import math
from collections import defaultdict

from django.db.models import Q, Sum

from hospitals.models import HospitalProfile
from inventory.models import FREE_UNITS_EXPRESSION, BloodInventory


def haversine_km(lat1, lon1, lat2, lon2):
    """Calculate great-circle distance in kilometers between two coordinates."""
    if lat1 is None or lon1 is None or lat2 is None or lon2 is None:
        return None

    lat1_rad = math.radians(float(lat1))
    lon1_rad = math.radians(float(lon1))
    lat2_rad = math.radians(float(lat2))
    lon2_rad = math.radians(float(lon2))

    dlat = lat2_rad - lat1_rad
    dlon = lon2_rad - lon1_rad

    a = (
        math.sin(dlat / 2) ** 2
        + math.cos(lat1_rad) * math.cos(lat2_rad) * math.sin(dlon / 2) ** 2
    )
    c = 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))
    return round(6371.0 * c, 1)


def estimate_route_distance_and_eta(lat1, lon1, lat2, lon2):
    """Estimate road route distance (km) and driving ETA (minutes) from coordinates."""
    straight_km = haversine_km(lat1, lon1, lat2, lon2)
    if straight_km is None:
        return None, None
    route_km = round(straight_km * 1.25, 1)
    eta_minutes = max(1, int(round((route_km / 35.0) * 60.0)))
    return route_km, eta_minutes


def discover_hospitals_with_inventory(
    *,
    blood_group="",
    component="",
    search_query="",
    origin_lat=None,
    origin_lng=None,
):
    """Return verified hospitals with public stock summaries and distances."""
    available_stock = BloodInventory.objects.available()
    if blood_group:
        available_stock = available_stock.filter(blood_group=blood_group)
    if component:
        available_stock = available_stock.filter(component=component)

    grouped_stock = (
        available_stock.values("hospital_id", "blood_group", "component")
        .annotate(units=Sum(FREE_UNITS_EXPRESSION))
        .order_by("blood_group", "component")
    )

    blood_group_labels = dict(BloodInventory.BloodGroup.choices)
    component_labels = dict(BloodInventory.Component.choices)

    stock_by_hospital = defaultdict(
        lambda: {
            "total_units": 0,
            "blood_groups": set(),
            "components": set(),
            "items": [],
        }
    )

    for row in grouped_stock:
        units = row["units"] or 0
        if units <= 0:
            continue
        entry = stock_by_hospital[row["hospital_id"]]
        entry["total_units"] += units
        entry["blood_groups"].add(row["blood_group"])
        entry["components"].add(
            component_labels.get(row["component"], row["component"])
        )
        entry["items"].append({
            "blood_group": row["blood_group"],
            "blood_group_label": blood_group_labels.get(
                row["blood_group"], row["blood_group"]
            ),
            "component": row["component"],
            "component_label": component_labels.get(
                row["component"], row["component"]
            ),
            "units": units,
        })

    hospitals = HospitalProfile.objects.filter(
        verification_status=HospitalProfile.VerificationStatus.VERIFIED
    )
    if blood_group or component:
        hospitals = hospitals.filter(id__in=stock_by_hospital.keys())

    if search_query:
        hospitals = hospitals.filter(
            Q(hospital_name__icontains=search_query)
            | Q(city__icontains=search_query)
            | Q(district__icontains=search_query)
            | Q(state__icontains=search_query)
        )

    results = []
    for hospital in hospitals:
        stock = stock_by_hospital.get(hospital.id)
        distance_km = haversine_km(
            origin_lat,
            origin_lng,
            hospital.latitude,
            hospital.longitude,
        )
        route_km, eta_minutes = estimate_route_distance_and_eta(
            origin_lat,
            origin_lng,
            hospital.latitude,
            hospital.longitude,
        )
        stock_by_group = {}
        if stock:
            for item in stock["items"]:
                bg = item["blood_group"]
                stock_by_group[bg] = stock_by_group.get(bg, 0) + item["units"]

        results.append({
            "id": hospital.id,
            "hospital_name": hospital.hospital_name,
            "hospital_type": hospital.get_hospital_type_display(),
            "address": hospital.address,
            "city": hospital.city,
            "district": hospital.district,
            "state": hospital.state,
            "postal_code": hospital.postal_code,
            "contact_person": hospital.contact_person,
            "contact_phone": hospital.contact_phone,
            "contact_email": hospital.contact_email,
            "latitude": float(hospital.latitude)
            if hospital.latitude is not None
            else None,
            "longitude": float(hospital.longitude)
            if hospital.longitude is not None
            else None,
            "distance_km": distance_km,
            "route_km": route_km,
            "eta_minutes": eta_minutes,
            "total_units": stock["total_units"] if stock else 0,
            "stock_by_group": stock_by_group,
            "available_blood_groups": sorted(stock["blood_groups"])
            if stock
            else [],
            "available_components": sorted(stock["components"])
            if stock
            else [],
            "stock_items": stock["items"] if stock else [],
        })

    results.sort(
        key=lambda item: (
            item["route_km"] is None,
            item["route_km"] if item["route_km"] is not None else 0.0,
            -item["total_units"],
            item["hospital_name"].lower(),
        )
    )
    return results
