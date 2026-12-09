from functools import wraps

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Count, Q
from django.http import QueryDict
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from accounts.models import User
from donors.models import FamilyLink
from donors.wallet import (
    VNRBD_WALLET_NOTICE,
    WalletError,
    respond_family_link_consent,
    revoke_family_link,
)
from hospitals.models import HospitalProfile
from inventory.models import BloodInventory
from inventory.services import release_all_open_allocations_for_request
from notifications.models import Notification
from notifications.services import create_notification
from requests_app.emergency_services import launch_emergency_broadcast
from requests_app.models import BloodRequest
from .forms import PatientBloodRequestForm, PatientProfileForm
from .services import discover_hospitals_with_inventory


def patient_required(view_func):
    """Ensure the user is an authenticated Individual with a PatientProfile."""

    @wraps(view_func)
    def wrapped_view(request, *args, **kwargs):
        if request.user.role != User.Role.INDIVIDUAL:
            messages.error(
                request,
                "You are not authorized to access the patient portal.",
            )
            return redirect("home")

        if not hasattr(request.user, "patient_profile"):
            return redirect("register_patient")

        return view_func(request, *args, **kwargs)

    return login_required(wrapped_view)


@login_required
def register_patient(request):
    if request.user.role != User.Role.INDIVIDUAL:
        messages.error(
            request, "You are not authorized to register as a patient."
        )
        return redirect("home")

    if hasattr(request.user, "patient_profile"):
        return redirect("patient_dashboard")

    if request.method == "POST":
        form = PatientProfileForm(request.POST)

        if form.is_valid():
            patient_profile = form.save(commit=False)
            patient_profile.user = request.user
            patient_profile.save()

            messages.success(
                request,
                "Your patient profile has been created successfully!",
            )
            return redirect("patient_dashboard")
    else:
        form = PatientProfileForm()

    return render(
        request,
        "patients/register.html",
        {"form": form},
    )


@patient_required
def patient_dashboard(request):
    patient = request.user.patient_profile
    patient_requests = BloodRequest.objects.filter(
        patient=patient
    ).select_related("requesting_hospital")

    counts = patient_requests.aggregate(
        total=Count("id"),
        pending=Count("id", filter=Q(status=BloodRequest.RequestStatus.PENDING)),
        approved=Count(
            "id", filter=Q(status=BloodRequest.RequestStatus.APPROVED)
        ),
        fulfilled=Count(
            "id", filter=Q(status=BloodRequest.RequestStatus.FULFILLED)
        ),
    )

    recent_requests = patient_requests.order_by("-created_at", "-id")[:5]
    user_notifications = Notification.objects.filter(recipient=request.user)
    unread_notifications_count = user_notifications.filter(
        is_read=False
    ).count()
    recent_notifications = user_notifications.order_by("-created_at", "-id")[:5]

    return render(
        request,
        "patients/dashboard.html",
        {
            "patient": patient,
            "total_requests": counts["total"],
            "pending_requests": counts["pending"],
            "approved_requests": counts["approved"],
            "fulfilled_requests": counts["fulfilled"],
            "recent_requests": recent_requests,
            "recent_notifications": recent_notifications,
            "unread_notifications_count": unread_notifications_count,
        },
    )


