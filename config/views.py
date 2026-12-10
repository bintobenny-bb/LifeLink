import csv
import os
from datetime import timedelta
from functools import wraps
from pathlib import Path

from django.conf import settings
from django.contrib.auth import update_session_auth_hash
from django.contrib.auth.forms import PasswordChangeForm
from django.core.management import call_command
from django.db.models.deletion import ProtectedError

from accounts.audit import record_audit_event
from accounts.forms import (
    AdminAccountSettingsForm,
    AdminUserCreateForm,
    AdminUserUpdateForm,
)
from accounts.models import AuditLog, User
from ai_assistant.services.demand_forecast import (
    dispatch_shortage_alerts_to_admins,
    generate_blood_demand_insights,
)
from ai_assistant.services.gemini_service import (
    check_gemini_availability,
    get_gemini_model_name,
)
from hospitals.models import HospitalProfile
from donors.models import CreditTransaction, DonorAlert, DonorProfile, FamilyLink
from donors.wallet import VNRBD_WALLET_NOTICE, WalletError, reverse_credit_transaction
from patients.models import PatientProfile
from requests_app.emergency_services import (
    EmergencyBroadcastError,
    escalate_emergency_broadcast,
    launch_emergency_broadcast,
)
from requests_app.forms import BloodRequestForm
from requests_app.models import (
    BloodRequest,
    EmergencyBroadcast,
    OPEN_REQUEST_STATUSES,
)
from inventory.models import (
    FREE_UNITS_EXPRESSION,
    BloodInventory,
    total_free_units,
)
from inventory.transfers import (
    evaluate_and_dispatch_critical_stock_alerts,
    get_critical_stock_thresholds,
)
from notifications.forms import NotificationForm
from notifications.models import Notification
from notifications.services import create_notification, send_notification_email
from django.utils import timezone
from django.views.decorators.http import require_POST
from django.shortcuts import render, redirect, get_object_or_404
from django.contrib.auth.decorators import login_required
from django.contrib import messages
from django.core.exceptions import ValidationError
from django.http import (
    FileResponse,
    Http404,
    HttpResponse,
    HttpResponseForbidden,
    JsonResponse,
    QueryDict,
)
from django.core.paginator import Paginator
from django.db.models import Count, Exists, OuterRef, Q, Sum
from django.db.models.functions import Lower

from inventory.forms import BloodInventoryForm, validate_available_inventory_rules


_PAGE_SIZE_CHOICES = (10, 15)


def staff_admin_required(message):
    def decorator(view_func):
        @wraps(view_func)
        def wrapped_view(request, *args, **kwargs):
            if (
                request.user.role != User.Role.ADMIN
                or not request.user.is_staff
            ):
                messages.error(request, message)
                return redirect("home")

            return view_func(request, *args, **kwargs)

        return login_required(wrapped_view)

    return decorator


def home(request):
    return render(request, 'home.html')


@staff_admin_required('You are not authorized to access the admin dashboard.')
def admin_dashboard(request):
    total_users = User.objects.count()
    total_hospitals = HospitalProfile.objects.count()
    total_donors = DonorProfile.objects.count()
    total_patients = PatientProfile.objects.count()

    available_qs = BloodInventory.objects.available()
    available_units = total_free_units(available_qs)
    pending_requests = BloodRequest.objects.filter(
        status=BloodRequest.RequestStatus.PENDING
    ).count()
    emergency_requests = BloodRequest.objects.filter(
        priority=BloodRequest.Priority.EMERGENCY
    ).count()
    active_emergency_broadcasts = (
        EmergencyBroadcast.objects.filter(
            status__in=[
                EmergencyBroadcast.BroadcastStatus.ACTIVE,
                EmergencyBroadcast.BroadcastStatus.CLAIMED,
            ],
            blood_request__status__in=OPEN_REQUEST_STATUSES,
        )
        .select_related("blood_request", "blood_request__requesting_hospital")
        .order_by("-created_at", "-id")[:5]
    )
    active_emergency_count = EmergencyBroadcast.objects.filter(
        status__in=[
            EmergencyBroadcast.BroadcastStatus.ACTIVE,
            EmergencyBroadcast.BroadcastStatus.CLAIMED,
        ],
        blood_request__status__in=OPEN_REQUEST_STATUSES,
    ).count()
    unread_notifications = Notification.objects.filter(is_read=False).count()

    recent_donors = (
        DonorProfile.objects.select_related("user")
        .order_by("-created_at", "-id")[:5]
    )
    recent_requests = (
        BloodRequest.objects.select_related(
            "patient__user",
            "requesting_hospital",
            "requested_by",
        )
        .order_by("-created_at", "-id")[:5]
    )

    units_by_group = {
        row["blood_group"]: row["units"] or 0
        for row in available_qs.values("blood_group").annotate(
            units=Sum(FREE_UNITS_EXPRESSION)
        )
    }
    max_group_units = max(units_by_group.values(), default=0)
    inventory_by_group = [
        {
            "value": value,
            "label": label,
            "units": units_by_group.get(value, 0),
            "share": round(units_by_group.get(value, 0) * 100 / available_units)
            if available_units
            else 0,
            "bar_width": round(
                units_by_group.get(value, 0) * 100 / max_group_units
            )
            if max_group_units
            else 0,
        }
        for value, label in BloodInventory.BloodGroup.choices
    ]

    total_requests = BloodRequest.objects.count()
    counts_by_status = {
        row["status"]: row["total"]
        for row in BloodRequest.objects.values("status").annotate(
            total=Count("id")
        )
    }
    request_status_stats = [
        {
            "value": value,
            "label": label,
            "count": counts_by_status.get(value, 0),
            "percentage": round(
                counts_by_status.get(value, 0) * 100 / total_requests
            )
            if total_requests
            else 0,
        }
        for value, label in BloodRequest.RequestStatus.choices
    ]

    context = {
        "total_users": total_users,
        "total_hospitals": total_hospitals,
        "total_donors": total_donors,
        "total_patients": total_patients,
        "available_units": available_units,
        "pending_requests": pending_requests,
        "emergency_requests": emergency_requests,
        "active_emergency_broadcasts": active_emergency_broadcasts,
        "active_emergency_count": active_emergency_count,
        "total_requests": total_requests,
        "unread_notifications": unread_notifications,
        "recent_donors": recent_donors,
        "recent_requests": recent_requests,
        "inventory_by_group": inventory_by_group,
        "request_status_stats": request_status_stats,
        "ai_insights_summary": generate_blood_demand_insights(),
    }

    return render(
        request,
        "admin_dashboard/index.html",
        context
    )


@staff_admin_required('You are not authorized to access hospital management.')
def hospital_management(request):
    search_query = request.GET.get("q", "").strip()
    selected_status = request.GET.get("status", "").strip()
    selected_sort = request.GET.get("sort", "newest").strip()
    valid_statuses = {
        value for value, _ in HospitalProfile.VerificationStatus.choices
    }
    if selected_status not in valid_statuses:
        selected_status = ""
    if selected_sort not in {"newest", "oldest", "name_asc"}:
        selected_sort = "newest"

    hospitals = HospitalProfile.objects.all()

    if selected_status:
        hospitals = hospitals.filter(verification_status=selected_status)

    if search_query:
        hospitals = hospitals.filter(
            Q(hospital_name__icontains=search_query)
            | Q(registration_number__icontains=search_query)
            | Q(city__icontains=search_query)
            | Q(district__icontains=search_query)
        )

    if selected_sort == "oldest":
        hospitals = hospitals.order_by("created_at", "id")
    elif selected_sort == "name_asc":
        hospitals = hospitals.order_by(Lower("hospital_name"), "id")
    else:
        hospitals = hospitals.order_by("-created_at", "-id")

    page_size = _get_page_size(request)
    filtered_hospital_count = hospitals.count()
    page_obj = Paginator(hospitals, page_size).get_page(
        request.GET.get("page")
    )

    params = QueryDict("", mutable=True)
    if search_query:
        params["q"] = search_query
    if selected_status:
        params["status"] = selected_status
    params["sort"] = selected_sort
    params["per_page"] = str(page_size)

    status = HospitalProfile.VerificationStatus
    status_counts = dict(
        HospitalProfile.objects.values_list("verification_status")
        .annotate(total=Count("id")),
    )

    context = {
        "hospitals": page_obj.object_list,
        "page_obj": page_obj,
        "page_size": page_size,
        "page_size_choices": _PAGE_SIZE_CHOICES,
        "filtered_hospital_count": filtered_hospital_count,
        "range_start": page_obj.start_index(),
        "range_end": page_obj.end_index(),
        "pagination_query": params.urlencode(),
        "search_query": search_query,
        "selected_status": selected_status,
        "selected_sort": selected_sort,
        "total_hospitals": HospitalProfile.objects.count(),
        "pending_hospitals": status_counts.get(status.PENDING, 0),
        "verified_hospitals": status_counts.get(status.VERIFIED, 0),
        "rejected_hospitals": status_counts.get(status.REJECTED, 0),
    }

    return render(
        request,
        "admin_dashboard/hospitals.html",
        context
    )


@staff_admin_required('You are not authorized to view hospital details.')
def hospital_details(request, hospital_id):
    hospital = get_object_or_404(
        HospitalProfile,
        id=hospital_id
    )

    return render(
        request,
        "admin_dashboard/hospital_details.html",
        {"hospital": hospital}
    )


