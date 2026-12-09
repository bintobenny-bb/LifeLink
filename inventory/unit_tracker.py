from datetime import timedelta

from django.db import transaction
from django.utils import timezone

from donors.models import DonationRecord
from hospitals.models import HospitalProfile
from notifications.models import Notification
from notifications.services import create_notification, send_notification_email
from .models import BloodInventory, BloodUnit, StockAdjustmentLog, UnitEvent


class UnitTrackingError(Exception):
    """Domain validation error for serialized BloodUnit transitions."""


_ALLOWED_TRANSITIONS = {
    BloodUnit.UnitStatus.COLLECTED: {
        BloodUnit.UnitStatus.TESTED,
        BloodUnit.UnitStatus.SEPARATED,
        BloodUnit.UnitStatus.DISCARDED,
    },
    BloodUnit.UnitStatus.TESTED: {
        BloodUnit.UnitStatus.STORED,
        BloodUnit.UnitStatus.DISCARDED,
    },
    BloodUnit.UnitStatus.STORED: {
        BloodUnit.UnitStatus.ALLOCATED,
        BloodUnit.UnitStatus.IN_TRANSIT,
        BloodUnit.UnitStatus.DISCARDED,
    },
    BloodUnit.UnitStatus.ALLOCATED: {
        BloodUnit.UnitStatus.STORED,
        BloodUnit.UnitStatus.IN_TRANSIT,
        BloodUnit.UnitStatus.TRANSFUSED,
        BloodUnit.UnitStatus.DISCARDED,
    },
    BloodUnit.UnitStatus.IN_TRANSIT: {
        BloodUnit.UnitStatus.STORED,
        BloodUnit.UnitStatus.DISCARDED,
    },
    BloodUnit.UnitStatus.SEPARATED: set(),
    BloodUnit.UnitStatus.TRANSFUSED: set(),
    BloodUnit.UnitStatus.DISCARDED: set(),
}

_COMPONENT_SHELF_LIFE_DAYS = {
    BloodInventory.Component.WHOLE_BLOOD: 35,
    BloodInventory.Component.RED_CELLS: 42,
    BloodInventory.Component.PLASMA: 365,
    BloodInventory.Component.PLATELETS: 5,
    BloodInventory.Component.CRYOPRECIPITATE: 365,
}

_SEPARATION_TARGET_COMPONENTS = {
    BloodInventory.Component.RED_CELLS,
    BloodInventory.Component.PLASMA,
    BloodInventory.Component.PLATELETS,
    BloodInventory.Component.CRYOPRECIPITATE,
}


def _assert_transition(current_status, target_status):
    allowed = _ALLOWED_TRANSITIONS.get(current_status, set())
    if target_status not in allowed:
        raise UnitTrackingError(
            f"Invalid unit status transition from {current_status} to {target_status}."
        )


def create_units_from_verified_donation(*, hospital, donation_record_id, actor, notes=""):
    """Generate serialized BloodUnit record(s) from a verified hospital DonationRecord."""
    with transaction.atomic():
        try:
            record = (
                DonationRecord.objects.select_for_update()
                .select_related("donor", "hospital")
                .get(pk=donation_record_id, hospital=hospital)
            )
        except DonationRecord.DoesNotExist as exc:
            raise UnitTrackingError("Donation record was not found for this hospital.") from exc

        if record.verification_status != DonationRecord.VerificationStatus.VERIFIED:
            raise UnitTrackingError(
                "Only hospital-verified donations can generate serialized blood units."
            )

        if record.blood_units.exists():
            raise UnitTrackingError(
                "Serialized blood unit(s) have already been generated for this donation."
            )

        component = record.donation_type
        if component not in BloodInventory.Component.values:
            component = BloodInventory.Component.WHOLE_BLOOD

        shelf_days = _COMPONENT_SHELF_LIFE_DAYS.get(component, 35)
        expiry_date = record.donation_date + timedelta(days=shelf_days)

        created_units = []
        cleaned_notes = (notes or "").strip()
        for idx in range(max(1, record.units_donated)):
            unit = BloodUnit.objects.create(
                donation_record=record,
                blood_group=record.donor.blood_group,
                component=component,
                collected_date=record.donation_date,
                expiry_date=expiry_date,
                testing_status=BloodInventory.TestingStatus.PENDING,
                unit_status=BloodUnit.UnitStatus.COLLECTED,
                current_hospital=hospital,
                notes=cleaned_notes,
            )
            UnitEvent.objects.create(
                unit=unit,
                event_type=UnitEvent.EventType.COLLECTED,
                from_status="",
                to_status=BloodUnit.UnitStatus.COLLECTED,
                hospital=hospital,
                actor=actor,
                notes=cleaned_notes
                or f"Collected bag #{idx + 1} from verified donation #{record.id}.",
            )
            created_units.append(unit)
        return created_units