@patient_required
def patient_request_list(request):
    patient = request.user.patient_profile
    search_query = request.GET.get("q", "").strip()
    selected_status = request.GET.get("status", "").strip()
    selected_priority = request.GET.get("priority", "").strip()
    selected_blood_group = request.GET.get("blood_group", "").strip()
    selected_sort = request.GET.get("sort", "newest").strip()

    if selected_status not in {
        value for value, _ in BloodRequest.RequestStatus.choices
    }:
        selected_status = ""
    if selected_priority not in {
        value for value, _ in BloodRequest.Priority.choices
    }:
        selected_priority = ""
    if selected_blood_group not in {
        value for value, _ in BloodRequest.BloodGroup.choices
    }:
        selected_blood_group = ""
    if selected_sort not in {"newest", "oldest", "required_asc"}:
        selected_sort = "newest"

    requests_qs = BloodRequest.objects.filter(
        patient=patient
    ).select_related("requesting_hospital")

    if search_query:
        requests_qs = requests_qs.filter(
            Q(request_number__icontains=search_query)
            | Q(reason__icontains=search_query)
            | Q(requesting_hospital__hospital_name__icontains=search_query)
        )
    if selected_status:
        requests_qs = requests_qs.filter(status=selected_status)
    if selected_priority:
        requests_qs = requests_qs.filter(priority=selected_priority)
    if selected_blood_group:
        requests_qs = requests_qs.filter(blood_group=selected_blood_group)

    if selected_sort == "oldest":
        requests_qs = requests_qs.order_by("created_at", "id")
    elif selected_sort == "required_asc":
        requests_qs = requests_qs.order_by("required_by", "id")
    else:
        requests_qs = requests_qs.order_by("-created_at", "-id")

    page_obj = Paginator(requests_qs, 10).get_page(request.GET.get("page"))

    params = QueryDict("", mutable=True)
    if search_query:
        params["q"] = search_query
    if selected_status:
        params["status"] = selected_status
    if selected_priority:
        params["priority"] = selected_priority
    if selected_blood_group:
        params["blood_group"] = selected_blood_group
    params["sort"] = selected_sort

    return render(
        request,
        "patients/request_list.html",
        {
            "patient": patient,
            "blood_requests": page_obj.object_list,
            "page_obj": page_obj,
            "filtered_count": requests_qs.count(),
            "pagination_query": params.urlencode(),
            "search_query": search_query,
            "selected_status": selected_status,
            "selected_priority": selected_priority,
            "selected_blood_group": selected_blood_group,
            "selected_sort": selected_sort,
            "status_choices": BloodRequest.RequestStatus.choices,
            "priority_choices": BloodRequest.Priority.choices,
            "blood_group_choices": BloodRequest.BloodGroup.choices,
        },
    )


@patient_required
def patient_request_create(request):
    patient = request.user.patient_profile

    if request.method == "POST":
        form = PatientBloodRequestForm(request.POST, patient=patient)
        if form.is_valid():
            with transaction.atomic():
                blood_request = form.save(commit=False)
                blood_request.requested_by = request.user
                blood_request.patient = patient
                blood_request.status = BloodRequest.RequestStatus.PENDING
                blood_request.save()

                notif_type = (
                    Notification.NotificationType.EMERGENCY
                    if blood_request.priority == BloodRequest.Priority.EMERGENCY
                    else Notification.NotificationType.BLOOD_REQUEST
                )
                create_notification(
                    recipient=request.user,
                    notification_type=notif_type,
                    title=f"Blood Request {blood_request.request_number} Submitted",
                    message=(
                        f"Your request for {blood_request.units_required} unit(s) of "
                        f"{blood_request.get_blood_group_display()} "
                        f"({blood_request.get_component_display()}) has been submitted."
                    ),
                    related_request=blood_request,
                )

                if blood_request.requesting_hospital is not None:
                    create_notification(
                        recipient=blood_request.requesting_hospital.user,
                        notification_type=notif_type,
                        title=f"New Blood Request {blood_request.request_number}",
                        message=(
                            f"A {blood_request.get_priority_display().lower()} request for "
                            f"{blood_request.units_required} unit(s) of "
                            f"{blood_request.get_blood_group_display()} "
                            f"({blood_request.get_component_display()}) selected your hospital."
                        ),
                        related_request=blood_request,
                    )

                if blood_request.priority == BloodRequest.Priority.EMERGENCY:
                    launch_emergency_broadcast(
                        blood_request=blood_request,
                        actor=request.user,
                        alert_eligible_donors=True,
                        allow_existing=True,
                    )

            messages.success(
                request,
                f"Blood request {blood_request.request_number} submitted successfully.",
            )
            return redirect("patient_request_detail", request_id=blood_request.id)
    else:
        initial = {}
        hospital_id = request.GET.get("hospital", "").strip()
        if hospital_id.isdigit():
            preferred = HospitalProfile.objects.filter(
                pk=int(hospital_id),
                verification_status=HospitalProfile.VerificationStatus.VERIFIED,
            ).first()
            if preferred:
                initial["requesting_hospital"] = preferred

        blood_group = request.GET.get("blood_group", "").strip()
        if blood_group in BloodRequest.BloodGroup.values:
            initial["blood_group"] = blood_group

        component = request.GET.get("component", "").strip()
        if component in BloodRequest.Component.values:
            initial["component"] = component

        form = PatientBloodRequestForm(initial=initial, patient=patient)

    return render(
        request,
        "patients/request_form.html",
        {
            "patient": patient,
            "form": form,
        },
    )


