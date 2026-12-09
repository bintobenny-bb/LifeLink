
from django.conf import settings
from django.db import models
from requests_app.models import BloodRequest


class Notification(models.Model):

    class NotificationType(models.TextChoices):
        BLOOD_REQUEST = "BLOOD_REQUEST", "Blood Request"
        EMERGENCY = "EMERGENCY", "Emergency Alert"
        REQUEST_UPDATE = "REQUEST_UPDATE", "Request Update"
        HOSPITAL_VERIFICATION = (
            "HOSPITAL_VERIFICATION",
            "Hospital Verification",
        )
        INVENTORY_ALERT = "INVENTORY_ALERT", "Inventory Alert"
        DONOR_ALERT = "DONOR_ALERT", "Donor Alert"
        DONATION_REMINDER = "DONATION_REMINDER", "Donation Reminder"
        DONATION_CAMP = "DONATION_CAMP", "Donation Camp Announcement"
        APPOINTMENT_REMINDER = (
            "APPOINTMENT_REMINDER",
            "Appointment Reminder",
        )
        SYSTEM = "SYSTEM", "System Notification"

    recipient = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="notifications"
    )

    notification_type = models.CharField(
        max_length=25,
        choices=NotificationType.choices,
        default=NotificationType.SYSTEM
    )

    title = models.CharField(max_length=200)
    message = models.TextField()

    related_request = models.ForeignKey(
        BloodRequest,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="notifications"
    )

    is_read = models.BooleanField(default=False)

    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.title} - {self.recipient.username}"


class CommunicationDispatchLog(models.Model):
    """Audit log for consent-gated SMS & WhatsApp emergency notifications."""

    class Channel(models.TextChoices):
        SMS = "SMS", "SMS"
        WHATSAPP = "WHATSAPP", "WhatsApp"

    class DeliveryStatus(models.TextChoices):
        SENT = "SENT", "Sent"
        SKIPPED_OPT_OUT = "SKIPPED_OPT_OUT", "Skipped (Opt-Out / No Consent)"
        FAILED = "FAILED", "Failed"

    recipient = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="communication_logs",
    )
    channel = models.CharField(max_length=16, choices=Channel.choices)
    destination = models.CharField(max_length=24, blank=True)
    status = models.CharField(max_length=24, choices=DeliveryStatus.choices)
    provider = models.CharField(max_length=32, default="log")
    reason = models.CharField(max_length=255, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "-id"]

    def __str__(self):
        return f"{self.channel} -> {self.recipient.username}: {self.status}"
