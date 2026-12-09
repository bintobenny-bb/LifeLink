from datetime import timedelta

from django import forms
from django.conf import settings
from django.db import transaction
from django.db.models import Sum
from django.utils import timezone

from accounts.audit import record_audit_event
from accounts.models import AuditLog, User
from hospitals.models import HospitalProfile
from notifications.models import Notification
from notifications.services import create_notification
from .models import (
    FREE_UNITS_EXPRESSION,
    BloodInventory,
    BloodStockTransfer,
    StockAdjustmentLog,
)
from .unit_tracker import sync_units_on_transfer


class StockTransferError(Exception):
    """Domain validation or concurrency error during hospital stock transfer."""


def request_stock_transfer(
    *,
    destination_hospital,
    source_batch_id,
    units_requested,
    requested_by,
    notes="",
):
    """Create a pending stock transfer request from another verified hospital's batch."""
    if (
        destination_hospital.verification_status
        != HospitalProfile.VerificationStatus.VERIFIED
    ):
        raise StockTransferError(
            "Only verified hospitals can request blood stock transfers."
        )

    try:
        qty = int(units_requested)
    except (TypeError, ValueError) as exc:
        raise StockTransferError("Requested transfer quantity must be a whole number.") from exc

    if qty <= 0:
        raise StockTransferError("Requested transfer quantity must be at least 1 unit.")

    today = timezone.localdate()
    source_batch = (
        BloodInventory.objects.select_related("hospital", "hospital__user")
        .filter(pk=source_batch_id)
        .first()
    )
    if source_batch is None:
        raise StockTransferError("Source blood inventory batch was not found.")

    source_hospital = source_batch.hospital
    if source_hospital.id == destination_hospital.id:
        raise StockTransferError(
            "Source and destination hospitals must be different."
        )

    if (
        source_hospital.verification_status
        != HospitalProfile.VerificationStatus.VERIFIED
    ):
        raise StockTransferError(
            "Stock can only be requested from a verified hospital."
        )

    if (
        source_batch.inventory_status != BloodInventory.InventoryStatus.AVAILABLE
        or source_batch.testing_status != BloodInventory.TestingStatus.CLEARED
        or source_batch.expiry_date <= today
    ):
        raise StockTransferError(
            "Only cleared, non-expired Available batches can be transferred."
        )

    if qty > source_batch.unreserved_units:
        raise StockTransferError(
            f"Batch {source_batch.batch_number} only has {source_batch.unreserved_units} "
            "unreserved unit(s) available for transfer."
        )

    transfer = BloodStockTransfer.objects.create(
        source_hospital=source_hospital,
        destination_hospital=destination_hospital,
        source_batch=source_batch,
        units_requested=qty,
        status=BloodStockTransfer.TransferStatus.PENDING,
        requested_by=requested_by,
        notes=(notes or "").strip(),
    )

    create_notification(
        recipient=source_hospital.user,
        notification_type=Notification.NotificationType.INVENTORY_ALERT,
        title=f"Incoming Stock Transfer Request from {destination_hospital.hospital_name}",
        message=(
            f"{destination_hospital.hospital_name} requested {qty} unit(s) of "
            f"{source_batch.get_blood_group_display()} {source_batch.get_component_display()} "
            f"from batch {source_batch.batch_number}."
        ),
    )
    return transfer


