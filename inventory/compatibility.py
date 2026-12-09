from .models import BloodInventory

CLINICAL_COMPATIBILITY_NOTICE = (
    "ABO/Rh compatibility matching alone is not sufficient to authorize a "
    "transfusion. Final crossmatch compatibility testing and clinical "
    "authorization must remain with qualified hospital personnel."
)

# Donor blood groups accepted for a recipient blood group by component,
# ordered with exact group match first.
_COMPONENT_COMPATIBILITY = {
    BloodInventory.Component.RED_CELLS: {
        "O-": ["O-"],
        "O+": ["O+", "O-"],
        "A-": ["A-", "O-"],
        "A+": ["A+", "A-", "O+", "O-"],
        "B-": ["B-", "O-"],
        "B+": ["B+", "B-", "O+", "O-"],
        "AB-": ["AB-", "A-", "B-", "O-"],
        "AB+": ["AB+", "AB-", "A+", "A-", "B+", "B-", "O+", "O-"],
    },
    BloodInventory.Component.WHOLE_BLOOD: {
        "O-": ["O-"],
        "O+": ["O+", "O-"],
        "A-": ["A-"],
        "A+": ["A+", "A-"],
        "B-": ["B-"],
        "B+": ["B+", "B-"],
        "AB-": ["AB-"],
        "AB+": ["AB+", "AB-"],
    },
    BloodInventory.Component.PLASMA: {
        "O-": ["O-", "O+", "A-", "A+", "B-", "B+", "AB-", "AB+"],
        "O+": ["O+", "O-", "A+", "A-", "B+", "B-", "AB+", "AB-"],
        "A-": ["A-", "A+", "AB-", "AB+"],
        "A+": ["A+", "A-", "AB+", "AB-"],
        "B-": ["B-", "B+", "AB-", "AB+"],
        "B+": ["B+", "B-", "AB+", "AB-"],
        "AB-": ["AB-", "AB+"],
        "AB+": ["AB+", "AB-"],
    },
    BloodInventory.Component.PLATELETS: {
        "O-": ["O-", "A-", "B-", "AB-"],
        "O+": ["O+", "O-", "A+", "A-", "B+", "B-", "AB+", "AB-"],
        "A-": ["A-", "AB-"],
        "A+": ["A+", "A-", "AB+", "AB-"],
        "B-": ["B-", "AB-"],
        "B+": ["B+", "B-", "AB+", "AB-"],
        "AB-": ["AB-"],
        "AB+": ["AB+", "AB-"],
    },
    BloodInventory.Component.CRYOPRECIPITATE: {
        "O-": ["O-", "O+", "A-", "A+", "B-", "B+", "AB-", "AB+"],
        "O+": ["O+", "O-", "A+", "A-", "B+", "B-", "AB+", "AB-"],
        "A-": ["A-", "A+", "AB-", "AB+"],
        "A+": ["A+", "A-", "AB+", "AB-"],
        "B-": ["B-", "B+", "AB-", "AB+"],
        "B+": ["B+", "B-", "AB+", "AB-"],
        "AB-": ["AB-", "AB+"],
        "AB+": ["AB+", "AB-"],
    },
}


def get_compatible_donor_blood_groups(recipient_blood_group, component):
    """Return compatible donor blood groups for a recipient and blood component."""
    component_map = _COMPONENT_COMPATIBILITY.get(component)
    if not component_map:
        return [recipient_blood_group]
    return list(component_map.get(recipient_blood_group, [recipient_blood_group]))


def is_component_blood_compatible(
    *,
    donor_blood_group,
    donor_component,
    recipient_blood_group,
    recipient_component,
):
    """Check whether a donor unit is component-identical and ABO/Rh-compatible."""
    if donor_component != recipient_component:
        return False, "INCOMPATIBLE"

    compatible = get_compatible_donor_blood_groups(
        recipient_blood_group, recipient_component
    )
    if donor_blood_group not in compatible:
        return False, "INCOMPATIBLE"

    if donor_blood_group == recipient_blood_group:
        return True, "EXACT"
    return True, "COMPATIBLE"
