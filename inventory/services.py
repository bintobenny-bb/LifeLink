from datetime import timedelta

from django.db import transaction
from django.db.models import Sum
from django.utils import timezone

from accounts.audit import record_audit_event
from accounts.models import AuditLog
from hospitals.models import HospitalProfile
from notifications.models import Notification
from notifications.services import create_notification, send_notification_email
from requests_app.models import BloodRequest
from .compatibility import (
    get_compatible_donor_blood_groups,
    is_component_blood_compatible,
)
from .models import BloodInventory, InventoryAllocation, StockAdjustmentLog
from .unit_tracker import (
    sync_units_on_issue,
    sync_units_on_release,
    sync_units_on_reserve,
)

_ALLOCATABLE_REQUEST_STATUSES = {
    BloodRequest.RequestStatus.PENDING,
    BloodRequest.RequestStatus.UNDER_REVIEW,
    BloodRequest.RequestStatus.APPROVED,
    BloodRequest.RequestStatus.PARTIALLY_FULFILLED,
}


class AllocationError(Exception):
    """Domain validation or concurrency error during allocation/fulfillment."""


def _log_adjustment(
    *,
    batch,
    action_type,
    available_delta,
    reserved_delta,
    available_before,
    reserved_before,
    performed_by,
    blood_request=None,
    allocation=None,
    notes="",
):
    return StockAdjustmentLog.objects.create(
        inventory_batch=batch,
        blood_request=blood_request,
        allocation=allocation,
        action_type=action_type,
        available_delta=available_delta,
        reserved_delta=reserved_delta,
        available_before=available_before,
        available_after=batch.units_available,
        reserved_before=reserved_before,
        reserved_after=batch.units_reserved,
        performed_by=performed_by,
        notes=notes,
    )


def release_expired_reservations(*, hospital=None, performed_by=None):
    """Release overdue RESERVED allocations and restore unreserved batch stock."""
    now = timezone.now()
    with transaction.atomic():
        expired_qs = InventoryAllocation.objects.filter(
            status=InventoryAllocation.AllocationStatus.RESERVED,
            reserved_until__isnull=False,
            reserved_until__lt=now,
        )
        if hospital is not None:
            expired_qs = expired_qs.filter(hospital=hospital)

        expired_list = list(
            expired_qs.select_for_update().order_by("inventory_batch_id", "id")
        )
        if not expired_list:
            return 0

        batch_ids = sorted({alloc.inventory_batch_id for alloc in expired_list})
        batches_by_id = {
            batch.id: batch
            for batch in BloodInventory.objects.filter(id__in=batch_ids)
            .order_by("id")
            .select_for_update()
        }

        released_count = 0
        for alloc in expired_list:
            batch = batches_by_id[alloc.inventory_batch_id]
            available_before = batch.units_available
            reserved_before = batch.units_reserved

            release_qty = min(reserved_before, alloc.units_allocated)
            batch.units_reserved = max(0, reserved_before - release_qty)
            batch.save(update_fields=["units_reserved", "updated_at"])

            alloc.status = InventoryAllocation.AllocationStatus.EXPIRED
            alloc.released_at = now
            alloc.save(update_fields=["status", "released_at", "updated_at"])

            _log_adjustment(
                batch=batch,
                action_type=StockAdjustmentLog.ActionType.EXPIRE_RELEASE,
                available_delta=0,
                reserved_delta=batch.units_reserved - reserved_before,
                available_before=available_before,
                reserved_before=reserved_before,
                performed_by=performed_by,
                blood_request=alloc.blood_request,
                allocation=alloc,
                notes="Reservation expired automatically and returned to available stock.",
            )
            sync_units_on_release(
                allocation=alloc,
                hospital=alloc.hospital,
                actor=performed_by,
                reason="Reservation expired automatically and returned to stored inventory.",
            )
            released_count += 1

        return released_count