def process_stock_transfer(
    *,
    transfer_id,
    source_hospital,
    actor,
    action,
    notes="",
):
    """Approve/complete or reject a pending outgoing stock transfer atomically."""
    if action not in {"APPROVE", "REJECT"}:
        raise StockTransferError("Invalid transfer action.")

    today = timezone.localdate()
    now = timezone.now()

    with transaction.atomic():
        try:
            transfer = (
                BloodStockTransfer.objects.select_for_update()
                .select_related(
                    "source_hospital",
                    "destination_hospital",
                    "destination_hospital__user",
                    "source_batch",
                )
                .get(pk=transfer_id, source_hospital=source_hospital)
            )
        except BloodStockTransfer.DoesNotExist as exc:
            raise StockTransferError(
                "Transfer request was not found for this hospital."
            ) from exc

        if transfer.status != BloodStockTransfer.TransferStatus.PENDING:
            raise StockTransferError(
                f"Transfer is already {transfer.get_status_display()}."
            )

        cleaned_notes = (notes or "").strip()

        if action == "REJECT":
            transfer.status = BloodStockTransfer.TransferStatus.REJECTED
            transfer.approved_by = actor
            if cleaned_notes:
                transfer.notes = cleaned_notes
            transfer.save(
                update_fields=["status", "approved_by", "notes", "updated_at"]
            )
            dest_user = transfer.destination_hospital.user
            transaction.on_commit(
                lambda: None
            )
            notif = create_notification(
                recipient=dest_user,
                notification_type=Notification.NotificationType.INVENTORY_ALERT,
                title=f"Stock Transfer Rejected by {source_hospital.hospital_name}",
                message=(
                    f"Your request for {transfer.units_requested} unit(s) from batch "
                    f"{transfer.source_batch.batch_number} was rejected."
                ),
                send_email=False,
            )
            return transfer

        # APPROVE & COMPLETE transfer with row lock on source batch
        batch = BloodInventory.objects.select_for_update().get(
            pk=transfer.source_batch_id
        )
        if (
            batch.inventory_status != BloodInventory.InventoryStatus.AVAILABLE
            or batch.testing_status != BloodInventory.TestingStatus.CLEARED
            or batch.expiry_date <= today
        ):
            raise StockTransferError(
                f"Source batch {batch.batch_number} is no longer cleared or non-expired."
            )

        if transfer.units_requested > batch.unreserved_units:
            raise StockTransferError(
                f"Source batch {batch.batch_number} only has {batch.unreserved_units} "
                "unreserved unit(s) remaining."
            )

        available_before = batch.units_available
        reserved_before = batch.units_reserved
        qty = transfer.units_requested

        batch.units_available = available_before - qty
        batch.save(update_fields=["units_available", "updated_at"])

        dest_batch = BloodInventory.objects.create(
            hospital=transfer.destination_hospital,
            blood_group=batch.blood_group,
            component=batch.component,
            batch_number=f"TRF-{transfer.id}-{batch.batch_number}"[:100],
            units_available=qty,
            units_reserved=0,
            collection_date=batch.collection_date,
            expiry_date=batch.expiry_date,
            testing_status=BloodInventory.TestingStatus.CLEARED,
            inventory_status=BloodInventory.InventoryStatus.AVAILABLE,
            storage_location=f"Transferred from {source_hospital.hospital_name}"[:150],
        )

        StockAdjustmentLog.objects.create(
            inventory_batch=batch,
            action_type=StockAdjustmentLog.ActionType.MANUAL_ADJUSTMENT,
            available_delta=-qty,
            reserved_delta=0,
            available_before=available_before,
            available_after=batch.units_available,
            reserved_before=reserved_before,
            reserved_after=batch.units_reserved,
            performed_by=actor,
            notes=(
                f"Stock transfer #{transfer.id} out to "
                f"{transfer.destination_hospital.hospital_name}."
            ),
        )
        StockAdjustmentLog.objects.create(
            inventory_batch=dest_batch,
            action_type=StockAdjustmentLog.ActionType.MANUAL_ADJUSTMENT,
            available_delta=qty,
            reserved_delta=0,
            available_before=0,
            available_after=dest_batch.units_available,
            reserved_before=0,
            reserved_after=0,
            performed_by=actor,
            notes=(
                f"Stock transfer #{transfer.id} received from "
                f"{source_hospital.hospital_name}."
            ),
        )

        transfer.destination_batch = dest_batch
        transfer.units_transferred = qty
        transfer.status = BloodStockTransfer.TransferStatus.COMPLETED
        transfer.approved_by = actor
        transfer.completed_at = now
        if cleaned_notes:
            transfer.notes = cleaned_notes
        transfer.save(
            update_fields=[
                "destination_batch",
                "units_transferred",
                "status",
                "approved_by",
                "completed_at",
                "notes",
                "updated_at",
            ]
        )
        sync_units_on_transfer(
            source_batch=batch,
            dest_batch=dest_batch,
            qty=qty,
            source_hospital=source_hospital,
            dest_hospital=transfer.destination_hospital,
            transfer=transfer,
            actor=actor,
        )

        create_notification(
            recipient=transfer.destination_hospital.user,
            notification_type=Notification.NotificationType.INVENTORY_ALERT,
            title=f"Stock Transfer Completed: {dest_batch.batch_number}",
            message=(
                f"{source_hospital.hospital_name} approved and transferred {qty} "
                f"unit(s) of {batch.get_blood_group_display()} {batch.get_component_display()} "
                f"to your inventory ({dest_batch.batch_number})."
            ),
            send_email=False,
        )
        record_audit_event(
            actor=actor,
            action=AuditLog.ActionType.TRANSFER_COMPLETED,
            target_model="BloodStockTransfer",
            target_id=str(transfer.id),
            details=(
                f"Transferred {qty} unit(s) from {source_hospital.hospital_name} "
                f"({batch.batch_number}) to {transfer.destination_hospital.hospital_name} "
                f"({dest_batch.batch_number})."
            ),
        )
        return transfer


