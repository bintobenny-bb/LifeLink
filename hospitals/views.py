import csv
from datetime import timedelta
from functools import wraps

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Count, F, Q, Sum
from django.http import HttpResponse, HttpResponseForbidden, QueryDict
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from accounts.audit import record_audit_event
from accounts.models import AuditLog, User
from donors.forms import DonationCampForm
from donors.models import (
    CampRegistration,
    DonationAppointment,
    DonationCamp,
    DonationRecord,
    DonorAlert,
    DonorProfile,
    FamilyLink,
)
from donors.recognition import build_qr_svg
from donors.wallet import WalletError, verify_family_link_by_hospital
from donors.services import (
    DonorAlertError,
    find_nearby_donors,
    send_donor_emergency_alert,
)
from inventory.compatibility import CLINICAL_COMPATIBILITY_NOTICE
from inventory.forms import validate_available_inventory_rules
from inventory.clinical_quality import (
    ClinicalQualityError,
    build_nbtc_monthly_summary,
    record_tti_screening,
    record_wastage_disposal,
    run_hospital_stock_reconciliation,
    witness_wastage_disposal,
)
from inventory.models import (
    FREE_UNITS_EXPRESSION,
    BloodInventory,
    BloodStockTransfer,
    BloodUnit,
    InventoryAllocation,
    StockAdjustmentLog,
    TTIScreeningPanel,
    WastageRecord,
    total_free_units,
)
from inventory.unit_tracker import (
    UnitTrackingError,
    create_units_from_verified_donation,
    discard_blood_unit,
    record_unit_testing,
    separate_blood_unit,
    store_cleared_unit,
)
from inventory.transfers import (
    StockTransferError,
    evaluate_and_dispatch_critical_stock_alerts,
    process_stock_transfer,
    request_stock_transfer,
)
from inventory.services import (
    AllocationError,
    get_compatible_batches_for_request,
    get_request_allocation_summary,
    issue_allocated_stock,
    release_all_open_allocations_for_request,
    release_allocation,
    release_expired_reservations,
    reserve_inventory_for_request,
)
from notifications.models import Notification
from notifications.services import create_notification
from requests_app.emergency_services import (
    EmergencyBroadcastError,
    respond_to_emergency_target,
)
from requests_app.models import (
    BloodRequest,
    EmergencyHospitalTarget,
    OPEN_REQUEST_STATUSES,
)
from .donation_services import (
    DonationIntakeError,
    record_hospital_donation,
    verify_hospital_donation,
)
from .forms import (
    HospitalBloodInventoryForm,
    HospitalDonationIntakeForm,
    HospitalDonationVerifyForm,
    HospitalProfileForm,
    HospitalRegistrationForm,
    HospitalStaffCreateForm,
    HospitalStaffUpdateForm,
)
from .models import HospitalProfile, HospitalStaffMembership
from .permissions import hospital_permission_required

verified_hospital_required = hospital_permission_required("view_dashboard")

LOW_STOCK_THRESHOLD = 5

_HOSPITAL_ALLOWED_TRANSITIONS = {
    BloodRequest.RequestStatus.PENDING: {
        BloodRequest.RequestStatus.PENDING,
        BloodRequest.RequestStatus.UNDER_REVIEW,
        BloodRequest.RequestStatus.APPROVED,
        BloodRequest.RequestStatus.REJECTED,
    },
    BloodRequest.RequestStatus.UNDER_REVIEW: {
        BloodRequest.RequestStatus.UNDER_REVIEW,
        BloodRequest.RequestStatus.APPROVED,
        BloodRequest.RequestStatus.REJECTED,
    },
    BloodRequest.RequestStatus.APPROVED: {
        BloodRequest.RequestStatus.APPROVED,
        BloodRequest.RequestStatus.PARTIALLY_FULFILLED,
        BloodRequest.RequestStatus.FULFILLED,
        BloodRequest.RequestStatus.REJECTED,
    },
    BloodRequest.RequestStatus.PARTIALLY_FULFILLED: {
        BloodRequest.RequestStatus.PARTIALLY_FULFILLED,
        BloodRequest.RequestStatus.FULFILLED,
        BloodRequest.RequestStatus.REJECTED,
    },
}


# Role resolution lives cleanly in hospitals/permissions.py (`hospital_permission_required`).


def hospital_register(request):
    # Prevent logged-in users from creating another account
    if request.user.is_authenticated:
        return redirect("home")

    if request.method == "POST":
        account_form = HospitalRegistrationForm(request.POST)
        profile_form = HospitalProfileForm(
            request.POST,
            request.FILES,
        )

        if account_form.is_valid() and profile_form.is_valid():
            with transaction.atomic():
                user = account_form.save()

                hospital = profile_form.save(commit=False)
                hospital.user = user
                hospital.save()

            messages.success(
                request,
                "Hospital registration submitted successfully. "
                "Your account is awaiting admin verification.",
            )
            return redirect("login")
    else:
        account_form = HospitalRegistrationForm()
        profile_form = HospitalProfileForm()

    return render(
        request,
        "hospitals/register.html",
        {
            "account_form": account_form,
            "profile_form": profile_form,
        },
    )


@verified_hospital_required
def hospital_dashboard(request):
    hospital = request.hospital_profile
    today = timezone.localdate()
    soon_cutoff = today + timedelta(days=7)

    hospital_inventory = BloodInventory.objects.filter(hospital=hospital)
    available_inventory = BloodInventory.objects.available().filter(
        hospital=hospital
    )

    total_batches = hospital_inventory.count()
    total_units = (
        hospital_inventory.aggregate(total=Sum("units_available"))["total"]
        or 0
    )
    available_units = total_free_units(available_inventory)

    bg_labels = dict(BloodInventory.BloodGroup.choices)
    comp_labels = dict(BloodInventory.Component.choices)
    low_stock_alerts = [
        {
            "blood_group": bg_labels.get(row["blood_group"], row["blood_group"]),
            "component": comp_labels.get(row["component"], row["component"]),
            "units": row["units"] or 0,
        }
        for row in available_inventory.values("blood_group", "component")
        .annotate(units=Sum(FREE_UNITS_EXPRESSION))
        .filter(units__lte=LOW_STOCK_THRESHOLD)
        .order_by("units", "blood_group")
    ]

    expiring_batches = (
        hospital_inventory.exclude(
            inventory_status=BloodInventory.InventoryStatus.DISCARDED
        )
        .filter(expiry_date__lte=soon_cutoff)
        .order_by("expiry_date", "id")[:5]
    )
    expiring_count = (
        hospital_inventory.exclude(
            inventory_status=BloodInventory.InventoryStatus.DISCARDED
        )
        .filter(expiry_date__lte=soon_cutoff)
        .count()
    )

    assigned_requests = BloodRequest.objects.filter(
        requesting_hospital=hospital
    ).select_related("patient", "patient__user", "requested_by")

    request_counts = assigned_requests.aggregate(
        incoming=Count(
            "id",
            filter=Q(
                status__in=[
                    BloodRequest.RequestStatus.PENDING,
                    BloodRequest.RequestStatus.UNDER_REVIEW,
                ]
            ),
        ),
        approved=Count(
            "id",
            filter=Q(
                status__in=[
                    BloodRequest.RequestStatus.APPROVED,
                    BloodRequest.RequestStatus.PARTIALLY_FULFILLED,
                ]
            ),
        ),
        fulfilled=Count(
            "id", filter=Q(status=BloodRequest.RequestStatus.FULFILLED)
        ),
    )

    recent_inventory = hospital_inventory.order_by("-updated_at", "-id")[:5]
    recent_requests = assigned_requests.order_by("-created_at", "-id")[:5]
    recent_notifications = Notification.objects.filter(
        recipient=request.user
    ).order_by("-created_at", "-id")[:5]
    unread_notifications_count = Notification.objects.filter(
        recipient=request.user, is_read=False
    ).count()
    pending_emergency_targets = (
        EmergencyHospitalTarget.objects.filter(
            hospital=hospital,
            response_status=EmergencyHospitalTarget.ResponseStatus.PENDING,
            broadcast__blood_request__status__in=OPEN_REQUEST_STATUSES,
        )
        .select_related("broadcast", "broadcast__blood_request")
        .order_by("-created_at", "-id")[:5]
    )
    pending_emergency_targets_count = EmergencyHospitalTarget.objects.filter(
        hospital=hospital,
        response_status=EmergencyHospitalTarget.ResponseStatus.PENDING,
        broadcast__blood_request__status__in=OPEN_REQUEST_STATUSES,
    ).count()

    pending_donations_count = DonationRecord.objects.filter(
        hospital=hospital,
        verification_status=DonationRecord.VerificationStatus.PENDING,
    ).count()
    recent_donations = (
        DonationRecord.objects.filter(hospital=hospital)
        .select_related("donor", "donor__user", "recorded_by", "verified_by")
        .order_by("-created_at", "-id")[:5]
    )
    todays_appointments = (
        DonationAppointment.objects.filter(
            hospital=hospital,
            appointment_date=today,
            status=DonationAppointment.AppointmentStatus.BOOKED,
        )
        .select_related("donor", "donor__user")
        .order_by("time_slot", "id")[:5]
    )
    staff_members_count = HospitalStaffMembership.objects.filter(
        hospital=hospital, is_active=True
    ).count()

    return render(
        request,
        "hospitals/dashboard.html",
        {
            "hospital": hospital,
            "today": today,
            "total_batches": total_batches,
            "total_units": total_units,
            "available_units": available_units,
            "low_stock_alerts": low_stock_alerts,
            "low_stock_count": len(low_stock_alerts),
            "low_stock_threshold": LOW_STOCK_THRESHOLD,
            "expiring_batches": expiring_batches,
            "expiring_count": expiring_count,
            "incoming_requests_count": request_counts["incoming"],
            "approved_requests_count": request_counts["approved"],
            "fulfilled_requests_count": request_counts["fulfilled"],
            "recent_inventory": recent_inventory,
            "recent_requests": recent_requests,
            "recent_notifications": recent_notifications,
            "unread_notifications_count": unread_notifications_count,
            "pending_emergency_targets": pending_emergency_targets,
            "pending_emergency_targets_count": pending_emergency_targets_count,
            "pending_donations_count": pending_donations_count,
            "recent_donations": recent_donations,
            "todays_appointments": todays_appointments,
            "staff_members_count": staff_members_count,
        },
    )


