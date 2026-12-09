
from django.conf import settings
from django.db import models
from django.core.validators import MinValueValidator
from django.core.exceptions import ValidationError

from patients.models import PatientProfile
from hospitals.models import HospitalProfile


class BloodRequest(models.Model):

    class BloodGroup(models.TextChoices):
        A_POSITIVE = "A+", "A Positive"
        A_NEGATIVE = "A-", "A Negative"
        B_POSITIVE = "B+", "B Positive"
        B_NEGATIVE = "B-", "B Negative"
        AB_POSITIVE = "AB+", "AB Positive"
        AB_NEGATIVE = "AB-", "AB Negative"
        O_POSITIVE = "O+", "O Positive"
        O_NEGATIVE = "O-", "O Negative"

    class Component(models.TextChoices):
        WHOLE_BLOOD = "WHOLE_BLOOD", "Whole Blood"
        RED_CELLS = "RED_CELLS", "Red Blood Cells"
        PLASMA = "PLASMA", "Plasma"
        PLATELETS = "PLATELETS", "Platelets"
        CRYOPRECIPITATE = "CRYOPRECIPITATE", "Cryoprecipitate"

    class Priority(models.TextChoices):
        NORMAL = "NORMAL", "Normal"
        URGENT = "URGENT", "Urgent"
        EMERGENCY = "EMERGENCY", "Emergency"

    class RequestStatus(models.TextChoices):
        PENDING = "PENDING", "Pending"
        UNDER_REVIEW = "UNDER_REVIEW", "Under Review"
        APPROVED = "APPROVED", "Approved"
        PARTIALLY_FULFILLED = "PARTIALLY_FULFILLED", "Partially Fulfilled"
        FULFILLED = "FULFILLED", "Fulfilled"
        REJECTED = "REJECTED", "Rejected"
        CANCELLED = "CANCELLED", "Cancelled"

    request_number = models.CharField(
        max_length=30,
        unique=True,
        editable=False
    )

    requested_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="blood_requests"
    )

    patient = models.ForeignKey(
        PatientProfile,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="blood_requests"
    )

    requesting_hospital = models.ForeignKey(
        HospitalProfile,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="blood_requests"
    )

    blood_group = models.CharField(
        max_length=3,
        choices=BloodGroup.choices
    )

    component = models.CharField(
        max_length=20,
        choices=Component.choices
    )

    units_required = models.PositiveIntegerField(
        validators=[MinValueValidator(1)]
    )

    priority = models.CharField(
        max_length=15,
        choices=Priority.choices,
        default=Priority.NORMAL
    )

    required_by = models.DateTimeField()

    reason = models.TextField()

    additional_info = models.TextField(blank=True, default="")

    status = models.CharField(
        max_length=25,
        choices=RequestStatus.choices,
        default=RequestStatus.PENDING
    )

    admin_notes = models.TextField(blank=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def clean(self):
        super().clean()

        if not self.patient and not self.requesting_hospital:
            raise ValidationError(
                "A patient or requesting hospital must be specified."
            )

        if self.units_required is not None and self.units_required < 1:
            raise ValidationError({
                "units_required": "At least one unit must be requested."
            })

    def save(self, *args, **kwargs):
        if not self.request_number:
            from uuid import uuid4
            self.request_number = f"LL-{uuid4().hex[:12].upper()}"

        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.request_number} - {self.blood_group}"


OPEN_REQUEST_STATUSES = (
    BloodRequest.RequestStatus.PENDING,
    BloodRequest.RequestStatus.UNDER_REVIEW,
    BloodRequest.RequestStatus.APPROVED,
    BloodRequest.RequestStatus.PARTIALLY_FULFILLED,
)