@staff_admin_required('You are not authorized to perform this action.')
@require_POST
def update_hospital_verification(request, hospital_id, status):
    hospital = get_object_or_404(
        HospitalProfile,
        id=hospital_id
    )

    if status not in [
        HospitalProfile.VerificationStatus.VERIFIED,
        HospitalProfile.VerificationStatus.REJECTED,
    ]:
        messages.error(request, "Invalid verification action.")
        return redirect("hospital_management")

    hospital.verification_status = status
    hospital.save(update_fields=["verification_status", "updated_at"])

    if status == HospitalProfile.VerificationStatus.VERIFIED:
        record_audit_event(
            request=request,
            actor=request.user,
            action=AuditLog.ActionType.HOSPITAL_VERIFIED,
            target_model="HospitalProfile",
            target_id=str(hospital.id),
            details=f"Verified hospital {hospital.hospital_name}.",
        )
        create_notification(
            recipient=hospital.user,
            notification_type=Notification.NotificationType.HOSPITAL_VERIFICATION,
            title="Hospital Account Verified",
            message=(
                f"{hospital.hospital_name} has been verified by a LifeLink "
                "administrator. You can now access your hospital portal."
            ),
        )
        messages.success(
            request,
            f"{hospital.hospital_name} has been successfully verified."
        )
    else:
        record_audit_event(
            request=request,
            actor=request.user,
            action=AuditLog.ActionType.HOSPITAL_REJECTED,
            target_model="HospitalProfile",
            target_id=str(hospital.id),
            details=f"Rejected hospital {hospital.hospital_name}.",
        )
        create_notification(
            recipient=hospital.user,
            notification_type=Notification.NotificationType.HOSPITAL_VERIFICATION,
            title="Hospital Verification Update",
            message=(
                f"Your hospital registration for {hospital.hospital_name} "
                "was rejected. Please contact the LifeLink administrator."
            ),
        )
        messages.warning(
            request,
            f"{hospital.hospital_name} has been rejected."
        )

    return redirect("hospital_management")


@staff_admin_required('You are not authorized to access user management.')
def user_management(request):
    search_query = request.GET.get("q", "").strip()
    selected_role = request.GET.get("role", "").strip()
    selected_status = request.GET.get("status", "").strip()
    selected_sort = request.GET.get("sort", "username_asc").strip()

    if selected_status not in {"active", "inactive"}:
        selected_status = ""
    if selected_sort not in {"username_asc", "newest", "oldest"}:
        selected_sort = "username_asc"

    users = User.objects.all()

    if search_query:
        users = users.filter(
            Q(username__icontains=search_query)
            | Q(email__icontains=search_query)
            | Q(first_name__icontains=search_query)
            | Q(last_name__icontains=search_query)
            | Q(phone_number__icontains=search_query)
        )

    if selected_role in [User.Role.ADMIN, User.Role.INDIVIDUAL, User.Role.HOSPITAL]:
        users = users.filter(role=selected_role)

    if selected_status == "active":
        users = users.filter(is_active=True)
    elif selected_status == "inactive":
        users = users.filter(is_active=False)

    if selected_sort == "newest":
        users = users.order_by("-date_joined", "-id")
    elif selected_sort == "oldest":
        users = users.order_by("date_joined", "id")
    else:
        users = users.order_by(Lower("username"), "id")

    page_size = _get_page_size(request)
    filtered_user_count = users.count()
    page_obj = Paginator(users, page_size).get_page(request.GET.get("page"))

    params = QueryDict("", mutable=True)
    if search_query:
        params["q"] = search_query
    if selected_role in [User.Role.ADMIN, User.Role.INDIVIDUAL, User.Role.HOSPITAL]:
        params["role"] = selected_role
    if selected_status:
        params["status"] = selected_status
    params["sort"] = selected_sort
    params["per_page"] = str(page_size)

    role_counts = dict(
        User.objects.values_list("role").annotate(total=Count("id"))
    )

    context = {
        "users": page_obj.object_list,
        "page_obj": page_obj,
        "page_size": page_size,
        "page_size_choices": _PAGE_SIZE_CHOICES,
        "filtered_user_count": filtered_user_count,
        "range_start": page_obj.start_index(),
        "range_end": page_obj.end_index(),
        "pagination_query": params.urlencode(),
        "search_query": search_query,
        "selected_role": selected_role,
        "selected_status": selected_status,
        "selected_sort": selected_sort,
        "selected_individual": selected_role == User.Role.INDIVIDUAL,
        "selected_hospital": selected_role == User.Role.HOSPITAL,
        "selected_admin": selected_role == User.Role.ADMIN,
        "total_users": User.objects.count(),
        "individual_users": role_counts.get(User.Role.INDIVIDUAL, 0),
        "hospital_users": role_counts.get(User.Role.HOSPITAL, 0),
        "admin_users": role_counts.get(User.Role.ADMIN, 0),
    }

    return render(
        request,
        "admin_dashboard/users.html",
        context
    )


@staff_admin_required("You are not authorized to add users.")
def user_add(request):
    if request.method == "POST":
        form = AdminUserCreateForm(request.POST)
        if form.is_valid():
            created_user = form.save()
            messages.success(
                request,
                f"User account {created_user.username} has been created.",
            )
            return redirect("user_details", user_id=created_user.id)
    else:
        form = AdminUserCreateForm()

    return render(
        request,
        "admin_dashboard/user_form.html",
        {
            "form": form,
            "is_edit": False,
        },
    )


@staff_admin_required("You are not authorized to edit users.")
def user_edit(request, user_id):
    selected_user = get_object_or_404(User, id=user_id)
    editing_self = selected_user.id == request.user.id

    if request.method == "POST":
        form = AdminUserUpdateForm(
            request.POST,
            instance=selected_user,
            editing_self=editing_self,
        )
        if form.is_valid():
            updated_user = form.save()
            messages.success(
                request,
                f"User account {updated_user.username} has been updated.",
            )
            return redirect("user_details", user_id=updated_user.id)
    else:
        form = AdminUserUpdateForm(
            instance=selected_user,
            editing_self=editing_self,
        )

    return render(
        request,
        "admin_dashboard/user_form.html",
        {
            "form": form,
            "selected_user": selected_user,
            "is_edit": True,
        },
    )


@staff_admin_required("You are not authorized to delete users.")
@require_POST
def user_delete(request, user_id):
    selected_user = get_object_or_404(User, id=user_id)

    if selected_user.id == request.user.id:
        messages.error(request, "You cannot delete your own account.")
        return redirect("user_details", user_id=user_id)

    username = selected_user.username
    try:
        selected_user.delete()
    except ProtectedError:
        messages.error(
            request,
            f"Cannot delete {username} because linked blood requests or protected records reference this account.",
        )
        return redirect("user_details", user_id=user_id)

    messages.success(request, f"User account {username} has been deleted.")
    return redirect("user_management")


@staff_admin_required('You are not authorized to view user details.')
def user_details(request, user_id):
    selected_user = get_object_or_404(User, id=user_id)

    return render(
        request,
        "admin_dashboard/user_details.html",
        {
            "selected_user": selected_user,
            "can_toggle_status": selected_user.id != request.user.id,
        }
    )


@staff_admin_required('You are not authorized to perform this action.')
@require_POST
def toggle_user_status(request, user_id):
    selected_user = get_object_or_404(User, id=user_id)

    if selected_user.id == request.user.id:
        messages.error(
            request,
            "You cannot deactivate your own account."
        )
        return redirect("user_details", user_id=user_id)

    selected_user.is_active = not selected_user.is_active
    selected_user.save(update_fields=["is_active"])

    if selected_user.is_active:
        messages.success(
            request,
            f"{selected_user.username}'s account has been activated."
        )
    else:
        messages.warning(
            request,
            f"{selected_user.username}'s account has been deactivated."
        )

    return redirect("user_details", user_id=user_id)

@staff_admin_required('You are not authorized to access donor management.')
def donor_management(request):
    donors, filters = _get_filtered_donors(request)
    page_size = _get_page_size(request)

    filtered_donor_count = donors.count()
    page_obj = Paginator(donors, page_size).get_page(request.GET.get("page"))

    total_donors = DonorProfile.objects.count()
    available_donors = DonorProfile.objects.filter(is_available=True).count()
    donor_counts_by_group = {
        item["blood_group"]: item["donor_count"]
        for item in DonorProfile.objects.values("blood_group").annotate(
            donor_count=Count("id")
        )
    }
    blood_group_distribution = [
        {
            "value": value,
            "label": label,
            "count": donor_counts_by_group.get(value, 0),
            "percentage": round(
                donor_counts_by_group.get(value, 0) * 100 / total_donors
            ) if total_donors else 0,
        }
        for value, label in DonorProfile.BloodGroup.choices
    ]

    return render(
        request,
        "admin_dashboard/donors.html",
        {
            "page_obj": page_obj,
            "donors": page_obj.object_list,
            **filters,
            "page_size": page_size,
            "page_size_choices": _PAGE_SIZE_CHOICES,
            "filtered_donor_count": filtered_donor_count,
            "range_start": page_obj.start_index(),
            "range_end": page_obj.end_index(),
            "pagination_query": _donor_filter_query(filters, page_size=page_size),
            "total_filter_query": _donor_filter_query(
                filters, page_size=page_size, availability=""
            ),
            "available_filter_query": _donor_filter_query(
                filters, page_size=page_size, availability="available"
            ),
            "unavailable_filter_query": _donor_filter_query(
                filters, page_size=page_size, availability="unavailable"
            ),
            "export_query": _donor_filter_query(filters),
            "total_donors": total_donors,
            "available_donors": available_donors,
            "unavailable_donors": total_donors - available_donors,
            "blood_group_distribution": blood_group_distribution,
        }
    )


def _get_page_size(request):
    """Return the validated ``per_page`` value shared by the list views."""
    page_size = request.GET.get("per_page", "10")
    if page_size not in {str(size) for size in _PAGE_SIZE_CHOICES}:
        page_size = "10"
    return int(page_size)


def _get_filtered_donors(request):
    search_query = request.GET.get("q", "").strip()
    selected_blood_group = request.GET.get("blood_group", "").strip()
    selected_availability = request.GET.get("availability", "").strip()
    selected_sort = request.GET.get("sort", "name_asc").strip()

    valid_blood_groups = {
        value for value, _ in DonorProfile.BloodGroup.choices
    }
    if selected_blood_group not in valid_blood_groups:
        selected_blood_group = ""

    if selected_availability not in {"available", "unavailable"}:
        selected_availability = ""

    if selected_sort not in {"name_asc", "newest", "oldest"}:
        selected_sort = "name_asc"

    donors = DonorProfile.objects.select_related("user")

    if search_query:
        donors = donors.filter(
            Q(user__username__icontains=search_query)
            | Q(user__email__icontains=search_query)
            | Q(user__phone_number__icontains=search_query)
            | Q(address__icontains=search_query)
            | Q(city__icontains=search_query)
            | Q(district__icontains=search_query)
            | Q(state__icontains=search_query)
            | Q(postal_code__icontains=search_query)
        )

    if selected_blood_group:
        donors = donors.filter(blood_group=selected_blood_group)

    if selected_availability:
        donors = donors.filter(
            is_available=(selected_availability == "available")
        )

    if selected_sort == "newest":
        donors = donors.order_by("-created_at", "-id")
    elif selected_sort == "oldest":
        donors = donors.order_by("created_at", "id")
    else:
        donors = donors.order_by(Lower("user__username"), "id")

    return donors, {
        "search_query": search_query,
        "selected_blood_group": selected_blood_group,
        "selected_availability": selected_availability,
        "selected_sort": selected_sort,
        "blood_group_choices": DonorProfile.BloodGroup.choices,
    }


