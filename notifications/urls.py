from django.urls import path

from . import views

urlpatterns = [
    path("", views.notification_inbox, name="notification_inbox"),
    path(
        "mark-all-read/",
        views.notification_inbox_mark_all_read,
        name="notification_inbox_mark_all_read",
    ),
    path(
        "<int:notification_id>/",
        views.notification_inbox_detail,
        name="notification_inbox_detail",
    ),
    path(
        "<int:notification_id>/toggle-read/",
        views.notification_inbox_toggle_read,
        name="notification_inbox_toggle_read",
    ),
]
