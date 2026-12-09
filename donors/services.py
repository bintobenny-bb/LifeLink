from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from hospitals.models import HospitalProfile
from inventory.compatibility import get_compatible_donor_blood_groups
from inventory.models import BloodInventory
from notifications.channels import dispatch_emergency_donor_channels
from notifications.models import Notification
from notifications.services import create_notification
from patients.services import haversine_km
from requests_app.models import BloodRequest, OPEN_REQUEST_STATUSES
from .eligibility import calculate_donor_eligibility
from .models import DonorAlert, DonorProfile

_DONOR_TO_RECIPIENT_COMPATIBILITY = {
    "O-": ["O-", "O+", "A-", "A+", "B-", "B+", "AB-", "AB+"],
    "O+": ["O+", "A+", "B+", "AB+"],
    "A-": ["A-", "A+", "AB-", "AB+"],
    "A+": ["A+", "AB+"],
    "B-": ["B-", "B+", "AB-", "AB+"],
    "B+": ["B+", "AB+"],
    "AB-": ["AB-", "AB+"],
    "AB+": ["AB+"],
}


def get_compatible_recipient_blood_groups(donor_blood_group):
    """Return recipient blood groups safely compatible with a donor's group."""
    return _DONOR_TO_RECIPIENT_COMPATIBILITY.get(
        donor_blood_group, [donor_blood_group]
    )


def get_nearby_emergency_requests(donor, limit=6):
    """Return open emergency/urgent compatible blood requests ranked by proximity.

    Never returns private patient addresses or contact credentials.
    """
    compatible_groups = get_compatible_recipient_blood_groups(donor.blood_group)
    open_requests = (
        BloodRequest.objects.filter(
            status__in=OPEN_REQUEST_STATUSES,
            priority__in=[
                BloodRequest.Priority.EMERGENCY,
                BloodRequest.Priority.URGENT,
            ],
            blood_group__in=compatible_groups,
        )
        .select_related("requesting_hospital", "patient")
        .order_by("required_by", "-created_at")
    )

    donor_city = (donor.city or "").strip().lower()
    donor_district = (donor.district or "").strip().lower()
    donor_state = (donor.state or "").strip().lower()

    ranked = []
    for req in open_requests:
        hospital = req.requesting_hospital
        patient = req.patient

        target_city = (
            hospital.city if hospital else patient.city
        )
        target_district = (
            hospital.district if hospital else patient.district
        )
        target_state = (
            hospital.state if hospital else patient.state
        )

        distance_km = None
        if hospital is not None:
            distance_km = haversine_km(
                donor.latitude,
                donor.longitude,
                hospital.latitude,
                hospital.longitude,
            )

        area_rank = 3
        if target_city and target_city.strip().lower() == donor_city:
            area_rank = 0
        elif (
            target_district
            and target_district.strip().lower() == donor_district
        ):
            area_rank = 1
        elif target_state and target_state.strip().lower() == donor_state:
            area_rank = 2

        priority_rank = (
            0 if req.priority == BloodRequest.Priority.EMERGENCY else 1
        )
        ranked.append({
            "request": req,
            "hospital_name": (
                hospital.hospital_name
                if hospital
                else "Open Network Assignment"
            ),
            "city": target_city,
            "district": target_district,
            "state": target_state,
            "distance_km": distance_km,
            "sort_key": (
                priority_rank,
                area_rank if distance_km is None else 0,
                distance_km if distance_km is not None else 999999.0,
                req.required_by,
            ),
        })

    ranked.sort(key=lambda item: item["sort_key"])
    return ranked[:limit]


DONOR_FINDER_SCREENING_DISCLAIMER = (
    "Database eligibility reflects preliminary interval guidance only. Do not "
    "treat a donor as medically eligible without on-site clinical screening."
)


class DonorAlertError(Exception):
    """Raised when an emergency donor alert violates consent, state, or cooldown rules."""


def _alert_cooldown_cutoff():
    hours = max(
        1, int(getattr(settings, "LIFELINK_DONOR_ALERT_COOLDOWN_HOURS", 24))
    )
    return timezone.now() - timedelta(hours=hours)


