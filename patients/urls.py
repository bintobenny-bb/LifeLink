from django.urls import path
from . import views

urlpatterns = [
    path("register/", views.register_patient, name="register_patient"),
    path("dashboard/", views.patient_dashboard, name="patient_dashboard"),
    path("requests/", views.patient_request_list, name="patient_request_list"),
    path(
        "requests/new/",
        views.patient_request_create,
        name="patient_request_create",
    ),
    path(
        "requests/<int:request_id>/",
        views.patient_request_detail,
        name="patient_request_detail",
    ),
    path(
        "requests/<int:request_id>/cancel/",
        views.patient_request_cancel,
        name="patient_request_cancel",
    ),
    path(
        "hospitals/",
        views.patient_hospital_discovery,
        name="patient_hospital_discovery",
    ),
    path(
        "family-links/",
        views.patient_family_links,
        name="patient_family_links",
    ),
    path(
        "family-links/<int:link_id>/respond/",
        views.patient_family_link_respond,
        name="patient_family_link_respond",
    ),
    path(
        "family-links/<int:link_id>/revoke/",
        views.patient_family_link_revoke,
        name="patient_family_link_revoke",
    ),
]
