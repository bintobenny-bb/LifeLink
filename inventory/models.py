
import uuid

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.db.models import F, IntegerField, Sum
from django.db.models.functions import Cast
from django.utils import timezone

from hospitals.models import HospitalProfile


#: Genuinely free units in a batch: physical units minus reserved units.
#: Casts avoid unsigned-integer underflow errors on MariaDB/MySQL when a
#: batch's reserved count ever exceeds its physical count.
FREE_UNITS_EXPRESSION = (
    Cast(F("units_available"), IntegerField())
    - Cast(F("units_reserved"), IntegerField())
)


def total_free_units(queryset):
    """Sum genuinely available (unreserved) units across ``queryset``."""
    return queryset.aggregate(total=Sum(FREE_UNITS_EXPRESSION))["total"] or 0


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

    def with_free_units(self):
        """Annotate each row with its genuinely free (unreserved) units."""
        return self.annotate(free_units=FREE_UNITS_EXPRESSION)

    def free_units_total(self):
        """Total genuinely available (unreserved) units in this queryset."""
        return total_free_units(self)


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


class BloodUnit(models.Model):
    """Serialized individual blood bag/component traceability linked to BloodInventory."""

    class UnitStatus(models.TextChoices):
        COLLECTED = "COLLECTED", "Collected"
        TESTED = "TESTED", "Tested"
        STORED = "STORED", "Stored in Inventory"
        ALLOCATED = "ALLOCATED", "Allocated to Request"
        IN_TRANSIT = "IN_TRANSIT", "In Transit"
        TRANSFUSED = "TRANSFUSED", "Transfused"
        SEPARATED = "SEPARATED", "Separated into Components"
        DISCARDED = "DISCARDED", "Discarded"

    unit_code = models.CharField(max_length=40, unique=True, db_index=True)
    public_tracking_token = models.CharField(
        max_length=64, unique=True, editable=False
    )
    donation_record = models.ForeignKey(
        "donors.DonationRecord",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="blood_units",
    )
    parent_unit = models.ForeignKey(
        "self",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="separated_components",
    )
    inventory_batch = models.ForeignKey(
        BloodInventory,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="tracked_units",
    )
    blood_group = models.CharField(
        max_length=3,
        choices=BloodInventory.BloodGroup.choices,
    )
    component = models.CharField(
        max_length=20,
        choices=BloodInventory.Component.choices,
    )
    collected_date = models.DateField()
    expiry_date = models.DateField()
    testing_status = models.CharField(
        max_length=20,
        choices=BloodInventory.TestingStatus.choices,
        default=BloodInventory.TestingStatus.PENDING,
    )
    unit_status = models.CharField(
        max_length=20,
        choices=UnitStatus.choices,
        default=UnitStatus.COLLECTED,
    )
    current_hospital = models.ForeignKey(
        HospitalProfile,
        on_delete=models.PROTECT,
        related_name="blood_units",
    )
    allocated_request = models.ForeignKey(
        "requests_app.BloodRequest",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="allocated_blood_units",
    )
    allocated_allocation = models.ForeignKey(
        InventoryAllocation,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="blood_units",
    )
    notes = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at", "-id"]

    def save(self, *args, **kwargs):
        if not self.unit_code:
            date_part = (self.collected_date or timezone.localdate()).strftime("%Y%m%d")
            self.unit_code = f"LLU-{date_part}-{uuid.uuid4().hex[:6].upper()}"
        if not self.public_tracking_token:
            self.public_tracking_token = uuid.uuid4().hex
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.unit_code} ({self.blood_group} {self.component} - {self.unit_status})"


