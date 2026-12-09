from .models import Notification


def unread_notifications(request):
    """Expose authenticated user's unread notification count across all templates."""
    user = getattr(request, "user", None)
    if user is None or not user.is_authenticated:
        return {"portal_unread_notifications_count": 0}

    return {
        "portal_unread_notifications_count": Notification.objects.filter(
            recipient=user,
            is_read=False,
        ).count()
    }
