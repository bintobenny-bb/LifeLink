from django.urls import path
from . import api_v1

urlpatterns = [
    path("inventory/", api_v1.api_v1_inventory, name="api_v1_inventory"),
    path("units/", api_v1.api_v1_units, name="api_v1_units"),
    path("units/<str:unit_code>/tti/", api_v1.api_v1_unit_tti, name="api_v1_unit_tti"),
    path("requests/", api_v1.api_v1_requests, name="api_v1_requests"),
]
