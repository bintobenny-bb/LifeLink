
from django import forms
from django.contrib.auth import get_user_model
from django.contrib.auth.forms import UserCreationForm
from django.utils import timezone

from donors.models import DonationRecord, DonorProfile
from inventory.forms import validate_available_inventory_rules
from inventory.models import BloodInventory
from .models import HospitalProfile, HospitalStaffMembership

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


class HospitalStaffCreateForm(UserCreationForm):
    first_name = forms.CharField(max_length=150, required=True)
    last_name = forms.CharField(max_length=150, required=False)
    email = forms.EmailField(required=True)
    phone_number = forms.CharField(max_length=15, required=False)
    staff_role = forms.ChoiceField(
        choices=HospitalStaffMembership.StaffRole.choices
    )
    designation = forms.CharField(max_length=120, required=False)

    class Meta:
        model = User
        fields = [
            "username",
            "first_name",
            "last_name",
            "email",
            "phone_number",
        ]

    def save(self, commit=True):
        user = super().save(commit=False)
        user.first_name = self.cleaned_data["first_name"].strip()
        user.last_name = (self.cleaned_data.get("last_name") or "").strip()
        user.email = self.cleaned_data["email"].strip()
        user.phone_number = (self.cleaned_data.get("phone_number") or "").strip()
        user.role = User.Role.HOSPITAL
        if commit:
            user.save()
        return user


class HospitalStaffUpdateForm(forms.Form):
    first_name = forms.CharField(max_length=150, required=True)
    last_name = forms.CharField(max_length=150, required=False)
    email = forms.EmailField(required=True)
    phone_number = forms.CharField(max_length=15, required=False)
    staff_role = forms.ChoiceField(
        choices=HospitalStaffMembership.StaffRole.choices
    )
    designation = forms.CharField(max_length=120, required=False)
    is_active = forms.BooleanField(required=False)

    def __init__(self, *args, membership=None, **kwargs):
        self.membership = membership
        if membership is not None and "initial" not in kwargs:
            kwargs["initial"] = {
                "first_name": membership.user.first_name,
                "last_name": membership.user.last_name,
                "email": membership.user.email,
                "phone_number": membership.user.phone_number,
                "staff_role": membership.staff_role,
                "designation": membership.designation,
                "is_active": membership.is_active,
            }
        super().__init__(*args, **kwargs)

    def clean_email(self):
        email = self.cleaned_data["email"].strip()
        qs = User.objects.filter(email__iexact=email)
        if self.membership is not None:
            qs = qs.exclude(pk=self.membership.user_id)
        if qs.exists():
            raise forms.ValidationError("A user with this email already exists.")
        return email


class HospitalDonationIntakeForm(forms.Form):
    donor = forms.ModelChoiceField(
        queryset=DonorProfile.objects.select_related("user").order_by(
            "user__username"
        )
    )
    donation_date = forms.DateField(
        initial=timezone.localdate,
        widget=forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"}),
    )
    collection_datetime = forms.DateTimeField(
        required=False,
        widget=forms.DateTimeInput(
            format="%Y-%m-%dT%H:%M", attrs={"type": "datetime-local"}
        ),
    )
    donation_type = forms.ChoiceField(
        choices=DonationRecord.DonationType.choices,
        initial=DonationRecord.DonationType.WHOLE_BLOOD,
    )
    units_donated = forms.IntegerField(min_value=1, max_value=5, initial=1)
    notes = forms.CharField(
        required=False,
        widget=forms.Textarea(attrs={"rows": 3, "placeholder": "Collection bag notes / clinical observations..."}),
    )

    def clean_donation_date(self):
        d = self.cleaned_data["donation_date"]
        if d > timezone.localdate():
            raise forms.ValidationError(
                "Donation date cannot be in the future."
            )
        return d


class HospitalDonationVerifyForm(forms.Form):
    decision = forms.ChoiceField(
        choices=[
            (DonationRecord.VerificationStatus.VERIFIED, "Verify & Issue Certificate"),
            (DonationRecord.VerificationStatus.DEFERRED, "Defer Donor"),
            (DonationRecord.VerificationStatus.REJECTED, "Reject Record"),
        ]
    )
    deferral_days = forms.IntegerField(min_value=0, max_value=3650, required=False, initial=0)
    reason = forms.CharField(
        max_length=255,
        required=False,
        widget=forms.TextInput(attrs={"placeholder": "Required when rejecting or deferring..."}),
    )
    notes = forms.CharField(
        required=False,
        widget=forms.Textarea(attrs={"rows": 2, "placeholder": "Optional medical verification remarks..."}),
    )

    def clean(self):
        cleaned = super().clean()
        decision = cleaned.get("decision")
        reason = (cleaned.get("reason") or "").strip()
        if decision in {
            DonationRecord.VerificationStatus.REJECTED,
            DonationRecord.VerificationStatus.DEFERRED,
        } and not reason:
            self.add_error(
                "reason",
                "Please provide a medical reason when rejecting or deferring a donation.",
            )
        return cleaned