@hospital_permission_required("manage_inventory")
def hospital_inventory_list(request):
    hospital = request.hospital_profile
    today = timezone.localdate()
    soon_cutoff = today + timedelta(days=7)

    search_query = request.GET.get("q", "").strip()
    selected_blood_group = request.GET.get("blood_group", "").strip()
    selected_component = request.GET.get("component", "").strip()
    selected_testing_status = request.GET.get("testing_status", "").strip()
    selected_inventory_status = request.GET.get("inventory_status", "").strip()
    selected_scope = request.GET.get("scope", "").strip()
    selected_sort = request.GET.get("sort", "expiry_asc").strip()

    if selected_blood_group not in BloodInventory.BloodGroup.values:
        selected_blood_group = ""
    if selected_component not in BloodInventory.Component.values:
        selected_component = ""
    if selected_testing_status not in BloodInventory.TestingStatus.values:
        selected_testing_status = ""
    if selected_inventory_status not in BloodInventory.InventoryStatus.values:
        selected_inventory_status = ""
    if selected_scope not in {"available", "expiring", "expired"}:
        selected_scope = ""
    if selected_sort not in {
        "expiry_asc",
        "expiry_desc",
        "newest",
        "units_desc",
        "units_asc",
    }:
        selected_sort = "expiry_asc"

    batches = BloodInventory.objects.filter(hospital=hospital)

    if selected_scope == "available":
        batches = BloodInventory.objects.available().filter(hospital=hospital)
    elif selected_scope == "expiring":
        batches = batches.exclude(
            inventory_status=BloodInventory.InventoryStatus.DISCARDED
        ).filter(expiry_date__gt=today, expiry_date__lte=soon_cutoff)
    elif selected_scope == "expired":
        batches = batches.filter(expiry_date__lte=today)

    if search_query:
        batches = batches.filter(
            Q(batch_number__icontains=search_query)
            | Q(storage_location__icontains=search_query)
        )
    if selected_blood_group:
        batches = batches.filter(blood_group=selected_blood_group)
    if selected_component:
        batches = batches.filter(component=selected_component)
    if selected_testing_status:
        batches = batches.filter(testing_status=selected_testing_status)
    if selected_inventory_status:
        batches = batches.filter(inventory_status=selected_inventory_status)

    sort_map = {
        "expiry_asc": ("expiry_date", "id"),
        "expiry_desc": ("-expiry_date", "-id"),
        "newest": ("-created_at", "-id"),
        "units_desc": ("-units_available", "expiry_date", "id"),
        "units_asc": ("units_available", "expiry_date", "id"),
    }
    batches = batches.order_by(*sort_map[selected_sort])

    page_obj = Paginator(batches, 10).get_page(request.GET.get("page"))

    params = QueryDict("", mutable=True)
    if search_query:
        params["q"] = search_query
    if selected_blood_group:
        params["blood_group"] = selected_blood_group
    if selected_component:
        params["component"] = selected_component
    if selected_testing_status:
        params["testing_status"] = selected_testing_status
    if selected_inventory_status:
        params["inventory_status"] = selected_inventory_status
    if selected_scope:
        params["scope"] = selected_scope
    params["sort"] = selected_sort

    all_hospital_batches = BloodInventory.objects.filter(hospital=hospital)
    total_units = (
        all_hospital_batches.aggregate(total=Sum("units_available"))["total"]
        or 0
    )
    available_units = total_free_units(
        BloodInventory.objects.available().filter(hospital=hospital)
    )
    quarantined_units = (
        all_hospital_batches.filter(
            inventory_status=BloodInventory.InventoryStatus.QUARANTINED
        ).aggregate(total=Sum("units_available"))["total"]
        or 0
    )
    expired_count = all_hospital_batches.filter(expiry_date__lte=today).count()

    return render(
        request,
        "hospitals/inventory_list.html",
        {
            "hospital": hospital,
            "today": today,
            "batches": page_obj.object_list,
            "page_obj": page_obj,
            "filtered_count": batches.count(),
            "pagination_query": params.urlencode(),
            "search_query": search_query,
            "selected_blood_group": selected_blood_group,
            "selected_component": selected_component,
            "selected_testing_status": selected_testing_status,
            "selected_inventory_status": selected_inventory_status,
            "selected_scope": selected_scope,
            "selected_sort": selected_sort,
            "blood_group_choices": BloodInventory.BloodGroup.choices,
            "component_choices": BloodInventory.Component.choices,
            "testing_status_choices": BloodInventory.TestingStatus.choices,
            "inventory_status_choices": BloodInventory.InventoryStatus.choices,
            "total_batches": all_hospital_batches.count(),
            "total_units": total_units,
            "available_units": available_units,
            "quarantined_units": quarantined_units,
            "expired_count": expired_count,
        },
    )


@hospital_permission_required("manage_inventory")
def hospital_inventory_add(request):
    hospital = request.hospital_profile

    if request.method == "POST":
        form = HospitalBloodInventoryForm(request.POST, hospital=hospital)
        if form.is_valid():
            item = form.save(commit=False)
            item.hospital = hospital
            item.save()
            messages.success(
                request,
                f"Inventory batch {item.batch_number} has been added.",
            )
            return redirect("hospital_inventory_detail", inventory_id=item.id)
    else:
        form = HospitalBloodInventoryForm(hospital=hospital)

    return render(
        request,
        "hospitals/inventory_form.html",
        {
            "hospital": hospital,
            "form": form,
            "is_edit": False,
        },
    )


@hospital_permission_required("manage_inventory")
def hospital_inventory_detail(request, inventory_id):
    hospital = request.hospital_profile
    release_expired_reservations(hospital=hospital, performed_by=request.user)
    item = get_object_or_404(BloodInventory, id=inventory_id, hospital=hospital)
    today = timezone.localdate()
    is_expired = item.expiry_date <= today
    is_discarded = (
        item.inventory_status == BloodInventory.InventoryStatus.DISCARDED
    )
    is_effectively_available = (
        BloodInventory.objects.available().filter(pk=item.pk).exists()
    )
    allocations = item.allocations.select_related(
        "blood_request", "allocated_by", "issued_by"
    ).order_by("-allocated_at", "-id")[:10]
    adjustment_logs = item.adjustment_logs.select_related(
        "blood_request", "performed_by"
    ).order_by("-created_at", "-id")[:15]

    return render(
        request,
        "hospitals/inventory_detail.html",
        {
            "hospital": hospital,
            "item": item,
            "today": today,
            "is_expired": is_expired,
            "is_discarded": is_discarded,
            "is_effectively_available": is_effectively_available,
            "testing_status_choices": BloodInventory.TestingStatus.choices,
            "allocations": allocations,
            "adjustment_logs": adjustment_logs,
        },
    )


@hospital_permission_required("manage_inventory")
def hospital_inventory_edit(request, inventory_id):
    hospital = request.hospital_profile
    item = get_object_or_404(BloodInventory, id=inventory_id, hospital=hospital)

    if item.inventory_status == BloodInventory.InventoryStatus.DISCARDED:
        messages.warning(
            request,
            "Discarded inventory records cannot be edited.",
        )
        return redirect("hospital_inventory_detail", inventory_id=item.id)

    if request.method == "POST":
        form = HospitalBloodInventoryForm(
            request.POST, instance=item, hospital=hospital
        )
        if form.is_valid():
            item = form.save()
            messages.success(
                request,
                f"Inventory batch {item.batch_number} has been updated.",
            )
            return redirect("hospital_inventory_detail", inventory_id=item.id)
    else:
        form = HospitalBloodInventoryForm(instance=item, hospital=hospital)

    return render(
        request,
        "hospitals/inventory_form.html",
        {
            "hospital": hospital,
            "form": form,
            "item": item,
            "is_edit": True,
        },
    )


@hospital_permission_required("update_testing")
@require_POST
def hospital_inventory_testing(request, inventory_id):
    hospital = request.hospital_profile
    item = get_object_or_404(BloodInventory, id=inventory_id, hospital=hospital)

    if item.inventory_status == BloodInventory.InventoryStatus.DISCARDED:
        messages.error(
            request, "Cannot update testing status on a discarded batch."
        )
        return redirect("hospital_inventory_detail", inventory_id=item.id)

    requested_status = request.POST.get("testing_status", "").strip()
    if requested_status not in BloodInventory.TestingStatus.values:
        messages.error(request, "Invalid testing status.")
        return redirect("hospital_inventory_detail", inventory_id=item.id)

    if item.testing_status == requested_status:
        messages.info(request, "Batch already has that testing status.")
        return redirect("hospital_inventory_detail", inventory_id=item.id)

    item.testing_status = requested_status
    update_fields = ["testing_status", "updated_at"]

    if (
        item.inventory_status == BloodInventory.InventoryStatus.AVAILABLE
        and requested_status != BloodInventory.TestingStatus.CLEARED
    ):
        item.inventory_status = BloodInventory.InventoryStatus.QUARANTINED
        update_fields.append("inventory_status")
        item.save(update_fields=update_fields)
        if requested_status == BloodInventory.TestingStatus.REACTIVE:
            create_notification(
                recipient=hospital.user,
                notification_type=Notification.NotificationType.INVENTORY_ALERT,
                title=f"Reactive Batch Quarantined: {item.batch_number}",
                message=(
                    f"Batch {item.batch_number} ({item.get_blood_group_display()} "
                    f"{item.get_component_display()}) was marked Reactive and "
                    "automatically moved to Quarantine."
                ),
            )
        messages.warning(
            request,
            f"Testing status set to {item.get_testing_status_display()}. "
            "Batch was automatically quarantined because it is no longer cleared.",
        )
    else:
        item.save(update_fields=update_fields)
        if requested_status == BloodInventory.TestingStatus.REACTIVE:
            create_notification(
                recipient=hospital.user,
                notification_type=Notification.NotificationType.INVENTORY_ALERT,
                title=f"Reactive Testing Alert: {item.batch_number}",
                message=(
                    f"Batch {item.batch_number} ({item.get_blood_group_display()} "
                    f"{item.get_component_display()}) recorded a Reactive screening result."
                ),
            )
        messages.success(
            request,
            f"Testing status updated to {item.get_testing_status_display()}.",
        )

    return redirect("hospital_inventory_detail", inventory_id=item.id)


