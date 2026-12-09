from django.db import transaction
from django.db.models import F, Sum
from django.utils import timezone

from accounts.models import User
from donors.services import (
    DonorAlertError,
    find_nearby_donors,
    send_donor_emergency_alert,
)
from hospitals.models import HospitalProfile
from inventory.compatibility import get_compatible_donor_blood_groups
from inventory.models import BloodInventory
from notifications.models import Notification
from notifications.services import create_notification
from patients.services import haversine_km
from .models import (
    BloodRequest,
    EmergencyActivityLog,
    EmergencyBroadcast,
    EmergencyHospitalTarget,
    OPEN_REQUEST_STATUSES,
)

_ESCALATION_STEPS = (
    (EmergencyBroadcast.EscalationLevel.LEVEL_1_LOCAL, 25),
    (EmergencyBroadcast.EscalationLevel.LEVEL_2_DISTRICT, 75),
    (EmergencyBroadcast.EscalationLevel.LEVEL_3_CRITICAL, 200),
)


class EmergencyBroadcastError(Exception):
    """Domain validation or anti-spam guard error for emergency broadcasts."""


def _get_origin_context(blood_request):
    """Return origin (lat, lng, city, district, state) from hospital or patient."""
    hospital = blood_request.requesting_hospital
    patient = blood_request.patient
    if hospital and hospital.latitude is not None and hospital.longitude is not None:
        return (
            float(hospital.latitude),
            float(hospital.longitude),
            hospital.city,
            hospital.district,
            hospital.state,
        )
    if patient and patient.latitude is not None and patient.longitude is not None:
        return (
            float(patient.latitude),
            float(patient.longitude),
            patient.city,
            patient.district,
            patient.state,
        )
    area_source = hospital or patient
    return (
        None,
        None,
        area_source.city if area_source else "",
        area_source.district if area_source else "",
        area_source.state if area_source else "",
    )


def identify_nearby_verified_hospitals(
    blood_request,
    *,
    radius_km=25,
    widen_to_all=False,
):
    """Identify verified hospitals near the emergency request with matching stock totals."""
    origin_lat, origin_lng, origin_city, origin_district, origin_state = (
        _get_origin_context(blood_request)
    )
    compatible_groups = get_compatible_donor_blood_groups(
        blood_request.blood_group, blood_request.component
    )

    stock_by_hospital = {
        row["hospital_id"]: row["units"] or 0
        for row in BloodInventory.objects.available()
        .filter(
            component=blood_request.component,
            blood_group__in=compatible_groups,
        )
        .values("hospital_id")
        .annotate(units=Sum(F("units_available") - F("units_reserved")))
    }

    verified_hospitals = HospitalProfile.objects.filter(
        verification_status=HospitalProfile.VerificationStatus.VERIFIED
    ).select_related("user")

    matches = []
    for hosp in verified_hospitals:
        distance_km = haversine_km(
            origin_lat, origin_lng, hosp.latitude, hosp.longitude
        )
        same_city = (
            bool(origin_city)
            and (hosp.city or "").strip().lower()
            == origin_city.strip().lower()
        )
        same_district = (
            bool(origin_district)
            and (hosp.district or "").strip().lower()
            == origin_district.strip().lower()
        )
        same_state = (
            bool(origin_state)
            and (hosp.state or "").strip().lower()
            == origin_state.strip().lower()
        )

        is_assigned = hosp.id == blood_request.requesting_hospital_id
        in_radius = False
        if is_assigned or widen_to_all:
            in_radius = True
        elif distance_km is not None:
            in_radius = distance_km <= radius_km
        else:
            in_radius = (
                same_city
                or same_district
                or (radius_km >= 75 and same_state)
            )

        if not in_radius:
            continue

        matches.append({
            "hospital": hosp,
            "distance_km": distance_km,
            "matching_units": stock_by_hospital.get(hosp.id, 0),
            "sort_key": (
                0 if is_assigned else 1,
                distance_km is None,
                distance_km if distance_km is not None else 999999.0,
                -stock_by_hospital.get(hosp.id, 0),
                hosp.id,
            ),
        })

    matches.sort(key=lambda row: row["sort_key"])
    return matches


