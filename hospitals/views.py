from datetime import timedelta
from functools import wraps

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Count, F, Q, Sum
from django.http import QueryDict
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from accounts.models import User
from donors.forms import DonationCampForm
from donors.models import (
    CampRegistration,
    DonationAppointment,
    DonationCamp,
    DonorAlert,
    DonorProfile,
)
from donors.services import (
    DonorAlertError,
    find_nearby_donors,
    send_donor_emergency_alert,
)
from inventory.compatibility import CLINICAL_COMPATIBILITY_NOTICE
from inventory.forms import validate_available_inventory_rules
from inventory.models import (
    BloodInventory,
    BloodStockTransfer,
    InventoryAllocation,
    StockAdjustmentLog,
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
from .forms import (
    HospitalBloodInventoryForm,
    HospitalProfileForm,
    HospitalRegistrationForm,
)
from .models import HospitalProfile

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


def verified_hospital_required(view_func):
    """Ensure the user is a verified HospitalProfile owner."""

    @wraps(view_func)
    def wrapped_view(request, *args, **kwargs):
        if request.user.role != User.Role.HOSPITAL:
            messages.error(
                request,
                "You are not authorized to access this page.",
            )
            return redirect("home")

        hospital = HospitalProfile.objects.filter(user=request.user).first()
        if hospital is None:
            messages.error(
                request,
                "Your account does not have a hospital profile. Contact support.",
            )
            return redirect("home")

        if (
            hospital.verification_status
            != HospitalProfile.VerificationStatus.VERIFIED
        ):
            return render(
                request,
                "hospitals/pending_verification.html",
                {"hospital": hospital},
            )

        request.hospital_profile = hospital
        return view_func(request, *args, **kwargs)

    return login_required(wrapped_view)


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
    available_units = (
        available_inventory.aggregate(total=Sum("units_available"))["total"]
        or 0
    )

    bg_labels = dict(BloodInventory.BloodGroup.choices)
    comp_labels = dict(BloodInventory.Component.choices)
    low_stock_alerts = [
        {
            "blood_group": bg_labels.get(row["blood_group"], row["blood_group"]),
            "component": comp_labels.get(row["component"], row["component"]),
            "units": row["units"] or 0,
        }
        for row in available_inventory.values("blood_group", "component")
        .annotate(units=Sum("units_available"))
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
        },
    )


@verified_hospital_required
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
    available_units = (
        BloodInventory.objects.available()
        .filter(hospital=hospital)
        .aggregate(total=Sum("units_available"))["total"]
        or 0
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


@verified_hospital_required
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


@verified_hospital_required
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


@verified_hospital_required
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


@verified_hospital_required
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


@verified_hospital_required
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


@verified_hospital_required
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


@verified_hospital_required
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
        .aggregate(total=Sum(F("units_available") - F("units_reserved")))["total"]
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


@verified_hospital_required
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


@verified_hospital_required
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



@verified_hospital_required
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



@verified_hospital_required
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


@verified_hospital_required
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


@verified_hospital_required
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


@verified_hospital_required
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


@verified_hospital_required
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


@verified_hospital_required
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


@verified_hospital_required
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


@verified_hospital_required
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


@verified_hospital_required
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


@verified_hospital_required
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


@verified_hospital_required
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


@verified_hospital_required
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


@verified_hospital_required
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


@verified_hospital_required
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