@hospital_permission_required("manage_inventory")
@require_POST
def hospital_inventory_status(request, inventory_id):
    hospital = request.hospital_profile
    item = get_object_or_404(BloodInventory, id=inventory_id, hospital=hospital)
    requested_status = request.POST.get("inventory_status", "").strip()

    if requested_status not in BloodInventory.InventoryStatus.values:
        messages.error(request, "Invalid inventory status.")
        return redirect("hospital_inventory_detail", inventory_id=item.id)

    if (
        item.inventory_status == BloodInventory.InventoryStatus.DISCARDED
        and requested_status != BloodInventory.InventoryStatus.DISCARDED
    ):
        messages.error(
            request, "Discarded inventory cannot be restored to active stock."
        )
        return redirect("hospital_inventory_detail", inventory_id=item.id)

    if item.inventory_status == requested_status:
        messages.info(request, "Batch already has that inventory status.")
        return redirect("hospital_inventory_detail", inventory_id=item.id)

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
        return redirect("hospital_inventory_detail", inventory_id=item.id)

    item.inventory_status = requested_status
    item.save(update_fields=["inventory_status", "updated_at"])
    messages.success(
        request,
        f"Batch {item.batch_number} marked as {item.get_inventory_status_display()}.",
    )
    return redirect("hospital_inventory_detail", inventory_id=item.id)


@hospital_permission_required("manage_requests")
def hospital_request_list(request):
    hospital = request.hospital_profile
    search_query = request.GET.get("q", "").strip()
    selected_status = request.GET.get("status", "").strip()
    selected_priority = request.GET.get("priority", "").strip()
    selected_blood_group = request.GET.get("blood_group", "").strip()
    selected_sort = request.GET.get("sort", "newest").strip()

    if selected_status not in BloodRequest.RequestStatus.values:
        selected_status = ""
    if selected_priority not in BloodRequest.Priority.values:
        selected_priority = ""
    if selected_blood_group not in BloodRequest.BloodGroup.values:
        selected_blood_group = ""
    if selected_sort not in {"newest", "required_asc", "units_desc"}:
        selected_sort = "newest"

    requests_qs = BloodRequest.objects.filter(
        requesting_hospital=hospital
    ).select_related("patient", "patient__user", "requested_by")

    if search_query:
        requests_qs = requests_qs.filter(
            Q(request_number__icontains=search_query)
            | Q(patient__user__username__icontains=search_query)
            | Q(patient__user__first_name__icontains=search_query)
            | Q(patient__user__last_name__icontains=search_query)
            | Q(reason__icontains=search_query)
        )
    if selected_status:
        requests_qs = requests_qs.filter(status=selected_status)
    if selected_priority:
        requests_qs = requests_qs.filter(priority=selected_priority)
    if selected_blood_group:
        requests_qs = requests_qs.filter(blood_group=selected_blood_group)

    sort_map = {
        "newest": ("-created_at", "-id"),
        "required_asc": ("required_by", "id"),
        "units_desc": ("-units_required", "-created_at"),
    }
    requests_qs = requests_qs.order_by(*sort_map[selected_sort])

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

    all_assigned = BloodRequest.objects.filter(requesting_hospital=hospital)
    counts = all_assigned.aggregate(
        total=Count("id"),
        incoming=Count(
            "id",
            filter=Q(
                status__in=[
                    BloodRequest.RequestStatus.PENDING,
                    BloodRequest.RequestStatus.UNDER_REVIEW,
                ]
            ),
        ),
        approved=Count(
            "id",
            filter=Q(
                status__in=[
                    BloodRequest.RequestStatus.APPROVED,
                    BloodRequest.RequestStatus.PARTIALLY_FULFILLED,
                ]
            ),
        ),
        fulfilled=Count(
            "id", filter=Q(status=BloodRequest.RequestStatus.FULFILLED)
        ),
    )

    return render(
        request,
        "hospitals/request_list.html",
        {
            "hospital": hospital,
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
            "total_assigned": counts["total"],
            "incoming_count": counts["incoming"],
            "approved_count": counts["approved"],
            "fulfilled_count": counts["fulfilled"],
        },
    )


@hospital_permission_required("manage_requests")
def hospital_request_detail(request, request_id):
    hospital = request.hospital_profile
    release_expired_reservations(hospital=hospital, performed_by=request.user)
    blood_request = get_object_or_404(
        BloodRequest.objects.select_related(
            "patient",
            "patient__user",
            "requested_by",
        ),
        id=request_id,
        requesting_hospital=hospital,
    )

    compatible_batches = get_compatible_batches_for_request(hospital, blood_request)
    matching_available_units = (
        BloodInventory.objects.available()
        .filter(
            hospital=hospital,
            blood_group=blood_request.blood_group,
            component=blood_request.component,
        )
        .aggregate(total=Sum(FREE_UNITS_EXPRESSION))["total"]
        or 0
    )
    allocation_summary = get_request_allocation_summary(blood_request)
    allocations = blood_request.allocations.select_related(
        "inventory_batch", "allocated_by", "issued_by"
    ).order_by("-allocated_at", "-id")
    adjustment_logs = blood_request.stock_adjustments.select_related(
        "inventory_batch", "performed_by"
    ).order_by("-created_at", "-id")

    allowed_next = _HOSPITAL_ALLOWED_TRANSITIONS.get(blood_request.status, set())
    status_options = [
        (value, label)
        for value, label in BloodRequest.RequestStatus.choices
        if value in allowed_next
    ]
    can_allocate = (
        blood_request.status
        in {
            BloodRequest.RequestStatus.PENDING,
            BloodRequest.RequestStatus.UNDER_REVIEW,
            BloodRequest.RequestStatus.APPROVED,
            BloodRequest.RequestStatus.PARTIALLY_FULFILLED,
        }
        and allocation_summary["remaining_needed"] > 0
    )

    return render(
        request,
        "hospitals/request_detail.html",
        {
            "hospital": hospital,
            "blood_request": blood_request,
            "matching_available_units": matching_available_units,
            "compatible_batches": compatible_batches,
            "allocation_summary": allocation_summary,
            "allocations": allocations,
            "adjustment_logs": adjustment_logs,
            "can_allocate": can_allocate,
            "clinical_notice": CLINICAL_COMPATIBILITY_NOTICE,
            "status_options": status_options,
            "is_terminal": not bool(allowed_next),
        },
    )


@hospital_permission_required("manage_requests")
@require_POST
def hospital_request_review(request, request_id):
    hospital = request.hospital_profile
    blood_request = get_object_or_404(
        BloodRequest.objects.select_related("requested_by"),
        id=request_id,
        requesting_hospital=hospital,
    )

    allowed_next = _HOSPITAL_ALLOWED_TRANSITIONS.get(blood_request.status)
    if not allowed_next:
        messages.error(
            request,
            f"Requests in {blood_request.get_status_display()} status cannot be modified.",
        )
        return redirect("hospital_request_detail", request_id=blood_request.id)

    requested_status = request.POST.get("status", "").strip()
    if requested_status not in allowed_next:
        messages.error(
            request,
            "Invalid status transition for this blood request.",
        )
        return redirect("hospital_request_detail", request_id=blood_request.id)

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
        return redirect("hospital_request_detail", request_id=blood_request.id)

    update_fields.append("updated_at")
    blood_request.save(update_fields=update_fields)

    if status_changed and requested_status == BloodRequest.RequestStatus.REJECTED:
        release_all_open_allocations_for_request(
            blood_request=blood_request,
            performed_by=request.user,
            reason="Released automatically after request rejection.",
        )

    if status_changed:
        create_notification(
            recipient=blood_request.requested_by,
            notification_type=Notification.NotificationType.REQUEST_UPDATE,
            title=f"Hospital Update for {blood_request.request_number}",
            message=(
                f"{hospital.hospital_name} updated your request "
                f"({blood_request.get_blood_group_display()} "
                f"{blood_request.get_component_display()}) to "
                f"{blood_request.get_status_display()}."
            ),
            related_request=blood_request,
        )

    messages.success(
        request,
        f"Request {blood_request.request_number} updated to "
        f"{blood_request.get_status_display()}.",
    )
    return redirect("hospital_request_detail", request_id=blood_request.id)


