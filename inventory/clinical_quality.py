from collections import defaultdict
from datetime import timedelta

from django.db import transaction
from django.db.models import Count, Sum
from django.utils import timezone

from accounts.audit import record_audit_event
from accounts.models import AuditLog
from donors.models import DonationRecord
from .models import (
    BloodInventory,
    BloodUnit,
    InventoryAllocation,
    StockAdjustmentLog,
    TTIScreeningPanel,
    UnitEvent,
    WastageRecord,
)
from .unit_tracker import UnitTrackingError, discard_blood_unit


class ClinicalQualityError(Exception):
    """Domain validation error in TTI screening, wastage governance, or reconciliation."""


def record_tti_screening(
    *,
    hospital,
    unit_id,
    actor,
    hiv_result,
    hbsag_result,
    hcv_result,
    syphilis_result,
    malaria_result,
    assay_method,
    reagent_lot_number,
    notes="",
):
    """Record 5-marker TTI panel on a BloodUnit; auto-quarantine/block if any marker is reactive."""
    lot = (reagent_lot_number or "").strip()
    if not lot:
        raise ClinicalQualityError("Reagent lot number is required for TTI screening.")

    if assay_method not in TTIScreeningPanel.AssayMethod.values:
        raise ClinicalQualityError("Invalid TTI assay method selected.")

    markers = {
        "hiv_result": hiv_result,
        "hbsag_result": hbsag_result,
        "hcv_result": hcv_result,
        "syphilis_result": syphilis_result,
        "malaria_result": malaria_result,
    }
    for name, val in markers.items():
        if val not in TTIScreeningPanel.MarkerResult.values:
            raise ClinicalQualityError(f"Invalid marker result for {name}.")

    any_reactive = any(
        val != TTIScreeningPanel.MarkerResult.NON_REACTIVE for val in markers.values()
    )
    overall_status = (
        BloodInventory.TestingStatus.REACTIVE
        if any_reactive
        else BloodInventory.TestingStatus.CLEARED
    )

    with transaction.atomic():
        try:
            unit = BloodUnit.objects.select_for_update().get(
                pk=unit_id, current_hospital=hospital
            )
        except BloodUnit.DoesNotExist as exc:
            raise ClinicalQualityError("Blood unit not found at this hospital.") from exc

        if unit.unit_status in {
            BloodUnit.UnitStatus.TRANSFUSED,
            BloodUnit.UnitStatus.DISCARDED,
            BloodUnit.UnitStatus.SEPARATED,
        }:
            raise ClinicalQualityError(
                f"Unit {unit.unit_code} is {unit.get_unit_status_display()} and cannot be screened."
            )

        panel = TTIScreeningPanel.objects.create(
            unit=unit,
            hospital=hospital,
            assay_method=assay_method,
            reagent_lot_number=lot,
            overall_status=overall_status,
            screened_by=actor,
            screened_at=timezone.now(),
            notes=(notes or "").strip(),
            **markers,
        )

        from_status = unit.unit_status
        unit.testing_status = overall_status
        if overall_status == BloodInventory.TestingStatus.REACTIVE:
            # Auto-quarantine linked batch if present and move unit out of STORED/ALLOCATED
            if unit.inventory_batch_id:
                batch = BloodInventory.objects.select_for_update().get(
                    pk=unit.inventory_batch_id
                )
                batch.testing_status = BloodInventory.TestingStatus.REACTIVE
                batch.inventory_status = BloodInventory.InventoryStatus.QUARANTINED
                batch.save(
                    update_fields=["testing_status", "inventory_status", "updated_at"]
                )
            unit.unit_status = BloodUnit.UnitStatus.TESTED
            unit.allocated_request = None
            unit.allocated_allocation = None
            unit.save(
                update_fields=[
                    "testing_status",
                    "unit_status",
                    "allocated_request",
                    "allocated_allocation",
                    "updated_at",
                ]
            )
            UnitEvent.objects.create(
                unit=unit,
                event_type=UnitEvent.EventType.TESTED,
                from_status=from_status,
                to_status=BloodUnit.UnitStatus.TESTED,
                hospital=hospital,
                actor=actor,
                notes=(
                    f"TTI Screening ({assay_method}, Lot {lot}): REACTIVE — unit quarantined."
                ),
            )
        else:
            if unit.unit_status == BloodUnit.UnitStatus.COLLECTED:
                unit.unit_status = BloodUnit.UnitStatus.TESTED
            unit.save(update_fields=["testing_status", "unit_status", "updated_at"])
            UnitEvent.objects.create(
                unit=unit,
                event_type=UnitEvent.EventType.TESTED,
                from_status=from_status,
                to_status=unit.unit_status,
                hospital=hospital,
                actor=actor,
                notes=f"TTI Screening ({assay_method}, Lot {lot}): All 5 markers Non-Reactive.",
            )

        record_audit_event(
            actor=actor,
            action=AuditLog.ActionType.TTI_SCREENED,
            target_model="BloodUnit",
            target_id=str(unit.id),
            details=(
                f"TTI panel #{panel.id} ({assay_method}, lot {lot}) on unit {unit.unit_code}: "
                f"{overall_status}."
            ),
        )
        return panel