def separate_blood_unit(*, hospital, unit_id, actor, target_components, notes=""):
    """Split one Whole Blood parent unit into serialized child components."""
    cleaned_targets = [
        c for c in (target_components or []) if c in _SEPARATION_TARGET_COMPONENTS
    ]
    # Deduplicate preserving order
    unique_targets = list(dict.fromkeys(cleaned_targets))
    if not unique_targets:
        raise UnitTrackingError(
            "Select at least one valid component (Red Cells, Plasma, Platelets, or Cryoprecipitate)."
        )

    with transaction.atomic():
        try:
            parent = BloodUnit.objects.select_for_update().get(
                pk=unit_id, current_hospital=hospital
            )
        except BloodUnit.DoesNotExist as exc:
            raise UnitTrackingError("Blood unit not found at this hospital.") from exc

        if parent.component != BloodInventory.Component.WHOLE_BLOOD:
            raise UnitTrackingError(
                "Only Whole Blood units can undergo component separation."
            )
        _assert_transition(parent.unit_status, BloodUnit.UnitStatus.SEPARATED)
        if parent.separated_components.exists():
            raise UnitTrackingError(
                f"Unit {parent.unit_code} has already been separated."
            )

        from_status = parent.unit_status
        parent.unit_status = BloodUnit.UnitStatus.SEPARATED
        parent.save(update_fields=["unit_status", "updated_at"])
        UnitEvent.objects.create(
            unit=parent,
            event_type=UnitEvent.EventType.SEPARATED,
            from_status=from_status,
            to_status=BloodUnit.UnitStatus.SEPARATED,
            hospital=hospital,
            actor=actor,
            notes=(notes or "").strip()
            or f"Separated into {', '.join(unique_targets)}.",
        )

        children = []
        child_initial_status = (
            BloodUnit.UnitStatus.TESTED
            if parent.testing_status != BloodInventory.TestingStatus.PENDING
            else BloodUnit.UnitStatus.COLLECTED
        )
        for comp in unique_targets:
            shelf_days = _COMPONENT_SHELF_LIFE_DAYS.get(comp, 35)
            child = BloodUnit.objects.create(
                donation_record=parent.donation_record,
                parent_unit=parent,
                blood_group=parent.blood_group,
                component=comp,
                collected_date=parent.collected_date,
                expiry_date=parent.collected_date + timedelta(days=shelf_days),
                testing_status=parent.testing_status,
                unit_status=child_initial_status,
                current_hospital=hospital,
                notes=f"Separated from {parent.unit_code}.",
            )
            UnitEvent.objects.create(
                unit=child,
                event_type=UnitEvent.EventType.COLLECTED,
                from_status="",
                to_status=child_initial_status,
                hospital=hospital,
                actor=actor,
                notes=f"Component derived from parent unit {parent.unit_code}.",
            )
            children.append(child)
        return parent, children


def record_unit_testing(*, hospital, unit_id, actor, testing_status, notes=""):
    """Record laboratory screening outcome on a Collected unit."""
    if testing_status not in {
        BloodInventory.TestingStatus.CLEARED,
        BloodInventory.TestingStatus.REACTIVE,
    }:
        raise UnitTrackingError("Testing status must be Cleared or Reactive.")

    with transaction.atomic():
        try:
            unit = BloodUnit.objects.select_for_update().get(
                pk=unit_id, current_hospital=hospital
            )
        except BloodUnit.DoesNotExist as exc:
            raise UnitTrackingError("Blood unit not found at this hospital.") from exc

        _assert_transition(unit.unit_status, BloodUnit.UnitStatus.TESTED)
        from_status = unit.unit_status
        unit.testing_status = testing_status
        unit.unit_status = BloodUnit.UnitStatus.TESTED
        unit.save(update_fields=["testing_status", "unit_status", "updated_at"])

        UnitEvent.objects.create(
            unit=unit,
            event_type=UnitEvent.EventType.TESTED,
            from_status=from_status,
            to_status=BloodUnit.UnitStatus.TESTED,
            hospital=hospital,
            actor=actor,
            notes=(notes or "").strip()
            or f"Lab screening result recorded: {unit.get_testing_status_display()}.",
        )
        return unit