@hospital_permission_required("manage_requests")
@require_POST
def hospital_request_allocate(request, request_id):
    hospital = request.hospital_profile
    get_object_or_404(
        BloodRequest, id=request_id, requesting_hospital=hospital
    )

    mode = request.POST.get("mode", "").strip().lower()
    clinical_notes = request.POST.get("clinical_notes", "").strip()
    try:
        reservation_hours = int(request.POST.get("reservation_hours", "48") or 48)
    except ValueError:
        messages.error(request, "Reservation duration must be a whole number of hours.")
        return redirect("hospital_request_detail", request_id=request_id)


    batch_quantities = {}
    for key, raw_value in request.POST.items():
        if not key.startswith("batch_"):
            continue
        raw_id = key[len("batch_"):]
        val_str = (raw_value or "").strip()
        if not val_str or val_str == "0":
            continue
        try:
            batch_id = int(raw_id)
            qty = int(val_str)
        except ValueError:
            messages.error(request, "Invalid batch allocation quantity entered.")
            return redirect("hospital_request_detail", request_id=request_id)


    auto_allocate = mode == "auto" and not batch_quantities

    try:
        created = reserve_inventory_for_request(
            hospital=hospital,
            request_id=request_id,
            user=request.user,
            batch_quantities=batch_quantities or None,
            auto_allocate=auto_allocate,
            reservation_hours=reservation_hours,
            clinical_notes=clinical_notes,
        )
        total_reserved = sum(a.units_allocated for a in created)
        messages.success(
            request,
            f"Reserved {total_reserved} compatible unit(s) across {len(created)} batch(es).",
        )
    except AllocationError as exc:
        messages.error(request, str(exc))

    return redirect("hospital_request_detail", request_id=request_id)



@hospital_permission_required("manage_requests")
@require_POST
def hospital_allocation_issue(request, request_id, allocation_id):
    hospital = request.hospital_profile
    get_object_or_404(
        BloodRequest, id=request_id, requesting_hospital=hospital
    )

    units_to_issue = request.POST.get("units_to_issue", "").strip()
    crossmatch_verified = request.POST.get(
        "crossmatch_verified", ""
    ).strip().lower() in {"1", "true", "on", "yes"}
    clinical_notes = request.POST.get("clinical_notes", "").strip()

    try:
        allocation = issue_allocated_stock(
            hospital=hospital,
            request_id=request_id,
            allocation_id=allocation_id,
            user=request.user,
            units_to_issue=units_to_issue,
            crossmatch_verified=crossmatch_verified,
            clinical_notes=clinical_notes,
        )
        messages.success(
            request,
            f"Issued {allocation.units_issued} unit(s) from batch "
            f"{allocation.inventory_batch.batch_number} and updated inventory stock.",
        )
    except AllocationError as exc:
        messages.error(request, str(exc))

    return redirect("hospital_request_detail", request_id=request_id)



@hospital_permission_required("manage_requests")
@require_POST
def hospital_allocation_release(request, request_id, allocation_id):
    hospital = request.hospital_profile
    get_object_or_404(
        BloodRequest, id=request_id, requesting_hospital=hospital
    )
    reason = request.POST.get("reason", "").strip()

    try:
        allocation = release_allocation(
            hospital=hospital,
            request_id=request_id,
            allocation_id=allocation_id,
            user=request.user,
            reason=reason,
        )
        messages.success(
            request,
            f"Released {allocation.units_allocated} reserved unit(s) back to batch "
            f"{allocation.inventory_batch.batch_number}.",
        )
    except AllocationError as exc:
        messages.error(request, str(exc))

    return redirect("hospital_request_detail", request_id=request_id)


@hospital_permission_required("find_donors")
def hospital_donor_finder(request):
    hospital = request.hospital_profile
    selected_blood_group = request.GET.get("blood_group", "").strip()
    location_query = request.GET.get("q", "").strip()
    include_compatible = request.GET.get("compatible", "").strip() in {
        "1",
        "true",
        "on",
        "yes",
    }
    include_ineligible = request.GET.get("include_ineligible", "").strip() in {
        "1",
        "true",
        "on",
        "yes",
    }
    raw_max_km = request.GET.get("max_km", "").strip()
    max_distance_km = None
    if raw_max_km:
        try:
            val = float(raw_max_km)
            if val > 0:
                max_distance_km = val
        except ValueError:
            max_distance_km = None

    linked_request = None
    raw_request_id = request.GET.get("request_id", "").strip()
    if raw_request_id.isdigit():
        linked_request = BloodRequest.objects.filter(
            id=int(raw_request_id),
            requesting_hospital=hospital,
        ).first()
        if linked_request and not selected_blood_group:
            selected_blood_group = linked_request.blood_group
            include_compatible = True

    if selected_blood_group not in DonorProfile.BloodGroup.values:
        selected_blood_group = ""

    donors_list, screening_disclaimer = find_nearby_donors(
        hospital=hospital,
        blood_group=selected_blood_group,
        include_compatible=include_compatible,
        location_query=location_query,
        max_distance_km=max_distance_km,
        eligible_only=not include_ineligible,
    )

    page_obj = Paginator(donors_list, 12).get_page(request.GET.get("page"))

    params = QueryDict("", mutable=True)
    if selected_blood_group:
        params["blood_group"] = selected_blood_group
    if location_query:
        params["q"] = location_query
    if include_compatible:
        params["compatible"] = "1"
    if include_ineligible:
        params["include_ineligible"] = "1"
    if max_distance_km is not None:
        params["max_km"] = raw_max_km
    if linked_request is not None:
        params["request_id"] = str(linked_request.id)

    open_requests = BloodRequest.objects.filter(
        requesting_hospital=hospital,
        status__in=OPEN_REQUEST_STATUSES,
    ).order_by("-created_at")

    return render(
        request,
        "hospitals/donor_finder.html",
        {
            "hospital": hospital,
            "donors_list": page_obj.object_list,
            "page_obj": page_obj,
            "total_matches": len(donors_list),
            "pagination_query": params.urlencode(),
            "selected_blood_group": selected_blood_group,
            "location_query": location_query,
            "include_compatible": include_compatible,
            "include_ineligible": include_ineligible,
            "max_km": raw_max_km if max_distance_km is not None else "",
            "linked_request": linked_request,
            "open_requests": open_requests,
            "blood_group_choices": DonorProfile.BloodGroup.choices,
            "screening_disclaimer": screening_disclaimer,
        },
    )


@hospital_permission_required("find_donors")
@require_POST
def hospital_send_donor_alert(request, donor_id):
    hospital = request.hospital_profile
    donor = get_object_or_404(
        DonorProfile.objects.select_related("user"), id=donor_id
    )

    linked_request = None
    raw_request_id = request.POST.get("blood_request_id", "").strip()
    if raw_request_id.isdigit():
        linked_request = get_object_or_404(
            BloodRequest,
            id=int(raw_request_id),
            requesting_hospital=hospital,
        )

    message_text = request.POST.get("message", "").strip()
    if not message_text:
        req_note = (
            f" for request {linked_request.request_number}"
            if linked_request
            else ""
        )
        message_text = (
            f"Emergency blood requirement{req_note} at {hospital.hospital_name} "
            f"({hospital.city}, {hospital.district}). Please confirm if you are available."
        )

    try:
        send_donor_emergency_alert(
            hospital=hospital,
            donor=donor,
            sent_by=request.user,
            message=message_text,
            blood_request=linked_request,
        )
        messages.success(
            request,
            "Emergency alert sent to the donor successfully.",
        )
    except DonorAlertError as exc:
        messages.error(request, str(exc))

    return redirect("hospital_donor_alerts")


@hospital_permission_required("find_donors")
def hospital_donor_alerts(request):
    hospital = request.hospital_profile
    selected_status = request.GET.get("status", "").strip()
    search_query = request.GET.get("q", "").strip()

    if selected_status not in DonorAlert.ResponseStatus.values:
        selected_status = ""

    alerts_qs = DonorAlert.objects.filter(hospital=hospital).select_related(
        "donor", "donor__user", "blood_request"
    )
    if selected_status:
        alerts_qs = alerts_qs.filter(response_status=selected_status)
    if search_query:
        alerts_qs = alerts_qs.filter(
            Q(donor__user__username__icontains=search_query)
            | Q(blood_request__request_number__icontains=search_query)
            | Q(message__icontains=search_query)
        )

    alerts_qs = alerts_qs.order_by("-created_at", "-id")
    page_obj = Paginator(alerts_qs, 12).get_page(request.GET.get("page"))

    params = QueryDict("", mutable=True)
    if selected_status:
        params["status"] = selected_status
    if search_query:
        params["q"] = search_query

    counts = DonorAlert.objects.filter(hospital=hospital).aggregate(
        total=Count("id"),
        pending=Count(
            "id",
            filter=Q(response_status=DonorAlert.ResponseStatus.PENDING),
        ),
        accepted=Count(
            "id",
            filter=Q(response_status=DonorAlert.ResponseStatus.ACCEPTED),
        ),
        declined=Count(
            "id",
            filter=Q(response_status=DonorAlert.ResponseStatus.DECLINED),
        ),
    )

    return render(
        request,
        "hospitals/donor_alerts.html",
        {
            "hospital": hospital,
            "alerts": page_obj.object_list,
            "page_obj": page_obj,
            "filtered_count": alerts_qs.count(),
            "pagination_query": params.urlencode(),
            "selected_status": selected_status,
            "search_query": search_query,
            "status_choices": DonorAlert.ResponseStatus.choices,
            "total_alerts": counts["total"] or 0,
            "pending_alerts": counts["pending"] or 0,
            "accepted_alerts": counts["accepted"] or 0,
            "declined_alerts": counts["declined"] or 0,
        },
    )