def get_request_allocation_summary(blood_request):
    """Return active reserved, issued, and remaining needed unit totals."""
    reserved_total = (
        blood_request.allocations.filter(
            status=InventoryAllocation.AllocationStatus.RESERVED
        ).aggregate(total=Sum("units_allocated"))["total"]
        or 0
    )
    issued_total = (
        blood_request.allocations.filter(
            status=InventoryAllocation.AllocationStatus.ISSUED
        ).aggregate(total=Sum("units_issued"))["total"]
        or 0
    )
    covered_total = reserved_total + issued_total
    remaining_needed = max(0, blood_request.units_required - covered_total)
    return {
        "reserved_units": reserved_total,
        "issued_units": issued_total,
        "covered_units": covered_total,
        "remaining_needed": remaining_needed,
    }


def get_compatible_batches_for_request(hospital, blood_request):
    """Return verified, non-expired compatible batches sorted by exactness & FEFO."""
    today = timezone.localdate()
    compatible_groups = get_compatible_donor_blood_groups(
        blood_request.blood_group, blood_request.component
    )
    already_reserved_batch_ids = set(
        blood_request.allocations.filter(
            status=InventoryAllocation.AllocationStatus.RESERVED
        ).values_list("inventory_batch_id", flat=True)
    )

    batches = (
        BloodInventory.objects.available()
        .filter(
            hospital=hospital,
            component=blood_request.component,
            blood_group__in=compatible_groups,
            expiry_date__gt=today,
        )
        .order_by("expiry_date", "id")
    )

    result = []
    for batch in batches:
        unreserved = batch.unreserved_units
        if unreserved <= 0:
            continue
        is_exact = batch.blood_group == blood_request.blood_group
        result.append({
            "batch": batch,
            "unreserved_units": unreserved,
            "match_tier": "EXACT" if is_exact else "COMPATIBLE",
            "already_reserved_for_request": batch.id in already_reserved_batch_ids,
        })

    result.sort(
        key=lambda row: (
            0 if row["match_tier"] == "EXACT" else 1,
            row["batch"].expiry_date,
            row["batch"].id,
        )
    )
    return result


