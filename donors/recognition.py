import hashlib
import hmac
from xml.sax.saxutils import escape

from django.conf import settings
from django.db.models import Count, Q, Sum
from django.utils import timezone

from .models import DonationRecord, DonorProfile

VOLUNTARY_GUIDELINE_NOTICE = (
    "LifeLink follows voluntary non-remunerated blood donation principles. "
    "Badges and milestones celebrate verified community service only — no "
    "monetary rewards or material incentives are offered."
)

RECOGNITION_MILESTONES = (
    {
        "code": "FIRST_LIFESAVER",
        "title": "First Lifesaver",
        "required_verified": 1,
        "tier": "Starter",
        "description": "Completed your first verified voluntary blood donation.",
    },
    {
        "code": "BRONZE_SUPPORTER",
        "title": "Bronze Voluntary Donor",
        "required_verified": 3,
        "tier": "Bronze",
        "description": "Achieved 3 verified voluntary blood donations.",
    },
    {
        "code": "SILVER_GUARDIAN",
        "title": "Silver Life Guardian",
        "required_verified": 5,
        "tier": "Silver",
        "description": "Reached 5 verified voluntary blood donations.",
    },
    {
        "code": "GOLD_HERO",
        "title": "Gold Humanitarian Hero",
        "required_verified": 10,
        "tier": "Gold",
        "description": "Completed 10 or more verified voluntary blood donations.",
    },
)


def get_donor_recognition_summary(donor):
    """Compute verified-only donation milestones and achievement badges for a donor."""
    verified_qs = DonationRecord.objects.filter(
        donor=donor,
        verification_status=DonationRecord.VerificationStatus.VERIFIED,
    )
    agg = verified_qs.aggregate(
        count=Count("id"),
        units=Sum("units_donated"),
    )
    verified_count = agg["count"] or 0
    verified_units = agg["units"] or 0

    earned_badges = []
    next_milestone = None
    for milestone in RECOGNITION_MILESTONES:
        if verified_count >= milestone["required_verified"]:
            earned_badges.append(milestone)
        elif next_milestone is None:
            remaining = milestone["required_verified"] - verified_count
            progress_pct = round(
                verified_count * 100 / milestone["required_verified"]
            )
            next_milestone = {
                **milestone,
                "remaining": remaining,
                "progress_pct": progress_pct,
            }

    return {
        "verified_count": verified_count,
        "verified_units": verified_units,
        "earned_badges": earned_badges,
        "highest_badge": earned_badges[-1] if earned_badges else None,
        "next_milestone": next_milestone,
        "all_milestones": RECOGNITION_MILESTONES,
        "public_recognition_opt_in": bool(donor.public_recognition_opt_in),
        "guideline_notice": VOLUNTARY_GUIDELINE_NOTICE,
    }


def get_public_recognition_leaderboard(limit=20):
    """Return opted-in donors ranked strictly by verified donation count."""
    top_donors = (
        DonorProfile.objects.filter(public_recognition_opt_in=True)
        .select_related("user")
        .annotate(
            verified_donations=Count(
                "donation_records",
                filter=Q(
                    donation_records__verification_status=(
                        DonationRecord.VerificationStatus.VERIFIED
                    )
                ),
            ),
            verified_units=Sum(
                "donation_records__units_donated",
                filter=Q(
                    donation_records__verification_status=(
                        DonationRecord.VerificationStatus.VERIFIED
                    )
                ),
            ),
        )
        .filter(verified_donations__gt=0)
        .order_by("-verified_donations", "-verified_units", "id")[:limit]
    )

    leaderboard = []
    for rank, donor in enumerate(top_donors, start=1):
        badge = None
        for m in RECOGNITION_MILESTONES:
            if donor.verified_donations >= m["required_verified"]:
                badge = m
        leaderboard.append({
            "rank": rank,
            "donor_id": donor.id,
            "display_name": donor.user.get_full_name() or donor.user.username,
            "city": donor.city,
            "state": donor.state,
            "blood_group": donor.blood_group,
            "verified_donations": donor.verified_donations,
            "verified_units": donor.verified_units or 0,
            "highest_badge": badge,
        })
    return leaderboard