@hospital_permission_required("manage_emergencies")
def hospital_emergency_list(request):
    hospital = request.hospital_profile
    selected_status = request.GET.get("status", "").strip()
    if selected_status not in EmergencyHospitalTarget.ResponseStatus.values:
        selected_status = ""

    targets_qs = EmergencyHospitalTarget.objects.filter(
        hospital=hospital
    ).select_related(
        "broadcast",
        "broadcast__blood_request",
        "broadcast__blood_request__requesting_hospital",
    )
    if selected_status:
        targets_qs = targets_qs.filter(response_status=selected_status)
    targets_qs = targets_qs.order_by("-created_at", "-id")

    page_obj = Paginator(targets_qs, 12).get_page(request.GET.get("page"))

    counts = EmergencyHospitalTarget.objects.filter(hospital=hospital).aggregate(
        total=Count("id"),
        pending=Count(
            "id",
            filter=Q(
                response_status=EmergencyHospitalTarget.ResponseStatus.PENDING
            ),
        ),
        accepted=Count(
            "id",
            filter=Q(
                response_status=EmergencyHospitalTarget.ResponseStatus.ACCEPTED
            ),
        ),
    )

    return render(
        request,
        "hospitals/emergencies.html",
        {
            "hospital": hospital,
            "targets": page_obj.object_list,
            "page_obj": page_obj,
            "selected_status": selected_status,
            "status_choices": EmergencyHospitalTarget.ResponseStatus.choices,
            "total_targets": counts["total"] or 0,
            "pending_targets": counts["pending"] or 0,
            "accepted_targets": counts["accepted"] or 0,
        },
    )


@hospital_permission_required("manage_emergencies")
@require_POST
def hospital_emergency_respond(request, target_id):
    hospital = request.hospital_profile
    get_object_or_404(EmergencyHospitalTarget, pk=target_id, hospital=hospital)
    response_status = request.POST.get("response_status", "").strip()
    response_note = request.POST.get("response_note", "").strip()

    try:
        target = respond_to_emergency_target(
            target_id=target_id,
            hospital=hospital,
            user=request.user,
            response_status=response_status,
            response_note=response_note,
        )
        messages.success(
            request,
            f"Emergency response recorded as {target.get_response_status_display()} for "
            f"{target.broadcast.blood_request.request_number}.",
        )
        if (
            target.response_status
            == EmergencyHospitalTarget.ResponseStatus.ACCEPTED
            and target.broadcast.blood_request.requesting_hospital_id == hospital.id
        ):
            return redirect(
                "hospital_request_detail",
                request_id=target.broadcast.blood_request_id,
            )
    except EmergencyBroadcastError as exc:
        messages.error(request, str(exc))

    return redirect("hospital_emergency_list")


@hospital_permission_required("manage_camps")
def hospital_camp_list(request):
    hospital = request.hospital_profile
    if request.method == "POST":
        form = DonationCampForm(request.POST)
        if form.is_valid():
            camp = form.save(commit=False)
            camp.hospital = hospital
            camp.save()
            messages.success(
                request,
                f"Donation camp \"{camp.title}\" published successfully.",
            )
            return redirect("hospital_camp_detail", camp_id=camp.id)
    else:
        form = DonationCampForm(
            initial={
                "city": hospital.city,
                "district": hospital.district,
                "state": hospital.state,
                "latitude": hospital.latitude,
                "longitude": hospital.longitude,
            }
        )

    camps = (
        DonationCamp.objects.filter(hospital=hospital)
        .prefetch_related("registrations")
        .order_by("-camp_date", "-id")
    )
    return render(
        request,
        "hospitals/camps.html",
        {
            "hospital": hospital,
            "form": form,
            "camps": camps,
        },
    )


@hospital_permission_required("manage_camps")
def hospital_camp_detail(request, camp_id):
    hospital = request.hospital_profile
    camp = get_object_or_404(DonationCamp, pk=camp_id, hospital=hospital)
    registrations = camp.registrations.select_related(
        "donor", "donor__user"
    ).order_by("-registered_at", "-id")
    return render(
        request,
        "hospitals/camp_detail.html",
        {
            "hospital": hospital,
            "camp": camp,
            "registrations": registrations,
        },
    )


@hospital_permission_required("manage_camps")
@require_POST
def hospital_camp_attendance(request, camp_id, reg_id):
    hospital = request.hospital_profile
    camp = get_object_or_404(DonationCamp, pk=camp_id, hospital=hospital)
    reg = get_object_or_404(CampRegistration, pk=reg_id, camp=camp)
    new_status = request.POST.get("status", "").strip()
    if new_status not in {
        CampRegistration.RegistrationStatus.ATTENDED,
        CampRegistration.RegistrationStatus.CANCELLED,
    }:
        messages.error(request, "Invalid camp registration status.")
        return redirect("hospital_camp_detail", camp_id=camp.id)

    reg.status = new_status
    reg.save(update_fields=["status", "updated_at"])
    messages.success(
        request,
        f"Marked {reg.donor.user.username} as {reg.get_status_display()}.",
    )
    return redirect("hospital_camp_detail", camp_id=camp.id)


@hospital_permission_required("manage_appointments")
def hospital_appointments(request):
    hospital = request.hospital_profile
    selected_status = request.GET.get("status", "").strip()
    if selected_status not in DonationAppointment.AppointmentStatus.values:
        selected_status = ""

    appts_qs = DonationAppointment.objects.filter(
        hospital=hospital
    ).select_related("donor", "donor__user")
    if selected_status:
        appts_qs = appts_qs.filter(status=selected_status)
    appts_qs = appts_qs.order_by("appointment_date", "time_slot", "id")

    return render(
        request,
        "hospitals/appointments.html",
        {
            "hospital": hospital,
            "appointments": appts_qs,
            "selected_status": selected_status,
            "status_choices": DonationAppointment.AppointmentStatus.choices,
        },
    )


@hospital_permission_required("manage_appointments")
@require_POST
def hospital_appointment_status(request, appointment_id):
    hospital = request.hospital_profile
    appt = get_object_or_404(
        DonationAppointment, pk=appointment_id, hospital=hospital
    )
    new_status = request.POST.get("status", "").strip()
    if new_status not in {
        DonationAppointment.AppointmentStatus.COMPLETED,
        DonationAppointment.AppointmentStatus.CANCELLED,
    }:
        messages.error(request, "Invalid appointment update.")
        return redirect("hospital_appointments")

    appt.status = new_status
    appt.save(update_fields=["status", "updated_at"])
    messages.success(
        request,
        f"Appointment on {appt.appointment_date.strftime('%d %b %Y')} updated to "
        f"{appt.get_status_display()}.",
    )
    return redirect("hospital_appointments")


@hospital_permission_required("manage_transfers")
def hospital_stock_transfers(request):
    hospital = request.hospital_profile
    if request.method == "POST":
        source_batch_id = request.POST.get("source_batch_id", "").strip()
        units_requested = request.POST.get("units_requested", "").strip()
        notes = request.POST.get("notes", "").strip()
        try:
            transfer = request_stock_transfer(
                destination_hospital=hospital,
                source_batch_id=source_batch_id,
                units_requested=units_requested,
                requested_by=request.user,
                notes=notes,
            )
            messages.success(
                request,
                f"Stock transfer request #{transfer.id} submitted to "
                f"{transfer.source_hospital.hospital_name}.",
            )
            return redirect("hospital_stock_transfers")
        except StockTransferError as exc:
            messages.error(request, str(exc))

    incoming_transfers = (
        BloodStockTransfer.objects.filter(source_hospital=hospital)
        .select_related(
            "destination_hospital", "source_batch", "destination_batch"
        )
        .order_by("-created_at", "-id")
    )
    outgoing_transfers = (
        BloodStockTransfer.objects.filter(destination_hospital=hospital)
        .select_related("source_hospital", "source_batch", "destination_batch")
        .order_by("-created_at", "-id")
    )
    available_partner_batches = (
        BloodInventory.objects.available()
        .exclude(hospital=hospital)
        .select_related("hospital")
        .order_by("expiry_date", "id")[:40]
    )

    return render(
        request,
        "hospitals/transfers.html",
        {
            "hospital": hospital,
            "incoming_transfers": incoming_transfers,
            "outgoing_transfers": outgoing_transfers,
            "available_partner_batches": available_partner_batches,
        },
    )


@hospital_permission_required("manage_transfers")
@require_POST
def hospital_transfer_action(request, transfer_id):
    hospital = request.hospital_profile
    get_object_or_404(
        BloodStockTransfer, pk=transfer_id, source_hospital=hospital
    )
    action = request.POST.get("action", "").strip().upper()
    notes = request.POST.get("notes", "").strip()

    try:
        transfer = process_stock_transfer(
            transfer_id=transfer_id,
            source_hospital=hospital,
            actor=request.user,
            action=action,
            notes=notes,
        )
        messages.success(
            request,
            f"Stock transfer #{transfer.id} is now {transfer.get_status_display()}.",
        )
    except StockTransferError as exc:
        messages.error(request, str(exc))

    return redirect("hospital_stock_transfers")


@hospital_permission_required("manage_inventory")
@require_POST
def hospital_check_critical_stock(request):
    hospital = request.hospital_profile
    result = evaluate_and_dispatch_critical_stock_alerts(
        hospital=hospital, send_admin_summary=True
    )
    if result["hospital_alerts"]:
        messages.warning(
            request,
            f"Critical stock check flagged low blood group(s) at {hospital.hospital_name}. "
            f"Dispatched {result['notifications_sent']} new alert notification(s).",
        )
    else:
        messages.success(
            request,
            f"All blood groups at {hospital.hospital_name} are above critical thresholds.",
        )
    return redirect("hospital_inventory_list")


@hospital_permission_required("manage_staff")
def hospital_staff_list(request):
    hospital = request.hospital_profile
    staff_members = (
        HospitalStaffMembership.objects.filter(hospital=hospital)
        .select_related("user", "created_by")
        .order_by("-is_active", "staff_role", "user__username")
    )
    staff_user_ids = [m.user_id for m in staff_members] + [hospital.user_id]
    recent_staff_activity = (
        AuditLog.objects.filter(actor_id__in=staff_user_ids)
        .select_related("actor")
        .order_by("-created_at", "-id")[:15]
    )
    return render(
        request,
        "hospitals/staff_list.html",
        {
            "hospital": hospital,
            "staff_members": staff_members,
            "recent_staff_activity": recent_staff_activity,
            "active_count": sum(1 for m in staff_members if m.is_active),
        },
    )