class EmergencyBroadcast(models.Model):
    """Coordinates urgent multi-hospital and donor mobilization for a BloodRequest."""

    class EscalationLevel(models.TextChoices):
        LEVEL_1_LOCAL = "LEVEL_1_LOCAL", "Tier 1: Local Hospital & Area (25 km)"
        LEVEL_2_DISTRICT = (
            "LEVEL_2_DISTRICT",
            "Tier 2: Regional Hospital Network (75 km)",
        )
        LEVEL_3_CRITICAL = (
            "LEVEL_3_CRITICAL",
            "Tier 3: Critical Wide-Area Broadcast (200 km)",
        )

    class BroadcastStatus(models.TextChoices):
        ACTIVE = "ACTIVE", "Active Broadcast"
        CLAIMED = "CLAIMED", "Hospital Committed"
        RESOLVED = "RESOLVED", "Resolved"
        CLOSED = "CLOSED", "Closed"

    blood_request = models.OneToOneField(
        BloodRequest,
        on_delete=models.CASCADE,
        related_name="emergency_broadcast",
    )
    initiated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="initiated_emergency_broadcasts",
    )
    escalation_level = models.CharField(
        max_length=25,
        choices=EscalationLevel.choices,
        default=EscalationLevel.LEVEL_1_LOCAL,
    )
    status = models.CharField(
        max_length=20,
        choices=BroadcastStatus.choices,
        default=BroadcastStatus.ACTIVE,
    )
    search_radius_km = models.PositiveIntegerField(default=25)
    escalated_count = models.PositiveIntegerField(default=0)
    last_escalated_at = models.DateTimeField(null=True, blank=True)
    last_donor_wave_at = models.DateTimeField(null=True, blank=True)
    notes = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at", "-id"]

    def __str__(self):
        return (
            f"Broadcast {self.blood_request.request_number} "
            f"({self.get_escalation_level_display()})"
        )


class EmergencyHospitalTarget(models.Model):
    """Tracks each verified hospital notified in an EmergencyBroadcast and its response."""

    class ResponseStatus(models.TextChoices):
        PENDING = "PENDING", "Awaiting Response"
        ACCEPTED = "ACCEPTED", "Hospital Accepted"
        DECLINED = "DECLINED", "Declined"
        INSUFFICIENT_STOCK = "INSUFFICIENT_STOCK", "Insufficient Stock"

    broadcast = models.ForeignKey(
        EmergencyBroadcast,
        on_delete=models.CASCADE,
        related_name="hospital_targets",
    )
    hospital = models.ForeignKey(
        HospitalProfile,
        on_delete=models.CASCADE,
        related_name="emergency_broadcast_targets",
    )
    notification = models.ForeignKey(
        "notifications.Notification",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
    )
    distance_km = models.DecimalField(
        max_digits=7,
        decimal_places=1,
        null=True,
        blank=True,
    )
    matching_available_units = models.PositiveIntegerField(default=0)
    response_status = models.CharField(
        max_length=25,
        choices=ResponseStatus.choices,
        default=ResponseStatus.PENDING,
    )
    response_note = models.CharField(max_length=255, blank=True)
    responded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="hospital_emergency_responses",
    )
    responded_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        constraints = [
            models.UniqueConstraint(
                fields=["broadcast", "hospital"],
                name="unique_emergency_broadcast_hospital",
            )
        ]

    def __str__(self):
        return (
            f"{self.broadcast.blood_request.request_number} -> "
            f"{self.hospital.hospital_name} ({self.response_status})"
        )


class EmergencyActivityLog(models.Model):
    """Chronological emergency broadcast audit log across escalations & responses."""

    class EventType(models.TextChoices):
        BROADCAST_STARTED = "BROADCAST_STARTED", "Broadcast Started"
        HOSPITALS_NOTIFIED = "HOSPITALS_NOTIFIED", "Hospitals Notified"
        DONORS_ALERTED = "DONORS_ALERTED", "Eligible Donors Alerted"
        HOSPITAL_RESPONDED = "HOSPITAL_RESPONDED", "Hospital Responded"
        DONOR_RESPONDED = "DONOR_RESPONDED", "Donor Responded"
        ESCALATED = "ESCALATED", "Broadcast Escalated"
        RESOLVED = "RESOLVED", "Broadcast Resolved"

    broadcast = models.ForeignKey(
        EmergencyBroadcast,
        on_delete=models.CASCADE,
        related_name="activity_logs",
    )
    event_type = models.CharField(
        max_length=30,
        choices=EventType.choices,
    )
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="emergency_activity_logs",
    )
    summary = models.CharField(max_length=255)
    details = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "-id"]

    def __str__(self):
        return f"{self.broadcast.blood_request.request_number}: {self.summary}"