def get_record_verification_signature(record):
    """Return deterministic HMAC-SHA256 verification signature for a verified record."""
    if not record.is_certificate_available or not record.verification_token:
        return ""
    payload = f"{record.id}:{record.certificate_number}:{record.verification_token}"
    digest = hmac.new(
        settings.SECRET_KEY.encode("utf-8"),
        payload.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    return digest[:16].upper()


def build_verification_qr_svg(verify_payload, size=147):
    """Generate a deterministic 21x21 QR-patterned inline SVG without external deps."""
    grid = 21
    cell = size // grid
    actual_size = cell * grid
    digest = hashlib.sha256(verify_payload.encode("utf-8")).digest()

    def is_finder(r, c, top, left):
        dr, dc = r - top, c - left
        if not (0 <= dr < 7 and 0 <= dc < 7):
            return None
        if dr in (0, 6) or dc in (0, 6):
            return True
        if 2 <= dr <= 4 and 2 <= dc <= 4:
            return True
        return False

    rects = []
    bit_idx = 0
    for r in range(grid):
        for c in range(grid):
            filled = None
            for top, left in ((0, 0), (0, 14), (14, 0)):
                res = is_finder(r, c, top, left)
                if res is not None:
                    filled = res
                    break
            if filled is None:
                if (r in (0, 7) and c == 7) or (c in (0, 7) and r == 7):
                    filled = False
                elif r == 6 or c == 6:
                    filled = (r + c) % 2 == 0
                else:
                    byte_val = digest[(bit_idx // 8) % len(digest)]
                    filled = bool((byte_val >> (bit_idx % 8)) & 1)
                    bit_idx += 1
            if filled:
                rects.append(
                    f'<rect x="{c * cell}" y="{r * cell}" '
                    f'width="{cell}" height="{cell}" fill="#17212f" />'
                )

    safe_payload = escape(verify_payload)
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{actual_size}" '
        f'height="{actual_size}" viewBox="0 0 {actual_size} {actual_size}" '
        f'role="img" aria-label="Certificate Verification QR Code" '
        f'data-verify-payload="{safe_payload}">'
        f'<title>{safe_payload}</title>'
        f'<rect width="{actual_size}" height="{actual_size}" fill="#ffffff" />'
        + "".join(rects)
        + "</svg>"
    )


def send_due_appointment_reminders(*, donor=None, window_hours=48):
    """Send non-duplicate appointment reminder notifications for upcoming bookings."""
    from notifications.models import Notification
    from notifications.services import create_notification
    from .models import DonationAppointment

    today = timezone.localdate()
    end_date = today + timezone.timedelta(hours=window_hours)
    qs = DonationAppointment.objects.filter(
        status=DonationAppointment.AppointmentStatus.BOOKED,
        appointment_date__gte=today,
        appointment_date__lte=end_date,
    ).select_related("donor__user", "hospital")
    if donor is not None:
        qs = qs.filter(donor=donor)

    sent = 0
    cutoff = timezone.now() - timezone.timedelta(hours=24)
    for appt in qs:
        title = (
            f"Appointment Reminder: {appt.appointment_date.strftime('%d %b %Y')} "
            f"({appt.get_time_slot_display()})"
        )
        already = Notification.objects.filter(
            recipient=appt.donor.user,
            notification_type=Notification.NotificationType.APPOINTMENT_REMINDER,
            title=title,
            created_at__gte=cutoff,
        ).exists()
        if already:
            continue
        create_notification(
            recipient=appt.donor.user,
            notification_type=Notification.NotificationType.APPOINTMENT_REMINDER,
            title=title,
            message=(
                f"Reminder for your {appt.get_donation_type_display()} donation "
                f"appointment at {appt.hospital.hospital_name} ({appt.hospital.city})."
            ),
        )
        sent += 1
    return sent