def reserve_inventory_for_request(
    *,
    hospital,
    request_id,
    user,
    batch_quantities=None,
    auto_allocate=False,
    reservation_hours=48,
    clinical_notes="",
):
    """Atomically reserve compatible verified stock batches for a blood request.

    Never deducts physical ``units_available`` upon reservation. Uses row-level
    locks ordered deterministically to prevent concurrent over-allocation.
    """
    if hospital.verification_status != HospitalProfile.VerificationStatus.VERIFIED:
        raise AllocationError(
            "Only verified hospitals can allocate blood inventory."
        )

    release_expired_reservations(hospital=hospital, performed_by=user)

    now = timezone.now()
    today = timezone.localdate()
    reserved_until = now + timedelta(hours=max(1, int(reservation_hours or 48)))

    with transaction.atomic():
        try:
            blood_request = BloodRequest.objects.select_for_update().get(
                id=request_id,
                requesting_hospital=hospital,
            )
        except BloodRequest.DoesNotExist as exc:
            raise AllocationError(
                "Blood request not found for this hospital."
            ) from exc

        if blood_request.status not in _ALLOCATABLE_REQUEST_STATUSES:
            raise AllocationError(
                f"Requests in {blood_request.get_status_display()} status cannot be allocated."
            )

        summary = get_request_allocation_summary(blood_request)
        remaining_needed = summary["remaining_needed"]
        if remaining_needed <= 0:
            raise AllocationError(
                "This blood request already has sufficient reserved or issued units."
            )

        existing_reserved_batches = set(
            InventoryAllocation.objects.filter(
                blood_request=blood_request,
                status=InventoryAllocation.AllocationStatus.RESERVED,
            ).values_list("inventory_batch_id", flat=True)
        )

        allocations_plan = []
        if batch_quantities:
            clean_plan = {}
            for raw_id, raw_qty in batch_quantities.items():
                try:
                    batch_id = int(raw_id)
                    qty = int(raw_qty)
                except (TypeError, ValueError) as exc:
                    raise AllocationError(
                        "Batch allocation quantities must be positive whole numbers."
                    ) from exc
                if qty <= 0:
                    raise AllocationError(
                        "Allocation quantity for each selected batch must be at least 1."
                    )
                clean_plan[batch_id] = qty

            if not clean_plan:
                raise AllocationError("Select at least one batch unit to reserve.")

            planned_total = sum(clean_plan.values())
            if planned_total > remaining_needed:
                raise AllocationError(
                    f"Cannot reserve {planned_total} unit(s); only {remaining_needed} unit(s) remain unallocated for this request."
                )

            batch_ids = sorted(clean_plan.keys())
            locked_batches = {
                b.id: b
                for b in BloodInventory.objects.filter(id__in=batch_ids)
                .order_by("id")
                .select_for_update()
            }
            if len(locked_batches) != len(batch_ids):
                raise AllocationError("One or more selected batches were not found.")

            for batch_id in batch_ids:
                batch = locked_batches[batch_id]
                qty = clean_plan[batch_id]
                if batch_id in existing_reserved_batches:
                    raise AllocationError(
                        f"Batch {batch.batch_number} already has an active reservation for this request."
                    )
                _validate_batch_for_request(
                    batch=batch,
                    hospital=hospital,
                    blood_request=blood_request,
                    qty=qty,
                    today=today,
                )
                allocations_plan.append((batch, qty))

        elif auto_allocate:
            compatible_groups = get_compatible_donor_blood_groups(
                blood_request.blood_group, blood_request.component
            )
            candidate_ids = sorted(
                BloodInventory.objects.available()
                .filter(
                    hospital=hospital,
                    component=blood_request.component,
                    blood_group__in=compatible_groups,
                    expiry_date__gt=today,
                )
                .exclude(id__in=existing_reserved_batches)
                .values_list("id", flat=True)
            )
            locked_candidates = list(
                BloodInventory.objects.filter(id__in=candidate_ids)
                .order_by("id")
                .select_for_update()
            )
            locked_candidates.sort(
                key=lambda b: (
                    0 if b.blood_group == blood_request.blood_group else 1,
                    b.expiry_date,
                    b.id,
                )
            )

            needed = remaining_needed
            for batch in locked_candidates:
                if needed <= 0:
                    break
                if (
                    batch.testing_status != BloodInventory.TestingStatus.CLEARED
                    or batch.inventory_status != BloodInventory.InventoryStatus.AVAILABLE
                    or batch.expiry_date <= today
                ):
                    continue
                avail = batch.unreserved_units
                if avail <= 0:
                    continue
                take = min(needed, avail)
                allocations_plan.append((batch, take))
                needed -= take

            if not allocations_plan:
                raise AllocationError(
                    "No compatible unreserved blood units are currently available at this hospital."
                )
        else:
            raise AllocationError(
                "Choose batches to allocate or enable automatic compatible reservation."
            )

        created_allocations = []
        total_reserved_now = 0
        for batch, qty in allocations_plan:
            available_before = batch.units_available
            reserved_before = batch.units_reserved

            batch.units_reserved = reserved_before + qty
            batch.save(update_fields=["units_reserved", "updated_at"])

            allocation = InventoryAllocation.objects.create(
                blood_request=blood_request,
                inventory_batch=batch,
                hospital=hospital,
                units_allocated=qty,
                status=InventoryAllocation.AllocationStatus.RESERVED,
                reserved_until=reserved_until,
                allocated_by=user,
                clinical_notes=(clinical_notes or "").strip(),
            )
            _log_adjustment(
                batch=batch,
                action_type=StockAdjustmentLog.ActionType.RESERVE,
                available_delta=0,
                reserved_delta=qty,
                available_before=available_before,
                reserved_before=reserved_before,
                performed_by=user,
                blood_request=blood_request,
                allocation=allocation,
                notes=f"Reserved {qty} unit(s) for {blood_request.request_number}.",
            )
            sync_units_on_reserve(
                batch=batch,
                blood_request=blood_request,
                allocation=allocation,
                qty=qty,
                hospital=hospital,
                actor=user,
            )
            created_allocations.append(allocation)
            total_reserved_now += qty

        req_update_fields = []
        if blood_request.status in {
            BloodRequest.RequestStatus.PENDING,
            BloodRequest.RequestStatus.UNDER_REVIEW,
        }:
            blood_request.status = BloodRequest.RequestStatus.APPROVED
            req_update_fields.append("status")

        cleaned_notes = (clinical_notes or "").strip()
        if cleaned_notes and cleaned_notes != blood_request.admin_notes:
            blood_request.admin_notes = cleaned_notes
            req_update_fields.append("admin_notes")

        if req_update_fields:
            req_update_fields.append("updated_at")
            blood_request.save(update_fields=req_update_fields)

        notif = create_notification(
            recipient=blood_request.requested_by,
            notification_type=Notification.NotificationType.REQUEST_UPDATE,
            title=f"Stock Reserved for {blood_request.request_number}",
            message=(
                f"{hospital.hospital_name} verified and reserved {total_reserved_now} "
                f"compatible unit(s) for your request ({blood_request.get_blood_group_display()} "
                f"{blood_request.get_component_display()}). Status: {blood_request.get_status_display()}."
            ),
            related_request=blood_request,
            send_email=False,
        )
        transaction.on_commit(lambda n=notif: send_notification_email(n))

        record_audit_event(
            actor=user,
            action=AuditLog.ActionType.STOCK_ALLOCATED,
            target_model="BloodRequest",
            target_id=str(blood_request.id),
            details=(
                f"{hospital.hospital_name} reserved {total_reserved_now} unit(s) for "
                f"{blood_request.request_number}."
            ),
        )

        return created_allocations