def get_critical_stock_thresholds():
    """Return configured low/critical stock thresholds by blood group."""
    configured = getattr(settings, "LIFELINK_CRITICAL_STOCK_THRESHOLDS", {}) or {}
    default_limit = int(configured.get("DEFAULT", 5))
    return {
        bg: int(configured.get(bg, default_limit))
        for bg, _ in BloodInventory.BloodGroup.choices
    }


def evaluate_and_dispatch_critical_stock_alerts(*, hospital=None, send_admin_summary=True):
    """Check verified hospitals' cleared unreserved stock against thresholds & notify."""
    thresholds = get_critical_stock_thresholds()
    hospitals_qs = HospitalProfile.objects.filter(
        verification_status=HospitalProfile.VerificationStatus.VERIFIED
    ).select_related("user")
    if hospital is not None:
        hospitals_qs = hospitals_qs.filter(pk=hospital.pk)

    stock_rows = (
        BloodInventory.objects.available()
        .values("hospital_id", "blood_group")
        .annotate(units=Sum(FREE_UNITS_EXPRESSION))
    )
    stock_map = {
        (row["hospital_id"], row["blood_group"]): row["units"] or 0
        for row in stock_rows
    }

    cutoff = timezone.now() - timedelta(hours=24)
    hospital_alerts = []
    notifications_sent = 0

    for hosp in hospitals_qs:
        low_groups = []
        for bg, _ in BloodInventory.BloodGroup.choices:
            units = stock_map.get((hosp.id, bg), 0)
            threshold = thresholds[bg]
            if units <= threshold:
                low_groups.append({
                    "blood_group": bg,
                    "units": units,
                    "threshold": threshold,
                })

        if not low_groups:
            continue

        hospital_alerts.append({
            "hospital": hosp,
            "low_groups": low_groups,
        })

        title = f"Critical Stock Alert: {hosp.hospital_name}"
        already_sent = Notification.objects.filter(
            recipient=hosp.user,
            notification_type=Notification.NotificationType.INVENTORY_ALERT,
            title=title,
            created_at__gte=cutoff,
        ).exists()
        if not already_sent:
            summary_str = ", ".join(
                f"{g['blood_group']}: {g['units']}u (min {g['threshold']}u)"
                for g in low_groups[:6]
            )
            create_notification(
                recipient=hosp.user,
                notification_type=Notification.NotificationType.INVENTORY_ALERT,
                title=title,
                message=(
                    f"Low or empty cleared stock detected at {hosp.hospital_name}: "
                    f"{summary_str}."
                ),
            )
            notifications_sent += 1

    if send_admin_summary and hospital_alerts:
        admin_title = (
            f"Platform Critical Stock Summary ({timezone.localdate().strftime('%d %b %Y')})"
        )
        for admin_user in User.objects.filter(
            role=User.Role.ADMIN, is_staff=True
        ):
            already_admin = Notification.objects.filter(
                recipient=admin_user,
                notification_type=Notification.NotificationType.INVENTORY_ALERT,
                title=admin_title,
                created_at__gte=cutoff,
            ).exists()
            if not already_admin:
                create_notification(
                    recipient=admin_user,
                    notification_type=Notification.NotificationType.INVENTORY_ALERT,
                    title=admin_title,
                    message=(
                        f"{len(hospital_alerts)} verified hospital(s) currently have "
                        "blood groups at or below configured critical thresholds."
                    ),
                )
                notifications_sent += 1

    return {
        "thresholds": thresholds,
        "hospital_alerts": hospital_alerts,
        "notifications_sent": notifications_sent,
    }