@hospital_permission_required("manage_staff")
def hospital_staff_create(request):
    hospital = request.hospital_profile
    if request.method == "POST":
        form = HospitalStaffCreateForm(request.POST)
        if form.is_valid():
            with transaction.atomic():
                staff_user = form.save()
                membership = HospitalStaffMembership.objects.create(
                    user=staff_user,
                    hospital=hospital,
                    staff_role=form.cleaned_data["staff_role"],
                    designation=(form.cleaned_data.get("designation") or "").strip(),
                    is_active=True,
                    created_by=request.user,
                )
                record_audit_event(
                    request=request,
                    actor=request.user,
                    action=AuditLog.ActionType.STAFF_CREATED,
                    target_model="HospitalStaffMembership",
                    target_id=str(membership.id),
                    details=(
                        f"Added staff {staff_user.username} ({membership.get_staff_role_display()}) "
                        f"at {hospital.hospital_name}."
                    ),
                )
            messages.success(
                request,
                f"Staff account '{staff_user.username}' created with role {membership.get_staff_role_display()}.",
            )
            return redirect("hospital_staff_list")
    else:
        form = HospitalStaffCreateForm()

    return render(
        request,
        "hospitals/staff_form.html",
        {
            "hospital": hospital,
            "form": form,
            "is_edit": False,
        },
    )


@hospital_permission_required("manage_staff")
def hospital_staff_edit(request, membership_id):
    hospital = request.hospital_profile
    membership = get_object_or_404(
        HospitalStaffMembership.objects.select_related("user"),
        pk=membership_id,
        hospital=hospital,
    )
    if request.method == "POST":
        form = HospitalStaffUpdateForm(request.POST, membership=membership)
        if form.is_valid():
            with transaction.atomic():
                u = membership.user
                u.first_name = form.cleaned_data["first_name"].strip()
                u.last_name = (form.cleaned_data.get("last_name") or "").strip()
                u.email = form.cleaned_data["email"].strip()
                u.phone_number = (form.cleaned_data.get("phone_number") or "").strip()
                is_active = bool(form.cleaned_data.get("is_active"))
                u.is_active = is_active
                u.save(update_fields=["first_name", "last_name", "email", "phone_number", "is_active"])

                membership.staff_role = form.cleaned_data["staff_role"]
                membership.designation = (form.cleaned_data.get("designation") or "").strip()
                membership.is_active = is_active
                membership.save(update_fields=["staff_role", "designation", "is_active", "updated_at"])

                record_audit_event(
                    request=request,
                    actor=request.user,
                    action=AuditLog.ActionType.STAFF_UPDATED,
                    target_model="HospitalStaffMembership",
                    target_id=str(membership.id),
                    details=(
                        f"Updated staff {u.username}: role={membership.get_staff_role_display()}, active={is_active}."
                    ),
                )
            messages.success(request, f"Updated staff account '{u.username}'.")
            return redirect("hospital_staff_list")
    else:
        form = HospitalStaffUpdateForm(membership=membership)

    return render(
        request,
        "hospitals/staff_form.html",
        {
            "hospital": hospital,
            "form": form,
            "membership": membership,
            "is_edit": True,
        },
    )


@hospital_permission_required("manage_staff")
@require_POST
def hospital_staff_toggle(request, membership_id):
    hospital = request.hospital_profile
    membership = get_object_or_404(
        HospitalStaffMembership.objects.select_related("user"),
        pk=membership_id,
        hospital=hospital,
    )
    if membership.user_id == request.user.id:
        messages.error(request, "You cannot deactivate your own active session account.")
        return redirect("hospital_staff_list")

    with transaction.atomic():
        new_active = not membership.is_active
        membership.is_active = new_active
        membership.save(update_fields=["is_active", "updated_at"])
        membership.user.is_active = new_active
        membership.user.save(update_fields=["is_active"])
        record_audit_event(
            request=request,
            actor=request.user,
            action=AuditLog.ActionType.STAFF_UPDATED,
            target_model="HospitalStaffMembership",
            target_id=str(membership.id),
            details=f"{'Activated' if new_active else 'Deactivated'} staff {membership.user.username}.",
        )
    messages.success(
        request,
        f"Staff account '{membership.user.username}' is now {'active' if new_active else 'deactivated'}.",
    )
    return redirect("hospital_staff_list")


@hospital_permission_required("intake_donations")
def hospital_donation_list(request):
    hospital = request.hospital_profile
    selected_status = request.GET.get("status", "").strip()
    search_query = request.GET.get("q", "").strip()

    if selected_status not in DonationRecord.VerificationStatus.values:
        selected_status = ""

    records_qs = (
        DonationRecord.objects.filter(hospital=hospital)
        .select_related(
            "donor",
            "donor__user",
            "recorded_by",
            "verified_by",
            "appointment",
            "camp_registration__camp",
        )
        .order_by("-created_at", "-id")
    )
    if selected_status:
        records_qs = records_qs.filter(verification_status=selected_status)
    if search_query:
        records_qs = records_qs.filter(
            Q(donor__user__username__icontains=search_query)
            | Q(donor__user__first_name__icontains=search_query)
            | Q(donor__user__last_name__icontains=search_query)
            | Q(certificate_number__icontains=search_query)
        )

    page_obj = Paginator(records_qs, 15).get_page(request.GET.get("page"))

    all_hospital_records = DonationRecord.objects.filter(hospital=hospital)
    counts = all_hospital_records.aggregate(
        total=Count("id"),
        pending=Count(
            "id",
            filter=Q(verification_status=DonationRecord.VerificationStatus.PENDING),
        ),
        verified=Count(
            "id",
            filter=Q(verification_status=DonationRecord.VerificationStatus.VERIFIED),
        ),
        rejected=Count(
            "id",
            filter=Q(
                verification_status__in=[
                    DonationRecord.VerificationStatus.REJECTED,
                    DonationRecord.VerificationStatus.DEFERRED,
                ]
            ),
        ),
    )

    convertible_appointments = (
        DonationAppointment.objects.filter(
            hospital=hospital,
            status=DonationAppointment.AppointmentStatus.COMPLETED,
            donation_record__isnull=True,
        )
        .select_related("donor", "donor__user")
        .order_by("-appointment_date", "-id")[:10]
    )
    convertible_camp_regs = (
        CampRegistration.objects.filter(
            camp__hospital=hospital,
            status=CampRegistration.RegistrationStatus.ATTENDED,
            donation_record__isnull=True,
        )
        .select_related("donor", "donor__user", "camp")
        .order_by("-updated_at", "-id")[:10]
    )

    return render(
        request,
        "hospitals/donation_list.html",
        {
            "hospital": hospital,
            "records": page_obj.object_list,
            "page_obj": page_obj,
            "selected_status": selected_status,
            "search_query": search_query,
            "status_choices": DonationRecord.VerificationStatus.choices,
            "counts": counts,
            "convertible_appointments": convertible_appointments,
            "convertible_camp_regs": convertible_camp_regs,
        },
    )


@hospital_permission_required("intake_donations")
def hospital_donation_intake(request):
    hospital = request.hospital_profile
    appointment = None
    camp_registration = None

    appt_id = (
        request.POST.get("appointment_id") or request.GET.get("appointment_id") or ""
    ).strip()
    reg_id = (
        request.POST.get("camp_registration_id")
        or request.GET.get("camp_registration_id")
        or ""
    ).strip()

    if appt_id.isdigit():
        appointment = get_object_or_404(
            DonationAppointment.objects.select_related("donor", "donor__user"),
            pk=int(appt_id),
            hospital=hospital,
        )
    if reg_id.isdigit():
        camp_registration = get_object_or_404(
            CampRegistration.objects.select_related("camp", "donor", "donor__user"),
            pk=int(reg_id),
            camp__hospital=hospital,
        )

    donor_query = request.GET.get("donor_q", "").strip()
    donor_qs = DonorProfile.objects.select_related("user").order_by("user__username")
    if donor_query:
        donor_qs = donor_qs.filter(
            Q(user__username__icontains=donor_query)
            | Q(user__first_name__icontains=donor_query)
            | Q(user__last_name__icontains=donor_query)
            | Q(blood_group__icontains=donor_query)
        )

    if request.method == "POST":
        form = HospitalDonationIntakeForm(request.POST)
        if form.is_valid():
            try:
                record = record_hospital_donation(
                    hospital=hospital,
                    donor=form.cleaned_data["donor"],
                    donation_date=form.cleaned_data["donation_date"],
                    collection_datetime=form.cleaned_data.get("collection_datetime"),
                    donation_type=form.cleaned_data["donation_type"],
                    units_donated=form.cleaned_data["units_donated"],
                    recorded_by=request.user,
                    notes=form.cleaned_data.get("notes", ""),
                    appointment=appointment,
                    camp_registration=camp_registration,
                )
                messages.success(
                    request,
                    f"Donation intake #{record.id} recorded as Pending Verification.",
                )
                return redirect("hospital_donation_detail", record_id=record.id)
            except DonationIntakeError as exc:
                messages.error(request, str(exc))
    else:
        initial = {"donation_date": timezone.localdate(), "units_donated": 1}
        if appointment is not None:
            initial.update({
                "donor": appointment.donor,
                "donation_date": min(appointment.appointment_date, timezone.localdate()),
                "donation_type": appointment.donation_type,
            })
        elif camp_registration is not None:
            initial.update({
                "donor": camp_registration.donor,
                "donation_date": min(camp_registration.camp.camp_date, timezone.localdate()),
            })
        form = HospitalDonationIntakeForm(initial=initial)
        form.fields["donor"].queryset = donor_qs

    return render(
        request,
        "hospitals/donation_intake.html",
        {
            "hospital": hospital,
            "form": form,
            "donor_query": donor_query,
            "appointment": appointment,
            "camp_registration": camp_registration,
        },
    )


