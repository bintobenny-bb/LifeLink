from django import forms
from django.utils import timezone

from .models import DonationAppointment, DonationCamp, DonorProfile


def _validate_coordinate_pair(cleaned_data):
    latitude = cleaned_data.get("latitude")
    longitude = cleaned_data.get("longitude")
    if (latitude is None) != (longitude is None):
        raise forms.ValidationError(
            "Please select both latitude and longitude coordinates on the map."
        )
    return cleaned_data


class DonorProfileForm(forms.ModelForm):
    """Donor onboarding form excluding server-managed availability timestamp."""

    class Meta:
        model = DonorProfile
        exclude = [
            "user",
            "availability_updated_at",
            "created_at",
            "updated_at",
        ]
        widgets = {
            "date_of_birth": forms.DateInput(
                format="%Y-%m-%d",
                attrs={"type": "date"},
            ),
            "address": forms.Textarea(
                attrs={"rows": 3, "placeholder": "Enter your full address"}
            ),
            "latitude": forms.HiddenInput(),
            "longitude": forms.HiddenInput(),
        }

    def clean(self):
        return _validate_coordinate_pair(super().clean())


class DonorProfileUpdateForm(forms.ModelForm):
    """Self-service form allowing donors to update profile, contact, location, and consents."""

    first_name = forms.CharField(
        max_length=150,
        required=False,
        widget=forms.TextInput(attrs={"placeholder": "First name"}),
    )
    last_name = forms.CharField(
        max_length=150,
        required=False,
        widget=forms.TextInput(attrs={"placeholder": "Last name"}),
    )
    phone_number = forms.CharField(
        max_length=15,
        required=False,
        widget=forms.TextInput(attrs={"placeholder": "e.g., 9876543210"}),
    )

    class Meta:
        model = DonorProfile
        fields = [
            "date_of_birth",
            "gender",
            "blood_group",
            "address",
            "city",
            "district",
            "state",
            "postal_code",
            "is_available",
            "contact_consent",
            "location_sharing_consent",
            "public_recognition_opt_in",
            "sms_opt_in",
            "whatsapp_opt_in",
            "latitude",
            "longitude",
        ]
        widgets = {
            "date_of_birth": forms.DateInput(
                format="%Y-%m-%d",
                attrs={"type": "date"},
            ),
            "address": forms.Textarea(
                attrs={"rows": 3, "placeholder": "Enter your residential address"}
            ),
            "latitude": forms.HiddenInput(),
            "longitude": forms.HiddenInput(),
        }

    def __init__(self, *args, user=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.user = user or getattr(self.instance, "user", None)
        self._original_is_available = (
            self.instance.is_available if self.instance and self.instance.pk else None
        )
        if self.user is not None and not self.is_bound:
            self.fields["first_name"].initial = self.user.first_name
            self.fields["last_name"].initial = self.user.last_name
            self.fields["phone_number"].initial = self.user.phone_number

    def clean_phone_number(self):
        return (self.cleaned_data.get("phone_number") or "").strip()

    def clean(self):
        cleaned_data = super().clean()
        cleaned_data = _validate_coordinate_pair(cleaned_data)
        dob = cleaned_data.get("date_of_birth")
        if dob and dob >= timezone.localdate():
            raise forms.ValidationError(
                "Date of birth must be in the past."
            )
        return cleaned_data

    def save(self, commit=True):
        profile = super().save(commit=False)
        if (
            self._original_is_available is not None
            and profile.is_available != self._original_is_available
        ):
            profile.availability_updated_at = timezone.now()

        if commit:
            profile.save()
            if self.user is not None:
                self.user.first_name = (
                    self.cleaned_data.get("first_name") or ""
                ).strip()
                self.user.last_name = (
                    self.cleaned_data.get("last_name") or ""
                ).strip()
                self.user.phone_number = (
                    self.cleaned_data.get("phone_number") or ""
                ).strip()
                self.user.save(
                    update_fields=["first_name", "last_name", "phone_number"]
                )
        return profile


class DonationCampForm(forms.ModelForm):
    """Hospital form for publishing a voluntary blood donation camp."""

    class Meta:
        model = DonationCamp
        fields = [
            "title",
            "description",
            "venue",
            "city",
            "district",
            "state",
            "camp_date",
            "start_time",
            "end_time",
            "capacity",
            "latitude",
            "longitude",
        ]
        widgets = {
            "camp_date": forms.DateInput(
                format="%Y-%m-%d", attrs={"type": "date"}
            ),
            "start_time": forms.TimeInput(
                format="%H:%M", attrs={"type": "time"}
            ),
            "end_time": forms.TimeInput(
                format="%H:%M", attrs={"type": "time"}
            ),
            "description": forms.Textarea(
                attrs={"rows": 3, "placeholder": "Camp details and instructions"}
            ),
            "capacity": forms.NumberInput(attrs={"min": 1, "max": 2000}),
            "latitude": forms.HiddenInput(),
            "longitude": forms.HiddenInput(),
        }

    def clean(self):
        cleaned_data = _validate_coordinate_pair(super().clean())
        camp_date = cleaned_data.get("camp_date")
        start_time = cleaned_data.get("start_time")
        end_time = cleaned_data.get("end_time")

        if camp_date and camp_date < timezone.localdate():
            raise forms.ValidationError(
                "Donation camp date cannot be in the past."
            )
        if start_time and end_time and end_time <= start_time:
            raise forms.ValidationError(
                "Camp end time must be after start time."
            )
        return cleaned_data


class DonationAppointmentForm(forms.ModelForm):
    """Donor booking form selecting a verified hospital, date, and time slot."""

    class Meta:
        model = DonationAppointment
        fields = [
            "hospital",
            "appointment_date",
            "time_slot",
            "donation_type",
            "notes",
        ]
        widgets = {
            "appointment_date": forms.DateInput(
                format="%Y-%m-%d", attrs={"type": "date"}
            ),
            "notes": forms.TextInput(
                attrs={"placeholder": "Optional scheduling notes..."}
            ),
        }

    def __init__(self, *args, **kwargs):
        from hospitals.models import HospitalProfile

        super().__init__(*args, **kwargs)
        self.fields["hospital"].queryset = HospitalProfile.objects.filter(
            verification_status=HospitalProfile.VerificationStatus.VERIFIED
        ).order_by("hospital_name")

    def clean_appointment_date(self):
        appt_date = self.cleaned_data.get("appointment_date")
        if appt_date and appt_date < timezone.localdate():
            raise forms.ValidationError(
                "Appointment date must be today or in the future."
            )
        return appt_date
