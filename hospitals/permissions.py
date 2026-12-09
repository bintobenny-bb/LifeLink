from functools import wraps

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import HttpResponseForbidden
from django.shortcuts import redirect, render

from accounts.models import User
from .models import HospitalProfile, HospitalStaffMembership

ROLE_PERMISSIONS = {
    HospitalStaffMembership.StaffRole.HOSPITAL_ADMIN: frozenset({
        "view_dashboard",
        "manage_staff",
        "manage_inventory",
        "update_testing",
        "manage_requests",
        "manage_emergencies",
        "manage_transfers",
        "find_donors",
        "manage_camps",
        "manage_appointments",
        "intake_donations",
        "verify_donations",
    }),
    HospitalStaffMembership.StaffRole.MEDICAL_OFFICER: frozenset({
        "view_dashboard",
        "update_testing",
        "manage_requests",
        "manage_emergencies",
        "manage_transfers",
        "find_donors",
        "manage_camps",
        "manage_appointments",
        "intake_donations",
        "verify_donations",
    }),
    HospitalStaffMembership.StaffRole.LAB_TECHNICIAN: frozenset({
        "view_dashboard",
        "manage_inventory",
        "update_testing",
        "intake_donations",
    }),
    HospitalStaffMembership.StaffRole.ISSUE_OFFICER: frozenset({
        "view_dashboard",
        "manage_inventory",
        "manage_requests",
        "manage_emergencies",
        "manage_transfers",
        "find_donors",
    }),
    HospitalStaffMembership.StaffRole.CAMP_COORDINATOR: frozenset({
        "view_dashboard",
        "find_donors",
        "manage_emergencies",
        "manage_camps",
        "manage_appointments",
        "intake_donations",
    }),
}


def resolve_hospital_access(user):
    """Resolve hospital profile, active staff role, and permission set for a user."""
    if not getattr(user, "is_authenticated", False) or user.role != User.Role.HOSPITAL:
        return None, None, "", set(), None

    primary_hospital = HospitalProfile.objects.filter(user=user).first()
    if primary_hospital is not None:
        role = HospitalStaffMembership.StaffRole.HOSPITAL_ADMIN
        return (
            primary_hospital,
            role,
            "Hospital Administrator (Owner)",
            set(ROLE_PERMISSIONS[role]),
            None,
        )

    membership = (
        HospitalStaffMembership.objects.select_related("hospital")
        .filter(user=user, is_active=True)
        .first()
    )
    if membership is None or not user.is_active:
        return None, None, "", set(), None

    perms = set(ROLE_PERMISSIONS.get(membership.staff_role, ()))
    return (
        membership.hospital,
        membership.staff_role,
        membership.get_staff_role_display(),
        perms,
        membership,
    )


def hospital_permission_required(permission_name=None):
    """Ensure the user is a verified hospital owner or active permitted staff member."""

    def decorator(view_func):
        @wraps(view_func)
        def wrapped_view(request, *args, **kwargs):
            if request.user.role != User.Role.HOSPITAL:
                messages.error(
                    request,
                    "You are not authorized to access this page.",
                )
                return redirect("home")

            hospital, staff_role, role_label, perms, membership = (
                resolve_hospital_access(request.user)
            )
            if hospital is None:
                messages.error(
                    request,
                    "Your hospital account is inactive or lacks an assigned hospital profile.",
                )
                return redirect("home")

            if (
                hospital.verification_status
                != HospitalProfile.VerificationStatus.VERIFIED
            ):
                return render(
                    request,
                    "hospitals/pending_verification.html",
                    {"hospital": hospital},
                )

            if permission_name and permission_name not in perms:
                return HttpResponseForbidden(
                    "Your hospital staff role is not permitted to perform this action."
                )

            request.hospital_profile = hospital
            request.hospital_staff_role = staff_role
            request.hospital_staff_role_label = role_label
            request.hospital_permissions = perms
            request.hospital_staff_membership = membership
            return view_func(request, *args, **kwargs)

        return login_required(wrapped_view)

    return decorator