def _notify_new_hospital_targets(*, broadcast, matches, actor):
    """Create non-duplicate EmergencyHospitalTarget rows and notifications."""
    existing_hospital_ids = set(
        broadcast.hospital_targets.values_list("hospital_id", flat=True)
    )
    req = broadcast.blood_request
    newly_created = []

    for item in matches:
        hosp = item["hospital"]
        if hosp.id in existing_hospital_ids:
            continue

        dist_note = (
            f" ({item['distance_km']} km away)"
            if item["distance_km"] is not None
            else ""
        )
        notif = create_notification(
            recipient=hosp.user,
            notification_type=Notification.NotificationType.EMERGENCY,
            title=f"Emergency Blood Broadcast: {req.request_number}",
            message=(
                f"URGENT: {req.units_required} unit(s) of "
                f"{req.get_blood_group_display()} {req.get_component_display()} "
                f"needed{dist_note}. Review and respond in Hospital Emergency Queue."
            ),
            related_request=req,
        )
        target = EmergencyHospitalTarget.objects.create(
            broadcast=broadcast,
            hospital=hosp,
            notification=notif,
            distance_km=item["distance_km"],
            matching_available_units=item["matching_units"],
        )
        newly_created.append(target)

    if newly_created:
        EmergencyActivityLog.objects.create(
            broadcast=broadcast,
            event_type=EmergencyActivityLog.EventType.HOSPITALS_NOTIFIED,
            actor=actor,
            summary=f"Notified {len(newly_created)} verified hospital(s).",
            details=", ".join(
                t.hospital.hospital_name for t in newly_created
            ),
        )
    return newly_created


def _dispatch_consented_donor_wave(*, broadcast, actor, max_donors=10):
    """Send spam-guarded alerts to eligible consented donors within broadcast radius."""
    req = broadcast.blood_request
    origin_lat, origin_lng, _, origin_district, _ = _get_origin_context(req)
    sender_hospital = req.requesting_hospital

    # Fallback: pick nearest notified hospital so DonorAlert carries a verified hospital
    if sender_hospital is None:
        first_target = (
            broadcast.hospital_targets.select_related("hospital")
            .order_by("distance_km", "id")
            .first()
        )
        sender_hospital = first_target.hospital if first_target else None

    if sender_hospital is None:
        return 0

    candidates, _ = find_nearby_donors(
        hospital=sender_hospital,
        origin_lat=origin_lat,
        origin_lng=origin_lng,
        blood_group=req.blood_group,
        include_compatible=True,
        location_query="" if origin_lat is not None else origin_district,
        max_distance_km=(
            broadcast.search_radius_km
            if origin_lat is not None
            else None
        ),
        eligible_only=True,
    )

    alerted = 0
    for row in candidates:
        if alerted >= max_donors:
            break
        donor = row["donor"]
        if not donor.contact_consent:
            continue
        try:
            send_donor_emergency_alert(
                hospital=sender_hospital,
                donor=donor,
                sent_by=actor,
                blood_request=req,
                message=(
                    f"CRITICAL EMERGENCY ({req.request_number}): "
                    f"{req.get_blood_group_display()} compatible donors urgently needed "
                    f"at {sender_hospital.hospital_name} ({sender_hospital.city}). "
                    "Eligibility remains subject to on-site medical screening."
                ),
            )
            alerted += 1
        except DonorAlertError:
            continue

    if alerted:
        broadcast.last_donor_wave_at = timezone.now()
        broadcast.save(update_fields=["last_donor_wave_at", "updated_at"])
        EmergencyActivityLog.objects.create(
            broadcast=broadcast,
            event_type=EmergencyActivityLog.EventType.DONORS_ALERTED,
            actor=actor,
            summary=f"Sent emergency alerts to {alerted} consented eligible donor(s).",
        )
    return alerted


