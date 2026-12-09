from .models import AuditLog
from .rate_limit import get_client_ip


def record_audit_event(
    *,
    request=None,
    actor=None,
    action,
    target_model="",
    target_id="",
    details="",
):
    """Persist a security or clinical audit event safely."""
    resolved_actor = actor
    if (
        resolved_actor is None
        and request is not None
        and getattr(request, "user", None) is not None
        and request.user.is_authenticated
    ):
        resolved_actor = request.user

    ip_address = get_client_ip(request) if request is not None else None
    return AuditLog.objects.create(
        actor=resolved_actor,
        action=action,
        target_model=str(target_model or "")[:60],
        target_id=str(target_id or "")[:60],
        ip_address=ip_address,
        details=str(details or ""),
    )