def _validate_batch_for_request(*, batch, hospital, blood_request, qty, today):
    if batch.hospital_id != hospital.id:
        raise AllocationError(
            f"Batch {batch.batch_number} does not belong to {hospital.hospital_name}."
        )
    if batch.testing_status != BloodInventory.TestingStatus.CLEARED:
        raise AllocationError(
            f"Batch {batch.batch_number} has not passed screening clearance."
        )
    if batch.inventory_status != BloodInventory.InventoryStatus.AVAILABLE:
        raise AllocationError(
            f"Batch {batch.batch_number} is currently {batch.get_inventory_status_display()}."
        )
    if batch.expiry_date <= today:
        raise AllocationError(
            f"Batch {batch.batch_number} is expired and cannot be allocated."
        )
    compatible, _ = is_component_blood_compatible(
        donor_blood_group=batch.blood_group,
        donor_component=batch.component,
        recipient_blood_group=blood_request.blood_group,
        recipient_component=blood_request.component,
    )
    if not compatible:
        raise AllocationError(
            f"Batch {batch.batch_number} ({batch.get_blood_group_display()} "
            f"{batch.get_component_display()}) is not compatible with "
            f"{blood_request.get_blood_group_display()} {blood_request.get_component_display()}."
        )
    if qty > batch.unreserved_units:
        raise AllocationError(
            f"Batch {batch.batch_number} only has {batch.unreserved_units} unreserved unit(s) available."
        )


