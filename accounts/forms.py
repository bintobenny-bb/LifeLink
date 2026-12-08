from django import forms
from django.contrib.auth.forms import UserCreationForm

from .models import User


class IndividualRegistrationForm(UserCreationForm):

    class Meta:
        model = User
        fields = [
            "username",
            "email",
            "phone_number",
        ]

    def save(self, commit=True):
        user = super().save(commit=False)
        user.role = User.Role.INDIVIDUAL

        if commit:
            user.save()

        return user


class AdminUserCreateForm(UserCreationForm):
    """Admin dashboard form for creating a new LifeLink user account."""

    class Meta:
        model = User
        fields = [
            "username",
            "email",
            "first_name",
            "last_name",
            "phone_number",
            "role",
            "is_staff",
            "is_active",
        ]

    def clean_email(self):
        return (self.cleaned_data.get("email") or "").strip().lower()


class AdminUserUpdateForm(forms.ModelForm):
    """Admin dashboard form for editing an existing user account."""

    class Meta:
        model = User
        fields = [
            "username",
            "email",
            "first_name",
            "last_name",
            "phone_number",
            "role",
            "is_staff",
            "is_active",
        ]

    def __init__(self, *args, editing_self=False, **kwargs):
        super().__init__(*args, **kwargs)
        self.editing_self = editing_self

    def clean_email(self):
        return (self.cleaned_data.get("email") or "").strip().lower()

    def clean(self):
        cleaned_data = super().clean()
        if self.editing_self:
            if not cleaned_data.get("is_active"):
                self.add_error(
                    "is_active",
                    "You cannot deactivate your own account.",
                )
            if cleaned_data.get("role") != User.Role.ADMIN:
                self.add_error(
                    "role",
                    "You cannot remove your own Administrator role.",
                )
            if not cleaned_data.get("is_staff"):
                self.add_error(
                    "is_staff",
                    "You cannot remove your own staff access.",
                )
        return cleaned_data


class AdminAccountSettingsForm(forms.ModelForm):
    """Self-service profile settings form for the signed-in administrator."""

    class Meta:
        model = User
        fields = [
            "first_name",
            "last_name",
            "email",
            "phone_number",
        ]

    def clean_email(self):
        return (self.cleaned_data.get("email") or "").strip().lower()
