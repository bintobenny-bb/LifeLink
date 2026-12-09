from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db.models import Count, Q
from django.http import QueryDict
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_POST

from accounts.models import User
from .models import Notification
from .services import (
    ALERT_NOTIFICATION_TYPES,
    get_role_notification_type_choices,
)


def _safe_next_url(request, fallback):
    candidate = request.POST.get("next", "").strip()
    if candidate and url_has_allowed_host_and_scheme(
        candidate,
        allowed_hosts={request.get_host()},
        require_https=request.is_secure(),
    ):
        return candidate
    return fallback


def _resolve_related_request_url(user, related_request):
    """Return a role-appropriate URL for a linked BloodRequest, if accessible."""
    if related_request is None:
        return ""

    if user.role == User.Role.ADMIN and user.is_staff:
        return reverse("request_detail", args=[related_request.id])

    if (
        user.role == User.Role.HOSPITAL
        and hasattr(user, "hospital_profile")
        and related_request.requesting_hospital_id == user.hospital_profile.id
    ):
        return reverse("hospital_request_detail", args=[related_request.id])

    if (
        user.role == User.Role.INDIVIDUAL
        and hasattr(user, "patient_profile")
        and related_request.patient_id == user.patient_profile.id
    ):
        return reverse("patient_request_detail", args=[related_request.id])

    return ""


@login_required
def notification_inbox(request):
    user = request.user
    search_query = request.GET.get("q", "").strip()
    selected_type = request.GET.get("notification_type", "").strip()
    selected_read_status = request.GET.get("read_status", "").strip()
    selected_sort = request.GET.get("sort", "newest").strip()

    type_choices = get_role_notification_type_choices(user)
    valid_types = {value for value, _ in Notification.NotificationType.choices}
    if selected_type not in valid_types:
        selected_type = ""
    if selected_read_status not in {"unread", "read"}:
        selected_read_status = ""
    if selected_sort not in {"newest", "oldest"}:
        selected_sort = "newest"

    notifications_qs = Notification.objects.filter(
        recipient=user
    ).select_related("related_request")

    if search_query:
        notifications_qs = notifications_qs.filter(
            Q(title__icontains=search_query)
            | Q(message__icontains=search_query)
            | Q(related_request__request_number__icontains=search_query)
        )
    if selected_type:
        notifications_qs = notifications_qs.filter(
            notification_type=selected_type
        )
    if selected_read_status == "unread":
        notifications_qs = notifications_qs.filter(is_read=False)
    elif selected_read_status == "read":
        notifications_qs = notifications_qs.filter(is_read=True)

    if selected_sort == "oldest":
        notifications_qs = notifications_qs.order_by("created_at", "id")
    else:
        notifications_qs = notifications_qs.order_by("-created_at", "-id")

    page_obj = Paginator(notifications_qs, 12).get_page(request.GET.get("page"))

    params = QueryDict("", mutable=True)
    if search_query:
        params["q"] = search_query
    if selected_type:
        params["notification_type"] = selected_type
    if selected_read_status:
        params["read_status"] = selected_read_status
    params["sort"] = selected_sort

    all_user_notifications = Notification.objects.filter(recipient=user)
    counts = all_user_notifications.aggregate(
        total=Count("id"),
        unread=Count("id", filter=Q(is_read=False)),
        read=Count("id", filter=Q(is_read=True)),
        alerts=Count(
            "id",
            filter=Q(notification_type__in=ALERT_NOTIFICATION_TYPES),
        ),
    )

    return render(
        request,
        "notifications/inbox.html",
        {
            "notifications_list": page_obj.object_list,
            "page_obj": page_obj,
            "filtered_count": notifications_qs.count(),
            "pagination_query": params.urlencode(),
            "search_query": search_query,
            "selected_type": selected_type,
            "selected_read_status": selected_read_status,
            "selected_sort": selected_sort,
            "type_choices": type_choices,
            "total_notifications": counts["total"] or 0,
            "unread_notifications": counts["unread"] or 0,
            "read_notifications": counts["read"] or 0,
            "alert_notifications": counts["alerts"] or 0,
        },
    )


@login_required
def notification_inbox_detail(request, notification_id):
    notification = get_object_or_404(
        Notification.objects.select_related("related_request"),
        id=notification_id,
        recipient=request.user,
    )
    related_request_url = _resolve_related_request_url(
        request.user, notification.related_request
    )
    return render(
        request,
        "notifications/detail.html",
        {
            "notification": notification,
            "related_request_url": related_request_url,
        },
    )


@login_required
@require_POST
def notification_inbox_toggle_read(request, notification_id):
    notification = get_object_or_404(
        Notification,
        id=notification_id,
        recipient=request.user,
    )
    notification.is_read = not notification.is_read
    notification.save(update_fields=["is_read"])

    label = "read" if notification.is_read else "unread"
    messages.success(request, f"Notification marked as {label}.")

    fallback = reverse("notification_inbox_detail", args=[notification.id])
    return redirect(_safe_next_url(request, fallback))


@login_required
@require_POST
def notification_inbox_mark_all_read(request):
    updated = Notification.objects.filter(
        recipient=request.user,
        is_read=False,
    ).update(is_read=True)

    if updated:
        messages.success(
            request, f"Marked {updated} notification(s) as read."
        )
    else:
        messages.info(request, "All your notifications are already read.")

    return redirect(_safe_next_url(request, reverse("notification_inbox")))