def issue_allocated_stock(
    *,
    hospital,
    request_id,
    allocation_id,
    user,
    units_to_issue,
    crossmatch_verified,
    clinical_notes="",
):
    """Clinically authorize and issue reserved stock, deducting physical inventory."""
    if not crossmatch_verified:
        raise AllocationError(
            "Crossmatch and final clinical authorization must be confirmed before issuing blood."
        )

    release_expired_reservations(hospital=hospital, performed_by=user)
    now = timezone.now()

    try:
        issue_qty = int(units_to_issue)
    except (TypeError, ValueError) as exc:
        raise AllocationError("Issued quantity must be a whole number.") from exc

    if issue_qty <= 0:
        raise AllocationError("Issued quantity must be at least 1 unit.")

    with transaction.atomic():
        try:
            blood_request = BloodRequest.objects.select_for_update().get(
                id=request_id,
                requesting_hospital=hospital,
            )
            allocation = InventoryAllocation.objects.select_for_update().get(
                id=allocation_id,
                blood_request=blood_request,
                hospital=hospital,
            )
            batch = BloodInventory.objects.select_for_update().get(
                id=allocation.inventory_batch_id,
                hospital=hospital,
            )
        except (
            BloodRequest.DoesNotExist,
            InventoryAllocation.DoesNotExist,
            BloodInventory.DoesNotExist,
        ) as exc:
            raise AllocationError(
                "Allocation record or blood request was not found."
            ) from exc

        if allocation.status != InventoryAllocation.AllocationStatus.RESERVED:
            raise AllocationError(
                f"Allocation is already {allocation.get_status_display()} and cannot be issued again."
            )

        today = timezone.localdate()
        if (
            hospital.verification_status
            != HospitalProfile.VerificationStatus.VERIFIED
        ):
            raise AllocationError(
                "Only verified hospitals can issue allocated blood inventory."
            )
        if batch.testing_status != BloodInventory.TestingStatus.CLEARED:
            raise AllocationError(
                f"Batch {batch.batch_number} is {batch.get_testing_status_display()} and cannot be issued."
            )
        if batch.inventory_status != BloodInventory.InventoryStatus.AVAILABLE:
            raise AllocationError(
                f"Batch {batch.batch_number} is {batch.get_inventory_status_display()} and cannot be issued."
            )
        if batch.expiry_date <= today:
            raise AllocationError(
                f"Batch {batch.batch_number} has expired and cannot be issued."
            )

        if issue_qty > allocation.units_allocated:
            raise AllocationError(
                f"Cannot issue {issue_qty} unit(s); only {allocation.units_allocated} unit(s) were reserved in this allocation."
            )

        if batch.units_available < issue_qty:
            raise AllocationError(
                f"Insufficient physical units remaining in batch {batch.batch_number}."
            )

        available_before = batch.units_available
        reserved_before = batch.units_reserved

        batch.units_available = available_before - issue_qty
        batch.units_reserved = max(0, reserved_before - allocation.units_allocated)
        batch.save(
            update_fields=["units_available", "units_reserved", "updated_at"]
        )

        allocation.status = InventoryAllocation.AllocationStatus.ISSUED
        allocation.units_issued = issue_qty
        allocation.crossmatch_verified = True
        allocation.issued_by = user
        allocation.issued_at = now
        if clinical_notes:
            allocation.clinical_notes = clinical_notes.strip()
        allocation.save(
            update_fields=[
                "status",
                "units_issued",
                "crossmatch_verified",
                "issued_by",
                "issued_at",
                "clinical_notes",
                "updated_at",
            ]
        )

        _log_adjustment(
            batch=batch,
            action_type=StockAdjustmentLog.ActionType.ISSUE_DEDUCTION,
            available_delta=batch.units_available - available_before,
            reserved_delta=batch.units_reserved - reserved_before,
            available_before=available_before,
            reserved_before=reserved_before,
            performed_by=user,
            blood_request=blood_request,
            allocation=allocation,
            notes=(
                clinical_notes.strip()
                or f"Issued {issue_qty} unit(s) for {blood_request.request_number}."
            ),
        )
        sync_units_on_issue(
            allocation=allocation,
            blood_request=blood_request,
            issue_qty=issue_qty,
            hospital=hospital,
            actor=user,
        )

        total_issued = (
            InventoryAllocation.objects.filter(
                blood_request=blood_request,
                status=InventoryAllocation.AllocationStatus.ISSUED,
            ).aggregate(total=Sum("units_issued"))["total"]
            or 0
        )
        new_status = (
            BloodRequest.RequestStatus.FULFILLED
            if total_issued >= blood_request.units_required
            else BloodRequest.RequestStatus.PARTIALLY_FULFILLED
        )
        blood_request.status = new_status
        req_updates = ["status", "updated_at"]
        if clinical_notes:
            blood_request.admin_notes = clinical_notes.strip()
            req_updates.append("admin_notes")
        blood_request.save(update_fields=req_updates)

        notif = create_notification(
            recipient=blood_request.requested_by,
            notification_type=Notification.NotificationType.REQUEST_UPDATE,
            title=f"Blood Units Issued for {blood_request.request_number}",
            message=(
                f"{hospital.hospital_name} issued {issue_qty} unit(s) from batch "
                f"{batch.batch_number}. Total fulfilled: {total_issued} of "
                f"{blood_request.units_required} unit(s). Current status: "
                f"{blood_request.get_status_display()}."
            ),
            related_request=blood_request,
            send_email=False,
        )
        transaction.on_commit(lambda n=notif: send_notification_email(n))

        record_audit_event(
            actor=user,
            action=AuditLog.ActionType.STOCK_ISSUED,
            target_model="InventoryAllocation",
            target_id=str(allocation.id),
            details=(
                f"{hospital.hospital_name} issued {issue_qty} unit(s) from batch "
                f"{batch.batch_number} for {blood_request.request_number}."
            ),
        )

        return allocation


