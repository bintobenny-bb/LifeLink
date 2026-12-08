from django import forms
from django.core.exceptions import ValidationError
from django.db.models import Q
from django.utils import timezone

from hospitals.models import HospitalProfile
from .models import BloodInventory


def validate_available_inventory_rules(
    *,
    hospital,
    expiry_date,
    testing_status,
    inventory_status,
    units_available,
):
    """Validate business rules when inventory is marked as AVAILABLE."""
    if inventory_status != BloodInventory.InventoryStatus.AVAILABLE:
        return

    if (
        hospital is not None
        and hospital.verification_status
        != HospitalProfile.VerificationStatus.VERIFIED
    ):
        raise ValidationError(
            "Only verified hospitals can have available blood inventory."
        )

    if expiry_date is not None and expiry_date <= timezone.localdate():
        raise ValidationError(
            "Expired blood inventory cannot be marked as available."
        )

    if testing_status == BloodInventory.TestingStatus.REACTIVE:
        raise ValidationError(
            "Reactively tested blood cannot be marked as available."
        )

    if testing_status != BloodInventory.TestingStatus.CLEARED:
        raise ValidationError(
            "Testing status must be cleared before marking blood inventory as available."
        )

    if units_available is not None and units_available <= 0:
        raise ValidationError(
            "Available blood inventory must have more than 0 units."
        )


class BloodInventoryForm(forms.ModelForm):
    """Admin form for creating and updating blood inventory batches."""

    class Meta:
        model = BloodInventory
        fields = [
            "hospital",
            "blood_group",
            "component",
            "batch_number",
            "units_available",
            "collection_date",
            "expiry_date",
            "testing_status",
            "inventory_status",
            "storage_location",
        ]
        widgets = {
            "collection_date": forms.DateInput(
                format="%Y-%m-%d",
                attrs={"type": "date"},
            ),
            "expiry_date": forms.DateInput(
                format="%Y-%m-%d",
                attrs={"type": "date"},
            ),
            "units_available": forms.NumberInput(attrs={"min": 0}),
            "batch_number": forms.TextInput(
                attrs={"placeholder": "e.g., LL-2026-001"}
            ),
            "storage_location": forms.TextInput(
                attrs={"placeholder": "e.g., Cold Room A - Rack 3"}
            ),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        verified_filter = Q(
            verification_status=HospitalProfile.VerificationStatus.VERIFIED
        )
        if self.instance and self.instance.pk and self.instance.hospital_id:
            verified_filter |= Q(pk=self.instance.hospital_id)

        self.fields["hospital"].queryset = HospitalProfile.objects.filter(
            verified_filter
        ).order_by("hospital_name")
        self.fields["hospital"].empty_label = "Select a verified hospital"

    def clean_batch_number(self):
        batch_number = (self.cleaned_data.get("batch_number") or "").strip()
        if not batch_number:
            raise forms.ValidationError("Batch number is required.")
        return batch_number

    def clean_units_available(self):
        units = self.cleaned_data.get("units_available")
        if units is None or units < 0:
            raise forms.ValidationError(
                "Available units cannot be negative."
            )
        return units

    def clean_storage_location(self):
        return (self.cleaned_data.get("storage_location") or "").strip()

    def clean(self):
        cleaned_data = super().clean()
        hospital = cleaned_data.get("hospital")
        collection_date = cleaned_data.get("collection_date")
        expiry_date = cleaned_data.get("expiry_date")
        testing_status = cleaned_data.get("testing_status")
        inventory_status = cleaned_data.get("inventory_status")
        units_available = cleaned_data.get("units_available")

        if collection_date and expiry_date and expiry_date <= collection_date:
            self.add_error(
                "expiry_date",
                "Expiry date must be after collection date.",
            )

        validate_available_inventory_rules(
            hospital=hospital,
            expiry_date=expiry_date,
            testing_status=testing_status,
            inventory_status=inventory_status,
            units_available=units_available,
        )

        return cleaned_data
