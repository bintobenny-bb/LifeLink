from django import forms

from accounts.models import User
from hospitals.models import HospitalProfile
from patients.models import PatientProfile
from .models import BloodRequest


class BloodRequestAdminForm(forms.ModelForm):
    """Admin form for creating and editing BloodRequest records."""

    class Meta:
        model = BloodRequest
        fields = "__all__"

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["requested_by"].queryset = User.objects.order_by("username")
        self.fields["patient"].queryset = (
            PatientProfile.objects.select_related("user").order_by(
                "user__username"
            )
        )
        self.fields["requesting_hospital"].queryset = (
            HospitalProfile.objects.order_by("hospital_name")
        )


class BloodRequestForm(forms.ModelForm):
    """Custom admin dashboard form for BloodRequest creation and editing."""

    required_by = forms.DateTimeField(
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
            "requested_by",
            "patient",
            "requesting_hospital",
            "blood_group",
            "component",
            "units_required",
            "priority",
            "required_by",
            "reason",
            "additional_info",
            "status",
            "admin_notes",
        ]
        widgets = {
            "units_required": forms.NumberInput(attrs={"min": 1}),
            "reason": forms.Textarea(
                attrs={
                    "rows": 3,
                    "placeholder": "Describe the medical need or request reason",
                }
            ),
            "admin_notes": forms.Textarea(
                attrs={
                    "rows": 3,
                    "placeholder": "Optional administrative notes",
                }
            ),
            "additional_info": forms.Textarea(
                attrs={
                    "rows": 2,
                    "placeholder": "Optional additional request details",
                }
            ),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["requested_by"].queryset = User.objects.order_by("username")
        self.fields["patient"].queryset = (
            PatientProfile.objects.select_related("user").order_by(
                "user__username"
            )
        )
        self.fields["patient"].empty_label = "No linked patient (optional)"
        self.fields["requesting_hospital"].queryset = (
            HospitalProfile.objects.order_by("hospital_name")
        )
        self.fields["requesting_hospital"].empty_label = (
            "No linked hospital (optional)"
        )

    def clean_reason(self):
        reason = (self.cleaned_data.get("reason") or "").strip()
        if not reason:
            raise forms.ValidationError("Please provide a reason for the request.")
        return reason

    def clean_admin_notes(self):
        return (self.cleaned_data.get("admin_notes") or "").strip()
