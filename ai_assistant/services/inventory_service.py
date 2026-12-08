from inventory.models import BloodInventory


def get_available_inventory():
    """Return the stock the public AI assistant may mention."""
    return list(
        BloodInventory.objects.available().values(
            "blood_group",
            "component",
            "units_available",
            "hospital__hospital_name",
        )
    )
