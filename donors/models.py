
import uuid

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.utils import timezone


class DonorProfile(models.Model):

    class BloodGroup(models.TextChoices):
        A_POSITIVE = "A+", "A Positive"
        A_NEGATIVE = "A-", "A Negative"
        B_POSITIVE = "B+", "B Positive"
        B_NEGATIVE = "B-", "B Negative"
        AB_POSITIVE = "AB+", "AB Positive"
        AB_NEGATIVE = "AB-", "AB Negative"
        O_POSITIVE = "O+", "O Positive"
        O_NEGATIVE = "O-", "O Negative"

    class Gender(models.TextChoices):
        MALE = "MALE", "Male"
        FEMALE = "FEMALE", "Female"
        OTHER = "OTHER", "Other"
        PREFER_NOT_TO_SAY = "PREFER_NOT_TO_SAY", "Prefer not to say"

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="donor_profile"
    )

    date_of_birth = models.DateField()
    gender = models.CharField(
        max_length=20,
        choices=Gender.choices
    )

    blood_group = models.CharField(
        max_length=3,
        choices=BloodGroup.choices
    )

    address = models.TextField()
    city = models.CharField(max_length=100)
    district = models.CharField(max_length=100)
    state = models.CharField(max_length=100)
    postal_code = models.CharField(max_length=10)

    is_available = models.BooleanField(default=False)
    availability_updated_at = models.DateTimeField(
        null=True,
        blank=True,
    )

    contact_consent = models.BooleanField(default=False)
    location_sharing_consent = models.BooleanField(default=False)
    public_recognition_opt_in = models.BooleanField(default=False)
    sms_opt_in = models.BooleanField(default=False)
    whatsapp_opt_in = models.BooleanField(default=False)

    latitude = models.DecimalField(
        max_digits=9,
        decimal_places=6,
        null=True,
        blank=True,
    )
    longitude = models.DecimalField(
        max_digits=9,
        decimal_places=6,
        null=True,
        blank=True,
    )

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"{self.user.username} - {self.blood_group}"