def release_allocation(
    *,
    hospital,
    request_id,
    allocation_id,
    user,
    reason="",
):
    """Cancel an active reservation and return held units to unreserved stock."""
    now = timezone.now()
    with transaction.atomic():
        try:
            blood_request = BloodRequest.objects.select_for_update().get(
                id=request_id,
                requesting_hospital=hospital,
            )
            allocation = InventoryAllocation.objects.select_for_update().get(
                id=allocation_id,
                blood_request=blood_request,
                hospital=hospital,
            )
            batch = BloodInventory.objects.select_for_update().get(
                id=allocation.inventory_batch_id,
                hospital=hospital,
            )
        except (
            BloodRequest.DoesNotExist,
            InventoryAllocation.DoesNotExist,
            BloodInventory.DoesNotExist,
        ) as exc:
            raise AllocationError(
                "Reserved allocation was not found for this hospital."
            ) from exc

        if allocation.status != InventoryAllocation.AllocationStatus.RESERVED:
            raise AllocationError(
                "Only active reserved allocations can be released."
            )

        available_before = batch.units_available
        reserved_before = batch.units_reserved
        release_qty = min(reserved_before, allocation.units_allocated)

        batch.units_reserved = max(0, reserved_before - release_qty)
        batch.save(update_fields=["units_reserved", "updated_at"])

        allocation.status = InventoryAllocation.AllocationStatus.CANCELLED
        allocation.released_at = now
        if reason:
            allocation.clinical_notes = reason.strip()
        allocation.save(
            update_fields=[
                "status",
                "released_at",
                "clinical_notes",
                "updated_at",
            ]
        )

        _log_adjustment(
            batch=batch,
            action_type=StockAdjustmentLog.ActionType.RELEASE,
            available_delta=0,
            reserved_delta=batch.units_reserved - reserved_before,
            available_before=available_before,
            reserved_before=reserved_before,
            performed_by=user,
            blood_request=blood_request,
            allocation=allocation,
            notes=reason.strip()
            or f"Released {release_qty} reserved unit(s) for {blood_request.request_number}.",
        )
        sync_units_on_release(
            allocation=allocation,
            hospital=hospital,
            actor=user,
            reason=reason.strip(),
        )
        return allocation


def release_all_open_allocations_for_request(
    *,
    blood_request,
    performed_by,
    reason="Request closed before issue",
):
    """Release every active RESERVED allocation belonging to a request."""
    now = timezone.now()
    with transaction.atomic():
        open_allocs = list(
            InventoryAllocation.objects.filter(
                blood_request=blood_request,
                status=InventoryAllocation.AllocationStatus.RESERVED,
            )
            .select_for_update()
            .order_by("inventory_batch_id", "id")
        )
        if not open_allocs:
            return 0

        batch_ids = sorted({a.inventory_batch_id for a in open_allocs})
        batches_by_id = {
            b.id: b
            for b in BloodInventory.objects.filter(id__in=batch_ids)
            .order_by("id")
            .select_for_update()
        }

        for alloc in open_allocs:
            batch = batches_by_id[alloc.inventory_batch_id]
            available_before = batch.units_available
            reserved_before = batch.units_reserved
            release_qty = min(reserved_before, alloc.units_allocated)

            batch.units_reserved = max(0, reserved_before - release_qty)
            batch.save(update_fields=["units_reserved", "updated_at"])

            alloc.status = InventoryAllocation.AllocationStatus.CANCELLED
            alloc.released_at = now
            alloc.clinical_notes = reason
            alloc.save(
                update_fields=[
                    "status",
                    "released_at",
                    "clinical_notes",
                    "updated_at",
                ]
            )

            _log_adjustment(
                batch=batch,
                action_type=StockAdjustmentLog.ActionType.RELEASE,
                available_delta=0,
                reserved_delta=batch.units_reserved - reserved_before,
                available_before=available_before,
                reserved_before=reserved_before,
                performed_by=performed_by,
                blood_request=blood_request,
                allocation=alloc,
                notes=reason,
            )
            sync_units_on_release(
                allocation=alloc,
                hospital=alloc.hospital,
                actor=performed_by,
                reason=reason,
            )

        return len(open_allocs)
