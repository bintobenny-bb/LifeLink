import json
import logging

from django.http import JsonResponse
from django.views.decorators.http import require_POST

from ai_assistant.services.gemini_service import (
    AIServiceUnavailable,
    generate_response,
)

logger = logging.getLogger(__name__)


@require_POST
def chat_api(request):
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
