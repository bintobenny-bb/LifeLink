import csv
from functools import wraps

from accounts.models import User
from hospitals.models import HospitalProfile
from donors.models import DonorProfile
from patients.models import PatientProfile
from requests_app.models import BloodRequest
from inventory.models import BloodInventory
from django.utils import timezone
from django.views.decorators.http import require_POST
from django.shortcuts import render, redirect, get_object_or_404
from django.contrib.auth.decorators import login_required
from django.contrib import messages
from django.http import HttpResponse, QueryDict
from django.core.paginator import Paginator
from django.db.models import Count, Exists, OuterRef, Q, Sum
from django.db.models.functions import Lower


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

    available_units = BloodInventory.objects.filter(
        hospital__verification_status=HospitalProfile.VerificationStatus.VERIFIED,
        inventory_status=BloodInventory.InventoryStatus.AVAILABLE,
        testing_status=BloodInventory.TestingStatus.CLEARED,
        expiry_date__gt=timezone.localdate(),
        units_available__gt=0
    ).aggregate(
        total=Sum("units_available")
    )["total"] or 0

    context = {
        "total_users": total_users,
        "total_hospitals": total_hospitals,
        "total_donors": total_donors,
        "available_units": available_units,
    }

    return render(
        request,
        "admin_dashboard/index.html",
        context
    )


@staff_admin_required('You are not authorized to access hospital management.')
def hospital_management(request):
    search_query = request.GET.get("q", "").strip()

    hospitals = HospitalProfile.objects.all().order_by("-created_at")

    if search_query:
        hospitals = hospitals.filter(
            Q(hospital_name__icontains=search_query)
            | Q(registration_number__icontains=search_query)
        )

    context = {
        "hospitals": hospitals,
        "search_query": search_query,
        "total_hospitals": HospitalProfile.objects.count(),
        "pending_hospitals": HospitalProfile.objects.filter(
            verification_status="PENDING"
        ).count(),
        "verified_hospitals": HospitalProfile.objects.filter(
            verification_status="VERIFIED"
        ).count(),
        "rejected_hospitals": HospitalProfile.objects.filter(
            verification_status="REJECTED"
        ).count(),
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
    hospital.save()

    if status == HospitalProfile.VerificationStatus.VERIFIED:
        messages.success(
            request,
            f"{hospital.hospital_name} has been successfully verified."
        )
    else:
        messages.warning(
            request,
            f"{hospital.hospital_name} has been rejected."
        )

    return redirect("hospital_management")


@staff_admin_required('You are not authorized to access user management.')
def user_management(request):
    search_query = request.GET.get("q", "").strip()
    selected_role = request.GET.get("role", "").strip()

    users = User.objects.all()

    if search_query:
        users = users.filter(
            Q(username__icontains=search_query)
            | Q(email__icontains=search_query)
            | Q(phone_number__icontains=search_query)
        )

    if selected_role in ["ADMIN", "INDIVIDUAL", "HOSPITAL"]:
        users = users.filter(role=selected_role)

    users = users.order_by(Lower("username"), "id")

    context = {
        "users": users,
        "search_query": search_query,
        "selected_role": selected_role,
        "selected_individual": selected_role == "INDIVIDUAL",
        "selected_hospital": selected_role == "HOSPITAL",
        "selected_admin": selected_role == "ADMIN",
        "total_users": User.objects.count(),
        "individual_users": User.objects.filter(role="INDIVIDUAL").count(),
        "hospital_users": User.objects.filter(role="HOSPITAL").count(),
        "admin_users": User.objects.filter(role="ADMIN").count(),
    }

    return render(
        request,
        "admin_dashboard/users.html",
        context
    )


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
    page_size = request.GET.get("per_page", "10")
    if page_size not in {"10", "15"}:
        page_size = "10"
    page_size = int(page_size)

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
            "page_size_choices": (10, 15),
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

    patients = patients.order_by(Lower("user__username"), "id")
    page_size = request.GET.get("per_page", "10")
    if page_size not in {"10", "15"}:
        page_size = "10"
    page_size = int(page_size)

    filtered_patient_count = patients.count()
    page_obj = Paginator(patients, page_size).get_page(request.GET.get("page"))

    patient_requests = BloodRequest.objects.filter(patient__isnull=False)
    patients_with_requests = PatientProfile.objects.filter(
        blood_requests__isnull=False
    ).distinct().count()
    open_request_statuses = (
        BloodRequest.RequestStatus.PENDING,
        BloodRequest.RequestStatus.UNDER_REVIEW,
        BloodRequest.RequestStatus.APPROVED,
        BloodRequest.RequestStatus.PARTIALLY_FULFILLED,
    )

    filters = {
        "search_query": search_query,
        "selected_gender": selected_gender,
        "selected_blood_group": selected_blood_group,
        "selected_request_status": selected_request_status,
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
            "page_size_choices": (10, 15),
            "filtered_patient_count": filtered_patient_count,
            "range_start": page_obj.start_index(),
            "range_end": page_obj.end_index(),
            "pagination_query": _patient_filter_query(filters, page_size),
            "total_patients": PatientProfile.objects.count(),
            "patients_with_requests": patients_with_requests,
            "total_patient_requests": patient_requests.count(),
            "open_patient_requests": patient_requests.filter(
                status__in=open_request_statuses
            ).count(),
            "emergency_patient_requests": patient_requests.filter(
                priority=BloodRequest.Priority.EMERGENCY
            ).count(),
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
