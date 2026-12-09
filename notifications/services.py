from django.conf import settings
from django.core.mail import send_mail

from accounts.models import User
from .models import Notification

ROLE_NOTIFICATION_TYPES = {
    User.Role.ADMIN: [choice[0] for choice in Notification.NotificationType.choices],
    User.Role.HOSPITAL: [
        Notification.NotificationType.BLOOD_REQUEST,
        Notification.NotificationType.EMERGENCY,
        Notification.NotificationType.REQUEST_UPDATE,
        Notification.NotificationType.HOSPITAL_VERIFICATION,
        Notification.NotificationType.INVENTORY_ALERT,
        Notification.NotificationType.DONATION_CAMP,
        Notification.NotificationType.APPOINTMENT_REMINDER,
        Notification.NotificationType.SYSTEM,
    ],
    User.Role.INDIVIDUAL: [
        Notification.NotificationType.BLOOD_REQUEST,
        Notification.NotificationType.EMERGENCY,
        Notification.NotificationType.REQUEST_UPDATE,
        Notification.NotificationType.DONOR_ALERT,
        Notification.NotificationType.DONATION_REMINDER,
        Notification.NotificationType.DONATION_CAMP,
        Notification.NotificationType.APPOINTMENT_REMINDER,
        Notification.NotificationType.SYSTEM,
    ],
}

ALERT_NOTIFICATION_TYPES = (
    Notification.NotificationType.EMERGENCY,
    Notification.NotificationType.DONOR_ALERT,
    Notification.NotificationType.INVENTORY_ALERT,
)


def send_notification_email(notification):
    """Send an email copy of a Notification when recipient email & setting allow."""
    if not getattr(settings, "LIFELINK_EMAIL_NOTIFICATIONS_ENABLED", True):
        return False

    recipient = notification.recipient
    recipient_email = (getattr(recipient, "email", "") or "").strip()
    if not recipient_email:
        return False

    name = recipient.get_full_name() or recipient.username
    request_line = (
        f"\nRelated Blood Request: {notification.related_request.request_number}"
        if notification.related_request_id
        else ""
    )
    body = (
        f"Hello {name},\n\n"
        f"Category: {notification.get_notification_type_display()}\n"
        f"{notification.message}{request_line}\n\n"
        "— LifeLink Blood Bank & Coordination Platform"
    )
    send_mail(
        subject=f"[LifeLink] {notification.title}",
        message=body,
        from_email=getattr(
            settings, "DEFAULT_FROM_EMAIL", "LifeLink <no-reply@lifelink.local>"
        ),
        recipient_list=[recipient_email],
        fail_silently=True,
    )
    return True


def create_notification(
    *,
    recipient,
    notification_type,
    title,
    message,
    related_request=None,
    send_email=True,
):
    """Create a user notification and optionally dispatch an email copy."""
    notification = Notification.objects.create(
        recipient=recipient,
        notification_type=notification_type,
        title=title,
        message=message,
        related_request=related_request,
    )
    if send_email:
        send_notification_email(notification)
    return notification


def get_role_notification_type_choices(user):
    """Return notification type options relevant to the authenticated user's role."""
    allowed_order = ROLE_NOTIFICATION_TYPES.get(
        user.role,
        ROLE_NOTIFICATION_TYPES[User.Role.INDIVIDUAL],
    )
    user_present_types = set(
        Notification.objects.filter(recipient=user)
        .values_list("notification_type", flat=True)
        .distinct()
    )
    allowed_set = set(allowed_order) | user_present_types
    return [
        (value, label)
        for value, label in Notification.NotificationType.choices
        if value in allowed_set
    ]
