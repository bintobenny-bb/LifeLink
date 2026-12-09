from django.urls import path, include
from django.contrib import admin
from inventory import views as inventory_views
from . import views

urlpatterns = [
    path('admin/', admin.site.urls),
    path("api/ai/", include("ai_assistant.urls")),
    path("api/v1/", include("hospitals.api_urls")),
    path("accounts/", include("accounts.urls")),
    path('', views.home, name='home'),
    path("donors/", include("donors.urls")),
    path("patients/", include("patients.urls")),
    path("hospitals/", include("hospitals.urls")),
    path("notifications/", include("notifications.urls")),
    path("units/track/<str:token>/", inventory_views.public_unit_journey, name="public_unit_journey"),
    path("i18n/", include("django.conf.urls.i18n")),
    path("manifest.json", views.pwa_manifest, name="pwa_manifest"),
    path("sw.js", views.pwa_service_worker, name="pwa_service_worker"),
    path("offline/", views.pwa_offline, name="pwa_offline"),
    path("lifelink-admin/", views.admin_dashboard, name="admin_dashboard"),
    path("lifelink-admin/hospitals/",
         views.hospital_management, name="hospital_management"),
    path("lifelink-admin/hospitals/<int:hospital_id>/verify/<str:status>/",
         views.update_hospital_verification, name="update_hospital_verification"),
    path("lifelink-admin/hospitals/<int:hospital_id>/",
         views.hospital_details, name="hospital_details"),
    path("lifelink-admin/users/", views.user_management, name="user_management"),
    path("lifelink-admin/users/add/", views.user_add, name="user_add"),
    path(
        "lifelink-admin/users/<int:user_id>/", views.user_details, name="user_details"),
    path("lifelink-admin/users/<int:user_id>/edit/", views.user_edit, name="user_edit"),
    path("lifelink-admin/users/<int:user_id>/delete/", views.user_delete, name="user_delete"),
    path("lifelink-admin/users/<int:user_id>/toggle-status/",
         views.toggle_user_status, name="toggle_user_status"),
    path("lifelink-admin/donors/", views.donor_management, name="donor_management"),
    path(
        "lifelink-admin/donors/export/",
        views.donor_export,
        name="donor_export",
    ),
    path(
        "lifelink-admin/donors/<int:donor_id>/availability/",
        views.update_donor_availability,
        name="update_donor_availability",
    ),
    path(
        "lifelink-admin/donors/<int:donor_id>/",
        views.donor_details,
        name="donor_details",
    ),
    path(
        "lifelink-admin/patients/",
        views.patient_management,
        name="patient_management",
    ),
    path(
        "lifelink-admin/patients/<int:patient_id>/",
        views.patient_details,
        name="patient_details",
    ),
    path(
        "lifelink-admin/inventory/",
        views.inventory_management,
        name="inventory_management",
    ),
    path(
        "lifelink-admin/inventory/add/",
        views.inventory_add,
        name="inventory_add",
    ),
    path(
        "lifelink-admin/inventory/<int:inventory_id>/",
        views.inventory_detail,
        name="inventory_detail",
    ),
    path(
        "lifelink-admin/inventory/<int:inventory_id>/edit/",
        views.inventory_edit,
        name="inventory_edit",
    ),
    path(
        "lifelink-admin/inventory/<int:inventory_id>/delete/",
        views.inventory_delete,
        name="inventory_delete",
    ),
    path(
        "lifelink-admin/inventory/<int:inventory_id>/testing-status/",
        views.update_inventory_testing_status,
        name="update_inventory_testing_status",
    ),
    path(
        "lifelink-admin/inventory/export/",
        views.inventory_export,
        name="inventory_export",
    ),
    path(
        "lifelink-admin/inventory/<int:inventory_id>/inventory-status/",
        views.update_inventory_status,
        name="update_inventory_status",
    ),
    path(
        "lifelink-admin/requests/",
        views.request_management,
        name="request_management",
    ),
    path(
        "lifelink-admin/requests/add/",
        views.request_add,
        name="request_add",
    ),
    path(
        "lifelink-admin/requests/export/",
        views.request_export,
        name="request_export",
    ),
    path(
        "lifelink-admin/requests/<int:request_id>/",
        views.request_detail,
        name="request_detail",
    ),
    path(
        "lifelink-admin/requests/<int:request_id>/edit/",
        views.request_edit,
        name="request_edit",
    ),
    path(
        "lifelink-admin/requests/<int:request_id>/delete/",
        views.request_delete,
        name="request_delete",
    ),
    path(
        "lifelink-admin/requests/<int:request_id>/status/",
        views.update_request_status,
        name="update_request_status",
    ),
    path(
        "lifelink-admin/notifications/",
        views.notification_management,
        name="notification_management",
    ),
    path(
        "lifelink-admin/notifications/add/",
        views.notification_add,
        name="notification_add",
    ),
    path(
        "lifelink-admin/notifications/mark-all-read/",
        views.notification_mark_all_read,
        name="notification_mark_all_read",
    ),
    path(
        "lifelink-admin/notifications/<int:notification_id>/",
        views.notification_detail,
        name="notification_detail",
    ),
    path(
        "lifelink-admin/notifications/<int:notification_id>/edit/",
        views.notification_edit,
        name="notification_edit",
    ),
    path(
        "lifelink-admin/notifications/<int:notification_id>/toggle-read/",
        views.notification_toggle_read,
        name="notification_toggle_read",
    ),
    path(
        "lifelink-admin/notifications/<int:notification_id>/delete/",
        views.notification_delete,
        name="notification_delete",
    ),
    path(
        "lifelink-admin/reports/",
        views.reports_analytics,
        name="reports_analytics",
    ),
    path(
        "lifelink-admin/ai-insights/",
        views.ai_insights,
        name="ai_insights",
    ),
    path(
        "lifelink-admin/ai-insights/notify/",
        views.ai_insights_notify,
        name="ai_insights_notify",
    ),
    path(
        "lifelink-admin/inventory/alerts/",
        views.admin_critical_stock_alerts,
        name="admin_critical_stock_alerts",
    ),
    path(
        "lifelink-admin/emergencies/",
        views.emergency_management,
        name="emergency_management",
    ),
    path(
        "lifelink-admin/emergencies/launch/<int:request_id>/",
        views.emergency_launch,
        name="emergency_launch",
    ),
    path(
        "lifelink-admin/emergencies/<int:broadcast_id>/",
        views.emergency_detail,
        name="emergency_detail",
    ),
    path(
        "lifelink-admin/emergencies/<int:broadcast_id>/escalate/",
        views.emergency_escalate,
        name="emergency_escalate",
    ),
    path(
        "lifelink-admin/hospitals/<int:hospital_id>/certificate/",
        views.hospital_certificate_download,
        name="hospital_certificate_download",
    ),
    path(
        "lifelink-admin/audit-logs/",
        views.audit_logs,
        name="audit_logs",
    ),
    path(
        "lifelink-admin/wallet/",
        views.admin_wallet_audit,
        name="admin_wallet_audit",
    ),
    path(
        "lifelink-admin/wallet/<int:tx_id>/reverse/",
        views.admin_wallet_reverse,
        name="admin_wallet_reverse",
    ),
    path(
        "lifelink-admin/settings/",
        views.admin_settings,
        name="admin_settings",
    ),
]
