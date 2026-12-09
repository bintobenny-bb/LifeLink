from django.db import transaction
from django.utils import timezone

from accounts.audit import record_audit_event
from accounts.models import AuditLog
from donors.models import (
    CampRegistration,
    DonationAppointment,
    DonationRecord,
    DonorProfile,
)
from donors.wallet import award_donation_credits
from notifications.models import Notification
from notifications.services import create_notification, send_notification_email
from .models import HospitalProfile


class DonationIntakeError(Exception):
    """Domain validation error during hospital donation intake or verification."""


def record_hospital_donation(
    *,
    hospital,
    donor,
    donation_date,
    donation_type,
    units_donated,
    recorded_by,
    collection_datetime=None,
    notes="",
    appointment=None,
    camp_registration=None,
):
    """Record a pending-verification donation cleanly without altering BloodInventory."""
    if hospital.verification_status != HospitalProfile.VerificationStatus.VERIFIED:
        raise DonationIntakeError(
            "Only verified hospitals can record blood donations."
        )

    today = timezone.localdate()
    if donation_date is None or donation_date > today:
        raise DonationIntakeError(
            "Donation collection date cannot be in the future."
        )

    try:
        units = int(units_donated)
    except (TypeError, ValueError) as exc:
        raise DonationIntakeError("Collected quantity must be a whole number.") from exc

    if units < 1 or units > 5:
        raise DonationIntakeError(
            "Collected quantity per donation must be between 1 and 5 units."
        )

    if donation_type not in DonationRecord.DonationType.values:
        raise DonationIntakeError("Invalid donation type selected.")

    with transaction.atomic():
        DonorProfile.objects.select_for_update().get(pk=donor.pk)

        locked_appt = None
        if appointment is not None:
            locked_appt = DonationAppointment.objects.select_for_update().get(
                pk=appointment.pk
            )
            if locked_appt.hospital_id != hospital.id:
                raise DonationIntakeError(
                    "This appointment does not belong to your hospital."
                )
            if locked_appt.donor_id != donor.id:
                raise DonationIntakeError(
                    "Selected donor does not match the linked appointment."
                )
            if (
                locked_appt.status
                != DonationAppointment.AppointmentStatus.COMPLETED
            ):
                raise DonationIntakeError(
                    "Only completed appointments can be converted into donation records."
                )
            if DonationRecord.objects.filter(appointment=locked_appt).exists():
                raise DonationIntakeError(
                    "A donation record already exists for this appointment."
                )

        locked_reg = None
        if camp_registration is not None:
            locked_reg = CampRegistration.objects.select_for_update().select_related(
                "camp"
            ).get(pk=camp_registration.pk)
            if locked_reg.camp.hospital_id != hospital.id:
                raise DonationIntakeError(
                    "This camp registration does not belong to your hospital."
                )
            if locked_reg.donor_id != donor.id:
                raise DonationIntakeError(
                    "Selected donor does not match the camp registration."
                )
            if (
                locked_reg.status
                != CampRegistration.RegistrationStatus.ATTENDED
            ):
                raise DonationIntakeError(
                    "Only attended camp registrations can be converted into donation records."
                )
            if DonationRecord.objects.filter(camp_registration=locked_reg).exists():
                raise DonationIntakeError(
                    "A donation record already exists for this camp registration."
                )

        if locked_appt is None and locked_reg is None:
            duplicate_exists = DonationRecord.objects.filter(
                donor=donor,
                hospital=hospital,
                donation_date=donation_date,
                donation_type=donation_type,
                verification_status__in=[
                    DonationRecord.VerificationStatus.PENDING,
                    DonationRecord.VerificationStatus.VERIFIED,
                ],
            ).exists()
            if duplicate_exists:
                raise DonationIntakeError(
                    "An active or verified donation record for this donor, type, and date already exists."
                )

        record = DonationRecord.objects.create(
            donor=donor,
            hospital=hospital,
            donation_date=donation_date,
            collection_datetime=collection_datetime or timezone.now(),
            donation_type=donation_type,
            units_donated=units,
            verification_status=DonationRecord.VerificationStatus.PENDING,
            recorded_by=recorded_by,
            appointment=locked_appt,
            camp_registration=locked_reg,
            notes=(notes or "").strip(),
        )

        record_audit_event(
            actor=recorded_by,
            action=AuditLog.ActionType.DONATION_RECORDED,
            target_model="DonationRecord",
            target_id=str(record.id),
            details=(
                f"Recorded pending {record.get_donation_type_display()} donation "
                f"({units}u) for donor {donor.user.username} at {hospital.hospital_name}."
            ),
        )
        return record


