
from django import forms
from django.contrib.auth import get_user_model
from django.contrib.auth.forms import UserCreationForm

from inventory.forms import validate_available_inventory_rules
from inventory.models import BloodInventory
from .models import HospitalProfile

User = get_user_model()


class HospitalRegistrationForm(UserCreationForm):
    email = forms.EmailField()
    phone_number = forms.CharField(max_length=15)

    class Meta:
        model = User
        fields = ["username", "email", "phone_number"]

    def save(self, commit=True):
        user = super().save(commit=False)
        user.role = User.Role.HOSPITAL

        if commit:
            user.save()

        return user


class HospitalProfileForm(forms.ModelForm):

    latitude = forms.DecimalField(
        min_value=-90,
        max_value=90,
        required=False,
        widget=forms.HiddenInput()
    )

    longitude = forms.DecimalField(
        min_value=-180,
        max_value=180,
        required=False,
        widget=forms.HiddenInput()
    )

    class Meta:
        model = HospitalProfile
        exclude = [
            "user",
            "verification_status",
            "created_at",
            "updated_at"
        ]

    def clean_registration_certificate(self):
        certificate = self.cleaned_data.get("registration_certificate")

        if certificate:
            allowed_extensions = [".pdf", ".jpg", ".jpeg", ".png"]
            extension = certificate.name.lower().rsplit(".", 1)[-1]

            if f".{extension}" not in allowed_extensions:
                raise forms.ValidationError(
                    "Only PDF, JPG, JPEG and PNG files are allowed."
                )

            if certificate.size > 5 * 1024 * 1024:
                raise forms.ValidationError(
                    "Certificate size must not exceed 5 MB."
                )

        return certificate

    def clean(self):
        cleaned_data = super().clean()

        latitude = cleaned_data.get("latitude")
        longitude = cleaned_data.get("longitude")

        if (latitude is None) != (longitude is None):
            raise forms.ValidationError(
                "Please select your hospital location on the map."
            )

        return cleaned_data



class HospitalBloodInventoryForm(forms.ModelForm):
    """Hospital-scoped form for creating and editing BloodInventory batches."""

    class Meta:
        model = BloodInventory
        fields = [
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
                attrs={"placeholder": "e.g., HOSP-2026-001"}
            ),
            "storage_location": forms.TextInput(
                attrs={"placeholder": "e.g., Blood Bank Fridge 2 - Shelf B"}
            ),
        }

    def __init__(self, *args, hospital=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.hospital = hospital or getattr(self.instance, "hospital", None)

    def clean_batch_number(self):
        batch_number = (self.cleaned_data.get("batch_number") or "").strip()
        if not batch_number:
            raise forms.ValidationError("Batch number is required.")
        return batch_number

    def clean_units_available(self):
        units = self.cleaned_data.get("units_available")
        if units is None or units < 0:
            raise forms.ValidationError("Stock quantity cannot be negative.")
        return units

    def clean_storage_location(self):
        return (self.cleaned_data.get("storage_location") or "").strip()

    def clean(self):
        cleaned_data = super().clean()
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
            hospital=self.hospital,
            expiry_date=expiry_date,
            testing_status=testing_status,
            inventory_status=inventory_status,
            units_available=units_available,
        )
        return cleaned_data
