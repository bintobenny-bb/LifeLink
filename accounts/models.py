
from django.conf import settings
from django.contrib.auth.models import AbstractUser, UserManager
from django.db import models


class CustomUserManager(UserManager):

    def create_superuser(self, username, email=None, password=None, **extra_fields):
        extra_fields.setdefault("role", "ADMIN")
        extra_fields.setdefault("is_staff", True)
        extra_fields.setdefault("is_superuser", True)

        return super().create_superuser(
            username=username,
            email=email,
            password=password,
            **extra_fields
        )


class User(AbstractUser):

    class Role(models.TextChoices):
        ADMIN = "ADMIN", "Administrator"
        INDIVIDUAL = "INDIVIDUAL", "Individual"
        HOSPITAL = "HOSPITAL", "Hospital"

    email = models.EmailField(unique=True)

    role = models.CharField(
        max_length=20,
        choices=Role.choices,
        default=Role.INDIVIDUAL
    )

    phone_number = models.CharField(
        max_length=15,
        blank=True
    )

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    objects = CustomUserManager()

    def __str__(self):
        return f"{self.username} ({self.role})"


class AuditLog(models.Model):
    """Immutable security and operational audit trail for key platform actions."""

    class ActionType(models.TextChoices):
        LOGIN_SUCCESS = "LOGIN_SUCCESS", "Login Succeeded"
        LOGIN_FAILED = "LOGIN_FAILED", "Login Failed"
        LOGIN_RATE_LIMITED = "LOGIN_RATE_LIMITED", "Login Rate Limited"
        PASSWORD_RESET_REQUESTED = (
            "PASSWORD_RESET_REQUESTED",
            "Password Reset Requested",
        )
        HOSPITAL_VERIFIED = "HOSPITAL_VERIFIED", "Hospital Verified"
        HOSPITAL_REJECTED = "HOSPITAL_REJECTED", "Hospital Rejected"
        CERTIFICATE_ACCESSED = (
            "CERTIFICATE_ACCESSED",
            "Hospital Certificate Accessed",
        )
        STOCK_ALLOCATED = "STOCK_ALLOCATED", "Stock Reserved / Allocated"
        STOCK_ISSUED = "STOCK_ISSUED", "Stock Issued & Deducted"
        TRANSFER_COMPLETED = "TRANSFER_COMPLETED", "Stock Transfer Completed"
        AI_RATE_LIMITED = "AI_RATE_LIMITED", "AI Endpoint Rate Limited"
        BACKUP_CREATED = "BACKUP_CREATED", "Database Backup Exported"

    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="audit_logs",
    )
    action = models.CharField(max_length=40, choices=ActionType.choices)
    target_model = models.CharField(max_length=60, blank=True)
    target_id = models.CharField(max_length=60, blank=True)
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    details = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "-id"]

    def __str__(self):
        actor_label = self.actor.username if self.actor else "Anonymous"
        return f"{self.action} by {actor_label} ({self.created_at})"
