from datetime import timedelta

from django.db import transaction
from django.db.models import Q, Sum
from django.utils import timezone

from accounts.audit import record_audit_event
from accounts.models import AuditLog
from hospitals.models import HospitalProfile
from notifications.models import Notification
from notifications.services import create_notification, send_notification_email
from patients.models import PatientProfile

from .models import CreditTransaction, DonationRecord, DonorProfile, FamilyLink

VNRBD_WALLET_NOTICE = (
    "Indian VNRBD Compliance Notice: Recognition credits are non-monetary "
    "community appreciation points with zero cash value. They cannot be "
    "transferred, sold, or exchanged for money, and NEVER affect blood "
    "availability, clinical priority, or emergency blood access."
)

CREDIT_POINTS_BY_DONATION_TYPE = {
    DonationRecord.DonationType.WHOLE_BLOOD: 100,
    DonationRecord.DonationType.RED_CELLS: 120,
    DonationRecord.DonationType.PLASMA: 80,
    DonationRecord.DonationType.PLATELETS: 120,
}

DEFAULT_CREDIT_EXPIRY_DAYS = 730  # 24 months


class WalletError(Exception):
    """Domain validation error for recognition wallet or family link operations."""


def award_donation_credits(*, record, actor=None):
    """Award non-monetary recognition credits once for a verified DonationRecord."""
    if record.verification_status != DonationRecord.VerificationStatus.VERIFIED:
        raise WalletError("Credits can only be awarded for hospital-verified donations.")

    with transaction.atomic():
        DonorProfile.objects.select_for_update().get(pk=record.donor_id)
        locked_record = (
            DonationRecord.objects.select_for_update()
            .select_related("donor", "donor__user", "hospital")
            .get(pk=record.pk)
        )

        if (
            locked_record.verification_status
            != DonationRecord.VerificationStatus.VERIFIED
        ):
            raise WalletError(
                "Credits can only be awarded for hospital-verified donations."
            )

        if CreditTransaction.objects.filter(
            donation_record=locked_record,
            transaction_type=CreditTransaction.TransactionType.EARNED,
        ).exists():
            return None

        per_unit = CREDIT_POINTS_BY_DONATION_TYPE.get(
            locked_record.donation_type, 100
        )
        points = per_unit * max(1, int(locked_record.units_donated or 1))
        base_date = locked_record.donation_date or timezone.localdate()
        expires_at = base_date + timedelta(days=DEFAULT_CREDIT_EXPIRY_DAYS)

        tx = CreditTransaction.objects.create(
            donor=locked_record.donor,
            transaction_type=CreditTransaction.TransactionType.EARNED,
            amount=points,
            donation_record=locked_record,
            expires_at=expires_at,
            created_by=actor,
            description=(
                f"Verified {locked_record.get_donation_type_display()} donation "
                f"at {locked_record.hospital.hospital_name} ({locked_record.donation_date})"
            ),
        )

        title = f"Recognition Credits Earned: +{points} pts"
        notif = create_notification(
            recipient=locked_record.donor.user,
            notification_type=Notification.NotificationType.SYSTEM,
            title=title,
            message=(
                f"You earned {points} non-monetary recognition points for your verified "
                f"donation at {locked_record.hospital.hospital_name}. "
                f"Valid until {expires_at.strftime('%d %b %Y')}."
            ),
            send_email=False,
        )
        transaction.on_commit(lambda n=notif: send_notification_email(n))

        record_audit_event(
            actor=actor,
            action=AuditLog.ActionType.CREDIT_AWARDED,
            target_model="CreditTransaction",
            target_id=str(tx.id),
            details=(
                f"Awarded +{points} non-monetary recognition credits to "
                f"{locked_record.donor.user.username} for verified DonationRecord #{locked_record.id}."
            ),
        )
        return tx