@hospital_permission_required("intake_donations")
def hospital_donation_detail(request, record_id):
    hospital = request.hospital_profile
    record = get_object_or_404(
        DonationRecord.objects.select_related(
            "donor",
            "donor__user",
            "recorded_by",
            "verified_by",
            "appointment",
            "camp_registration__camp",
        ),
        pk=record_id,
        hospital=hospital,
    )
    verify_form = (
        HospitalDonationVerifyForm()
        if record.verification_status == DonationRecord.VerificationStatus.PENDING
        and "verify_donations" in request.hospital_permissions
        else None
    )
    return render(
        request,
        "hospitals/donation_detail.html",
        {
            "hospital": hospital,
            "record": record,
            "verify_form": verify_form,
        },
    )


@hospital_permission_required("verify_donations")
@require_POST
def hospital_donation_verify(request, record_id):
    hospital = request.hospital_profile
    get_object_or_404(DonationRecord, pk=record_id, hospital=hospital)
    form = HospitalDonationVerifyForm(request.POST)
    if not form.is_valid():
        for field_errors in form.errors.values():
            for err in field_errors:
                messages.error(request, err)
        return redirect("hospital_donation_detail", record_id=record_id)

    try:
        updated = verify_hospital_donation(
            hospital=hospital,
            record_id=record_id,
            actor=request.user,
            decision=form.cleaned_data["decision"],
            reason=form.cleaned_data.get("reason", ""),
            deferral_days=form.cleaned_data.get("deferral_days") or 0,
            notes=form.cleaned_data.get("notes", ""),
        )
        messages.success(
            request,
            f"Donation record #{updated.id} marked as {updated.get_verification_status_display()}.",
        )
    except DonationIntakeError as exc:
        messages.error(request, str(exc))
    return redirect("hospital_donation_detail", record_id=record_id)


@hospital_permission_required("manage_inventory")
def hospital_unit_list(request):
    hospital = request.hospital_profile
    selected_status = request.GET.get("status", "").strip()
    selected_bg = request.GET.get("blood_group", "").strip()
    selected_comp = request.GET.get("component", "").strip()
    search_query = request.GET.get("q", "").strip()

    units_qs = (
        BloodUnit.objects.filter(current_hospital=hospital)
        .select_related("inventory_batch", "parent_unit", "allocated_request")
        .order_by("-created_at", "-id")
    )
    if selected_status in BloodUnit.UnitStatus.values:
        units_qs = units_qs.filter(unit_status=selected_status)
    else:
        selected_status = ""
    if selected_bg in BloodInventory.BloodGroup.values:
        units_qs = units_qs.filter(blood_group=selected_bg)
    else:
        selected_bg = ""
    if selected_comp in BloodInventory.Component.values:
        units_qs = units_qs.filter(component=selected_comp)
    else:
        selected_comp = ""
    if search_query:
        units_qs = units_qs.filter(
            Q(unit_code__icontains=search_query)
            | Q(inventory_batch__batch_number__icontains=search_query)
        )

    page_obj = Paginator(units_qs, 15).get_page(request.GET.get("page"))

    verified_untracked_donations = (
        DonationRecord.objects.filter(
            hospital=hospital,
            verification_status=DonationRecord.VerificationStatus.VERIFIED,
            blood_units__isnull=True,
        )
        .select_related("donor", "donor__user")
        .order_by("-verified_at", "-id")[:10]
    )

    return render(
        request,
        "hospitals/unit_list.html",
        {
            "hospital": hospital,
            "units": page_obj.object_list,
            "page_obj": page_obj,
            "selected_status": selected_status,
            "selected_bg": selected_bg,
            "selected_comp": selected_comp,
            "search_query": search_query,
            "status_choices": BloodUnit.UnitStatus.choices,
            "blood_group_choices": BloodInventory.BloodGroup.choices,
            "component_choices": BloodInventory.Component.choices,
            "verified_untracked_donations": verified_untracked_donations,
        },
    )


@hospital_permission_required("manage_inventory")
@require_POST
def hospital_unit_create_from_donation(request, record_id):
    hospital = request.hospital_profile
    try:
        units = create_units_from_verified_donation(
            hospital=hospital,
            donation_record_id=record_id,
            actor=request.user,
            notes=request.POST.get("notes", ""),
        )
        messages.success(
            request,
            f"Generated {len(units)} serialized blood unit(s) ({units[0].unit_code}).",
        )
        return redirect("hospital_unit_detail", unit_id=units[0].id)
    except UnitTrackingError as exc:
        messages.error(request, str(exc))
        return redirect("hospital_donation_detail", record_id=record_id)


@hospital_permission_required("manage_inventory")
def hospital_unit_detail(request, unit_id):
    hospital = request.hospital_profile
    unit = get_object_or_404(
        BloodUnit.objects.select_related(
            "current_hospital",
            "inventory_batch",
            "parent_unit",
            "donation_record",
            "allocated_request",
        ).prefetch_related("events__hospital", "events__actor", "separated_components"),
        pk=unit_id,
        current_hospital=hospital,
    )
    track_url = request.build_absolute_uri(
        reverse("public_unit_journey", args=[unit.public_tracking_token])
    )
    qr_svg = build_qr_svg(
        track_url,
        size=156,
        aria_label=f"Blood Unit {unit.unit_code} Journey QR",
    )
    matching_batches = BloodInventory.objects.filter(
        hospital=hospital,
        blood_group=unit.blood_group,
        component=unit.component,
        expiry_date__gt=timezone.localdate(),
    ).order_by("expiry_date")

    return render(
        request,
        "hospitals/unit_detail.html",
        {
            "hospital": hospital,
            "unit": unit,
            "track_url": track_url,
            "qr_svg": qr_svg,
            "matching_batches": matching_batches,
            "can_separate": (
                unit.component == BloodInventory.Component.WHOLE_BLOOD
                and unit.unit_status in {
                    BloodUnit.UnitStatus.COLLECTED,
                    BloodUnit.UnitStatus.TESTED,
                }
                and not unit.separated_components.exists()
            ),
            "can_test": (
                unit.unit_status == BloodUnit.UnitStatus.COLLECTED
                and "update_testing" in request.hospital_permissions
            ),
            "can_store": (
                unit.unit_status in {
                    BloodUnit.UnitStatus.TESTED,
                    BloodUnit.UnitStatus.IN_TRANSIT,
                }
                and unit.testing_status == BloodInventory.TestingStatus.CLEARED
            ),
            "can_discard": unit.unit_status not in {
                BloodUnit.UnitStatus.TRANSFUSED,
                BloodUnit.UnitStatus.DISCARDED,
                BloodUnit.UnitStatus.SEPARATED,
            },
        },
    )


@hospital_permission_required("manage_inventory")
@require_POST
def hospital_unit_action(request, unit_id):
    hospital = request.hospital_profile
    unit = get_object_or_404(BloodUnit, pk=unit_id, current_hospital=hospital)
    action = request.POST.get("action", "").strip().lower()
    notes = request.POST.get("notes", "").strip()

    try:
        if action == "separate":
            targets = request.POST.getlist("target_components")
            _, children = separate_blood_unit(
                hospital=hospital,
                unit_id=unit.id,
                actor=request.user,
                target_components=targets,
                notes=notes,
            )
            messages.success(
                request,
                f"Separated {unit.unit_code} into {len(children)} serialized component unit(s).",
            )
        elif action == "test":
            if "update_testing" not in request.hospital_permissions:
                return HttpResponseForbidden(
                    "Only authorized lab/medical staff can record unit screening results."
                )
            testing_status = request.POST.get("testing_status", "").strip()
            record_unit_testing(
                hospital=hospital,
                unit_id=unit.id,
                actor=request.user,
                testing_status=testing_status,
                notes=notes,
            )
            messages.success(
                request,
                f"Recorded lab screening status for unit {unit.unit_code}.",
            )
        elif action == "store":
            batch_id = request.POST.get("inventory_batch_id", "").strip()
            batch = None
            if batch_id.isdigit():
                batch = get_object_or_404(
                    BloodInventory, pk=int(batch_id), hospital=hospital
                )
            updated = store_cleared_unit(
                hospital=hospital,
                unit_id=unit.id,
                actor=request.user,
                inventory_batch=batch,
                notes=notes,
            )
            messages.success(
                request,
                f"Stored unit {updated.unit_code} into inventory batch {updated.inventory_batch.batch_number}.",
            )
        elif action == "discard":
            discard_blood_unit(
                hospital=hospital,
                unit_id=unit.id,
                actor=request.user,
                reason=request.POST.get("reason", "") or notes,
            )
            messages.warning(
                request,
                f"Discarded unit {unit.unit_code} cleanly with audit trail.",
            )
        else:
            messages.error(request, "Invalid unit lifecycle action.")
    except UnitTrackingError as exc:
        messages.error(request, str(exc))

    return redirect("hospital_unit_detail", unit_id=unit.id)