class DonationRecord(models.Model):
    """Tracks an individual donor's blood or component donation and certificate."""

    class DonationType(models.TextChoices):
        WHOLE_BLOOD = "WHOLE_BLOOD", "Whole Blood"
        RED_CELLS = "RED_CELLS", "Red Blood Cells (Double Red)"
        PLASMA = "PLASMA", "Plasma (Plasmapheresis)"
        PLATELETS = "PLATELETS", "Platelets (Plateletpheresis)"

    class VerificationStatus(models.TextChoices):
        PENDING = "PENDING", "Pending Verification"
        VERIFIED = "VERIFIED", "Verified"
        DEFERRED = "DEFERRED", "Deferred"
        REJECTED = "REJECTED", "Rejected"

    donor = models.ForeignKey(
        DonorProfile,
        on_delete=models.CASCADE,
        related_name="donation_records",
    )
    hospital = models.ForeignKey(
        "hospitals.HospitalProfile",
        on_delete=models.PROTECT,
        related_name="donation_records",
    )
    donation_date = models.DateField()
    donation_type = models.CharField(
        max_length=20,
        choices=DonationType.choices,
        default=DonationType.WHOLE_BLOOD,
    )
    units_donated = models.PositiveIntegerField(default=1)
    verification_status = models.CharField(
        max_length=20,
        choices=VerificationStatus.choices,
        default=VerificationStatus.PENDING,
    )
    deferral_days = models.PositiveIntegerField(
        default=0,
        help_text="Additional medical deferral period (days) beyond standard guideline intervals.",
    )
    deferral_reason = models.CharField(max_length=255, blank=True)
    certificate_number = models.CharField(
        max_length=40,
        unique=True,
        blank=True,
        null=True,
    )
    verification_token = models.CharField(
        max_length=64,
        unique=True,
        blank=True,
        null=True,
    )
    certificate_issued_at = models.DateTimeField(null=True, blank=True)
    collection_datetime = models.DateTimeField(null=True, blank=True)
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="recorded_donations",
    )
    verified_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="verified_donations",
    )
    verified_at = models.DateTimeField(null=True, blank=True)
    rejection_reason = models.CharField(max_length=255, blank=True)
    appointment = models.OneToOneField(
        "DonationAppointment",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="donation_record",
    )
    camp_registration = models.OneToOneField(
        "CampRegistration",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="donation_record",
    )
    notes = models.TextField(blank=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-donation_date", "-id"]

    @property
    def is_certificate_available(self):
        return (
            self.verification_status == self.VerificationStatus.VERIFIED
            and bool(self.certificate_number)
        )

    def _generate_certificate_number(self):
        date_part = (
            self.donation_date or timezone.localdate()
        ).strftime("%Y%m%d")
        return f"LL-CERT-{date_part}-{uuid.uuid4().hex[:6].upper()}"

    def save(self, *args, **kwargs):
        if self.verification_status == self.VerificationStatus.VERIFIED:
            if not self.certificate_number:
                self.certificate_number = self._generate_certificate_number()
            if not self.verification_token:
                self.verification_token = uuid.uuid4().hex
            if self.certificate_issued_at is None:
                self.certificate_issued_at = timezone.now()
        super().save(*args, **kwargs)

    def __str__(self):
        return (
            f"{self.donor.user.username} - {self.get_donation_type_display()} "
            f"({self.donation_date})"
        )


class DonorAlert(models.Model):
    """Tracks consent-aware emergency blood alerts sent to a donor by a hospital."""

    class ResponseStatus(models.TextChoices):
        PENDING = "PENDING", "Awaiting Response"
        ACCEPTED = "ACCEPTED", "Accepted"
        DECLINED = "DECLINED", "Declined"
        EXPIRED = "EXPIRED", "Expired"

    hospital = models.ForeignKey(
        "hospitals.HospitalProfile",
        on_delete=models.CASCADE,
        related_name="donor_alerts",
    )
    donor = models.ForeignKey(
        DonorProfile,
        on_delete=models.CASCADE,
        related_name="emergency_alerts",
    )
    blood_request = models.ForeignKey(
        "requests_app.BloodRequest",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="donor_alerts",
    )
    notification = models.ForeignKey(
        "notifications.Notification",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="donor_alerts",
    )
    sent_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="sent_donor_alerts",
    )
    message = models.TextField()
    response_status = models.CharField(
        max_length=20,
        choices=ResponseStatus.choices,
        default=ResponseStatus.PENDING,
    )
    response_note = models.CharField(max_length=255, blank=True)
    responded_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at", "-id"]

    def __str__(self):
        return (
            f"Alert {self.hospital.hospital_name} -> {self.donor.user.username} "
            f"({self.response_status})"
        )