def find_nearby_donors(
    *,
    hospital=None,
    origin_lat=None,
    origin_lng=None,
    blood_group="",
    include_compatible=False,
    location_query="",
    max_distance_km=None,
    eligible_only=True,
):
    """Return consent-aware donor matches for verified hospital or admin search.

    Never returns exact donor street addresses or raw coordinates, and hides
    direct contact info when ``contact_consent`` is False.
    """
    donors_qs = (
        DonorProfile.objects.filter(is_available=True)
        .select_related("user")
        .prefetch_related("donation_records")
    )

    if blood_group:
        if include_compatible:
            groups = get_compatible_donor_blood_groups(
                blood_group, BloodInventory.Component.RED_CELLS
            )
            donors_qs = donors_qs.filter(blood_group__in=groups)
        else:
            donors_qs = donors_qs.filter(blood_group=blood_group)

    if location_query:
        donors_qs = donors_qs.filter(
            Q(city__icontains=location_query)
            | Q(district__icontains=location_query)
            | Q(state__icontains=location_query)
        )

    eff_lat = origin_lat
    eff_lng = origin_lng
    if (
        eff_lat is None
        and hospital is not None
        and hospital.latitude is not None
        and hospital.longitude is not None
    ):
        eff_lat = float(hospital.latitude)
        eff_lng = float(hospital.longitude)

    cutoff = _alert_cooldown_cutoff()
    cooldown_donor_ids = set()
    if hospital is not None:
        cooldown_donor_ids = set(
            DonorAlert.objects.filter(
                hospital=hospital,
                created_at__gte=cutoff,
            ).values_list("donor_id", flat=True)
        )

    hospital_district = (
        (hospital.district or "").strip().lower() if hospital else ""
    )
    results = []
    for donor in donors_qs:
        eligibility = calculate_donor_eligibility(donor)
        if eligible_only and not eligibility["is_eligible"]:
            continue

        distance_km = None
        if (
            donor.location_sharing_consent
            and eff_lat is not None
            and eff_lng is not None
            and donor.latitude is not None
            and donor.longitude is not None
        ):
            distance_km = haversine_km(
                eff_lat,
                eff_lng,
                donor.latitude,
                donor.longitude,
            )

        if max_distance_km is not None:
            if distance_km is None or distance_km > max_distance_km:
                continue

        contact_shared = bool(donor.contact_consent)
        results.append({
            "donor": donor,
            "display_name": (
                donor.user.get_full_name() or donor.user.username
            ),
            "blood_group": donor.blood_group,
            "blood_group_label": donor.get_blood_group_display(),
            "area_label": f"{donor.city}, {donor.district}, {donor.state}",
            "location_shared": bool(donor.location_sharing_consent),
            "distance_km": distance_km,
            "contact_shared": contact_shared,
            "phone_number": donor.user.phone_number if contact_shared else "",
            "email": donor.user.email if contact_shared else "",
            "preliminary_eligible": eligibility["is_eligible"],
            "eligibility_label": eligibility["status_label"],
            "on_cooldown": donor.id in cooldown_donor_ids,
            "sort_key": (
                distance_km is None,
                distance_km if distance_km is not None else 999999.0,
                0
                if hospital_district
                and (donor.district or "").strip().lower() == hospital_district
                else 1,
                0 if eligibility["is_eligible"] else 1,
                donor.id,
            ),
        })

    results.sort(key=lambda row: row["sort_key"])
    return results, DONOR_FINDER_SCREENING_DISCLAIMER