@hospital_permission_required("update_testing")
def hospital_clinical_quality(request):
    hospital = request.hospital_profile
    unscreened_units = (
        BloodUnit.objects.filter(
            current_hospital=hospital,
            unit_status__in=[
                BloodUnit.UnitStatus.COLLECTED,
                BloodUnit.UnitStatus.TESTED,
            ],
        )
        .order_by("expiry_date", "id")[:25]
    )
    recent_panels = (
        TTIScreeningPanel.objects.filter(hospital=hospital)
        .select_related("unit", "screened_by")
        .order_by("-screened_at", "-id")[:15]
    )
    wastage_records = (
        WastageRecord.objects.filter(hospital=hospital)
        .select_related("blood_unit", "inventory_batch", "recorded_by", "witnessed_by")
        .order_by("-created_at", "-id")[:15]
    )
    reconciliation = run_hospital_stock_reconciliation(hospital)
    nbtc_summary = build_nbtc_monthly_summary(hospital=hospital)
    discardable_batches = BloodInventory.objects.filter(
        hospital=hospital,
        units_available__gt=F("units_reserved"),
    ).order_by("expiry_date")[:25]
    discardable_units = BloodUnit.objects.filter(
        current_hospital=hospital,
        unit_status__in=[
            BloodUnit.UnitStatus.COLLECTED,
            BloodUnit.UnitStatus.TESTED,
            BloodUnit.UnitStatus.STORED,
        ],
    ).order_by("expiry_date")[:25]

    return render(
        request,
        "hospitals/clinical_quality.html",
        {
            "hospital": hospital,
            "unscreened_units": unscreened_units,
            "recent_panels": recent_panels,
            "wastage_records": wastage_records,
            "reconciliation": reconciliation,
            "nbtc_summary": nbtc_summary,
            "discardable_batches": discardable_batches,
            "discardable_units": discardable_units,
            "marker_choices": TTIScreeningPanel.MarkerResult.choices,
            "assay_choices": TTIScreeningPanel.AssayMethod.choices,
            "wastage_reason_choices": WastageRecord.WastageReason.choices,
        },
    )


@hospital_permission_required("update_testing")
@require_POST
def hospital_unit_tti_screen(request, unit_id):
    hospital = request.hospital_profile
    try:
        panel = record_tti_screening(
            hospital=hospital,
            unit_id=unit_id,
            actor=request.user,
            hiv_result=request.POST.get("hiv_result", ""),
            hbsag_result=request.POST.get("hbsag_result", ""),
            hcv_result=request.POST.get("hcv_result", ""),
            syphilis_result=request.POST.get("syphilis_result", ""),
            malaria_result=request.POST.get("malaria_result", ""),
            assay_method=request.POST.get("assay_method", ""),
            reagent_lot_number=request.POST.get("reagent_lot_number", ""),
            notes=request.POST.get("notes", ""),
        )
        if panel.overall_status == BloodInventory.TestingStatus.REACTIVE:
            messages.warning(
                request,
                f"TTI Screening flagged REACTIVE marker(s) on {panel.unit.unit_code}; unit quarantined.",
            )
        else:
            messages.success(
                request,
                f"TTI Screening CLEARED on {panel.unit.unit_code} (Lot {panel.reagent_lot_number}).",
            )
    except ClinicalQualityError as exc:
        messages.error(request, str(exc))
    return redirect("hospital_clinical_quality")


@hospital_permission_required("manage_inventory")
@require_POST
def hospital_wastage_record(request):
    hospital = request.hospital_profile
    unit_id_raw = request.POST.get("unit_id", "").strip()
    batch_id_raw = request.POST.get("batch_id", "").strip()
    try:
        record = record_wastage_disposal(
            hospital=hospital,
            actor=request.user,
            reason=request.POST.get("reason", "").strip(),
            unit_id=int(unit_id_raw) if unit_id_raw.isdigit() else None,
            batch_id=int(batch_id_raw) if batch_id_raw.isdigit() else None,
            units_discarded=request.POST.get("units_discarded", "1"),
            notes=request.POST.get("notes", ""),
        )
        messages.success(
            request,
            f"Recorded wastage disposal #{record.id}; awaiting second-person witness verification.",
        )
    except ClinicalQualityError as exc:
        messages.error(request, str(exc))
    return redirect("hospital_clinical_quality")


@hospital_permission_required("verify_donations")
@require_POST
def hospital_wastage_witness(request, wastage_id):
    hospital = request.hospital_profile
    try:
        verified = witness_wastage_disposal(
            hospital=hospital,
            wastage_id=wastage_id,
            witness=request.user,
        )
        messages.success(
            request,
            f"Second-person disposal verification completed for wastage #{verified.id}.",
        )
    except ClinicalQualityError as exc:
        messages.error(request, str(exc))
    return redirect("hospital_clinical_quality")


@hospital_permission_required("update_testing")
def hospital_nbtc_monthly_csv(request):
    hospital = request.hospital_profile
    today = timezone.localdate()
    year = request.GET.get("year") or today.year
    month = request.GET.get("month") or today.month
    summary = build_nbtc_monthly_summary(hospital=hospital, year=year, month=month)

    response = HttpResponse(content_type="text/csv")
    response["Content-Disposition"] = (
        f'attachment; filename="nbtc-summary-{hospital.id}-{summary["year"]}-{summary["month"]:02d}.csv"'
    )
    writer = csv.writer(response)
    writer.writerow(["Hospital", hospital.hospital_name])
    writer.writerow(["Period", f'{summary["year"]}-{summary["month"]:02d}'])
    writer.writerow(["Metric", "Value"])
    writer.writerow(["Verified Voluntary Donations", summary["verified_donations"]])
    writer.writerow(["Whole Blood Units Separated", summary["separated_units"]])
    writer.writerow(["Total Units TTI Screened", summary["tti_total_screened"]])
    writer.writerow(["TTI Reactive Units Quarantined", summary["tti_reactive_count"]])
    writer.writerow(["Units Issued / Transfused", summary["units_issued"]])
    writer.writerow(["Total Wastage Units", summary["wastage_units_total"]])
    for w in summary["wastage_by_reason"]:
        writer.writerow([f'Wastage Reason: {w["reason"]}', w["units"]])
    return response


@hospital_permission_required("manage_staff")
def hospital_api_keys(request):
    from .models import HospitalAPIKey

    hospital = request.hospital_profile
    newly_issued_key = request.session.pop("newly_issued_api_key", None)

    if request.method == "POST":
        if hospital.verification_status != HospitalProfile.VerificationStatus.VERIFIED:
            messages.error(
                request,
                "Only verified hospitals can issue HIS/LIMS API keys.",
            )
            return redirect("hospital_api_keys")
        name = request.POST.get("name", "").strip() or "HIS/LIMS Integration"
        can_read_inventory = request.POST.get("can_read_inventory") == "on"
        can_write_lims = request.POST.get("can_write_lims") == "on"
        can_read_his = request.POST.get("can_read_his") == "on"

        key_obj, raw_key = HospitalAPIKey.issue_key(
            hospital=hospital,
            name=name,
            created_by=request.user,
            can_read_inventory=can_read_inventory,
            can_write_lims=can_write_lims,
            can_read_his=can_read_his,
        )
        record_audit_event(
            request=request,
            actor=request.user,
            action=AuditLog.ActionType.API_KEY_CREATED,
            target_model="HospitalAPIKey",
            target_id=str(key_obj.id),
            details=f"Issued API key '{key_obj.name}' ({key_obj.key_prefix}...) for {hospital.hospital_name}.",
        )
        request.session["newly_issued_api_key"] = raw_key
        messages.success(
            request,
            "API key created. Copy the raw token now — it will not be shown again.",
        )
        return redirect("hospital_api_keys")

    keys = HospitalAPIKey.objects.filter(hospital=hospital).select_related("created_by")
    return render(
        request,
        "hospitals/api_keys.html",
        {
            "hospital": hospital,
            "api_keys": keys,
            "newly_issued_key": newly_issued_key,
        },
    )


@hospital_permission_required("manage_staff")
@require_POST
def hospital_api_key_revoke(request, key_id):
    from .models import HospitalAPIKey

    hospital = request.hospital_profile
    key_obj = get_object_or_404(HospitalAPIKey, pk=key_id, hospital=hospital)
    key_obj.is_active = False
    key_obj.save(update_fields=["is_active"])
    record_audit_event(
        request=request,
        actor=request.user,
        action=AuditLog.ActionType.API_KEY_REVOKED,
        target_model="HospitalAPIKey",
        target_id=str(key_obj.id),
        details=f"Revoked API key '{key_obj.name}' ({key_obj.key_prefix}...).",
    )
    messages.info(request, f"Revoked API key '{key_obj.name}'.")
    return redirect("hospital_api_keys")


@hospital_permission_required("verify_donations")
def hospital_family_links(request):
    hospital = request.hospital_profile
    pending_links = (
        FamilyLink.objects.filter(
            status=FamilyLink.LinkStatus.PENDING_VERIFICATION,
            donor_consented=True,
            patient_consented=True,
        )
        .filter(Q(verifying_hospital=hospital) | Q(verifying_hospital__isnull=True))
        .select_related("donor", "donor__user", "patient", "patient__user")
        .order_by("-created_at", "-id")
    )
    reviewed_links = (
        FamilyLink.objects.filter(verifying_hospital=hospital)
        .exclude(status=FamilyLink.LinkStatus.PENDING_VERIFICATION)
        .select_related(
            "donor", "donor__user", "patient", "patient__user", "verified_by"
        )
        .order_by("-updated_at", "-id")[:30]
    )
    return render(
        request,
        "hospitals/family_links.html",
        {
            "hospital": hospital,
            "pending_links": pending_links,
            "reviewed_links": reviewed_links,
        },
    )


@hospital_permission_required("verify_donations")
@require_POST
def hospital_family_link_verify(request, link_id):
    hospital = request.hospital_profile
    decision = request.POST.get("decision", "").strip().upper()
    notes = request.POST.get("notes", "").strip()
    try:
        link = verify_family_link_by_hospital(
            link_id=link_id,
            hospital=hospital,
            actor=request.user,
            decision=decision,
            notes=notes,
        )
    except WalletError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(
            request,
            f"Family link #{link.id} marked {link.get_status_display()}.",
        )
    return redirect("hospital_family_links")