def launch_emergency_broadcast(
    *,
    blood_request,
    actor=None,
    notes="",
    alert_eligible_donors=True,
    allow_existing=False,
):
    """Start an EmergencyBroadcast for an open blood request and notify nearby hospitals/donors."""
    if blood_request.status not in OPEN_REQUEST_STATUSES:
        raise EmergencyBroadcastError(
            f"Cannot broadcast a closed request ({blood_request.get_status_display()})."
        )

    with transaction.atomic():
        locked_req = BloodRequest.objects.select_for_update().get(
            pk=blood_request.pk
        )
        existing = EmergencyBroadcast.objects.filter(
            blood_request=locked_req
        ).first()
        if existing is not None:
            if allow_existing:
                return existing
            raise EmergencyBroadcastError(
                "An emergency broadcast already exists for this blood request. Use Escalate to widen reach."
            )

        if locked_req.priority != BloodRequest.Priority.EMERGENCY:
            locked_req.priority = BloodRequest.Priority.EMERGENCY
            locked_req.save(update_fields=["priority", "updated_at"])

        broadcast = EmergencyBroadcast.objects.create(
            blood_request=locked_req,
            initiated_by=actor,
            escalation_level=EmergencyBroadcast.EscalationLevel.LEVEL_1_LOCAL,
            status=EmergencyBroadcast.BroadcastStatus.ACTIVE,
            search_radius_km=25,
            notes=(notes or "").strip(),
        )
        EmergencyActivityLog.objects.create(
            broadcast=broadcast,
            event_type=EmergencyActivityLog.EventType.BROADCAST_STARTED,
            actor=actor,
            summary=f"Emergency broadcast initiated for {locked_req.request_number}.",
            details=broadcast.notes,
        )

        matches = identify_nearby_verified_hospitals(
            locked_req, radius_km=broadcast.search_radius_km
        )
        _notify_new_hospital_targets(
            broadcast=broadcast, matches=matches, actor=actor
        )

        if alert_eligible_donors:
            _dispatch_consented_donor_wave(broadcast=broadcast, actor=actor)

        return broadcast


def escalate_emergency_broadcast(*, broadcast_id, actor, notes=""):
    """Escalate an active EmergencyBroadcast to the next regional tier cleanly."""
    now = timezone.now()
    with transaction.atomic():
        try:
            broadcast = EmergencyBroadcast.objects.select_for_update().select_related(
                "blood_request"
            ).get(pk=broadcast_id)
        except EmergencyBroadcast.DoesNotExist as exc:
            raise EmergencyBroadcastError(
                "Emergency broadcast was not found."
            ) from exc

        if broadcast.status in {
            EmergencyBroadcast.BroadcastStatus.RESOLVED,
            EmergencyBroadcast.BroadcastStatus.CLOSED,
        }:
            raise EmergencyBroadcastError(
                "Closed or resolved broadcasts cannot be escalated."
            )

        if broadcast.blood_request.status not in OPEN_REQUEST_STATUSES:
            raise EmergencyBroadcastError(
                "Underlying blood request is already closed."
            )

        levels = [step[0] for step in _ESCALATION_STEPS]
        current_idx = levels.index(broadcast.escalation_level)
        if current_idx >= len(_ESCALATION_STEPS) - 1:
            raise EmergencyBroadcastError(
                "This broadcast is already at Tier 3 (maximum wide-area escalation)."
            )

        next_level, next_radius = _ESCALATION_STEPS[current_idx + 1]
        broadcast.escalation_level = next_level
        broadcast.search_radius_km = next_radius
        broadcast.escalated_count += 1
        broadcast.last_escalated_at = now
        if notes:
            broadcast.notes = notes.strip()
        broadcast.save(
            update_fields=[
                "escalation_level",
                "search_radius_km",
                "escalated_count",
                "last_escalated_at",
                "notes",
                "updated_at",
            ]
        )

        EmergencyActivityLog.objects.create(
            broadcast=broadcast,
            event_type=EmergencyActivityLog.EventType.ESCALATED,
            actor=actor,
            summary=(
                f"Escalated to {broadcast.get_escalation_level_display()} "
                f"(radius {next_radius} km)."
            ),
            details=(notes or "").strip(),
        )

        widen_all = (
            next_level == EmergencyBroadcast.EscalationLevel.LEVEL_3_CRITICAL
        )
        matches = identify_nearby_verified_hospitals(
            broadcast.blood_request,
            radius_km=next_radius,
            widen_to_all=widen_all,
        )
        _notify_new_hospital_targets(
            broadcast=broadcast, matches=matches, actor=actor
        )
        _dispatch_consented_donor_wave(broadcast=broadcast, actor=actor)

        for admin_user in User.objects.filter(
            role=User.Role.ADMIN, is_staff=True
        ):
            create_notification(
                recipient=admin_user,
                notification_type=Notification.NotificationType.EMERGENCY,
                title=f"Emergency Escalated: {broadcast.blood_request.request_number}",
                message=(
                    f"{broadcast.blood_request.request_number} escalated to "
                    f"{broadcast.get_escalation_level_display()}."
                ),
                related_request=broadcast.blood_request,
            )

        return broadcast