def send_donor_emergency_alert(
    *,
    hospital,
    donor,
    sent_by,
    message,
    blood_request=None,
):
    """Send a consent-verified, cooldown-guarded emergency alert to a donor."""
    if hospital.verification_status != HospitalProfile.VerificationStatus.VERIFIED:
        raise DonorAlertError(
            "Only verified hospitals can send emergency donor alerts."
        )

    if not donor.is_available:
        raise DonorAlertError(
            "This donor is currently marked unavailable for donation."
        )

    cleaned_message = (message or "").strip()
    if not cleaned_message:
        raise DonorAlertError("Alert message cannot be empty.")

    cutoff = _alert_cooldown_cutoff()
    with transaction.atomic():
        recent_exists = DonorAlert.objects.filter(
            hospital=hospital,
            donor=donor,
            created_at__gte=cutoff,
        ).exists()
        if recent_exists:
            raise DonorAlertError(
                "Emergency alert cooldown active: this donor was already alerted recently."
            )

        if blood_request is not None:
            pending_req_exists = DonorAlert.objects.filter(
                hospital=hospital,
                donor=donor,
                blood_request=blood_request,
                response_status=DonorAlert.ResponseStatus.PENDING,
            ).exists()
            if pending_req_exists:
                raise DonorAlertError(
                    "An active emergency alert for this blood request is already awaiting donor response."
                )

        request_ref = (
            f" ({blood_request.request_number})" if blood_request else ""
        )
        notification = create_notification(
            recipient=donor.user,
            notification_type=Notification.NotificationType.DONOR_ALERT,
            title=f"Emergency Blood Alert from {hospital.hospital_name}{request_ref}",
            message=cleaned_message,
            related_request=blood_request,
            send_email=bool(donor.contact_consent),
        )
        alert = DonorAlert.objects.create(
            hospital=hospital,
            donor=donor,
            blood_request=blood_request,
            notification=notification,
            sent_by=sent_by,
            message=cleaned_message,
            response_status=DonorAlert.ResponseStatus.PENDING,
        )
        transaction.on_commit(
            lambda d=donor, m=cleaned_message: dispatch_emergency_donor_channels(
                donor=d, message=m
            )
        )
        return alert


def respond_to_donor_alert(
    *,
    alert_id,
    donor,
    status,
    response_note="",
):
    """Record a donor's acceptance or decline on an emergency alert and notify hospital."""
    if status not in {
        DonorAlert.ResponseStatus.ACCEPTED,
        DonorAlert.ResponseStatus.DECLINED,
    }:
        raise DonorAlertError("Invalid alert response choice.")

    now = timezone.now()
    with transaction.atomic():
        try:
            alert = DonorAlert.objects.select_for_update().select_related(
                "hospital", "hospital__user", "blood_request", "donor__user"
            ).get(id=alert_id, donor=donor)
        except DonorAlert.DoesNotExist as exc:
            raise DonorAlertError("Donor alert was not found.") from exc

        if alert.response_status != DonorAlert.ResponseStatus.PENDING:
            raise DonorAlertError(
                f"This alert has already been marked as {alert.get_response_status_display()}."
            )

        cleaned_note = (response_note or "").strip()
        alert.response_status = status
        alert.response_note = cleaned_note
        alert.responded_at = now
        alert.save(
            update_fields=[
                "response_status",
                "response_note",
                "responded_at",
                "updated_at",
            ]
        )

        donor_name = donor.user.get_full_name() or donor.user.username
        action_word = (
            "accepted"
            if status == DonorAlert.ResponseStatus.ACCEPTED
            else "declined"
        )
        note_suffix = f" Note: {cleaned_note}" if cleaned_note else ""
        create_notification(
            recipient=alert.hospital.user,
            notification_type=Notification.NotificationType.DONOR_ALERT,
            title=f"Donor Response: {donor_name} {action_word} alert",
            message=(
                f"Donor {donor_name} ({donor.get_blood_group_display()}) has "
                f"{action_word} your emergency alert.{note_suffix}"
            ),
            related_request=alert.blood_request,
        )
        if alert.blood_request_id is not None:
            from requests_app.models import (
                EmergencyActivityLog,
                EmergencyBroadcast,
            )

            broadcast = EmergencyBroadcast.objects.filter(
                blood_request_id=alert.blood_request_id
            ).first()
            if broadcast is not None:
                EmergencyActivityLog.objects.create(
                    broadcast=broadcast,
                    event_type=EmergencyActivityLog.EventType.DONOR_RESPONDED,
                    actor=donor.user,
                    summary=f"Donor {donor_name} {action_word} emergency alert.",
                    details=cleaned_note,
                )
        return alert
