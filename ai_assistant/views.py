import json
import logging

from django.conf import settings
from django.http import JsonResponse
from django.views.decorators.http import require_POST

from accounts.audit import record_audit_event
from accounts.models import AuditLog
from accounts.rate_limit import check_rate_limit, get_client_ip
from ai_assistant.services.gemini_service import (
    AIServiceUnavailable,
    generate_response,
)

logger = logging.getLogger(__name__)


@require_POST
def chat_api(request):
    ip = get_client_ip(request) or "unknown"
    actor_part = (
        f"u{request.user.pk}"
        if getattr(request, "user", None) is not None and request.user.is_authenticated
        else "anon"
    )
    allowed, _ = check_rate_limit(
        scope="ai_chat",
        identifier=f"{ip}:{actor_part}",
        limit=getattr(settings, "LIFELINK_AI_RATE_LIMIT", 20),
        window_seconds=getattr(settings, "LIFELINK_AI_RATE_WINDOW_SECONDS", 60),
        increment=True,
    )
    if not allowed:
        record_audit_event(
            request=request,
            action=AuditLog.ActionType.AI_RATE_LIMITED,
            target_model="AI",
            details="AI endpoint rate limit exceeded.",
        )
        return JsonResponse(
            {
                "success": False,
                "error": "Too many AI requests. Please wait a moment before trying again.",
            },
            status=429,
        )

    try:
        data = json.loads(request.body)
    except (json.JSONDecodeError, UnicodeDecodeError):
        return JsonResponse(
            {"error": "Invalid JSON request."},
            status=400
        )

    if not isinstance(data, dict):
        return JsonResponse(
            {"error": "The request body must be a JSON object."},
            status=400,
        )

    message = data.get("message")
    if not isinstance(message, str) or not message.strip():
        return JsonResponse(
            {"error": "Message cannot be empty."},
            status=400,
        )

    message = message.strip()
    if len(message) > 2000:
        return JsonResponse(
            {"error": "Message is too long. Maximum 2000 characters."},
            status=400,
        )

    try:
        ai_response = generate_response(message)
    except AIServiceUnavailable:
        logger.exception("LifeLink AI service request failed.")
        return JsonResponse(
            {
                "success": False,
                "error": "LifeLink AI is temporarily unavailable.",
            },
            status=503,
        )

    return JsonResponse({
        "success": True,
        "message": message,
        "response": ai_response,
    })