class DonationCamp(models.Model):
    """Voluntary blood donation camp published by a verified hospital."""

    class CampStatus(models.TextChoices):
        UPCOMING = "UPCOMING", "Upcoming"
        ONGOING = "ONGOING", "Ongoing"
        COMPLETED = "COMPLETED", "Completed"
        CANCELLED = "CANCELLED", "Cancelled"

    hospital = models.ForeignKey(
        "hospitals.HospitalProfile",
        on_delete=models.CASCADE,
        related_name="donation_camps",
    )
    title = models.CharField(max_length=180)
    description = models.TextField(blank=True)
    venue = models.CharField(max_length=255)
    city = models.CharField(max_length=100)
    district = models.CharField(max_length=100)
    state = models.CharField(max_length=100)
    latitude = models.DecimalField(
        max_digits=9,
        decimal_places=6,
        null=True,
        blank=True,
    )
    longitude = models.DecimalField(
        max_digits=9,
        decimal_places=6,
        null=True,
        blank=True,
    )
    camp_date = models.DateField()
    start_time = models.TimeField()
    end_time = models.TimeField()
    capacity = models.PositiveIntegerField(default=50)
    status = models.CharField(
        max_length=20,
        choices=CampStatus.choices,
        default=CampStatus.UPCOMING,
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["camp_date", "start_time", "id"]

    @property
    def registered_count(self):
        return self.registrations.exclude(
            status=CampRegistration.RegistrationStatus.CANCELLED
        ).count()

    @property
    def remaining_spots(self):
        return max(0, self.capacity - self.registered_count)

    def __str__(self):
        return f"{self.title} ({self.camp_date})"


class CampRegistration(models.Model):
    """Tracks donor registration and attendance for a DonationCamp."""

    class RegistrationStatus(models.TextChoices):
        REGISTERED = "REGISTERED", "Registered"
        ATTENDED = "ATTENDED", "Attended"
        CANCELLED = "CANCELLED", "Cancelled"

    camp = models.ForeignKey(
        DonationCamp,
        on_delete=models.CASCADE,
        related_name="registrations",
    )
    donor = models.ForeignKey(
        DonorProfile,
        on_delete=models.CASCADE,
        related_name="camp_registrations",
    )
    status = models.CharField(
        max_length=20,
        choices=RegistrationStatus.choices,
        default=RegistrationStatus.REGISTERED,
    )
    notes = models.CharField(max_length=255, blank=True)
    registered_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-registered_at", "-id"]
        constraints = [
            models.UniqueConstraint(
                fields=["camp", "donor"],
                name="unique_donor_camp_registration",
            )
        ]

    def __str__(self):
        return f"{self.donor.user.username} -> {self.camp.title} ({self.status})"


class DonationAppointment(models.Model):
    """Donor booking at a verified hospital blood bank with fixed daily time slots."""

    class TimeSlot(models.TextChoices):
        SLOT_09 = "09:00-10:00", "09:00 AM - 10:00 AM"
        SLOT_10 = "10:00-11:00", "10:00 AM - 11:00 AM"
        SLOT_11 = "11:00-12:00", "11:00 AM - 12:00 PM"
        SLOT_14 = "14:00-15:00", "02:00 PM - 03:00 PM"
        SLOT_15 = "15:00-16:00", "03:00 PM - 04:00 PM"

    class AppointmentStatus(models.TextChoices):
        BOOKED = "BOOKED", "Booked"
        COMPLETED = "COMPLETED", "Completed"
        CANCELLED = "CANCELLED", "Cancelled"

    donor = models.ForeignKey(
        DonorProfile,
        on_delete=models.CASCADE,
        related_name="appointments",
    )
    hospital = models.ForeignKey(
        "hospitals.HospitalProfile",
        on_delete=models.CASCADE,
        related_name="donation_appointments",
    )
    appointment_date = models.DateField()
    time_slot = models.CharField(
        max_length=20,
        choices=TimeSlot.choices,
    )
    donation_type = models.CharField(
        max_length=20,
        choices=DonationRecord.DonationType.choices,
        default=DonationRecord.DonationType.WHOLE_BLOOD,
    )
    status = models.CharField(
        max_length=20,
        choices=AppointmentStatus.choices,
        default=AppointmentStatus.BOOKED,
    )
    notes = models.CharField(max_length=255, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["appointment_date", "time_slot", "id"]

    def __str__(self):
        return (
            f"{self.donor.user.username} @ {self.hospital.hospital_name} "
            f"({self.appointment_date} {self.time_slot})"
        )


class CreditTransaction(models.Model):
    """Immutable non-monetary donor recognition ledger (VNRBD-compliant)."""

    class TransactionType(models.TextChoices):
        EARNED = "EARNED", "Earned"
        REDEEMED = "REDEEMED", "Redeemed (Non-Monetary)"
        EXPIRED = "EXPIRED", "Expired"
        REVERSED = "REVERSED", "Reversed"

    donor = models.ForeignKey(
        DonorProfile,
        on_delete=models.CASCADE,
        related_name="credit_transactions",
    )
    transaction_type = models.CharField(
        max_length=20,
        choices=TransactionType.choices,
    )
    amount = models.IntegerField(
        help_text="Positive for Earned; negative for Expired, Reversed, or non-monetary Redeemed."
    )
    donation_record = models.ForeignKey(
        DonationRecord,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="credit_transactions",
    )
    related_transaction = models.ForeignKey(
        "self",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="child_transactions",
    )
    expires_at = models.DateField(null=True, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="created_credit_transactions",
    )
    description = models.CharField(max_length=255)
    is_non_monetary = models.BooleanField(default=True, editable=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "-id"]

    def clean(self):
        if self.amount == 0:
            raise ValidationError("Credit transaction amount cannot be zero.")
        if self.transaction_type == self.TransactionType.EARNED and self.amount <= 0:
            raise ValidationError("Earned credit transactions must have a positive amount.")
        if (
            self.transaction_type
            in {
                self.TransactionType.REDEEMED,
                self.TransactionType.EXPIRED,
                self.TransactionType.REVERSED,
            }
            and self.amount >= 0
        ):
            raise ValidationError(
                "Redeemed, Expired, and Reversed transactions must have a negative amount."
            )

    def save(self, *args, **kwargs):
        if self.pk is not None:
            raise ValidationError(
                "CreditTransaction ledger entries are immutable and cannot be modified."
            )
        self.is_non_monetary = True
        self.full_clean()
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError(
            "CreditTransaction ledger entries are immutable and cannot be deleted."
        )

    def __str__(self):
        return f"{self.donor.user.username}: {self.transaction_type} ({self.amount:+d})"


class FamilyLink(models.Model):
    """Consented, hospital-verified donor-to-patient family relationship."""

    class RelationshipType(models.TextChoices):
        PARENT = "PARENT", "Parent"
        SPOUSE = "SPOUSE", "Spouse"
        CHILD = "CHILD", "Child"
        SIBLING = "SIBLING", "Sibling"
        OTHER = "OTHER", "Other Relative"

    class LinkStatus(models.TextChoices):
        PENDING_CONSENT = "PENDING_CONSENT", "Awaiting Mutual Consent"
        PENDING_VERIFICATION = "PENDING_VERIFICATION", "Pending Hospital Verification"
        APPROVED = "APPROVED", "Approved"
        REJECTED = "REJECTED", "Rejected"
        REVOKED = "REVOKED", "Revoked"

    donor = models.ForeignKey(
        DonorProfile,
        on_delete=models.CASCADE,
        related_name="family_links",
    )
    patient = models.ForeignKey(
        "patients.PatientProfile",
        on_delete=models.CASCADE,
        related_name="family_links",
    )
    relationship = models.CharField(
        max_length=20,
        choices=RelationshipType.choices,
    )
    status = models.CharField(
        max_length=24,
        choices=LinkStatus.choices,
        default=LinkStatus.PENDING_CONSENT,
    )
    donor_consented = models.BooleanField(default=False)
    donor_consented_at = models.DateTimeField(null=True, blank=True)
    patient_consented = models.BooleanField(default=False)
    patient_consented_at = models.DateTimeField(null=True, blank=True)
    verifying_hospital = models.ForeignKey(
        "hospitals.HospitalProfile",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="family_links",
    )
    verified_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="verified_family_links",
    )
    verified_at = models.DateTimeField(null=True, blank=True)
    decision_notes = models.CharField(max_length=255, blank=True)
    revoked_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="revoked_family_links",
    )
    revoked_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at", "-id"]

    def __str__(self):
        return (
            f"{self.donor.user.username} <-> {self.patient.user.username} "
            f"({self.get_relationship_display()} - {self.status})"
        )
