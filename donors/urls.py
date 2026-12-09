from django.urls import path
from . import views

urlpatterns = [
    path("register/", views.register_donor, name="register_donor"),
    path("dashboard/", views.donor_dashboard, name="donor_dashboard"),
    path("profile/edit/", views.donor_profile_edit, name="donor_profile_edit"),
    path(
        "availability/toggle/",
        views.donor_availability_toggle,
        name="donor_availability_toggle",
    ),
    path("eligibility/", views.donor_eligibility, name="donor_eligibility"),
    path(
        "donations/",
        views.donor_donation_history,
        name="donor_donation_history",
    ),
    path(
        "donations/<int:record_id>/certificate/",
        views.donor_donation_certificate,
        name="donor_donation_certificate",
    ),
    path(
        "verify/<str:token>/",
        views.donor_certificate_verify,
        name="donor_certificate_verify",
    ),
    path(
        "recognition/",
        views.donor_recognition,
        name="donor_recognition",
    ),
    path(
        "recognition/privacy/",
        views.donor_recognition_privacy_toggle,
        name="donor_recognition_privacy_toggle",
    ),
    path(
        "camps/",
        views.donor_camp_list,
        name="donor_camp_list",
    ),
    path(
        "camps/<int:camp_id>/register/",
        views.donor_camp_register,
        name="donor_camp_register",
    ),
    path(
        "camps/<int:camp_id>/cancel/",
        views.donor_camp_cancel,
        name="donor_camp_cancel",
    ),
    path(
        "appointments/",
        views.donor_appointments,
        name="donor_appointments",
    ),
    path(
        "appointments/<int:appointment_id>/cancel/",
        views.donor_appointment_cancel,
        name="donor_appointment_cancel",
    ),
    path(
        "alerts/",
        views.donor_alert_list,
        name="donor_alert_list",
    ),
    path(
        "alerts/<int:alert_id>/respond/",
        views.donor_alert_respond,
        name="donor_alert_respond",
    ),
]