def expire_due_credits(*, donor=None, actor=None):
    """Create EXPIRED ledger entries for any past-due EARNED credits not yet closed."""
    today = timezone.localdate()
    qs = CreditTransaction.objects.filter(
        transaction_type=CreditTransaction.TransactionType.EARNED,
        expires_at__lt=today,
    ).exclude(
        child_transactions__transaction_type__in=[
            CreditTransaction.TransactionType.EXPIRED,
            CreditTransaction.TransactionType.REVERSED,
        ]
    )
    if donor is not None:
        qs = qs.filter(donor=donor)

    expired_count = 0
    for earned_tx in qs.select_related("donor", "donor__user"):
        with transaction.atomic():
            DonorProfile.objects.select_for_update().get(pk=earned_tx.donor_id)
            already_closed = CreditTransaction.objects.filter(
                related_transaction=earned_tx,
                transaction_type__in=[
                    CreditTransaction.TransactionType.EXPIRED,
                    CreditTransaction.TransactionType.REVERSED,
                ],
            ).exists()
            if already_closed:
                continue

            CreditTransaction.objects.create(
                donor=earned_tx.donor,
                transaction_type=CreditTransaction.TransactionType.EXPIRED,
                amount=-abs(earned_tx.amount),
                donation_record=earned_tx.donation_record,
                related_transaction=earned_tx,
                created_by=actor,
                description=f"Expired recognition credits from {earned_tx.created_at.strftime('%d %b %Y')}",
            )
            expired_count += 1
    return expired_count


def reverse_credit_transaction(*, transaction_id, actor, reason):
    """Audited reversal of an EARNED recognition credit transaction."""
    cleaned_reason = (reason or "").strip()
    if not cleaned_reason:
        raise WalletError("A reversal reason is required for audit compliance.")

    with transaction.atomic():
        try:
            original = (
                CreditTransaction.objects.select_for_update()
                .select_related("donor", "donor__user", "donation_record")
                .get(pk=transaction_id)
            )
        except CreditTransaction.DoesNotExist as exc:
            raise WalletError("Credit transaction was not found.") from exc

        if original.transaction_type != CreditTransaction.TransactionType.EARNED:
            raise WalletError("Only Earned credit transactions can be reversed.")

        already_closed = CreditTransaction.objects.filter(
            related_transaction=original,
            transaction_type__in=[
                CreditTransaction.TransactionType.REVERSED,
                CreditTransaction.TransactionType.EXPIRED,
            ],
        ).exists()
        if already_closed:
            raise WalletError(
                "This credit transaction has already been reversed or expired."
            )

        reversal = CreditTransaction.objects.create(
            donor=original.donor,
            transaction_type=CreditTransaction.TransactionType.REVERSED,
            amount=-abs(original.amount),
            donation_record=original.donation_record,
            related_transaction=original,
            created_by=actor,
            description=f"Reversed: {cleaned_reason}"[:255],
        )

        notif = create_notification(
            recipient=original.donor.user,
            notification_type=Notification.NotificationType.SYSTEM,
            title=f"Recognition Credit Adjustment ({-abs(original.amount)} pts)",
            message=(
                f"{abs(original.amount)} recognition points from transaction #{original.id} "
                f"were reversed. Reason: {cleaned_reason}"
            ),
            send_email=False,
        )
        transaction.on_commit(lambda n=notif: send_notification_email(n))

        record_audit_event(
            actor=actor,
            action=AuditLog.ActionType.CREDIT_REVERSED,
            target_model="CreditTransaction",
            target_id=str(reversal.id),
            details=(
                f"Reversed CreditTransaction #{original.id} ({-abs(original.amount)} pts) "
                f"for donor {original.donor.user.username}: {cleaned_reason}"
            ),
        )
        return reversal


def get_donor_wallet_summary(donor):
    """Compute immutable ledger balance and breakdown for a DonorProfile."""
    expire_due_credits(donor=donor)
    tx_qs = CreditTransaction.objects.filter(donor=donor).select_related(
        "donation_record",
        "donation_record__hospital",
        "created_by",
    )
    earned = (
        tx_qs.filter(transaction_type=CreditTransaction.TransactionType.EARNED).aggregate(
            total=Sum("amount")
        )["total"]
        or 0
    )
    expired = abs(
        tx_qs.filter(
            transaction_type=CreditTransaction.TransactionType.EXPIRED
        ).aggregate(total=Sum("amount"))["total"]
        or 0
    )
    reversed_pts = abs(
        tx_qs.filter(
            transaction_type=CreditTransaction.TransactionType.REVERSED
        ).aggregate(total=Sum("amount"))["total"]
        or 0
    )
    redeemed = abs(
        tx_qs.filter(
            transaction_type=CreditTransaction.TransactionType.REDEEMED
        ).aggregate(total=Sum("amount"))["total"]
        or 0
    )
    raw_balance = tx_qs.aggregate(total=Sum("amount"))["total"] or 0
    return {
        "active_balance": max(0, raw_balance),
        "total_earned": earned,
        "total_expired": expired,
        "total_reversed": reversed_pts,
        "total_redeemed": redeemed,
        "transactions": tx_qs,
        "vnrbd_notice": VNRBD_WALLET_NOTICE,
    }


