
import hashlib
import secrets

from django.conf import settings
from django.db import models


class HospitalProfile(models.Model):

    class HospitalType(models.TextChoices):
        GOVERNMENT = "GOVERNMENT", "Government"
        PRIVATE = "PRIVATE", "Private"
        CHARITABLE = "CHARITABLE", "Charitable"
        OTHER = "OTHER", "Other"

    class VerificationStatus(models.TextChoices):
        PENDING = "PENDING", "Pending"
        VERIFIED = "VERIFIED", "Verified"
        REJECTED = "REJECTED", "Rejected"

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="hospital_profile"
    )

    hospital_name = models.CharField(max_length=200)
    registration_number = models.CharField(
        max_length=100,
        unique=True
    )

    hospital_type = models.CharField(
        max_length=20,
        choices=HospitalType.choices
    )

    contact_person = models.CharField(max_length=150)
    contact_email = models.EmailField()
    contact_phone = models.CharField(max_length=15)

    address = models.TextField()
    city = models.CharField(max_length=100)
    district = models.CharField(max_length=100)
    state = models.CharField(max_length=100)
    postal_code = models.CharField(max_length=10)
    latitude = models.DecimalField(
        max_digits=9,
        decimal_places=6,
        null=True,
        blank=True
    )
    longitude = models.DecimalField(
        max_digits=9,
        decimal_places=6,
        null=True,
        blank=True
    )
    registration_certificate = models.FileField(
        upload_to="hospital_documents/",
        null=True,
        blank=True
    )

    verification_status = models.CharField(
        max_length=20,
        choices=VerificationStatus.choices,
        default=VerificationStatus.PENDING
    )

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return self.hospital_name


class HospitalStaffMembership(models.Model):
    """Role-scoped clinical and administrative staff account bound to one hospital."""

    class StaffRole(models.TextChoices):
        HOSPITAL_ADMIN = "HOSPITAL_ADMIN", "Hospital Administrator"
        MEDICAL_OFFICER = "MEDICAL_OFFICER", "Medical Officer"
        LAB_TECHNICIAN = "LAB_TECHNICIAN", "Lab Technician"
        ISSUE_OFFICER = "ISSUE_OFFICER", "Issue Officer"
        CAMP_COORDINATOR = "CAMP_COORDINATOR", "Camp Coordinator"

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="hospital_staff_membership",
    )
    hospital = models.ForeignKey(
        HospitalProfile,
        on_delete=models.CASCADE,
        related_name="staff_members",
    )
    staff_role = models.CharField(
        max_length=25,
        choices=StaffRole.choices,
        default=StaffRole.LAB_TECHNICIAN,
    )
    designation = models.CharField(max_length=120, blank=True)
    is_active = models.BooleanField(default=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="created_hospital_staff",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["hospital", "staff_role", "user__username"]

    def __str__(self):
        return f"{self.user.username} ({self.get_staff_role_display()} @ {self.hospital.hospital_name})"


class HospitalAPIKey(models.Model):
    """Hospital-scoped API key for versioned HIS/LIMS REST integrations (/api/v1/)."""

    hospital = models.ForeignKey(
        HospitalProfile,
        on_delete=models.CASCADE,
        related_name="api_keys",
    )
    name = models.CharField(max_length=100)
    key_prefix = models.CharField(max_length=12)
    key_hash = models.CharField(max_length=64, unique=True)
    can_read_inventory = models.BooleanField(default=True)
    can_write_lims = models.BooleanField(default=False)
    can_read_his = models.BooleanField(default=True)
    is_active = models.BooleanField(default=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="created_hospital_api_keys",
    )
    last_used_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "-id"]

    @staticmethod
    def hash_key(raw_key: str) -> str:
        return hashlib.sha256((raw_key or "").encode("utf-8")).hexdigest()

    @classmethod
    def issue_key(
        cls,
        *,
        hospital,
        name,
        created_by=None,
        can_read_inventory=True,
        can_write_lims=False,
        can_read_his=True,
    ):
        raw_key = f"ll_live_{secrets.token_urlsafe(24)}"
        obj = cls.objects.create(
            hospital=hospital,
            name=(name or "HIS/LIMS Integration").strip()[:100],
            key_prefix=raw_key[:12],
            key_hash=cls.hash_key(raw_key),
            can_read_inventory=bool(can_read_inventory),
            can_write_lims=bool(can_write_lims),
            can_read_his=bool(can_read_his),
            is_active=True,
            created_by=created_by,
        )
        return obj, raw_key

    def __str__(self):
        return f"{self.hospital.hospital_name} - {self.name} ({self.key_prefix}...)"