def _build_request_lifecycle(status):
    """Return ordered progression steps and terminal flag for a BloodRequest."""
    terminal_states = {
        BloodRequest.RequestStatus.REJECTED,
        BloodRequest.RequestStatus.CANCELLED,
    }
    is_terminal = status in terminal_states

    order = [
        (BloodRequest.RequestStatus.PENDING, "Pending"),
        (BloodRequest.RequestStatus.UNDER_REVIEW, "Under Review"),
        (BloodRequest.RequestStatus.APPROVED, "Approved"),
        (BloodRequest.RequestStatus.FULFILLED, "Fulfilled"),
    ]

    status_rank = {
        BloodRequest.RequestStatus.PENDING: 0,
        BloodRequest.RequestStatus.UNDER_REVIEW: 1,
        BloodRequest.RequestStatus.APPROVED: 2,
        BloodRequest.RequestStatus.PARTIALLY_FULFILLED: 2,
        BloodRequest.RequestStatus.FULFILLED: 3,
    }
    current_idx = status_rank.get(status, -1)

    steps = []
    for index, (step_value, label) in enumerate(order):
        if is_terminal:
            state = "inactive"
        elif index < current_idx or (
            index == current_idx
            and status == BloodRequest.RequestStatus.FULFILLED
        ):
            state = "completed"
        elif index == current_idx:
            state = "current"
        else:
            state = "upcoming"
        steps.append({"value": step_value, "label": label, "state": state})

    return steps, is_terminal


@patient_required
def patient_request_detail(request, request_id):
    patient = request.user.patient_profile
    blood_request = get_object_or_404(
        BloodRequest.objects.select_related("requesting_hospital"),
        id=request_id,
        patient=patient,
    )
    lifecycle_steps, is_terminal_state = _build_request_lifecycle(
        blood_request.status
    )
    allocated_units = list(
        blood_request.allocated_blood_units.select_related("current_hospital")
        .prefetch_related("events__hospital")
        .order_by("id")
    )

    return render(
        request,
        "patients/request_detail.html",
        {
            "patient": patient,
            "blood_request": blood_request,
            "lifecycle_steps": lifecycle_steps,
            "is_terminal_state": is_terminal_state,
            "allocated_units": allocated_units,
            "can_cancel": (
                blood_request.status == BloodRequest.RequestStatus.PENDING
            ),
        },
    )


@patient_required
@require_POST
def patient_request_cancel(request, request_id):
    patient = request.user.patient_profile
    blood_request = get_object_or_404(
        BloodRequest.objects.select_related("requesting_hospital__user"),
        id=request_id,
        patient=patient,
    )

    if blood_request.status != BloodRequest.RequestStatus.PENDING:
        messages.error(
            request,
            "Only pending blood requests can be cancelled.",
        )
        return redirect("patient_request_detail", request_id=blood_request.id)

    blood_request.status = BloodRequest.RequestStatus.CANCELLED
    blood_request.save(update_fields=["status", "updated_at"])
    release_all_open_allocations_for_request(
        blood_request=blood_request,
        performed_by=request.user,
        reason="Released automatically after patient cancelled pending request.",
    )

    create_notification(
        recipient=request.user,
        notification_type=Notification.NotificationType.REQUEST_UPDATE,
        title=f"Blood Request {blood_request.request_number} Cancelled",
        message="You cancelled this pending blood request.",
        related_request=blood_request,
    )
    if blood_request.requesting_hospital is not None:
        create_notification(
            recipient=blood_request.requesting_hospital.user,
            notification_type=Notification.NotificationType.REQUEST_UPDATE,
            title=f"Request {blood_request.request_number} Cancelled",
            message=(
                f"Blood request {blood_request.request_number} was cancelled by the patient."
            ),
            related_request=blood_request,
        )

    messages.success(
        request,
        f"Blood request {blood_request.request_number} has been cancelled.",
    )
    return redirect("patient_request_detail", request_id=blood_request.id)