def store_cleared_unit(*, hospital, unit_id, actor, inventory_batch=None, notes=""):
    """Move a Cleared, non-expired unit into STORED and sync authoritative BloodInventory."""
    if hospital.verification_status != HospitalProfile.VerificationStatus.VERIFIED:
        raise UnitTrackingError(
            "Only verified hospitals can store blood units into available inventory."
        )

    today = timezone.localdate()
    with transaction.atomic():
        try:
            unit = BloodUnit.objects.select_for_update().get(
                pk=unit_id, current_hospital=hospital
            )
        except BloodUnit.DoesNotExist as exc:
            raise UnitTrackingError("Blood unit not found at this hospital.") from exc

        _assert_transition(unit.unit_status, BloodUnit.UnitStatus.STORED)
        if unit.testing_status != BloodInventory.TestingStatus.CLEARED:
            raise UnitTrackingError(
                f"Unit {unit.unit_code} cannot be stored until testing status is Cleared."
            )
        if unit.expiry_date <= today:
            raise UnitTrackingError(
                f"Unit {unit.unit_code} is expired and cannot be stored in available inventory."
            )

        if inventory_batch is not None:
            batch = BloodInventory.objects.select_for_update().get(
                pk=inventory_batch.id, hospital=hospital
            )
            if (
                batch.blood_group != unit.blood_group
                or batch.component != unit.component
            ):
                raise UnitTrackingError(
                    "Selected inventory batch blood group or component does not match this unit."
                )
            avail_before = batch.units_available
            res_before = batch.units_reserved
            batch.units_available = avail_before + 1
            batch.testing_status = BloodInventory.TestingStatus.CLEARED
            batch.inventory_status = BloodInventory.InventoryStatus.AVAILABLE
            batch.save(
                update_fields=[
                    "units_available",
                    "testing_status",
                    "inventory_status",
                    "updated_at",
                ]
            )
        else:
            batch, created = BloodInventory.objects.select_for_update().get_or_create(
                batch_number=f"UNT-{unit.unit_code}",
                defaults={
                    "hospital": hospital,
                    "blood_group": unit.blood_group,
                    "component": unit.component,
                    "units_available": 1,
                    "units_reserved": 0,
                    "collection_date": unit.collected_date,
                    "expiry_date": unit.expiry_date,
                    "testing_status": BloodInventory.TestingStatus.CLEARED,
                    "inventory_status": BloodInventory.InventoryStatus.AVAILABLE,
                    "storage_location": f"{hospital.hospital_name} Main Cold Storage",
                },
            )
            avail_before = 0 if created else batch.units_available
            res_before = 0 if created else batch.units_reserved
            if not created:
                batch.units_available = avail_before + 1
                batch.testing_status = BloodInventory.TestingStatus.CLEARED
                batch.inventory_status = BloodInventory.InventoryStatus.AVAILABLE
                batch.save(
                    update_fields=[
                        "units_available",
                        "testing_status",
                        "inventory_status",
                        "updated_at",
                    ]
                )

        StockAdjustmentLog.objects.create(
            inventory_batch=batch,
            action_type=StockAdjustmentLog.ActionType.MANUAL_ADJUSTMENT,
            available_delta=1,
            reserved_delta=0,
            available_before=avail_before,
            available_after=batch.units_available,
            reserved_before=res_before,
            reserved_after=batch.units_reserved,
            performed_by=actor,
            notes=f"Stored serialized unit {unit.unit_code} into batch {batch.batch_number}.",
        )

        from_status = unit.unit_status
        unit.unit_status = BloodUnit.UnitStatus.STORED
        unit.inventory_batch = batch
        unit.save(update_fields=["unit_status", "inventory_batch", "updated_at"])

        UnitEvent.objects.create(
            unit=unit,
            event_type=UnitEvent.EventType.STORED,
            from_status=from_status,
            to_status=BloodUnit.UnitStatus.STORED,
            hospital=hospital,
            actor=actor,
            notes=(notes or "").strip()
            or f"Stored in inventory batch {batch.batch_number}.",
        )
        return unit