def record_wastage_disposal(
    *,
    hospital,
    actor,
    reason,
    unit_id=None,
    batch_id=None,
    units_discarded=1,
    notes="",
):
    """Create structured WastageRecord (pending second-person witness sign-off)."""
    if reason not in WastageRecord.WastageReason.values:
        raise ClinicalQualityError("Select a valid structured wastage reason.")

    cleaned_notes = (notes or "").strip()
    reason_label = dict(WastageRecord.WastageReason.choices).get(reason, reason)
    full_reason = f"{reason_label}" + (f" - {cleaned_notes}" if cleaned_notes else "")

    with transaction.atomic():
        if unit_id is not None:
            try:
                unit = BloodUnit.objects.select_for_update().get(
                    pk=unit_id, current_hospital=hospital
                )
            except BloodUnit.DoesNotExist as exc:
                raise ClinicalQualityError("Blood unit not found at this hospital.") from exc

            if WastageRecord.objects.filter(blood_unit=unit).exists():
                raise ClinicalQualityError(
                    f"Wastage disposal has already been recorded for unit {unit.unit_code}."
                )

            try:
                discard_blood_unit(
                    hospital=hospital,
                    unit_id=unit.id,
                    actor=actor,
                    reason=full_reason,
                )
            except UnitTrackingError as exc:
                raise ClinicalQualityError(str(exc)) from exc

            return WastageRecord.objects.create(
                hospital=hospital,
                blood_unit=unit,
                inventory_batch=unit.inventory_batch,
                units_discarded=1,
                reason=reason,
                notes=cleaned_notes,
                recorded_by=actor,
                disposal_verified=False,
            )

        if batch_id is not None:
            try:
                batch = BloodInventory.objects.select_for_update().get(
                    pk=batch_id, hospital=hospital
                )
            except BloodInventory.DoesNotExist as exc:
                raise ClinicalQualityError("Inventory batch not found at this hospital.") from exc

            try:
                qty = int(units_discarded)
            except (TypeError, ValueError) as exc:
                raise ClinicalQualityError("Units discarded must be a whole number.") from exc

            if qty < 1 or qty > batch.unreserved_units:
                raise ClinicalQualityError(
                    f"Can discard between 1 and {batch.unreserved_units} unreserved unit(s) from batch {batch.batch_number}."
                )

            avail_before = batch.units_available
            res_before = batch.units_reserved
            batch.units_available = avail_before - qty
            updates = ["units_available", "updated_at"]
            if batch.units_available == 0:
                batch.inventory_status = BloodInventory.InventoryStatus.DISCARDED
                updates.append("inventory_status")
            batch.save(update_fields=updates)

            StockAdjustmentLog.objects.create(
                inventory_batch=batch,
                action_type=StockAdjustmentLog.ActionType.MANUAL_ADJUSTMENT,
                available_delta=-qty,
                reserved_delta=0,
                available_before=avail_before,
                available_after=batch.units_available,
                reserved_before=res_before,
                reserved_after=batch.units_reserved,
                performed_by=actor,
                notes=f"Structured wastage disposal: {full_reason}",
            )

            return WastageRecord.objects.create(
                hospital=hospital,
                inventory_batch=batch,
                units_discarded=qty,
                reason=reason,
                notes=cleaned_notes,
                recorded_by=actor,
                disposal_verified=False,
            )

        raise ClinicalQualityError("Specify a blood unit or inventory batch to discard.")


def witness_wastage_disposal(*, hospital, wastage_id, witness):
    """Second-person disposal sign-off (enforces witness != recorded_by)."""
    with transaction.atomic():
        try:
            record = WastageRecord.objects.select_for_update().get(
                pk=wastage_id, hospital=hospital
            )
        except WastageRecord.DoesNotExist as exc:
            raise ClinicalQualityError("Wastage record not found at this hospital.") from exc

        if record.disposal_verified:
            raise ClinicalQualityError("This wastage disposal has already been verified.")

        if record.recorded_by_id and record.recorded_by_id == witness.id:
            raise ClinicalQualityError(
                "Second-person disposal verification must be completed by a different authorized staff member."
            )

        record.disposal_verified = True
        record.witnessed_by = witness
        record.witnessed_at = timezone.now()
        record.save(
            update_fields=["disposal_verified", "witnessed_by", "witnessed_at"]
        )

        record_audit_event(
            actor=witness,
            action=AuditLog.ActionType.WASTAGE_VERIFIED,
            target_model="WastageRecord",
            target_id=str(record.id),
            details=f"Verified disposal of {record.units_discarded} unit(s) ({record.get_reason_display()}).",
        )
        return record


