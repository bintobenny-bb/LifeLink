import logging
import os

import requests
from django.utils import timezone

from .models import CommunicationDispatchLog

logger = logging.getLogger(__name__)


def _dispatch_to_gateway(*, channel, phone_number, message):
    """Send SMS or WhatsApp payload via configured webhook or safe local log backend."""
    provider = os.getenv("LIFELINK_SMS_PROVIDER", "log").strip().lower()
    webhook_env = (
        "LIFELINK_WHATSAPP_WEBHOOK_URL"
        if channel == CommunicationDispatchLog.Channel.WHATSAPP
        else "LIFELINK_SMS_WEBHOOK_URL"
    )
    webhook_url = os.getenv(webhook_env, "").strip()
    auth_token = os.getenv("LIFELINK_COMM_AUTH_TOKEN", "").strip()

    if provider == "webhook" and webhook_url:
        headers = {"Content-Type": "application/json"}
        if auth_token:
            headers["Authorization"] = f"Bearer {auth_token}"
        resp = requests.post(
            webhook_url,
            json={
                "channel": channel,
                "to": phone_number,
                "message": message,
                "sent_at": timezone.now().isoformat(),
            },
            headers=headers,
            timeout=10,
        )
        resp.raise_for_status()
        return "webhook"

    logger.info("LifeLink %s dispatch (log mode) to %s", channel, phone_number)
    return "log"


def send_donor_channel_message(*, donor, channel, message):
    """Send SMS or WhatsApp only if donor granted contact_consent and channel opt-in."""
    phone_number = (donor.user.phone_number or "").strip()
    opt_in = (
        bool(donor.whatsapp_opt_in)
        if channel == CommunicationDispatchLog.Channel.WHATSAPP
        else bool(donor.sms_opt_in)
    )

    if not donor.contact_consent or not opt_in:
        log = CommunicationDispatchLog.objects.create(
            recipient=donor.user,
            channel=channel,
            destination=phone_number,
            status=CommunicationDispatchLog.DeliveryStatus.SKIPPED_OPT_OUT,
            provider="none",
            reason="Donor has not opted in or contact_consent is disabled.",
        )
        return {"sent": False, "status": log.status, "log": log}

    if not phone_number:
        log = CommunicationDispatchLog.objects.create(
            recipient=donor.user,
            channel=channel,
            destination="",
            status=CommunicationDispatchLog.DeliveryStatus.FAILED,
            provider="none",
            reason="Donor phone number is missing.",
        )
        return {"sent": False, "status": log.status, "log": log}

    try:
        provider_used = _dispatch_to_gateway(
            channel=channel,
            phone_number=phone_number,
            message=message,
        )
    except Exception as exc:
        log = CommunicationDispatchLog.objects.create(
            recipient=donor.user,
            channel=channel,
            destination=phone_number,
            status=CommunicationDispatchLog.DeliveryStatus.FAILED,
            provider="webhook",
            reason=str(exc)[:255],
        )
        return {"sent": False, "status": log.status, "log": log}

    log = CommunicationDispatchLog.objects.create(
        recipient=donor.user,
        channel=channel,
        destination=phone_number,
        status=CommunicationDispatchLog.DeliveryStatus.SENT,
        provider=provider_used,
        reason="Dispatched successfully.",
    )
    return {"sent": True, "status": log.status, "log": log}


def dispatch_emergency_donor_channels(*, donor, message):
    """Dispatch emergency alert across opted-in SMS and WhatsApp channels."""
    results = {}
    for channel in (
        CommunicationDispatchLog.Channel.SMS,
        CommunicationDispatchLog.Channel.WHATSAPP,
    ):
        results[channel] = send_donor_channel_message(
            donor=donor,
            channel=channel,
            message=message,
        )
    return results
