from django.urls import path, include
from django.contrib import admin
from . import views

urlpatterns = [
    path('admin/', admin.site.urls),
    path("api/ai/", include("ai_assistant.urls")),
    path("accounts/", include("accounts.urls")),
    path('', views.home, name='home'),
    path("donors/", include("donors.urls")),
    path("patients/", include("patients.urls")),
    path("hospitals/", include("hospitals.urls")),
    path("lifelink-admin/", views.admin_dashboard, name="admin_dashboard"),
    path("lifelink-admin/hospitals/",
         views.hospital_management, name="hospital_management"),
    path("lifelink-admin/hospitals/<int:hospital_id>/verify/<str:status>/",
         views.update_hospital_verification, name="update_hospital_verification"),
    path("lifelink-admin/hospitals/<int:hospital_id>/",
         views.hospital_details, name="hospital_details"),
    path("lifelink-admin/users/", views.user_management, name="user_management"),
    path(
        "lifelink-admin/users/<int:user_id>/", views.user_details, name="user_details"),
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
]