def _donor_filter_query(filters, page_size=None, availability=None):
    params = QueryDict("", mutable=True)
    if filters["search_query"]:
        params["q"] = filters["search_query"]
    if filters["selected_blood_group"]:
        params["blood_group"] = filters["selected_blood_group"]

    if availability is None:
        availability = filters["selected_availability"]
    if availability:
        params["availability"] = availability

    params["sort"] = filters["selected_sort"]
    if page_size:
        params["per_page"] = str(page_size)
    return params.urlencode()


def _spreadsheet_safe(value):
    text = "" if value is None else str(value)
    if text.lstrip(" \t\r\n").startswith(("=", "+", "-", "@")):
        return f"'{text}"
    return text


@staff_admin_required('You are not authorized to export donor records.')
def donor_export(request):
    donors, _ = _get_filtered_donors(request)
    response = HttpResponse(content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = 'attachment; filename="lifelink-donors.csv"'
    writer = csv.writer(response)
    writer.writerow([
        "Username",
        "Full Name",
        "Email",
        "Phone Number",
        "Date of Birth",
        "Gender",
        "Blood Group",
        "Address",
        "City",
        "District",
        "State",
        "Postal Code",
        "Availability",
        "Contact Consent",
        "Location-Sharing Consent",
        "Registered At",
        "Availability Last Updated",
    ])

    for donor in donors.iterator(chunk_size=1000):
        writer.writerow([
            _spreadsheet_safe(donor.user.username),
            _spreadsheet_safe(donor.user.get_full_name()),
            _spreadsheet_safe(donor.user.email),
            _spreadsheet_safe(donor.user.phone_number),
            donor.date_of_birth.isoformat(),
            donor.get_gender_display(),
            donor.get_blood_group_display(),
            _spreadsheet_safe(donor.address),
            _spreadsheet_safe(donor.city),
            _spreadsheet_safe(donor.district),
            _spreadsheet_safe(donor.state),
            _spreadsheet_safe(donor.postal_code),
            "Available" if donor.is_available else "Unavailable",
            "Yes" if donor.contact_consent else "No",
            "Yes" if donor.location_sharing_consent else "No",
            timezone.localtime(donor.created_at).isoformat(),
            timezone.localtime(donor.availability_updated_at).isoformat()
            if donor.availability_updated_at else "",
        ])

    return response

@staff_admin_required('You are not authorized to view donor details.')
def donor_details(request, donor_id):
    donor = get_object_or_404(
        DonorProfile.objects.select_related("user"),
        id=donor_id
    )
    return render(
        request,
        "admin_dashboard/donor_details.html",
        {"donor": donor}
    )

@staff_admin_required('You are not authorized to update donor availability.')
@require_POST
def update_donor_availability(request, donor_id):
    donor = get_object_or_404(DonorProfile, id=donor_id)
    requested_status = request.POST.get("availability")
    if requested_status not in {"available", "unavailable"}:
        messages.error(request, "Invalid donor availability status.")
        return redirect("donor_details", donor_id=donor_id)

    is_available = requested_status == "available"
    if donor.is_available != is_available:
        donor.is_available = is_available
        donor.availability_updated_at = timezone.now()
        # ``updated_at`` is ``auto_now``, so it is refreshed automatically.
        donor.save(update_fields=[
            "is_available",
            "availability_updated_at",
            "updated_at",
        ])
        status_label = "available" if is_available else "unavailable"
        messages.success(
            request,
            f"{donor.user.username} is now marked as {status_label}."
        )
    else:
        messages.info(request, "The donor already has that availability status.")

    return redirect("donor_details", donor_id=donor_id)


@staff_admin_required('You are not authorized to access patient management.')
def patient_management(request):
    search_query = request.GET.get("q", "").strip()
    selected_gender = request.GET.get("gender", "").strip()
    selected_blood_group = request.GET.get("blood_group", "").strip()
    selected_request_status = request.GET.get("request_status", "").strip()
    selected_has_requests = request.GET.get("has_requests") == "1"

    valid_genders = {value for value, _ in PatientProfile.Gender.choices}
    if selected_gender not in valid_genders:
        selected_gender = ""

    valid_blood_groups = {
        value for value, _ in BloodRequest.BloodGroup.choices
    }
    if selected_blood_group not in valid_blood_groups:
        selected_blood_group = ""

    valid_request_statuses = {
        value for value, _ in BloodRequest.RequestStatus.choices
    }
    if selected_request_status not in valid_request_statuses:
        selected_request_status = ""

    patients = PatientProfile.objects.select_related("user").annotate(
        request_count=Count("blood_requests", distinct=True)
    )

    if search_query:
        patients = patients.filter(
            Q(user__username__icontains=search_query)
            | Q(user__first_name__icontains=search_query)
            | Q(user__last_name__icontains=search_query)
            | Q(user__email__icontains=search_query)
            | Q(user__phone_number__icontains=search_query)
            | Q(address__icontains=search_query)
            | Q(city__icontains=search_query)
            | Q(district__icontains=search_query)
            | Q(state__icontains=search_query)
            | Q(postal_code__icontains=search_query)
            | Q(emergency_contact_name__icontains=search_query)
            | Q(emergency_contact_phone__icontains=search_query)
        )

    if selected_gender:
        patients = patients.filter(gender=selected_gender)

    if selected_blood_group:
        matching_blood_group_request = BloodRequest.objects.filter(
            patient_id=OuterRef("pk"),
            blood_group=selected_blood_group,
        )
        patients = patients.filter(Exists(matching_blood_group_request))

    if selected_request_status:
        matching_status_request = BloodRequest.objects.filter(
            patient_id=OuterRef("pk"),
            status=selected_request_status,
        )
        patients = patients.filter(Exists(matching_status_request))

    if selected_has_requests:
        matching_patient_request = BloodRequest.objects.filter(
            patient_id=OuterRef("pk")
        )
        patients = patients.filter(Exists(matching_patient_request))

    patients = patients.order_by(Lower("user__username"), "id")
    page_size = _get_page_size(request)

    filtered_patient_count = patients.count()
    page_obj = Paginator(patients, page_size).get_page(request.GET.get("page"))

    patient_requests = BloodRequest.objects.filter(patient__isnull=False)
    patients_with_requests = (
        PatientProfile.objects.filter(blood_requests__isnull=False)
        .distinct()
        .count()
    )
    request_counts = BloodRequest.objects.aggregate(
        open=Count(
            "id",
            filter=Q(status__in=OPEN_REQUEST_STATUSES),
        ),
        emergency=Count(
            "id",
            filter=Q(priority=BloodRequest.Priority.EMERGENCY),
        ),
    )

    filters = {
        "search_query": search_query,
        "selected_gender": selected_gender,
        "selected_blood_group": selected_blood_group,
        "selected_request_status": selected_request_status,
        "selected_has_requests": selected_has_requests,
    }

    return render(
        request,
        "admin_dashboard/patients.html",
        {
            "patients": page_obj.object_list,
            "page_obj": page_obj,
            **filters,
            "gender_choices": PatientProfile.Gender.choices,
            "blood_group_choices": BloodRequest.BloodGroup.choices,
            "request_status_choices": BloodRequest.RequestStatus.choices,
            "page_size": page_size,
            "page_size_choices": _PAGE_SIZE_CHOICES,
            "filtered_patient_count": filtered_patient_count,
            "range_start": page_obj.start_index(),
            "range_end": page_obj.end_index(),
            "pagination_query": _patient_filter_query(filters, page_size),
            "total_patients": PatientProfile.objects.count(),
            "patients_with_requests": patients_with_requests,
            "total_patient_requests": patient_requests.count(),
            "open_blood_requests": request_counts["open"],
            "emergency_blood_requests": request_counts["emergency"],
        }
    )


def _patient_filter_query(filters, page_size):
    params = QueryDict("", mutable=True)
    if filters["search_query"]:
        params["q"] = filters["search_query"]
    if filters["selected_gender"]:
        params["gender"] = filters["selected_gender"]
    if filters["selected_blood_group"]:
        params["blood_group"] = filters["selected_blood_group"]
    if filters["selected_request_status"]:
        params["request_status"] = filters["selected_request_status"]
    if filters["selected_has_requests"]:
        params["has_requests"] = "1"
    params["per_page"] = str(page_size)
    return params.urlencode()


@staff_admin_required('You are not authorized to view patient details.')
def patient_details(request, patient_id):
    patient = get_object_or_404(
        PatientProfile.objects.select_related("user"),
        id=patient_id
    )
    blood_requests = patient.blood_requests.select_related(
        "requested_by",
        "requesting_hospital",
    ).order_by("-created_at", "-id")

    return render(
        request,
        "admin_dashboard/patient_details.html",
        {
            "patient": patient,
            "blood_requests": blood_requests,
        }
    )


_INVENTORY_SORT_MAP = {
    "expiry_asc": ("expiry_date", "id"),
    "expiry_desc": ("-expiry_date", "-id"),
    "newest": ("-created_at", "-id"),
    "units_desc": ("-units_available", "expiry_date", "id"),
    "units_asc": ("units_available", "expiry_date", "id"),
    "hospital_asc": (Lower("hospital__hospital_name"), "expiry_date", "id"),
}


def _get_filtered_inventory(request):
    search_query = request.GET.get("q", "").strip()
    selected_blood_group = request.GET.get("blood_group", "").strip()
    selected_component = request.GET.get("component", "").strip()
    selected_hospital = request.GET.get("hospital", "").strip()
    selected_testing_status = request.GET.get("testing_status", "").strip()
    selected_inventory_status = request.GET.get("inventory_status", "").strip()
    selected_scope = request.GET.get("scope", "").strip()
    selected_sort = request.GET.get("sort", "expiry_asc").strip()

    if selected_blood_group not in {
        value for value, _ in BloodInventory.BloodGroup.choices
    }:
        selected_blood_group = ""

    if selected_component not in {
        value for value, _ in BloodInventory.Component.choices
    }:
        selected_component = ""

    if selected_testing_status not in {
        value for value, _ in BloodInventory.TestingStatus.choices
    }:
        selected_testing_status = ""

    if selected_inventory_status not in {
        value for value, _ in BloodInventory.InventoryStatus.choices
    }:
        selected_inventory_status = ""

    if selected_scope not in {"available", "expired"}:
        selected_scope = ""

    if selected_sort not in _INVENTORY_SORT_MAP:
        selected_sort = "expiry_asc"

    try:
        hospital_id = int(selected_hospital) if selected_hospital else None
    except ValueError:
        hospital_id = None
        selected_hospital = ""

    today = timezone.localdate()
    inventory_qs = BloodInventory.objects.select_related("hospital")

    if selected_scope == "available":
        inventory_qs = inventory_qs.available()
    elif selected_scope == "expired":
        inventory_qs = inventory_qs.filter(expiry_date__lte=today)

    if search_query:
        inventory_qs = inventory_qs.filter(
            Q(hospital__hospital_name__icontains=search_query)
            | Q(batch_number__icontains=search_query)
        )

    if selected_blood_group:
        inventory_qs = inventory_qs.filter(blood_group=selected_blood_group)

    if selected_component:
        inventory_qs = inventory_qs.filter(component=selected_component)

    if hospital_id is not None:
        inventory_qs = inventory_qs.filter(hospital_id=hospital_id)

    if selected_testing_status:
        inventory_qs = inventory_qs.filter(
            testing_status=selected_testing_status
        )

    if selected_inventory_status:
        inventory_qs = inventory_qs.filter(
            inventory_status=selected_inventory_status
        )

    inventory_qs = inventory_qs.order_by(*_INVENTORY_SORT_MAP[selected_sort])

    return inventory_qs, {
        "search_query": search_query,
        "selected_blood_group": selected_blood_group,
        "selected_component": selected_component,
        "selected_hospital": str(hospital_id) if hospital_id is not None else "",
        "selected_testing_status": selected_testing_status,
        "selected_inventory_status": selected_inventory_status,
        "selected_scope": selected_scope,
        "selected_sort": selected_sort,
    }


def _inventory_filter_query(filters, page_size):
    params = QueryDict("", mutable=True)
    if filters["search_query"]:
        params["q"] = filters["search_query"]
    if filters["selected_blood_group"]:
        params["blood_group"] = filters["selected_blood_group"]
    if filters["selected_component"]:
        params["component"] = filters["selected_component"]
    if filters["selected_hospital"]:
        params["hospital"] = filters["selected_hospital"]
    if filters["selected_testing_status"]:
        params["testing_status"] = filters["selected_testing_status"]
    if filters["selected_inventory_status"]:
        params["inventory_status"] = filters["selected_inventory_status"]
    if filters["selected_scope"]:
        params["scope"] = filters["selected_scope"]
    params["sort"] = filters["selected_sort"]
    params["per_page"] = str(page_size)
    return params.urlencode()


@staff_admin_required("You are not authorized to access blood inventory management.")
def inventory_management(request):
    inventory_qs, filters = _get_filtered_inventory(request)
    page_size = _get_page_size(request)

    filtered_count = inventory_qs.count()
    page_obj = Paginator(inventory_qs, page_size).get_page(
        request.GET.get("page")
    )

    today = timezone.localdate()
    total_records = BloodInventory.objects.count()
    available_units = total_free_units(BloodInventory.objects.available())
    testing_pending_count = BloodInventory.objects.filter(
        testing_status=BloodInventory.TestingStatus.PENDING
    ).count()
    quarantined_units = (
        BloodInventory.objects.filter(
            inventory_status=BloodInventory.InventoryStatus.QUARANTINED
        ).aggregate(total=Sum("units_available"))["total"]
        or 0
    )
    expired_count = BloodInventory.objects.filter(
        expiry_date__lte=today
    ).count()

    hospital_choices = (
        HospitalProfile.objects.filter(
            Q(verification_status=HospitalProfile.VerificationStatus.VERIFIED)
            | Q(blood_inventory__isnull=False)
        )
        .distinct()
        .order_by("hospital_name")
    )

    return render(
        request,
        "admin_dashboard/inventory.html",
        {
            "inventory_items": page_obj.object_list,
            "page_obj": page_obj,
            **filters,
            "today": today,
            "blood_group_choices": BloodInventory.BloodGroup.choices,
            "component_choices": BloodInventory.Component.choices,
            "testing_status_choices": BloodInventory.TestingStatus.choices,
            "inventory_status_choices": BloodInventory.InventoryStatus.choices,
            "hospital_choices": hospital_choices,
            "page_size": page_size,
            "page_size_choices": _PAGE_SIZE_CHOICES,
            "filtered_count": filtered_count,
            "range_start": page_obj.start_index(),
            "range_end": page_obj.end_index(),
            "pagination_query": _inventory_filter_query(filters, page_size),
            "total_records": total_records,
            "available_units": available_units,
            "testing_pending_count": testing_pending_count,
            "quarantined_units": quarantined_units,
            "expired_count": expired_count,
        },
    )


@staff_admin_required("You are not authorized to add blood inventory.")
def inventory_add(request):
    if request.method == "POST":
        form = BloodInventoryForm(request.POST)
        if form.is_valid():
            item = form.save()
            messages.success(
                request,
                f"Inventory batch {item.batch_number} has been added.",
            )
            return redirect("inventory_detail", inventory_id=item.id)
    else:
        form = BloodInventoryForm()

    return render(
        request,
        "admin_dashboard/inventory_form.html",
        {
            "form": form,
            "is_edit": False,
        },
    )


@staff_admin_required("You are not authorized to view blood inventory details.")
def inventory_detail(request, inventory_id):
    item = get_object_or_404(
        BloodInventory.objects.select_related("hospital"),
        id=inventory_id,
    )
    today = timezone.localdate()
    is_expired = item.expiry_date <= today
    is_effectively_available = (
        BloodInventory.objects.available().filter(pk=item.pk).exists()
    )

    return render(
        request,
        "admin_dashboard/inventory_details.html",
        {
            "item": item,
            "today": today,
            "is_expired": is_expired,
            "is_effectively_available": is_effectively_available,
            "testing_status_choices": BloodInventory.TestingStatus.choices,
            "inventory_status_choices": BloodInventory.InventoryStatus.choices,
        },
    )


@staff_admin_required("You are not authorized to edit blood inventory.")
def inventory_edit(request, inventory_id):
    item = get_object_or_404(
        BloodInventory.objects.select_related("hospital"),
        id=inventory_id,
    )

    if request.method == "POST":
        form = BloodInventoryForm(request.POST, instance=item)
        if form.is_valid():
            item = form.save()
            messages.success(
                request,
                f"Inventory batch {item.batch_number} has been updated.",
            )
            return redirect("inventory_detail", inventory_id=item.id)
    else:
        form = BloodInventoryForm(instance=item)

    return render(
        request,
        "admin_dashboard/inventory_form.html",
        {
            "form": form,
            "item": item,
            "is_edit": True,
        },
    )


@staff_admin_required("You are not authorized to delete blood inventory.")
@require_POST
def inventory_delete(request, inventory_id):
    item = get_object_or_404(BloodInventory, id=inventory_id)
    batch_number = item.batch_number
    item.delete()
    messages.success(
        request,
        f"Inventory batch {batch_number} has been deleted.",
    )
    return redirect("inventory_management")


@staff_admin_required("You are not authorized to update testing status.")
@require_POST
def update_inventory_testing_status(request, inventory_id):
    item = get_object_or_404(
        BloodInventory.objects.select_related("hospital"),
        id=inventory_id,
    )
    requested_status = request.POST.get("testing_status", "").strip()
    if requested_status not in BloodInventory.TestingStatus.values:
        messages.error(request, "Invalid testing status.")
        return redirect("inventory_detail", inventory_id=item.id)

    if item.testing_status == requested_status:
        messages.info(request, "The batch already has that testing status.")
        return redirect("inventory_detail", inventory_id=item.id)

    item.testing_status = requested_status
    update_fields = ["testing_status", "updated_at"]

    if (
        item.inventory_status == BloodInventory.InventoryStatus.AVAILABLE
        and requested_status != BloodInventory.TestingStatus.CLEARED
    ):
        item.inventory_status = BloodInventory.InventoryStatus.QUARANTINED
        update_fields.append("inventory_status")
        item.save(update_fields=update_fields)
        messages.warning(
            request,
            f"Testing status updated to {item.get_testing_status_display()}. "
            "Batch was automatically moved to Quarantined because it is no longer cleared.",
        )
    else:
        item.save(update_fields=update_fields)
        messages.success(
            request,
            f"Testing status updated to {item.get_testing_status_display()}.",
        )

    return redirect("inventory_detail", inventory_id=item.id)


@staff_admin_required("You are not authorized to update inventory status.")
@require_POST
def update_inventory_status(request, inventory_id):
    item = get_object_or_404(
        BloodInventory.objects.select_related("hospital"),
        id=inventory_id,
    )
    requested_status = request.POST.get("inventory_status", "").strip()
    if requested_status not in BloodInventory.InventoryStatus.values:
        messages.error(request, "Invalid inventory status.")
        return redirect("inventory_detail", inventory_id=item.id)

    if item.inventory_status == requested_status:
        messages.info(request, "The batch already has that inventory status.")
        return redirect("inventory_detail", inventory_id=item.id)

    try:
        validate_available_inventory_rules(
            hospital=item.hospital,
            expiry_date=item.expiry_date,
            testing_status=item.testing_status,
            inventory_status=requested_status,
            units_available=item.units_available,
        )
    except ValidationError as error:
        messages.error(request, error.messages[0])
        return redirect("inventory_detail", inventory_id=item.id)

    item.inventory_status = requested_status
    item.save(update_fields=["inventory_status", "updated_at"])
    messages.success(
        request,
        f"Inventory status updated to {item.get_inventory_status_display()}.",
    )
    return redirect("inventory_detail", inventory_id=item.id)



@staff_admin_required("You are not authorized to export blood inventory.")
def inventory_export(request):
    inventory_qs, _ = _get_filtered_inventory(request)
    response = HttpResponse(content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = (
        'attachment; filename="lifelink-blood-inventory.csv"'
    )
    writer = csv.writer(response)
    writer.writerow([
        "Batch Number",
        "Hospital",
        "Verification Status",
        "Blood Group",
        "Component",
        "Units Available",
        "Collection Date",
        "Expiry Date",
        "Testing Status",
        "Inventory Status",
        "Storage Location",
        "Created At",
    ])

    for item in inventory_qs.iterator(chunk_size=1000):
        writer.writerow([
            _spreadsheet_safe(item.batch_number),
            _spreadsheet_safe(item.hospital.hospital_name),
            item.hospital.get_verification_status_display(),
            item.get_blood_group_display(),
            item.get_component_display(),
            item.units_available,
            item.collection_date.isoformat(),
            item.expiry_date.isoformat(),
            item.get_testing_status_display(),
            item.get_inventory_status_display(),
            _spreadsheet_safe(item.storage_location),
            timezone.localtime(item.created_at).isoformat(),
        ])

    return response


# =========================================
# BLOOD REQUESTS MANAGEMENT
# =========================================

_REQUEST_SORT_MAP = {
    "newest": ("-created_at", "-id"),
    "oldest": ("created_at", "id"),
    "required_asc": ("required_by", "id"),
    "units_desc": ("-units_required", "-created_at"),
    "units_asc": ("units_required", "-created_at"),
}


def _get_filtered_requests(request):
    search_query = request.GET.get("q", "").strip()
    selected_blood_group = request.GET.get("blood_group", "").strip()
    selected_component = request.GET.get("component", "").strip()
    selected_priority = request.GET.get("priority", "").strip()
    selected_status = request.GET.get("status", "").strip()
    selected_scope = request.GET.get("scope", "").strip()
    selected_sort = request.GET.get("sort", "newest").strip()

    if selected_blood_group not in {
        value for value, _ in BloodRequest.BloodGroup.choices
    }:
        selected_blood_group = ""

    if selected_component not in {
        value for value, _ in BloodRequest.Component.choices
    }:
        selected_component = ""

    if selected_priority not in {
        value for value, _ in BloodRequest.Priority.choices
    }:
        selected_priority = ""

    if selected_status not in {
        value for value, _ in BloodRequest.RequestStatus.choices
    }:
        selected_status = ""

    if selected_scope not in {"open"}:
        selected_scope = ""

    if selected_sort not in _REQUEST_SORT_MAP:
        selected_sort = "newest"

    blood_requests = BloodRequest.objects.select_related(
        "requested_by",
        "patient",
        "patient__user",
        "requesting_hospital",
    )

    if selected_scope == "open":
        blood_requests = blood_requests.filter(
            status__in=OPEN_REQUEST_STATUSES
        )

    if search_query:
        blood_requests = blood_requests.filter(
            Q(request_number__icontains=search_query)
            | Q(requested_by__username__icontains=search_query)
            | Q(requested_by__email__icontains=search_query)
            | Q(patient__user__username__icontains=search_query)
            | Q(patient__user__first_name__icontains=search_query)
            | Q(patient__user__last_name__icontains=search_query)
            | Q(requesting_hospital__hospital_name__icontains=search_query)
            | Q(reason__icontains=search_query)
        )

    if selected_blood_group:
        blood_requests = blood_requests.filter(
            blood_group=selected_blood_group
        )

    if selected_component:
        blood_requests = blood_requests.filter(component=selected_component)

    if selected_priority:
        blood_requests = blood_requests.filter(priority=selected_priority)

    if selected_status:
        blood_requests = blood_requests.filter(status=selected_status)

    blood_requests = blood_requests.order_by(*_REQUEST_SORT_MAP[selected_sort])

    return blood_requests, {
        "search_query": search_query,
        "selected_blood_group": selected_blood_group,
        "selected_component": selected_component,
        "selected_priority": selected_priority,
        "selected_status": selected_status,
        "selected_scope": selected_scope,
        "selected_sort": selected_sort,
    }


def _request_filter_query(filters, page_size):
    params = QueryDict("", mutable=True)
    if filters["search_query"]:
        params["q"] = filters["search_query"]
    if filters["selected_blood_group"]:
        params["blood_group"] = filters["selected_blood_group"]
    if filters["selected_component"]:
        params["component"] = filters["selected_component"]
    if filters["selected_priority"]:
        params["priority"] = filters["selected_priority"]
    if filters["selected_status"]:
        params["status"] = filters["selected_status"]
    if filters["selected_scope"]:
        params["scope"] = filters["selected_scope"]
    params["sort"] = filters["selected_sort"]
    params["per_page"] = str(page_size)
    return params.urlencode()


@staff_admin_required("You are not authorized to access blood requests.")
def request_management(request):
    blood_requests, filters = _get_filtered_requests(request)
    page_size = _get_page_size(request)

    filtered_count = blood_requests.count()
    page_obj = Paginator(blood_requests, page_size).get_page(
        request.GET.get("page")
    )

    counts = BloodRequest.objects.aggregate(
        total=Count("id"),
        pending=Count("id", filter=Q(status=BloodRequest.RequestStatus.PENDING)),
        open=Count("id", filter=Q(status__in=OPEN_REQUEST_STATUSES)),
        emergency=Count(
            "id", filter=Q(priority=BloodRequest.Priority.EMERGENCY)
        ),
        fulfilled=Count(
            "id", filter=Q(status=BloodRequest.RequestStatus.FULFILLED)
        ),
    )

    return render(
        request,
        "admin_dashboard/requests.html",
        {
            "blood_requests": page_obj.object_list,
            "page_obj": page_obj,
            **filters,
            "blood_group_choices": BloodRequest.BloodGroup.choices,
            "component_choices": BloodRequest.Component.choices,
            "priority_choices": BloodRequest.Priority.choices,
            "status_choices": BloodRequest.RequestStatus.choices,
            "page_size": page_size,
            "page_size_choices": _PAGE_SIZE_CHOICES,
            "filtered_count": filtered_count,
            "range_start": page_obj.start_index(),
            "range_end": page_obj.end_index(),
            "pagination_query": _request_filter_query(filters, page_size),
            "export_query": _request_filter_query(filters, page_size),
            "total_requests": counts["total"],
            "pending_requests": counts["pending"],
            "open_requests": counts["open"],
            "emergency_requests": counts["emergency"],
            "fulfilled_requests": counts["fulfilled"],
        },
    )


@staff_admin_required("You are not authorized to add blood requests.")
def request_add(request):
    if request.method == "POST":
        form = BloodRequestForm(request.POST)
        if form.is_valid():
            blood_request = form.save()
            messages.success(
                request,
                f"Blood request {blood_request.request_number} has been created.",
            )
            return redirect("request_detail", request_id=blood_request.id)
    else:
        form = BloodRequestForm(initial={"requested_by": request.user.id})

    return render(
        request,
        "admin_dashboard/request_form.html",
        {
            "form": form,
            "is_edit": False,
        },
    )


@staff_admin_required("You are not authorized to view blood request details.")
def request_detail(request, request_id):
    blood_request = get_object_or_404(
        BloodRequest.objects.select_related(
            "requested_by",
            "patient",
            "patient__user",
            "requesting_hospital",
        ),
        id=request_id,
    )

    matching_available_units = (
        BloodInventory.objects.available()
        .filter(
            blood_group=blood_request.blood_group,
            component=blood_request.component,
        )
        .aggregate(total=Sum(FREE_UNITS_EXPRESSION))["total"]
        or 0
    )

    return render(
        request,
        "admin_dashboard/request_details.html",
        {
            "blood_request": blood_request,
            "status_choices": BloodRequest.RequestStatus.choices,
            "matching_available_units": matching_available_units,
        },
    )


@staff_admin_required("You are not authorized to edit blood requests.")
def request_edit(request, request_id):
    blood_request = get_object_or_404(BloodRequest, id=request_id)

    if request.method == "POST":
        form = BloodRequestForm(request.POST, instance=blood_request)
        if form.is_valid():
            blood_request = form.save()
            messages.success(
                request,
                f"Blood request {blood_request.request_number} has been updated.",
            )
            return redirect("request_detail", request_id=blood_request.id)
    else:
        form = BloodRequestForm(instance=blood_request)

    return render(
        request,
        "admin_dashboard/request_form.html",
        {
            "form": form,
            "blood_request": blood_request,
            "is_edit": True,
        },
    )


@staff_admin_required("You are not authorized to delete blood requests.")
@require_POST
def request_delete(request, request_id):
    blood_request = get_object_or_404(BloodRequest, id=request_id)
    request_number = blood_request.request_number
    blood_request.delete()
    messages.success(
        request,
        f"Blood request {request_number} has been deleted.",
    )
    return redirect("request_management")


@staff_admin_required("You are not authorized to update blood request status.")
@require_POST
def update_request_status(request, request_id):
    blood_request = get_object_or_404(
        BloodRequest.objects.select_related("requested_by"),
        id=request_id,
    )
    requested_status = request.POST.get("status", "").strip()
    if requested_status not in BloodRequest.RequestStatus.values:
        messages.error(request, "Invalid blood request status.")
        return redirect("request_detail", request_id=blood_request.id)

    admin_notes = request.POST.get("admin_notes")
    update_fields = []
    if admin_notes is not None:
        cleaned_notes = admin_notes.strip()
        if cleaned_notes != blood_request.admin_notes:
            blood_request.admin_notes = cleaned_notes
            update_fields.append("admin_notes")

    status_changed = blood_request.status != requested_status
    if status_changed:
        blood_request.status = requested_status
        update_fields.append("status")

    if not update_fields:
        messages.info(request, "No changes were made to this blood request.")
        return redirect("request_detail", request_id=blood_request.id)

    update_fields.append("updated_at")
    blood_request.save(update_fields=update_fields)

    if status_changed:
        create_notification(
            recipient=blood_request.requested_by,
            notification_type=Notification.NotificationType.REQUEST_UPDATE,
            title=f"Blood Request {blood_request.request_number} Updated",
            message=(
                f"Your blood request ({blood_request.get_blood_group_display()} "
                f"{blood_request.get_component_display()}) status is now "
                f"{blood_request.get_status_display()}."
            ),
            related_request=blood_request,
        )

    messages.success(
        request,
        f"Request {blood_request.request_number} updated to "
        f"{blood_request.get_status_display()}.",
    )
    return redirect("request_detail", request_id=blood_request.id)


@staff_admin_required("You are not authorized to export blood requests.")
def request_export(request):
    blood_requests, _ = _get_filtered_requests(request)
    response = HttpResponse(content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = (
        'attachment; filename="lifelink-blood-requests.csv"'
    )
    writer = csv.writer(response)
    writer.writerow([
        "Request Number",
        "Requested By",
        "Patient",
        "Requesting Hospital",
        "Blood Group",
        "Component",
        "Units Required",
        "Priority",
        "Status",
        "Required By",
        "Reason",
        "Created At",
    ])

    for req in blood_requests.iterator(chunk_size=1000):
        writer.writerow([
            _spreadsheet_safe(req.request_number),
            _spreadsheet_safe(req.requested_by.username),
            _spreadsheet_safe(req.patient.user.username if req.patient else ""),
            _spreadsheet_safe(
                req.requesting_hospital.hospital_name
                if req.requesting_hospital
                else ""
            ),
            req.get_blood_group_display(),
            req.get_component_display(),
            req.units_required,
            req.get_priority_display(),
            req.get_status_display(),
            timezone.localtime(req.required_by).isoformat(),
            _spreadsheet_safe(req.reason),
            timezone.localtime(req.created_at).isoformat(),
        ])

    return response


# =========================================
# NOTIFICATIONS MANAGEMENT
# =========================================


def _get_filtered_notifications(request):
    search_query = request.GET.get("q", "").strip()
    selected_type = request.GET.get("notification_type", "").strip()
    selected_read = request.GET.get("read_status", "").strip()
    selected_sort = request.GET.get("sort", "newest").strip()

    if selected_type not in {
        value for value, _ in Notification.NotificationType.choices
    }:
        selected_type = ""

    if selected_read not in {"read", "unread"}:
        selected_read = ""

    if selected_sort not in {"newest", "oldest"}:
        selected_sort = "newest"

    notifications_qs = Notification.objects.select_related(
        "recipient",
        "related_request",
    )

    if search_query:
        notifications_qs = notifications_qs.filter(
            Q(title__icontains=search_query)
            | Q(message__icontains=search_query)
            | Q(recipient__username__icontains=search_query)
            | Q(recipient__email__icontains=search_query)
            | Q(related_request__request_number__icontains=search_query)
        )

    if selected_type:
        notifications_qs = notifications_qs.filter(
            notification_type=selected_type
        )

    if selected_read == "read":
        notifications_qs = notifications_qs.filter(is_read=True)
    elif selected_read == "unread":
        notifications_qs = notifications_qs.filter(is_read=False)

    if selected_sort == "oldest":
        notifications_qs = notifications_qs.order_by("created_at", "id")
    else:
        notifications_qs = notifications_qs.order_by("-created_at", "-id")

    return notifications_qs, {
        "search_query": search_query,
        "selected_type": selected_type,
        "selected_read": selected_read,
        "selected_sort": selected_sort,
    }


def _notification_filter_query(filters, page_size):
    params = QueryDict("", mutable=True)
    if filters["search_query"]:
        params["q"] = filters["search_query"]
    if filters["selected_type"]:
        params["notification_type"] = filters["selected_type"]
    if filters["selected_read"]:
        params["read_status"] = filters["selected_read"]
    params["sort"] = filters["selected_sort"]
    params["per_page"] = str(page_size)
    return params.urlencode()


@staff_admin_required("You are not authorized to access notifications.")
def notification_management(request):
    notifications_qs, filters = _get_filtered_notifications(request)
    page_size = _get_page_size(request)

    filtered_count = notifications_qs.count()
    page_obj = Paginator(notifications_qs, page_size).get_page(
        request.GET.get("page")
    )

    counts = Notification.objects.aggregate(
        total=Count("id"),
        unread=Count("id", filter=Q(is_read=False)),
        read=Count("id", filter=Q(is_read=True)),
        alerts=Count(
            "id",
            filter=Q(
                notification_type__in=[
                    Notification.NotificationType.EMERGENCY,
                    Notification.NotificationType.DONOR_ALERT,
                ]
            ),
        ),
    )

    return render(
        request,
        "admin_dashboard/notifications.html",
        {
            "notifications_list": page_obj.object_list,
            "page_obj": page_obj,
            **filters,
            "type_choices": Notification.NotificationType.choices,
            "page_size": page_size,
            "page_size_choices": _PAGE_SIZE_CHOICES,
            "filtered_count": filtered_count,
            "range_start": page_obj.start_index(),
            "range_end": page_obj.end_index(),
            "pagination_query": _notification_filter_query(filters, page_size),
            "total_notifications": counts["total"],
            "unread_notifications": counts["unread"],
            "read_notifications": counts["read"],
            "alert_notifications": counts["alerts"],
        },
    )


@staff_admin_required("You are not authorized to create notifications.")
def notification_add(request):
    if request.method == "POST":
        form = NotificationForm(request.POST)
        if form.is_valid():
            notification = form.save()
            send_notification_email(notification)
            messages.success(
                request,
                f"Notification \"{notification.title}\" has been sent to {notification.recipient.username}.",
            )
            return redirect(
                "notification_detail", notification_id=notification.id
            )
    else:
        form = NotificationForm()

    return render(
        request,
        "admin_dashboard/notification_form.html",
        {
            "form": form,
            "is_edit": False,
        },
    )


@staff_admin_required("You are not authorized to view notification details.")
def notification_detail(request, notification_id):
    notification = get_object_or_404(
        Notification.objects.select_related("recipient", "related_request"),
        id=notification_id,
    )
    return render(
        request,
        "admin_dashboard/notification_details.html",
        {"notification": notification},
    )


@staff_admin_required("You are not authorized to edit notifications.")
def notification_edit(request, notification_id):
    notification = get_object_or_404(Notification, id=notification_id)
    if request.method == "POST":
        form = NotificationForm(request.POST, instance=notification)
        if form.is_valid():
            notification = form.save()
            send_notification_email(notification)
            messages.success(
                request,
                f"Notification \"{notification.title}\" has been updated.",
            )
            return redirect(
                "notification_detail", notification_id=notification.id
            )
    else:
        form = NotificationForm(instance=notification)

    return render(
        request,
        "admin_dashboard/notification_form.html",
        {
            "form": form,
            "notification": notification,
            "is_edit": True,
        },
    )


@staff_admin_required("You are not authorized to update notifications.")
@require_POST
def notification_toggle_read(request, notification_id):
    notification = get_object_or_404(Notification, id=notification_id)
    notification.is_read = not notification.is_read
    notification.save(update_fields=["is_read"])
    status_label = "read" if notification.is_read else "unread"
    messages.success(
        request,
        f"Notification marked as {status_label}.",
    )
    return redirect("notification_detail", notification_id=notification.id)


@staff_admin_required("You are not authorized to update notifications.")
@require_POST
def notification_mark_all_read(request):
    updated = Notification.objects.filter(is_read=False).update(is_read=True)
    if updated:
        messages.success(
            request,
            f"Marked {updated} notification(s) as read.",
        )
    else:
        messages.info(request, "All notifications are already marked as read.")
    return redirect("notification_management")


@staff_admin_required("You are not authorized to delete notifications.")
@require_POST
def notification_delete(request, notification_id):
    notification = get_object_or_404(Notification, id=notification_id)
    title = notification.title
    notification.delete()
    messages.success(request, f"Notification \"{title}\" has been deleted.")
    return redirect("notification_management")


# =========================================
# REPORTS AND ANALYTICS
# =========================================


@staff_admin_required("You are not authorized to access reports and analytics.")
def reports_analytics(request):
    today = timezone.localdate()
    soon_cutoff = today + timedelta(days=7)

    available_qs = BloodInventory.objects.available()
    total_inventory_units = (
        BloodInventory.objects.aggregate(total=Sum("units_available"))["total"]
        or 0
    )
    available_units = total_free_units(available_qs)
    expiring_soon_batches = (
        BloodInventory.objects.select_related("hospital")
        .filter(
            hospital__verification_status=(
                HospitalProfile.VerificationStatus.VERIFIED
            ),
            inventory_status=BloodInventory.InventoryStatus.AVAILABLE,
            testing_status=BloodInventory.TestingStatus.CLEARED,
            expiry_date__gt=today,
            expiry_date__lte=soon_cutoff,
            units_available__gt=0,
        )
        .order_by("expiry_date", "id")[:10]
    )

    avail_group_map = {
        row["blood_group"]: row["units"] or 0
        for row in available_qs.values("blood_group").annotate(
            units=Sum(FREE_UNITS_EXPRESSION)
        )
    }
    total_group_map = {
        row["blood_group"]: row["units"] or 0
        for row in BloodInventory.objects.values("blood_group").annotate(
            units=Sum("units_available")
        )
    }
    max_group_units = max(total_group_map.values(), default=0)
    inventory_by_group = [
        {
            "value": value,
            "label": label,
            "available_units": avail_group_map.get(value, 0),
            "total_units": total_group_map.get(value, 0),
            "bar_width": round(
                avail_group_map.get(value, 0) * 100 / max_group_units
            )
            if max_group_units
            else 0,
        }
        for value, label in BloodInventory.BloodGroup.choices
    ]

    comp_map = {
        row["component"]: (row["units"] or 0, row["batches"] or 0)
        for row in available_qs.values("component").annotate(
            units=Sum(FREE_UNITS_EXPRESSION),
            batches=Count("id"),
        )
    }
    inventory_by_component = [
        {
            "value": value,
            "label": label,
            "units": comp_map.get(value, (0, 0))[0],
            "batches": comp_map.get(value, (0, 0))[1],
            "percentage": round(
                comp_map.get(value, (0, 0))[0] * 100 / available_units
            )
            if available_units
            else 0,
        }
        for value, label in BloodInventory.Component.choices
    ]

    total_requests = BloodRequest.objects.count()
    fulfilled_requests = BloodRequest.objects.filter(
        status=BloodRequest.RequestStatus.FULFILLED
    ).count()
    fulfillment_rate = (
        round(fulfilled_requests * 100 / total_requests)
        if total_requests
        else 0
    )

    status_map = {
        row["status"]: row["total"]
        for row in BloodRequest.objects.values("status").annotate(
            total=Count("id")
        )
    }
    requests_by_status = [
        {
            "value": value,
            "label": label,
            "count": status_map.get(value, 0),
            "percentage": round(
                status_map.get(value, 0) * 100 / total_requests
            )
            if total_requests
            else 0,
        }
        for value, label in BloodRequest.RequestStatus.choices
    ]

    priority_map = {
        row["priority"]: row["total"]
        for row in BloodRequest.objects.values("priority").annotate(
            total=Count("id")
        )
    }
    requests_by_priority = [
        {
            "value": value,
            "label": label,
            "count": priority_map.get(value, 0),
            "percentage": round(
                priority_map.get(value, 0) * 100 / total_requests
            )
            if total_requests
            else 0,
        }
        for value, label in BloodRequest.Priority.choices
    ]

    total_donors = DonorProfile.objects.count()
    available_donors = DonorProfile.objects.filter(is_available=True).count()
    verified_hospitals = HospitalProfile.objects.filter(
        verification_status=HospitalProfile.VerificationStatus.VERIFIED
    ).count()

    top_hospitals = (
        HospitalProfile.objects.filter(
            verification_status=HospitalProfile.VerificationStatus.VERIFIED
        )
        .annotate(
            available_stock=Sum(
                "blood_inventory__units_available",
                filter=Q(
                    blood_inventory__inventory_status=(
                        BloodInventory.InventoryStatus.AVAILABLE
                    ),
                    blood_inventory__testing_status=(
                        BloodInventory.TestingStatus.CLEARED
                    ),
                    blood_inventory__expiry_date__gt=today,
                    blood_inventory__units_available__gt=0,
                ),
            ),
            batch_count=Count("blood_inventory", distinct=True),
        )
        .order_by("-available_stock", "hospital_name")[:6]
    )

    return render(
        request,
        "admin_dashboard/reports.html",
        {
            "total_inventory_units": total_inventory_units,
            "available_units": available_units,
            "total_requests": total_requests,
            "fulfilled_requests": fulfilled_requests,
            "fulfillment_rate": fulfillment_rate,
            "total_donors": total_donors,
            "available_donors": available_donors,
            "verified_hospitals": verified_hospitals,
            "expiring_soon_batches": expiring_soon_batches,
            "inventory_by_group": inventory_by_group,
            "inventory_by_component": inventory_by_component,
            "requests_by_status": requests_by_status,
            "requests_by_priority": requests_by_priority,
            "top_hospitals": top_hospitals,
        },
    )


# =========================================
# ADMIN SETTINGS
# =========================================


@staff_admin_required("You are not authorized to access admin settings.")
def admin_settings(request):
    profile_form = AdminAccountSettingsForm(instance=request.user)
    password_form = PasswordChangeForm(request.user)

    if request.method == "POST":
        action = request.POST.get("action")
        if action == "update_profile":
            profile_form = AdminAccountSettingsForm(
                request.POST, instance=request.user
            )
            if profile_form.is_valid():
                profile_form.save()
                messages.success(
                    request,
                    "Your administrator profile settings have been updated.",
                )
                return redirect("admin_settings")
        elif action == "change_password":
            password_form = PasswordChangeForm(request.user, request.POST)
            if password_form.is_valid():
                updated_user = password_form.save()
                update_session_auth_hash(request, updated_user)
                messages.success(
                    request,
                    "Your password has been updated successfully.",
                )
                return redirect("admin_settings")
        elif action == "create_backup":
            call_command("backup_database", verbosity=0)
            record_audit_event(
                request=request,
                actor=request.user,
                action=AuditLog.ActionType.BACKUP_CREATED,
                target_model="Database",
                details="Manual JSON database backup triggered from Admin Settings.",
            )
            messages.success(
                request,
                "Database JSON snapshot created in backups/.",
            )
            return redirect("admin_settings")
        elif action == "check_ai_model":
            health = check_gemini_availability()
            if health["available"]:
                messages.success(
                    request,
                    f"AI Health Check Passed ({health['model']}): {health['detail']}",
                )
            else:
                messages.warning(
                    request,
                    f"AI Health Check ({health['model']}): {health['detail']}",
                )
            return redirect("admin_settings")

    db_engine = settings.DATABASES["default"]["ENGINE"].rsplit(".", 1)[-1]
    cache_backend = settings.CACHES["default"]["BACKEND"].rsplit(".", 1)[-1]
    system_info = {
        "database_backend": "MySQL / MariaDB" if db_engine == "mysql" else db_engine.upper(),
        "cache_backend": cache_backend,
        "timezone": settings.TIME_ZONE,
        "debug_mode": settings.DEBUG,
        "ai_configured": bool(os.getenv("GEMINI_API_KEY")),
        "ai_model": get_gemini_model_name(),
        "email_backend": settings.EMAIL_BACKEND.rsplit(".", 1)[-1],
    }

    return render(
        request,
        "admin_dashboard/settings.html",
        {
            "profile_form": profile_form,
            "password_form": password_form,
            "system_info": system_info,
        },
    )


@staff_admin_required("You are not authorized to access Emergency Command Center.")
def emergency_management(request):
    selected_status = request.GET.get("status", "").strip()
    search_query = request.GET.get("q", "").strip()

    if selected_status not in EmergencyBroadcast.BroadcastStatus.values:
        selected_status = ""

    broadcasts_qs = EmergencyBroadcast.objects.select_related(
        "blood_request",
        "blood_request__patient",
        "blood_request__patient__user",
        "blood_request__requesting_hospital",
        "initiated_by",
    )
    if selected_status:
        broadcasts_qs = broadcasts_qs.filter(status=selected_status)
    if search_query:
        broadcasts_qs = broadcasts_qs.filter(
            Q(blood_request__request_number__icontains=search_query)
            | Q(blood_request__blood_group__icontains=search_query)
            | Q(notes__icontains=search_query)
        )
    broadcasts_qs = broadcasts_qs.order_by("-created_at", "-id")
    page_obj = Paginator(broadcasts_qs, 10).get_page(request.GET.get("page"))

    open_unbroadcasted_requests = (
        BloodRequest.objects.filter(
            status__in=OPEN_REQUEST_STATUSES,
            emergency_broadcast__isnull=True,
        )
        .select_related("patient__user", "requesting_hospital")
        .order_by("-priority", "required_by")[:12]
    )

    counts = EmergencyBroadcast.objects.aggregate(
        total=Count("id"),
        active=Count(
            "id",
            filter=Q(status=EmergencyBroadcast.BroadcastStatus.ACTIVE),
        ),
        claimed=Count(
            "id",
            filter=Q(status=EmergencyBroadcast.BroadcastStatus.CLAIMED),
        ),
        escalated=Count("id", filter=Q(escalated_count__gt=0)),
    )

    return render(
        request,
        "admin_dashboard/emergencies.html",
        {
            "broadcasts": page_obj.object_list,
            "page_obj": page_obj,
            "selected_status": selected_status,
            "search_query": search_query,
            "status_choices": EmergencyBroadcast.BroadcastStatus.choices,
            "open_unbroadcasted_requests": open_unbroadcasted_requests,
            "total_broadcasts": counts["total"] or 0,
            "active_broadcasts": counts["active"] or 0,
            "claimed_broadcasts": counts["claimed"] or 0,
            "escalated_broadcasts": counts["escalated"] or 0,
        },
    )


@staff_admin_required("You are not authorized to launch emergency broadcasts.")
@require_POST
def emergency_launch(request, request_id):
    blood_request = get_object_or_404(BloodRequest, pk=request_id)
    notes = request.POST.get("notes", "").strip()
    alert_donors = request.POST.get("alert_donors", "1") in {
        "1",
        "true",
        "on",
        "yes",
    }

    try:
        broadcast = launch_emergency_broadcast(
            blood_request=blood_request,
            actor=request.user,
            notes=notes,
            alert_eligible_donors=alert_donors,
            allow_existing=False,
        )
        messages.success(
            request,
            f"Emergency broadcast launched for {blood_request.request_number}.",
        )
        return redirect("emergency_detail", broadcast_id=broadcast.id)
    except EmergencyBroadcastError as exc:
        messages.error(request, str(exc))
        existing = EmergencyBroadcast.objects.filter(
            blood_request=blood_request
        ).first()
        if existing:
            return redirect("emergency_detail", broadcast_id=existing.id)
        return redirect("emergency_management")


@staff_admin_required("You are not authorized to view emergency broadcast details.")
def emergency_detail(request, broadcast_id):
    broadcast = get_object_or_404(
        EmergencyBroadcast.objects.select_related(
            "blood_request",
            "blood_request__patient",
            "blood_request__patient__user",
            "blood_request__requesting_hospital",
            "initiated_by",
        ),
        pk=broadcast_id,
    )
    hospital_targets = broadcast.hospital_targets.select_related(
        "hospital", "responded_by"
    ).order_by("distance_km", "-matching_available_units", "id")
    donor_alerts = (
        DonorAlert.objects.filter(blood_request=broadcast.blood_request)
        .select_related("donor", "donor__user", "hospital")
        .order_by("-created_at", "-id")
    )
    activity_logs = broadcast.activity_logs.select_related("actor").order_by(
        "-created_at", "-id"
    )
    can_escalate = (
        broadcast.escalation_level
        != EmergencyBroadcast.EscalationLevel.LEVEL_3_CRITICAL
        and broadcast.status
        not in {
            EmergencyBroadcast.BroadcastStatus.RESOLVED,
            EmergencyBroadcast.BroadcastStatus.CLOSED,
        }
        and broadcast.blood_request.status in OPEN_REQUEST_STATUSES
    )

    return render(
        request,
        "admin_dashboard/emergency_detail.html",
        {
            "broadcast": broadcast,
            "blood_request": broadcast.blood_request,
            "hospital_targets": hospital_targets,
            "donor_alerts": donor_alerts,
            "activity_logs": activity_logs,
            "can_escalate": can_escalate,
        },
    )


@staff_admin_required("You are not authorized to escalate emergency broadcasts.")
@require_POST
def emergency_escalate(request, broadcast_id):
    notes = request.POST.get("notes", "").strip()
    try:
        broadcast = escalate_emergency_broadcast(
            broadcast_id=broadcast_id,
            actor=request.user,
            notes=notes,
        )
        messages.success(
            request,
            f"Broadcast escalated to {broadcast.get_escalation_level_display()}.",
        )
    except EmergencyBroadcastError as exc:
        messages.error(request, str(exc))

    return redirect("emergency_detail", broadcast_id=broadcast_id)


@staff_admin_required("You are not authorized to access AI demand insights.")
def ai_insights(request):
    insights = generate_blood_demand_insights()
    return render(
        request,
        "admin_dashboard/ai_insights.html",
        {"insights": insights},
    )


@staff_admin_required("You are not authorized to dispatch AI shortage alerts.")
@require_POST
def ai_insights_notify(request):
    insights = generate_blood_demand_insights()
    sent_count = dispatch_shortage_alerts_to_admins(insights=insights)
    if sent_count:
        messages.success(
            request,
            f"Dispatched predicted shortage alerts to {sent_count} administrator account(s).",
        )
    else:
        messages.info(
            request,
            "No new shortage alerts sent (either stock is adequate or alerts were already issued within 24 hours).",
        )
    return redirect("ai_insights")


@staff_admin_required("You are not authorized to access critical stock alerts.")
def admin_critical_stock_alerts(request):
    if request.method == "POST":
        result = evaluate_and_dispatch_critical_stock_alerts(
            send_admin_summary=True
        )
        messages.success(
            request,
            f"Critical stock evaluation completed ({result['notifications_sent']} new alert(s) dispatched).",
        )
        return redirect("admin_critical_stock_alerts")

    result = evaluate_and_dispatch_critical_stock_alerts(
        send_admin_summary=False
    )
    thresholds_list = sorted(get_critical_stock_thresholds().items())
    return render(
        request,
        "admin_dashboard/critical_alerts.html",
        {
            "thresholds": thresholds_list,
            "hospital_alerts": result["hospital_alerts"],
        },
    )


@login_required
def hospital_certificate_download(request, hospital_id):
    """Serve a hospital registration certificate strictly to staff admins or the owning hospital."""
    hospital = get_object_or_404(
        HospitalProfile.objects.select_related("user"),
        id=hospital_id,
    )
    is_staff_admin = (
        request.user.role == User.Role.ADMIN and request.user.is_staff
    )
    owning_hospital = getattr(request.user, "hospital_profile", None)
    is_owner = (
        request.user.role == User.Role.HOSPITAL
        and owning_hospital is not None
        and owning_hospital.id == hospital.id
    )
    if not (is_staff_admin or is_owner):
        return HttpResponseForbidden(
            "You are not authorized to access this hospital certificate."
        )

    if not hospital.registration_certificate:
        raise Http404("No registration certificate uploaded for this hospital.")

    media_root = Path(settings.MEDIA_ROOT).resolve()
    try:
        file_path = Path(hospital.registration_certificate.path).resolve()
        file_path.relative_to(media_root)
    except (ValueError, NotImplementedError, AttributeError) as exc:
        raise Http404("Certificate path is invalid.") from exc

    if not file_path.is_file():
        raise Http404("Certificate file not found on disk.")

    record_audit_event(
        request=request,
        actor=request.user,
        action=AuditLog.ActionType.CERTIFICATE_ACCESSED,
        target_model="HospitalProfile",
        target_id=str(hospital.id),
        details=f"Accessed registration certificate for {hospital.hospital_name}.",
    )

    as_attachment = request.GET.get("download") == "1"
    return FileResponse(
        open(file_path, "rb"),
        as_attachment=as_attachment,
        filename=os.path.basename(file_path),
    )


@staff_admin_required("You are not authorized to view audit logs.")
def audit_logs(request):
    """Read-only searchable security & operational audit log viewer."""
    search_query = request.GET.get("q", "").strip()
    selected_action = request.GET.get("action", "").strip()

    logs_qs = AuditLog.objects.select_related("actor").all()
    if search_query:
        logs_qs = logs_qs.filter(
            Q(actor__username__icontains=search_query)
            | Q(target_model__icontains=search_query)
            | Q(target_id__icontains=search_query)
            | Q(details__icontains=search_query)
            | Q(ip_address__icontains=search_query)
        )
    if selected_action:
        logs_qs = logs_qs.filter(action=selected_action)

    paginator = Paginator(logs_qs, 25)
    page_obj = paginator.get_page(request.GET.get("page"))

    return render(
        request,
        "admin_dashboard/audit_logs.html",
        {
            "page_obj": page_obj,
            "logs": page_obj.object_list,
            "search_query": search_query,
            "selected_action": selected_action,
            "action_choices": AuditLog.ActionType.choices,
            "total_logs": AuditLog.objects.count(),
        },
    )


@staff_admin_required("You are not authorized to audit donor recognition credits.")
def admin_wallet_audit(request):
    search_query = request.GET.get("q", "").strip()
    selected_type = request.GET.get("type", "").strip()

    tx_qs = CreditTransaction.objects.select_related(
        "donor", "donor__user", "donation_record", "created_by"
    ).all()
    if search_query:
        tx_qs = tx_qs.filter(
            Q(donor__user__username__icontains=search_query)
            | Q(description__icontains=search_query)
        )
    if selected_type in CreditTransaction.TransactionType.values:
        tx_qs = tx_qs.filter(transaction_type=selected_type)

    reversed_ids = set(
        CreditTransaction.objects.filter(
            related_transaction__isnull=False,
            transaction_type__in=[
                CreditTransaction.TransactionType.REVERSED,
                CreditTransaction.TransactionType.EXPIRED,
            ],
        ).values_list("related_transaction_id", flat=True)
    )

    paginator = Paginator(tx_qs, 25)
    page_obj = paginator.get_page(request.GET.get("page"))

    family_links = (
        FamilyLink.objects.select_related(
            "donor", "donor__user", "patient", "patient__user", "verifying_hospital"
        )
        .order_by("-created_at", "-id")[:20]
    )

    return render(
        request,
        "admin_dashboard/wallet_audit.html",
        {
            "page_obj": page_obj,
            "transactions": page_obj.object_list,
            "reversed_ids": reversed_ids,
            "family_links": family_links,
            "search_query": search_query,
            "selected_type": selected_type,
            "type_choices": CreditTransaction.TransactionType.choices,
            "vnrbd_notice": VNRBD_WALLET_NOTICE,
        },
    )


@staff_admin_required("You are not authorized to reverse recognition credits.")
@require_POST
def admin_wallet_reverse(request, tx_id):
    reason = request.POST.get("reason", "").strip()
    try:
        reversal = reverse_credit_transaction(
            transaction_id=tx_id,
            actor=request.user,
            reason=reason,
        )
    except WalletError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(
            request,
            f"Reversed transaction #{tx_id} with audit entry #{reversal.id}.",
        )
    return redirect("admin_wallet_audit")


def pwa_manifest(request):
    """Web App Manifest for installable LifeLink PWA experience."""
    manifest = {
        "name": "LifeLink Blood Bank & Coordination Platform",
        "short_name": "LifeLink",
        "start_url": "/",
        "display": "standalone",
        "background_color": "#f6f8fb",
        "theme_color": "#d62839",
        "orientation": "portrait-primary",
        "description": "Connected blood bank inventory, emergency requests, and donor coordination.",
        "icons": [
            {
                "src": "/static/icons/lifelink-icon.svg",
                "sizes": "any",
                "type": "image/svg+xml",
                "purpose": "any maskable",
            },
            {
                "src": "/static/icons/lifelink-192.png",
                "sizes": "192x192",
                "type": "image/png",
                "purpose": "any maskable",
            },
            {
                "src": "/static/icons/lifelink-512.png",
                "sizes": "512x512",
                "type": "image/png",
                "purpose": "any maskable",
            },
        ],
    }
    return JsonResponse(
        manifest,
        content_type="application/manifest+json",
    )


def pwa_service_worker(request):
    """Serve root-scoped service worker caching only static assets and offline fallback."""
    sw_source = """const CACHE_NAME = 'lifelink-static-v24';
const OFFLINE_URL = '/offline/';
const PRECACHE_URLS = [
  OFFLINE_URL,
  '/static/css/style.css',
  '/static/css/lifelink-tokens.css',
  '/static/css/lifelink-redesign.css?v=24',
  '/static/js/lifelink-theme.js?v=24',
  '/static/icons/lifelink-icon.svg',
  '/static/icons/lifelink-192.png',
  '/static/icons/lifelink-512.png'
];

self.addEventListener('install', (event) => {
  event.waitUntil(
    caches.open(CACHE_NAME).then((cache) => cache.addAll(PRECACHE_URLS))
  );
  self.skipWaiting();
});

self.addEventListener('activate', (event) => {
  event.waitUntil(
    caches.keys().then((keys) =>
      Promise.all(keys.filter((k) => k !== CACHE_NAME).map((k) => caches.delete(k)))
    )
  );
  self.clients.claim();
});

self.addEventListener('fetch', (event) => {
  if (event.request.method !== 'GET') return;
  const url = new URL(event.request.url);
  if (url.origin !== self.location.origin) return;

  // Never cache authenticated portals, admin views, or AI/API responses.
  // Use network-first for static assets so UI updates apply immediately when online.
  if (url.pathname.startsWith('/static/')) {
    event.respondWith(
      fetch(event.request)
        .then((response) => {
          if (response && response.ok) {
            const copy = response.clone();
            caches.open(CACHE_NAME).then((cache) => cache.put(event.request, copy));
          }
          return response;
        })
        .catch(() => caches.match(event.request))
    );
    return;
  }

  if (event.request.mode === 'navigate') {
    event.respondWith(
      fetch(event.request).catch(() => caches.match(OFFLINE_URL))
    );
  }
});
"""
    response = HttpResponse(sw_source, content_type="application/javascript")
    response["Service-Worker-Allowed"] = "/"
    return response


def pwa_offline(request):
    """Offline fallback page shown when navigation fails without network."""
    return render(request, "offline.html")
