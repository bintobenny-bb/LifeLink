
from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.db.models import F
from django.utils import timezone

from hospitals.models import HospitalProfile


class BloodInventoryQuerySet(models.QuerySet):
    def available(self):
        """Units that may actually be offered to a requester.

        Only stock at verified hospitals, cleared by testing, still within
        its expiry date and with units left is considered available.
        """
        return self.filter(
            hospital__verification_status=(
                HospitalProfile.VerificationStatus.VERIFIED
            ),
            inventory_status=BloodInventory.InventoryStatus.AVAILABLE,
            testing_status=BloodInventory.TestingStatus.CLEARED,
            expiry_date__gt=timezone.localdate(),
            units_available__gt=F("units_reserved"),
        )


class BloodInventory(models.Model):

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

    class TestingStatus(models.TextChoices):
        PENDING = "PENDING", "Testing Pending"
        CLEARED = "CLEARED", "Testing Cleared"
        REACTIVE = "REACTIVE", "Reactive"

    class InventoryStatus(models.TextChoices):
        QUARANTINED = "QUARANTINED", "Quarantined"
        AVAILABLE = "AVAILABLE", "Available"
        DISCARDED = "DISCARDED", "Discarded"

    hospital = models.ForeignKey(
        HospitalProfile,
        on_delete=models.PROTECT,
        related_name="blood_inventory"
    )

    blood_group = models.CharField(
        max_length=3,
        choices=BloodGroup.choices
    )

    component = models.CharField(
        max_length=20,
        choices=Component.choices
    )

    batch_number = models.CharField(
        max_length=100,
        unique=True
    )

    units_available = models.PositiveIntegerField(default=0)
    units_reserved = models.PositiveIntegerField(default=0)

    collection_date = models.DateField()
    expiry_date = models.DateField()

    testing_status = models.CharField(
        max_length=20,
        choices=TestingStatus.choices,
        default=TestingStatus.PENDING
    )

    inventory_status = models.CharField(
        max_length=20,
        choices=InventoryStatus.choices,
        default=InventoryStatus.QUARANTINED
    )

    storage_location = models.CharField(
        max_length=150,
        blank=True
    )

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    objects = BloodInventoryQuerySet.as_manager()

    def clean(self):
        super().clean()

        if self.expiry_date and self.collection_date:
            if self.expiry_date <= self.collection_date:
                raise ValidationError({
                    "expiry_date": "Expiry date must be after collection date."
                })

    @property
    def unreserved_units(self):
        return max(0, (self.units_available or 0) - (self.units_reserved or 0))

    def __str__(self):
        return (
            f"{self.batch_number} - "
            f"{self.blood_group} - {self.component}"
        )


class InventoryAllocation(models.Model):
    """Tracks reservation and clinical issuing of a BloodInventory batch for a request."""

    class AllocationStatus(models.TextChoices):
        RESERVED = "RESERVED", "Reserved"
        ISSUED = "ISSUED", "Issued"
        CANCELLED = "CANCELLED", "Cancelled"
        EXPIRED = "EXPIRED", "Expired"

    blood_request = models.ForeignKey(
        "requests_app.BloodRequest",
        on_delete=models.CASCADE,
        related_name="allocations",
    )
    inventory_batch = models.ForeignKey(
        BloodInventory,
        on_delete=models.PROTECT,
        related_name="allocations",
    )
    hospital = models.ForeignKey(
        HospitalProfile,
        on_delete=models.PROTECT,
        related_name="allocations",
    )
    units_allocated = models.PositiveIntegerField()
    units_issued = models.PositiveIntegerField(default=0)
    status = models.CharField(
        max_length=20,
        choices=AllocationStatus.choices,
        default=AllocationStatus.RESERVED,
    )
    crossmatch_verified = models.BooleanField(default=False)
    clinical_notes = models.TextField(blank=True)
    reserved_until = models.DateTimeField(null=True, blank=True)

    allocated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="created_allocations",
    )
    issued_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="issued_allocations",
    )

    allocated_at = models.DateTimeField(auto_now_add=True)
    issued_at = models.DateTimeField(null=True, blank=True)
    released_at = models.DateTimeField(null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-allocated_at", "-id"]

    def __str__(self):
        return (
            f"{self.blood_request.request_number} <- "
            f"{self.inventory_batch.batch_number} ({self.units_allocated}u, {self.status})"
        )


class StockAdjustmentLog(models.Model):
    """Audit trail of inventory reservations, releases, expiries, and issue deductions."""

    class ActionType(models.TextChoices):
        RESERVE = "RESERVE", "Reserved Stock"
        RELEASE = "RELEASE", "Released Reservation"
        EXPIRE_RELEASE = "EXPIRE_RELEASE", "Expired Reservation Released"
        ISSUE_DEDUCTION = "ISSUE_DEDUCTION", "Issued & Deducted"
        MANUAL_ADJUSTMENT = "MANUAL_ADJUSTMENT", "Manual Adjustment"

    inventory_batch = models.ForeignKey(
        BloodInventory,
        on_delete=models.CASCADE,
        related_name="adjustment_logs",
    )
    blood_request = models.ForeignKey(
        "requests_app.BloodRequest",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="stock_adjustments",
    )
    allocation = models.ForeignKey(
        InventoryAllocation,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="adjustment_logs",
    )
    action_type = models.CharField(
        max_length=25,
        choices=ActionType.choices,
    )
    available_delta = models.IntegerField(default=0)
    reserved_delta = models.IntegerField(default=0)
    available_before = models.PositiveIntegerField()
    available_after = models.PositiveIntegerField()
    reserved_before = models.PositiveIntegerField()
    reserved_after = models.PositiveIntegerField()
    performed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="stock_adjustments",
    )
    notes = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "-id"]

    def __str__(self):
        return (
            f"{self.inventory_batch.batch_number}: "
            f"{self.get_action_type_display()} ({self.available_delta}/{self.reserved_delta})"
        )


class BloodStockTransfer(models.Model):
    """Authorized hospital-to-hospital blood unit transfer request and completion record."""

    class TransferStatus(models.TextChoices):
        PENDING = "PENDING", "Pending Approval"
        COMPLETED = "COMPLETED", "Approved & Completed"
        REJECTED = "REJECTED", "Rejected"
        CANCELLED = "CANCELLED", "Cancelled"

    source_hospital = models.ForeignKey(
        HospitalProfile,
        on_delete=models.PROTECT,
        related_name="outgoing_stock_transfers",
    )
    destination_hospital = models.ForeignKey(
        HospitalProfile,
        on_delete=models.PROTECT,
        related_name="incoming_stock_transfers",
    )
    source_batch = models.ForeignKey(
        BloodInventory,
        on_delete=models.PROTECT,
        related_name="outgoing_transfers",
    )
    destination_batch = models.ForeignKey(
        BloodInventory,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="incoming_transfers",
    )
    units_requested = models.PositiveIntegerField()
    units_transferred = models.PositiveIntegerField(default=0)
    status = models.CharField(
        max_length=20,
        choices=TransferStatus.choices,
        default=TransferStatus.PENDING,
    )
    requested_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="requested_stock_transfers",
    )
    approved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="approved_stock_transfers",
    )
    notes = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    completed_at = models.DateTimeField(null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at", "-id"]

    def __str__(self):
        return (
            f"{self.source_hospital.hospital_name} -> "
            f"{self.destination_hospital.hospital_name} "
            f"({self.units_requested}u, {self.status})"
        )