def discard_blood_unit(*, hospital, unit_id, actor, reason):
    """Discard a unit and safely decrement linked STORED batch inventory if applicable."""
    cleaned_reason = (reason or "").strip()
    if not cleaned_reason:
        raise UnitTrackingError("A disposal reason is required to discard a blood unit.")

    with transaction.atomic():
        try:
            unit = BloodUnit.objects.select_for_update().get(
                pk=unit_id, current_hospital=hospital
            )
        except BloodUnit.DoesNotExist as exc:
            raise UnitTrackingError("Blood unit not found at this hospital.") from exc

        _assert_transition(unit.unit_status, BloodUnit.UnitStatus.DISCARDED)
        from_status = unit.unit_status

        if from_status == BloodUnit.UnitStatus.STORED and unit.inventory_batch_id:
            batch = BloodInventory.objects.select_for_update().get(
                pk=unit.inventory_batch_id
            )
            if batch.unreserved_units > 0 and batch.units_available > 0:
                avail_before = batch.units_available
                res_before = batch.units_reserved
                batch.units_available = avail_before - 1
                updates = ["units_available", "updated_at"]
                if batch.units_available == 0:
                    batch.inventory_status = BloodInventory.InventoryStatus.DISCARDED
                    updates.append("inventory_status")
                batch.save(update_fields=updates)
                StockAdjustmentLog.objects.create(
                    inventory_batch=batch,
                    action_type=StockAdjustmentLog.ActionType.MANUAL_ADJUSTMENT,
                    available_delta=-1,
                    reserved_delta=0,
                    available_before=avail_before,
                    available_after=batch.units_available,
                    reserved_before=res_before,
                    reserved_after=batch.units_reserved,
                    performed_by=actor,
                    notes=f"Discarded unit {unit.unit_code}: {cleaned_reason}",
                )

        unit.unit_status = BloodUnit.UnitStatus.DISCARDED
        unit.allocated_request = None
        unit.allocated_allocation = None
        unit.save(
            update_fields=[
                "unit_status",
                "allocated_request",
                "allocated_allocation",
                "updated_at",
            ]
        )

        UnitEvent.objects.create(
            unit=unit,
            event_type=UnitEvent.EventType.DISCARDED,
            from_status=from_status,
            to_status=BloodUnit.UnitStatus.DISCARDED,
            hospital=hospital,
            actor=actor,
            notes=cleaned_reason,
        )
        return unit


def sync_units_on_reserve(*, batch, blood_request, allocation, qty, hospital, actor):
    """Link available STORED BloodUnits on `batch` when reserving stock for a request."""
    units = list(
        BloodUnit.objects.filter(
            inventory_batch=batch,
            current_hospital=hospital,
            unit_status=BloodUnit.UnitStatus.STORED,
        )
        .select_for_update()
        .order_by("expiry_date", "id")[:qty]
    )
    for unit in units:
        unit.unit_status = BloodUnit.UnitStatus.ALLOCATED
        unit.allocated_request = blood_request
        unit.allocated_allocation = allocation
        unit.save(
            update_fields=[
                "unit_status",
                "allocated_request",
                "allocated_allocation",
                "updated_at",
            ]
        )
        UnitEvent.objects.create(
            unit=unit,
            event_type=UnitEvent.EventType.ALLOCATED,
            from_status=BloodUnit.UnitStatus.STORED,
            to_status=BloodUnit.UnitStatus.ALLOCATED,
            hospital=hospital,
            actor=actor,
            related_request=blood_request,
            notes=f"Reserved for request {blood_request.request_number}.",
        )
    return units