def request_family_link(
    *,
    donor,
    patient_identifier,
    relationship,
    hospital=None,
):
    """Donor initiates a consented family link request for a registered patient."""
    ident = (patient_identifier or "").strip()
    if not ident:
        raise WalletError("Please enter the patient's username or email address.")

    if relationship not in FamilyLink.RelationshipType.values:
        raise WalletError("Invalid family relationship selected.")

    patient = (
        PatientProfile.objects.select_related("user")
        .filter(Q(user__username__iexact=ident) | Q(user__email__iexact=ident))
        .first()
    )
    if patient is None:
        raise WalletError("No registered patient matched that username or email.")

    if patient.user_id == donor.user_id:
        raise WalletError("You cannot create a family link with your own account.")

    if hospital is not None and (
        hospital.verification_status != HospitalProfile.VerificationStatus.VERIFIED
    ):
        raise WalletError("Selected verifying hospital must be verified.")

    existing = FamilyLink.objects.filter(
        donor=donor,
        patient=patient,
        status__in=[
            FamilyLink.LinkStatus.PENDING_CONSENT,
            FamilyLink.LinkStatus.PENDING_VERIFICATION,
            FamilyLink.LinkStatus.APPROVED,
        ],
    ).exists()
    if existing:
        raise WalletError(
            "An active or pending family link already exists with this patient."
        )

    with transaction.atomic():
        link = FamilyLink.objects.create(
            donor=donor,
            patient=patient,
            relationship=relationship,
            status=FamilyLink.LinkStatus.PENDING_CONSENT,
            donor_consented=True,
            donor_consented_at=timezone.now(),
            patient_consented=False,
            verifying_hospital=hospital,
        )
        notif = create_notification(
            recipient=patient.user,
            notification_type=Notification.NotificationType.SYSTEM,
            title="New Family Link Consent Request",
            message=(
                f"Donor {donor.user.username} requested to link as your "
                f"{link.get_relationship_display()}. Review and confirm consent in your portal."
            ),
            send_email=False,
        )
        transaction.on_commit(lambda n=notif: send_notification_email(n))
        return link


def respond_family_link_consent(*, link_id, patient, consent, hospital=None):
    """Patient grants or declines consent for a pending FamilyLink."""
    with transaction.atomic():
        try:
            link = (
                FamilyLink.objects.select_for_update()
                .select_related("donor", "donor__user", "patient", "patient__user")
                .get(pk=link_id, patient=patient)
            )
        except FamilyLink.DoesNotExist as exc:
            raise WalletError("Family link request was not found.") from exc

        if link.status != FamilyLink.LinkStatus.PENDING_CONSENT:
            raise WalletError(
                "Only requests awaiting mutual consent can be confirmed or declined."
            )

        if consent:
            if hospital is not None:
                if (
                    hospital.verification_status
                    != HospitalProfile.VerificationStatus.VERIFIED
                ):
                    raise WalletError("Selected verifying hospital must be verified.")
                link.verifying_hospital = hospital
            link.patient_consented = True
            link.patient_consented_at = timezone.now()
            link.status = FamilyLink.LinkStatus.PENDING_VERIFICATION
            link.save()

            notif = create_notification(
                recipient=link.donor.user,
                notification_type=Notification.NotificationType.SYSTEM,
                title="Family Link Patient Consent Confirmed",
                message=(
                    f"{patient.user.username} confirmed consent for your family link. "
                    "It is now awaiting hospital verification."
                ),
                send_email=False,
            )
            transaction.on_commit(lambda n=notif: send_notification_email(n))
        else:
            link.patient_consented = False
            link.status = FamilyLink.LinkStatus.REJECTED
            link.decision_notes = "Consent declined by patient."
            link.save()

            notif = create_notification(
                recipient=link.donor.user,
                notification_type=Notification.NotificationType.SYSTEM,
                title="Family Link Declined",
                message=(
                    f"{patient.user.username} declined the family link request."
                ),
                send_email=False,
            )
            transaction.on_commit(lambda n=notif: send_notification_email(n))

        return link