def verify_hospital_donation(
    *,
    hospital,
    record_id,
    actor,
    decision,
    reason="",
    deferral_days=0,
    notes="",
):
    """Verify, defer, or reject a pending DonationRecord with certificate & deduplicated notification."""
    allowed_decisions = {
        DonationRecord.VerificationStatus.VERIFIED,
        DonationRecord.VerificationStatus.REJECTED,
        DonationRecord.VerificationStatus.DEFERRED,
    }
    if decision not in allowed_decisions:
        raise DonationIntakeError("Invalid verification decision.")

    cleaned_reason = (reason or "").strip()
    cleaned_notes = (notes or "").strip()
    try:
        deferral_int = max(0, int(deferral_days or 0))
    except (TypeError, ValueError) as exc:
        raise DonationIntakeError("Deferral days must be a whole number.") from exc

    if decision in {
        DonationRecord.VerificationStatus.REJECTED,
        DonationRecord.VerificationStatus.DEFERRED,
    } and not cleaned_reason:
        raise DonationIntakeError(
            "A rejection or medical deferral reason is required."
        )

    with transaction.atomic():
        try:
            record = (
                DonationRecord.objects.select_for_update()
                .select_related("donor", "donor__user", "hospital")
                .get(pk=record_id, hospital=hospital)
            )
        except DonationRecord.DoesNotExist as exc:
            raise DonationIntakeError(
                "Donation record was not found for this hospital."
            ) from exc

        if (
            record.verification_status
            != DonationRecord.VerificationStatus.PENDING
        ):
            raise DonationIntakeError(
                f"Donation record is already {record.get_verification_status_display()} and cannot be modified."
            )

        now = timezone.now()
        record.verification_status = decision
        record.verified_by = actor
        record.verified_at = now
        if cleaned_notes:
            record.notes = (
                f"{record.notes}\n{cleaned_notes}".strip()
                if record.notes
                else cleaned_notes
            )

        if decision == DonationRecord.VerificationStatus.VERIFIED:
            record.rejection_reason = ""
            record.save()
            award_donation_credits(record=record, actor=actor)

            title = f"Donation Verified & Certificate Issued: {record.certificate_number}"
            already_notified = Notification.objects.filter(
                recipient=record.donor.user,
                title=title,
            ).exists()
            if not already_notified:
                notif = create_notification(
                    recipient=record.donor.user,
                    notification_type=Notification.NotificationType.SYSTEM,
                    title=title,
                    message=(
                        f"Your {record.get_donation_type_display()} donation on "
                        f"{record.donation_date.strftime('%d %b %Y')} at {hospital.hospital_name} "
                        f"has been verified. Certificate {record.certificate_number} is now ready."
                    ),
                    send_email=False,
                )
                transaction.on_commit(lambda n=notif: send_notification_email(n))

            record_audit_event(
                actor=actor,
                action=AuditLog.ActionType.DONATION_VERIFIED,
                target_model="DonationRecord",
                target_id=str(record.id),
                details=(
                    f"Verified donation #{record.id} for donor {record.donor.user.username}; "
                    f"issued certificate {record.certificate_number}."
                ),
            )
        else:
            if decision == DonationRecord.VerificationStatus.REJECTED:
                record.rejection_reason = cleaned_reason
            else:
                record.deferral_reason = cleaned_reason
                record.deferral_days = deferral_int
                record.rejection_reason = cleaned_reason
            record.save()

            title = f"Donation Record {record.get_verification_status_display()} ({record.donation_date.strftime('%d %b %Y')})"
            already_notified = Notification.objects.filter(
                recipient=record.donor.user,
                title=title,
            ).exists()
            if not already_notified:
                notif = create_notification(
                    recipient=record.donor.user,
                    notification_type=Notification.NotificationType.SYSTEM,
                    title=title,
                    message=(
                        f"Your donation record at {hospital.hospital_name} was marked "
                        f"{record.get_verification_status_display()}: {cleaned_reason}"
                    ),
                    send_email=False,
                )
                transaction.on_commit(lambda n=notif: send_notification_email(n))

            record_audit_event(
                actor=actor,
                action=AuditLog.ActionType.DONATION_REJECTED,
                target_model="DonationRecord",
                target_id=str(record.id),
                details=(
                    f"Marked donation #{record.id} as {decision} "
                    f"for donor {record.donor.user.username}: {cleaned_reason}"
                ),
            )

        return record