class UnitEvent(models.Model):
    """Immutable append-only lifecycle event ledger for a serialized BloodUnit."""

    class EventType(models.TextChoices):
        COLLECTED = "COLLECTED", "Collected"
        TESTED = "TESTED", "Tested"
        STORED = "STORED", "Stored"
        ALLOCATED = "ALLOCATED", "Allocated"
        IN_TRANSIT = "IN_TRANSIT", "In Transit"
        TRANSFUSED = "TRANSFUSED", "Transfused"
        SEPARATED = "SEPARATED", "Separated"
        DISCARDED = "DISCARDED", "Discarded"

    unit = models.ForeignKey(
        BloodUnit,
        on_delete=models.PROTECT,
        related_name="events",
    )
    event_type = models.CharField(
        max_length=20,
        choices=EventType.choices,
    )
    from_status = models.CharField(max_length=20, blank=True)
    to_status = models.CharField(max_length=20)
    hospital = models.ForeignKey(
        HospitalProfile,
        on_delete=models.PROTECT,
        related_name="unit_events",
    )
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="unit_events",
    )
    related_request = models.ForeignKey(
        "requests_app.BloodRequest",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="unit_events",
    )
    related_transfer = models.ForeignKey(
        BloodStockTransfer,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="unit_events",
    )
    notes = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at", "id"]

    def save(self, *args, **kwargs):
        if self.pk is not None:
            raise ValidationError("UnitEvent records are immutable and cannot be modified.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError("UnitEvent records are immutable and cannot be deleted.")

    def __str__(self):
        return f"{self.unit.unit_code}: {self.event_type} @ {self.hospital.hospital_name}"


class TTIScreeningPanel(models.Model):
    """Detailed Transfusion-Transmitted Infection (TTI) screening record for a BloodUnit."""

    class MarkerResult(models.TextChoices):
        NON_REACTIVE = "NON_REACTIVE", "Non-Reactive (Negative)"
        REACTIVE = "REACTIVE", "Reactive (Positive)"
        INDETERMINATE = "INDETERMINATE", "Indeterminate"

    class AssayMethod(models.TextChoices):
        ELISA = "ELISA", "ELISA"
        CLIA = "CLIA", "CLIA"
        NAT = "NAT", "NAT (Nucleic Acid Test)"
        RAPID = "RAPID", "Rapid Screening"

    unit = models.ForeignKey(
        BloodUnit,
        on_delete=models.PROTECT,
        related_name="tti_panels",
    )
    hospital = models.ForeignKey(
        HospitalProfile,
        on_delete=models.PROTECT,
        related_name="tti_panels",
    )
    hiv_result = models.CharField(
        max_length=20,
        choices=MarkerResult.choices,
        default=MarkerResult.NON_REACTIVE,
    )
    hbsag_result = models.CharField(
        max_length=20,
        choices=MarkerResult.choices,
        default=MarkerResult.NON_REACTIVE,
    )
    hcv_result = models.CharField(
        max_length=20,
        choices=MarkerResult.choices,
        default=MarkerResult.NON_REACTIVE,
    )
    syphilis_result = models.CharField(
        max_length=20,
        choices=MarkerResult.choices,
        default=MarkerResult.NON_REACTIVE,
    )
    malaria_result = models.CharField(
        max_length=20,
        choices=MarkerResult.choices,
        default=MarkerResult.NON_REACTIVE,
    )
    assay_method = models.CharField(
        max_length=20,
        choices=AssayMethod.choices,
        default=AssayMethod.ELISA,
    )
    reagent_lot_number = models.CharField(max_length=80)
    overall_status = models.CharField(
        max_length=20,
        choices=BloodInventory.TestingStatus.choices,
        default=BloodInventory.TestingStatus.CLEARED,
    )
    screened_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        related_name="tti_screenings_performed",
    )
    reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="tti_screenings_reviewed",
    )
    screened_at = models.DateTimeField(default=timezone.now)
    notes = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-screened_at", "-id"]

    @property
    def has_reactive_marker(self):
        return any(
            val != self.MarkerResult.NON_REACTIVE
            for val in (
                self.hiv_result,
                self.hbsag_result,
                self.hcv_result,
                self.syphilis_result,
                self.malaria_result,
            )
        )

    def __str__(self):
        return f"TTI {self.unit.unit_code} ({self.overall_status})"


class WastageRecord(models.Model):
    """Structured blood wastage/disposal record requiring second-person verification."""

    class WastageReason(models.TextChoices):
        EXPIRED = "EXPIRED", "Expired Shelf Life"
        SEROREACTIVE_TTI = "SEROREACTIVE_TTI", "Seroreactive / Failed TTI Screening"
        HAEMOLYSED = "HAEMOLYSED", "Haemolysed"
        CLOTTED = "CLOTTED", "Clotted / Low Volume"
        BROKEN_BAG = "BROKEN_BAG", "Damaged / Leaking Bag"
        COLD_CHAIN_FAILURE = "COLD_CHAIN_FAILURE", "Cold-Chain Temperature Excursion"
        QC_SAMPLE = "QC_SAMPLE", "Quality Control / Destructive Testing"
        OTHER = "OTHER", "Other Clinical Disposal"

    hospital = models.ForeignKey(
        HospitalProfile,
        on_delete=models.PROTECT,
        related_name="wastage_records",
    )
    blood_unit = models.OneToOneField(
        BloodUnit,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="wastage_record",
    )
    inventory_batch = models.ForeignKey(
        BloodInventory,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="wastage_records",
    )
    units_discarded = models.PositiveIntegerField(default=1)
    reason = models.CharField(
        max_length=30,
        choices=WastageReason.choices,
    )
    notes = models.TextField(blank=True)
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        related_name="recorded_wastages",
    )
    witnessed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="witnessed_wastages",
    )
    witnessed_at = models.DateTimeField(null=True, blank=True)
    disposal_verified = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "-id"]

    def __str__(self):
        target = self.blood_unit.unit_code if self.blood_unit else (
            self.inventory_batch.batch_number if self.inventory_batch else "Unknown"
        )
        return f"Wastage {target} ({self.get_reason_display()})"