def respond_to_emergency_target(
    *,
    target_id,
    hospital,
    user,
    response_status,
    response_note="",
):
    """Record a verified hospital's response to an emergency broadcast target."""
    if hospital.verification_status != HospitalProfile.VerificationStatus.VERIFIED:
        raise EmergencyBroadcastError(
            "Only verified hospitals can respond to emergency broadcasts."
        )

    valid_responses = {
        EmergencyHospitalTarget.ResponseStatus.ACCEPTED,
        EmergencyHospitalTarget.ResponseStatus.DECLINED,
        EmergencyHospitalTarget.ResponseStatus.INSUFFICIENT_STOCK,
    }
    if response_status not in valid_responses:
        raise EmergencyBroadcastError("Invalid hospital emergency response.")

    now = timezone.now()
    with transaction.atomic():
        try:
            target = (
                EmergencyHospitalTarget.objects.select_for_update()
                .select_related("broadcast__blood_request", "hospital")
                .get(pk=target_id, hospital=hospital)
            )
        except EmergencyHospitalTarget.DoesNotExist as exc:
            raise EmergencyBroadcastError(
                "Emergency broadcast target not found for this hospital."
            ) from exc

        broadcast = target.broadcast
        blood_request = BloodRequest.objects.select_for_update().get(
            pk=broadcast.blood_request_id
        )
        if blood_request.status not in OPEN_REQUEST_STATUSES:
            raise EmergencyBroadcastError(
                "This emergency blood request is already closed."
            )

        cleaned_note = (response_note or "").strip()
        target.response_status = response_status
        target.response_note = cleaned_note
        target.responded_by = user
        target.responded_at = now
        target.save(
            update_fields=[
                "response_status",
                "response_note",
                "responded_by",
                "responded_at",
            ]
        )

        if (
            response_status
            == EmergencyHospitalTarget.ResponseStatus.ACCEPTED
        ):
            if blood_request.requesting_hospital_id is None:
                blood_request.requesting_hospital = hospital
                blood_request.save(
                    update_fields=["requesting_hospital", "updated_at"]
                )
            if (
                broadcast.status
                == EmergencyBroadcast.BroadcastStatus.ACTIVE
            ):
                broadcast.status = EmergencyBroadcast.BroadcastStatus.CLAIMED
                broadcast.save(update_fields=["status", "updated_at"])

            create_notification(
                recipient=blood_request.requested_by,
                notification_type=Notification.NotificationType.REQUEST_UPDATE,
                title=f"Emergency Response from {hospital.hospital_name}",
                message=(
                    f"{hospital.hospital_name} accepted emergency broadcast "
                    f"{blood_request.request_number} for clinical review and allocation."
                ),
                related_request=blood_request,
            )

        EmergencyActivityLog.objects.create(
            broadcast=broadcast,
            event_type=EmergencyActivityLog.EventType.HOSPITAL_RESPONDED,
            actor=user,
            summary=(
                f"{hospital.hospital_name} marked response as "
                f"{target.get_response_status_display()}."
            ),
            details=cleaned_note,
        )
        broadcast.blood_request = blood_request
        return target
