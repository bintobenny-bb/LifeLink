from django import forms
from django.utils import timezone

from hospitals.models import HospitalProfile
from requests_app.models import BloodRequest
from .models import PatientProfile


class PatientProfileForm(forms.ModelForm):
    latitude = forms.DecimalField(
        min_value=-90,
        max_value=90,
        required=False,
        widget=forms.HiddenInput(),
    )
    longitude = forms.DecimalField(
        min_value=-180,
        max_value=180,
        required=False,
        widget=forms.HiddenInput(),
    )

    class Meta:
        model = PatientProfile
        exclude = ["user", "created_at", "updated_at"]

        widgets = {
            "date_of_birth": forms.DateInput(
                format="%Y-%m-%d",
                attrs={"type": "date"},
            ),
            "address": forms.Textarea(
                attrs={
                    "rows": 3,
                    "placeholder": "Enter your full address",
                }
            ),
        }

    def clean(self):
        cleaned_data = super().clean()
        latitude = cleaned_data.get("latitude")
        longitude = cleaned_data.get("longitude")
        if (latitude is None) != (longitude is None):
            raise forms.ValidationError(
                "Please select both latitude and longitude on the map."
            )
        return cleaned_data


class PatientBloodRequestForm(forms.ModelForm):
    """Patient-facing form for submitting a new blood request."""

    required_by = forms.DateTimeField(
        label="Required Date & Time",
        widget=forms.DateTimeInput(
            format="%Y-%m-%dT%H:%M",
            attrs={"type": "datetime-local"},
        ),
        input_formats=[
            "%Y-%m-%dT%H:%M",
            "%Y-%m-%dT%H:%M:%S",
            "%Y-%m-%d %H:%M:%S",
            "%Y-%m-%d %H:%M",
        ],
    )

    class Meta:
        model = BloodRequest
        fields = [
            "blood_group",
            "component",
            "units_required",
            "required_by",
            "priority",
            "requesting_hospital",
            "reason",
            "additional_info",
        ]
        labels = {
            "units_required": "Required Units",
            "requesting_hospital": "Preferred Verified Hospital",
            "reason": "Reason for Request",
            "additional_info": "Additional Information",
        }
        widgets = {
            "units_required": forms.NumberInput(attrs={"min": 1, "max": 20}),
            "reason": forms.Textarea(
                attrs={
                    "rows": 3,
                    "placeholder": "Explain the medical situation or transfusion need",
                }
            ),
            "additional_info": forms.Textarea(
                attrs={
                    "rows": 3,
                    "placeholder": "Optional ward details, doctor reference, or timing notes",
                }
            ),
        }

    def __init__(self, *args, patient=None, **kwargs):
        super().__init__(*args, **kwargs)
        if patient is not None and not self.instance.patient_id:
            self.instance.patient = patient
        self.fields["requesting_hospital"].required = False
        self.fields["requesting_hospital"].queryset = (
            HospitalProfile.objects.filter(
                verification_status=HospitalProfile.VerificationStatus.VERIFIED
            ).order_by("hospital_name")
        )
        self.fields["requesting_hospital"].empty_label = (
            "No preference (assign any suitable hospital)"
        )

    def clean_units_required(self):
        units = self.cleaned_data.get("units_required")
        if units is None or units < 1:
            raise forms.ValidationError(
                "At least 1 unit must be requested."
            )
        return units

    def clean_required_by(self):
        required_by = self.cleaned_data.get("required_by")
        if required_by and required_by <= timezone.now():
            raise forms.ValidationError(
                "Required date and time must be in the future."
            )
        return required_by

    def clean_requesting_hospital(self):
        hospital = self.cleaned_data.get("requesting_hospital")
        if (
            hospital is not None
            and hospital.verification_status
            != HospitalProfile.VerificationStatus.VERIFIED
        ):
            raise forms.ValidationError(
                "Only verified hospitals can be selected as a preferred hospital."
            )
        return hospital

    def clean_reason(self):
        reason = (self.cleaned_data.get("reason") or "").strip()
        if not reason:
            raise forms.ValidationError("Please provide a reason for your blood request.")
        return reason

    def clean_additional_info(self):
        return (self.cleaned_data.get("additional_info") or "").strip()