def verify_family_link_by_hospital(*, link_id, hospital, actor, decision, notes=""):
    """Hospital verifies or rejects a mutually consented FamilyLink."""
    if hospital.verification_status != HospitalProfile.VerificationStatus.VERIFIED:
        raise WalletError("Only verified hospitals can verify family relationships.")

    if decision not in {
        FamilyLink.LinkStatus.APPROVED,
        FamilyLink.LinkStatus.REJECTED,
    }:
        raise WalletError("Invalid family link verification decision.")

    cleaned_notes = (notes or "").strip()

    with transaction.atomic():
        try:
            link = (
                FamilyLink.objects.select_for_update()
                .select_related(
                    "donor",
                    "donor__user",
                    "patient",
                    "patient__user",
                    "verifying_hospital",
                )
                .get(pk=link_id)
            )
        except FamilyLink.DoesNotExist as exc:
            raise WalletError("Family link was not found.") from exc

        if link.status != FamilyLink.LinkStatus.PENDING_VERIFICATION:
            raise WalletError(
                "Only mutually consented links pending verification can be reviewed."
            )

        if not (link.donor_consented and link.patient_consented):
            raise WalletError(
                "Both donor and patient consent are required before hospital verification."
            )

        if link.verifying_hospital_id and link.verifying_hospital_id != hospital.id:
            raise WalletError(
                "This family link is assigned to a different verifying hospital."
            )

        link.verifying_hospital = hospital
        link.verified_by = actor
        link.verified_at = timezone.now()
        link.status = decision
        link.decision_notes = cleaned_notes[:255]
        link.save()

        label = "Approved" if decision == FamilyLink.LinkStatus.APPROVED else "Rejected"
        for recipient in (link.donor.user, link.patient.user):
            notif = create_notification(
                recipient=recipient,
                notification_type=Notification.NotificationType.SYSTEM,
                title=f"Family Link {label}",
                message=(
                    f"Your family link ({link.get_relationship_display()}) was "
                    f"{label.lower()} by {hospital.hospital_name}."
                    + (f" Note: {cleaned_notes}" if cleaned_notes else "")
                ),
                send_email=False,
            )
            transaction.on_commit(lambda n=notif: send_notification_email(n))

        record_audit_event(
            actor=actor,
            action=AuditLog.ActionType.FAMILY_LINK_VERIFIED,
            target_model="FamilyLink",
            target_id=str(link.id),
            details=(
                f"Hospital {hospital.hospital_name} marked FamilyLink #{link.id} "
                f"({link.donor.user.username} <-> {link.patient.user.username}) as {decision}."
            ),
        )
        return link


def revoke_family_link(*, link_id, actor, reason=""):
    """Allow donor, patient, or admin to revoke an active or pending FamilyLink."""
    cleaned_reason = (reason or "").strip() or "Revoked by participant."
    with transaction.atomic():
        try:
            link = (
                FamilyLink.objects.select_for_update()
                .select_related("donor", "donor__user", "patient", "patient__user")
                .get(pk=link_id)
            )
        except FamilyLink.DoesNotExist as exc:
            raise WalletError("Family link was not found.") from exc

        allowed_users = {link.donor.user_id, link.patient.user_id}
        if actor.id not in allowed_users and actor.role != "ADMIN":
            raise WalletError("You are not authorized to revoke this family link.")

        if link.status in {
            FamilyLink.LinkStatus.REVOKED,
            FamilyLink.LinkStatus.REJECTED,
        }:
            raise WalletError("This family link is already closed.")

        link.status = FamilyLink.LinkStatus.REVOKED
        link.revoked_by = actor
        link.revoked_at = timezone.now()
        link.decision_notes = cleaned_reason[:255]
        link.save()

        for recipient in (link.donor.user, link.patient.user):
            if recipient.id == actor.id:
                continue
            notif = create_notification(
                recipient=recipient,
                notification_type=Notification.NotificationType.SYSTEM,
                title="Family Link Revoked",
                message=(
                    f"The family link between {link.donor.user.username} and "
                    f"{link.patient.user.username} was revoked. Reason: {cleaned_reason}"
                ),
                send_email=False,
            )
            transaction.on_commit(lambda n=notif: send_notification_email(n))

        record_audit_event(
            actor=actor,
            action=AuditLog.ActionType.FAMILY_LINK_REVOKED,
            target_model="FamilyLink",
            target_id=str(link.id),
            details=(
                f"Revoked FamilyLink #{link.id} by {actor.username}: {cleaned_reason}"
            ),
        )
        return link