def sync_units_on_issue(*, allocation, blood_request, issue_qty, hospital, actor):
    """Mark issued BloodUnits as TRANSFUSED and notify original donors cleanly (no patient PII)."""
    allocated_units = list(
        BloodUnit.objects.filter(
            allocated_allocation=allocation,
            unit_status=BloodUnit.UnitStatus.ALLOCATED,
        )
        .select_for_update()
        .select_related("donation_record__donor__user")
        .order_by("id")
    )
    issued_units = allocated_units[:issue_qty]
    released_units = allocated_units[issue_qty:]

    for unit in issued_units:
        unit.unit_status = BloodUnit.UnitStatus.TRANSFUSED
        unit.save(update_fields=["unit_status", "updated_at"])
        UnitEvent.objects.create(
            unit=unit,
            event_type=UnitEvent.EventType.TRANSFUSED,
            from_status=BloodUnit.UnitStatus.ALLOCATED,
            to_status=BloodUnit.UnitStatus.TRANSFUSED,
            hospital=hospital,
            actor=actor,
            related_request=blood_request,
            notes=f"Clinically issued and transfused for request {blood_request.request_number}.",
        )
        if unit.donation_record_id and unit.donation_record.donor_id:
            donor_user = unit.donation_record.donor.user
            title = f"Thank You! Your Blood Unit ({unit.unit_code}) Helped Save a Life"
            if not Notification.objects.filter(recipient=donor_user, title=title).exists():
                notif = create_notification(
                    recipient=donor_user,
                    notification_type=Notification.NotificationType.SYSTEM,
                    title=title,
                    message=(
                        f"A {unit.get_component_display()} unit from your verified donation "
                        f"on {unit.collected_date.strftime('%d %b %Y')} was transfused to a patient "
                        f"in need at {hospital.hospital_name}. Thank you for your voluntary gift."
                    ),
                    send_email=False,
                )
                transaction.on_commit(lambda n=notif: send_notification_email(n))

    for unit in released_units:
        unit.unit_status = BloodUnit.UnitStatus.STORED
        unit.allocated_request = None
        unit.allocated_allocation = None
        unit.save(
            update_fields=[
                "unit_status",
                "allocated_request",
                "allocated_allocation",
                "updated_at",
            ]
        )
        UnitEvent.objects.create(
            unit=unit,
            event_type=UnitEvent.EventType.STORED,
            from_status=BloodUnit.UnitStatus.ALLOCATED,
            to_status=BloodUnit.UnitStatus.STORED,
            hospital=hospital,
            actor=actor,
            notes="Returned unissued reserved unit back to stored inventory.",
        )

    return issued_units


def sync_units_on_release(*, allocation, hospital, actor, reason=""):
    """Return any ALLOCATED BloodUnits on a released/expired reservation back to STORED."""
    units = list(
        BloodUnit.objects.filter(
            allocated_allocation=allocation,
            unit_status=BloodUnit.UnitStatus.ALLOCATED,
        )
        .select_for_update()
        .order_by("id")
    )
    for unit in units:
        unit.unit_status = BloodUnit.UnitStatus.STORED
        unit.allocated_request = None
        unit.allocated_allocation = None
        unit.save(
            update_fields=[
                "unit_status",
                "allocated_request",
                "allocated_allocation",
                "updated_at",
            ]
        )
        UnitEvent.objects.create(
            unit=unit,
            event_type=UnitEvent.EventType.STORED,
            from_status=BloodUnit.UnitStatus.ALLOCATED,
            to_status=BloodUnit.UnitStatus.STORED,
            hospital=hospital,
            actor=actor,
            notes=(reason or "").strip() or "Reservation released back to stored inventory.",
        )
    return units


def sync_units_on_transfer(
    *, source_batch, dest_batch, qty, source_hospital, dest_hospital, transfer, actor
):
    """Transfer serialized STORED BloodUnits between hospitals with IN_TRANSIT -> STORED events."""
    units = list(
        BloodUnit.objects.filter(
            inventory_batch=source_batch,
            current_hospital=source_hospital,
            unit_status=BloodUnit.UnitStatus.STORED,
        )
        .select_for_update()
        .order_by("expiry_date", "id")[:qty]
    )
    for unit in units:
        UnitEvent.objects.create(
            unit=unit,
            event_type=UnitEvent.EventType.IN_TRANSIT,
            from_status=BloodUnit.UnitStatus.STORED,
            to_status=BloodUnit.UnitStatus.IN_TRANSIT,
            hospital=source_hospital,
            actor=actor,
            related_transfer=transfer,
            notes=f"Dispatched in transfer #{transfer.id} to {dest_hospital.hospital_name}.",
        )
        unit.current_hospital = dest_hospital
        unit.inventory_batch = dest_batch
        unit.unit_status = BloodUnit.UnitStatus.STORED
        unit.save(
            update_fields=[
                "current_hospital",
                "inventory_batch",
                "unit_status",
                "updated_at",
            ]
        )
        UnitEvent.objects.create(
            unit=unit,
            event_type=UnitEvent.EventType.STORED,
            from_status=BloodUnit.UnitStatus.IN_TRANSIT,
            to_status=BloodUnit.UnitStatus.STORED,
            hospital=dest_hospital,
            actor=actor,
            related_transfer=transfer,
            notes=f"Received into {dest_batch.batch_number} from {source_hospital.hospital_name}.",
        )
    return units
