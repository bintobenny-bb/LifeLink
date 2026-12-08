from django.contrib.auth.decorators import login_required
from django.shortcuts import render, redirect
from django.contrib import messages
from django.db import transaction

from accounts.models import User
from .forms import HospitalRegistrationForm, HospitalProfileForm
from .models import HospitalProfile


def hospital_register(request):

    # Prevent logged-in users from creating another account
    if request.user.is_authenticated:
        return redirect("home")

    if request.method == "POST":
        account_form = HospitalRegistrationForm(request.POST)
        profile_form = HospitalProfileForm(
            request.POST,
            request.FILES
        )

        if account_form.is_valid() and profile_form.is_valid():
            with transaction.atomic():
                user = account_form.save()

                hospital = profile_form.save(commit=False)
                hospital.user = user
                hospital.save()

            messages.success(
                request,
                "Hospital registration submitted successfully. "
                "Your account is awaiting admin verification."
            )
            return redirect("login")

    else:
        account_form = HospitalRegistrationForm()
        profile_form = HospitalProfileForm()

    return render(
        request,
        "hospitals/register.html",
        {
            "account_form": account_form,
            "profile_form": profile_form,
        }
    )


@login_required
def hospital_dashboard(request):

    if request.user.role != User.Role.HOSPITAL:
        messages.error(
            request,
            "You are not authorized to access this page."
        )
        return redirect("home")

    hospital = HospitalProfile.objects.filter(user=request.user).first()
    if hospital is None:
        messages.error(
            request,
            "Your account does not have a hospital profile. Contact support.",
        )
        return redirect("home")

    if hospital.verification_status != HospitalProfile.VerificationStatus.VERIFIED:
        return render(
            request,
            "hospitals/pending_verification.html",
            {"hospital": hospital}
        )

    return render(
        request,
        "hospitals/dashboard.html",
        {"hospital": hospital}
    )