def run_hospital_stock_reconciliation(hospital):
    """Compare digital BloodInventory pools against serialized BloodUnits & flag anomalies."""
    today = timezone.localdate()
    soon_cutoff = today + timedelta(days=7)

    batches = list(BloodInventory.objects.filter(hospital=hospital).order_by("id"))
    units = list(
        BloodUnit.objects.filter(current_hospital=hospital)
        .select_related("inventory_batch", "donation_record")
        .order_by("id")
    )

    units_by_batch = defaultdict(list)
    mismatched_units = []
    for unit in units:
        if unit.inventory_batch_id:
            units_by_batch[unit.inventory_batch_id].append(unit)
        if unit.unit_status == BloodUnit.UnitStatus.STORED:
            reasons = []
            if unit.testing_status != BloodInventory.TestingStatus.CLEARED:
                reasons.append("Stored unit is not Cleared")
            if unit.expiry_date <= today:
                reasons.append("Stored unit is expired")
            if unit.inventory_batch_id:
                b = unit.inventory_batch
                if (
                    b.hospital_id != unit.current_hospital_id
                    or b.blood_group != unit.blood_group
                    or b.component != unit.component
                ):
                    reasons.append("Unit metadata disagrees with linked batch")
            if reasons:
                mismatched_units.append({"unit": unit, "reasons": reasons})

    missing_units = []
    duplicate_units = []
    for batch in batches:
        linked = [
            u
            for u in units_by_batch.get(batch.id, [])
            if u.unit_status
            in {BloodUnit.UnitStatus.STORED, BloodUnit.UnitStatus.ALLOCATED}
        ]
        if linked and len(linked) < batch.units_available:
            missing_units.append({
                "batch": batch,
                "digital_units": batch.units_available,
                "tracked_units": len(linked),
                "gap": batch.units_available - len(linked),
            })
        elif batch.batch_number.startswith("UNT-") and batch.units_available > 0 and not linked:
            missing_units.append({
                "batch": batch,
                "digital_units": batch.units_available,
                "tracked_units": 0,
                "gap": batch.units_available,
            })
        if len(linked) > batch.units_available:
            duplicate_units.append({
                "batch": batch,
                "digital_units": batch.units_available,
                "tracked_units": len(linked),
                "excess": len(linked) - batch.units_available,
            })

    expiring_units = [
        u
        for u in units
        if u.unit_status
        in {BloodUnit.UnitStatus.STORED, BloodUnit.UnitStatus.TESTED}
        and today < u.expiry_date <= soon_cutoff
    ]

    return {
        "missing_units": missing_units,
        "duplicate_units": duplicate_units,
        "mismatched_units": mismatched_units,
        "expiring_units": expiring_units,
        "total_discrepancies": (
            len(missing_units) + len(duplicate_units) + len(mismatched_units)
        ),
    }


def build_nbtc_monthly_summary(*, hospital, year=None, month=None):
    """Build anonymized monthly NBTC compliance metrics for a hospital."""
    from datetime import datetime

    today = timezone.localdate()
    target_year = int(year or today.year)
    target_month = int(month or today.month)
    tz = timezone.get_current_timezone()
    month_start = timezone.make_aware(datetime(target_year, target_month, 1), tz)
    if target_month == 12:
        next_month_start = timezone.make_aware(datetime(target_year + 1, 1, 1), tz)
    else:
        next_month_start = timezone.make_aware(
            datetime(target_year, target_month + 1, 1), tz
        )

    verified_donations = DonationRecord.objects.filter(
        hospital=hospital,
        verification_status=DonationRecord.VerificationStatus.VERIFIED,
        donation_date__year=target_year,
        donation_date__month=target_month,
    ).count()

    separated_units = BloodUnit.objects.filter(
        current_hospital=hospital,
        unit_status=BloodUnit.UnitStatus.SEPARATED,
        collected_date__year=target_year,
        collected_date__month=target_month,
    ).count()

    tti_qs = TTIScreeningPanel.objects.filter(
        hospital=hospital,
        screened_at__gte=month_start,
        screened_at__lt=next_month_start,
    )
    tti_total = tti_qs.count()
    tti_reactive = tti_qs.filter(
        overall_status=BloodInventory.TestingStatus.REACTIVE
    ).count()

    wastage_qs = WastageRecord.objects.filter(
        hospital=hospital,
        created_at__gte=month_start,
        created_at__lt=next_month_start,
    )
    wastage_total = wastage_qs.aggregate(total=Sum("units_discarded"))["total"] or 0
    wastage_by_reason = list(
        wastage_qs.values("reason")
        .annotate(units=Sum("units_discarded"), records=Count("id"))
        .order_by("-units")
    )

    units_issued = (
        InventoryAllocation.objects.filter(
            hospital=hospital,
            status=InventoryAllocation.AllocationStatus.ISSUED,
            issued_at__gte=month_start,
            issued_at__lt=next_month_start,
        ).aggregate(total=Sum("units_issued"))["total"]
        or 0
    )

    return {
        "year": target_year,
        "month": target_month,
        "verified_donations": verified_donations,
        "separated_units": separated_units,
        "tti_total_screened": tti_total,
        "tti_reactive_count": tti_reactive,
        "wastage_units_total": wastage_total,
        "wastage_by_reason": wastage_by_reason,
        "units_issued": units_issued,
    }