@patient_required
def patient_hospital_discovery(request):
    patient = request.user.patient_profile
    search_query = request.GET.get("q", "").strip()
    selected_blood_group = request.GET.get("blood_group", "").strip()
    selected_component = request.GET.get("component", "").strip()

    if selected_blood_group not in BloodInventory.BloodGroup.values:
        selected_blood_group = ""
    if selected_component not in BloodInventory.Component.values:
        selected_component = ""

    origin_lat = None
    origin_lng = None
    raw_lat = request.GET.get("lat", "").strip()
    raw_lng = request.GET.get("lng", "").strip()
    if raw_lat and raw_lng:
        try:
            lat_val = float(raw_lat)
            lng_val = float(raw_lng)
            if -90.0 <= lat_val <= 90.0 and -180.0 <= lng_val <= 180.0:
                origin_lat = lat_val
                origin_lng = lng_val
        except ValueError:
            origin_lat = None
            origin_lng = None

    if origin_lat is None and patient.latitude is not None and patient.longitude is not None:
        origin_lat = float(patient.latitude)
        origin_lng = float(patient.longitude)

    hospitals = discover_hospitals_with_inventory(
        blood_group=selected_blood_group,
        component=selected_component,
        search_query=search_query,
        origin_lat=origin_lat,
        origin_lng=origin_lng,
    )

    hospitals_map_data = [
        {
            "id": item["id"],
            "name": item["hospital_name"],
            "city": item["city"],
            "district": item["district"],
            "lat": item["latitude"],
            "lng": item["longitude"],
            "total_units": item["total_units"],
            "blood_groups": item["available_blood_groups"],
            "distance_km": item["distance_km"],
            "route_km": item["route_km"],
            "eta_minutes": item["eta_minutes"],
            "phone": item["contact_phone"],
        }
        for item in hospitals
        if item["latitude"] is not None and item["longitude"] is not None
    ]

    return render(
        request,
        "patients/hospital_discovery.html",
        {
            "patient": patient,
            "hospitals": hospitals,
            "hospitals_map_data": hospitals_map_data,
            "search_query": search_query,
            "selected_blood_group": selected_blood_group,
            "selected_component": selected_component,
            "origin_lat": origin_lat,
            "origin_lng": origin_lng,
            "blood_group_choices": BloodInventory.BloodGroup.choices,
            "component_choices": BloodInventory.Component.choices,
        },
    )


@patient_required
def patient_family_links(request):
    patient = request.user.patient_profile
    links = (
        FamilyLink.objects.filter(patient=patient)
        .select_related("donor", "donor__user", "verifying_hospital")
        .order_by("-created_at", "-id")
    )
    verified_hospitals = HospitalProfile.objects.filter(
        verification_status=HospitalProfile.VerificationStatus.VERIFIED
    ).order_by("hospital_name")
    return render(
        request,
        "patients/family_links.html",
        {
            "patient": patient,
            "family_links": links,
            "verified_hospitals": verified_hospitals,
            "vnrbd_notice": VNRBD_WALLET_NOTICE,
        },
    )


@patient_required
@require_POST
def patient_family_link_respond(request, link_id):
    patient = request.user.patient_profile
    action = request.POST.get("decision", "").strip().lower()
    hospital_id = request.POST.get("hospital_id") or None
    hospital = None
    if hospital_id:
        hospital = HospitalProfile.objects.filter(pk=hospital_id).first()

    try:
        link = respond_family_link_consent(
            link_id=link_id,
            patient=patient,
            consent=(action == "accept"),
            hospital=hospital,
        )
    except WalletError as exc:
        messages.error(request, str(exc))
    else:
        if link.patient_consented:
            messages.success(
                request,
                "Consent confirmed. The family link is now pending hospital verification.",
            )
        else:
            messages.info(request, "Family link request declined.")
    return redirect("patient_family_links")


@patient_required
@require_POST
def patient_family_link_revoke(request, link_id):
    patient = request.user.patient_profile
    link = get_object_or_404(FamilyLink, pk=link_id, patient=patient)
    reason = request.POST.get("reason", "").strip() or "Revoked by patient."
    try:
        revoke_family_link(link_id=link.id, actor=request.user, reason=reason)
    except WalletError as exc:
        messages.error(request, str(exc))
    else:
        messages.info(request, "Family link has been revoked.")
    return redirect("patient_family_links")
