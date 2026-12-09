from .permissions import resolve_hospital_access


def hospital_portal_permissions(request):
    """Expose resolved hospital permissions and staff role to hospital portal templates."""
    user = getattr(request, "user", None)
    if not getattr(user, "is_authenticated", False):
        return {}

    hospital, staff_role, role_label, perms, membership = resolve_hospital_access(
        user
    )
    if hospital is None:
        return {}

    return {
        "hospital_permissions": perms,
        "hospital_staff_role": staff_role,
        "hospital_staff_role_label": role_label,
        "hospital_staff_membership": membership,
    }
