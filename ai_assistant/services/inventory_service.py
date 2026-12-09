from django.db.models import F, Sum

from inventory.models import BloodInventory


def get_available_inventory():
    """Return net unreserved stock the public AI assistant may mention."""
    return list(
        BloodInventory.objects.available()
        .values("blood_group", "component", "hospital__hospital_name")
        .annotate(units_available=Sum(F("units_available") - F("units_reserved")))
        .filter(units_available__gt=0)
        .order_by("hospital__hospital_name", "blood_group", "component")
    )
