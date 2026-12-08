from django import forms

from accounts.models import User
from requests_app.models import BloodRequest
from .models import Notification


class NotificationForm(forms.ModelForm):
    """Admin form for creating and updating platform notifications."""

    class Meta:
        model = Notification
        fields = [
            "recipient",
            "notification_type",
            "title",
            "message",
            "related_request",
            "is_read",
        ]
        widgets = {
            "title": forms.TextInput(
                attrs={"placeholder": "Enter a clear notification title"}
            ),
            "message": forms.Textarea(
                attrs={"rows": 4, "placeholder": "Write the notification message"}
            ),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["recipient"].queryset = User.objects.order_by("username")
        self.fields["related_request"].queryset = (
            BloodRequest.objects.order_by("-created_at")
        )
        self.fields["related_request"].empty_label = (
            "No linked blood request (optional)"
        )

    def clean_title(self):
        title = (self.cleaned_data.get("title") or "").strip()
        if not title:
            raise forms.ValidationError("Notification title is required.")
        return title

    def clean_message(self):
        message = (self.cleaned_data.get("message") or "").strip()
        if not message:
            raise forms.ValidationError("Notification message is required.")
        return message
