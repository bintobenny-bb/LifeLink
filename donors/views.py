from functools import wraps

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Count, Q, Sum
from django.http import HttpResponse, QueryDict
from django.shortcuts import get_object_or_404, redirect, render
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from accounts.models import User
from hospitals.models import HospitalProfile
from hospitals.permissions import resolve_hospital_access
from notifications.models import Notification
from notifications.services import create_notification
from patients.services import haversine_km
from .eligibility import calculate_donor_eligibility
from .forms import (
    DonationAppointmentForm,
    DonorProfileForm,
    DonorProfileUpdateForm,
)
from .models import (
    CampRegistration,
    CreditTransaction,
    DonationAppointment,
    DonationCamp,
    DonationRecord,
    DonorAlert,
    FamilyLink,
)
from .wallet import (
    WalletError,
    get_donor_wallet_summary,
    request_family_link,
    revoke_family_link,
)
from .recognition import (
    build_verification_qr_svg,
    get_donor_recognition_summary,
    get_public_recognition_leaderboard,
    get_record_verification_signature,
    send_due_appointment_reminders,
)
from .services import (
    DonorAlertError,
    get_nearby_emergency_requests,
    respond_to_donor_alert,
)


def donor_required(view_func):
    """Ensure the user is an authenticated Individual with a DonorProfile."""

    @wraps(view_func)
    def wrapped_view(request, *args, **kwargs):
        if request.user.role != User.Role.INDIVIDUAL:
            messages.error(
                request,
                "You are not authorized to access the donor portal.",
            )
            return redirect("home")

        if not hasattr(request.user, "donor_profile"):
            return redirect("register_donor")

        request.donor_profile = request.user.donor_profile
        return view_func(request, *args, **kwargs)

    return login_required(wrapped_view)


@login_required
def register_donor(request):
    if request.user.role != User.Role.INDIVIDUAL:
        messages.error(
            request, "You are not authorized to register as a donor."
        )
        return redirect("home")

    if hasattr(request.user, "donor_profile"):
        return redirect("donor_dashboard")

    if request.method == "POST":
        form = DonorProfileForm(request.POST)

        if form.is_valid():
            donor_profile = form.save(commit=False)
            donor_profile.user = request.user
            if donor_profile.is_available:
                donor_profile.availability_updated_at = timezone.now()
            donor_profile.save()

            messages.success(
                request,
                "Your donor profile has been created successfully!",
            )
            return redirect("donor_dashboard")
    else:
        form = DonorProfileForm()

    return render(
        request,
        "donors/register.html",
        {"form": form},
    )


@donor_required
def donor_dashboard(request):
    donor = request.donor_profile
    eligibility = calculate_donor_eligibility(donor)

    donation_qs = DonationRecord.objects.filter(donor=donor).select_related(
        "hospital"
    )
    donation_stats = donation_qs.aggregate(
        total=Count("id"),
        verified=Count(
            "id",
            filter=Q(
                verification_status=DonationRecord.VerificationStatus.VERIFIED
            ),
        ),
        units_donated=Sum(
            "units_donated",
            filter=Q(
                verification_status=DonationRecord.VerificationStatus.VERIFIED
            ),
        ),
    )

    recent_donations = donation_qs.order_by("-donation_date", "-id")[:5]
    nearby_requests = get_nearby_emergency_requests(donor, limit=5)

    user_notifications = Notification.objects.filter(recipient=request.user)
    unread_notifications_count = user_notifications.filter(
        is_read=False
    ).count()
    recent_notifications = user_notifications.order_by("-created_at", "-id")[:5]
    pending_alerts = (
        DonorAlert.objects.filter(
            donor=donor,
            response_status=DonorAlert.ResponseStatus.PENDING,
        )
        .select_related("hospital", "blood_request")
        .order_by("-created_at", "-id")[:5]
    )
    pending_alerts_count = DonorAlert.objects.filter(
        donor=donor,
        response_status=DonorAlert.ResponseStatus.PENDING,
    ).count()

    return render(
        request,
        "donors/dashboard.html",
        {
            "donor": donor,
            "eligibility": eligibility,
            "total_donations": donation_stats["total"] or 0,
            "verified_donations_count": donation_stats["verified"] or 0,
            "total_units_donated": donation_stats["units_donated"] or 0,
            "recent_donations": recent_donations,
            "nearby_requests": nearby_requests,
            "recent_notifications": recent_notifications,
            "unread_notifications_count": unread_notifications_count,
            "pending_alerts": pending_alerts,
            "pending_alerts_count": pending_alerts_count,
        },
    )


@donor_required
def donor_profile_edit(request):
    donor = request.donor_profile

    if request.method == "POST":
        form = DonorProfileUpdateForm(
            request.POST, instance=donor, user=request.user
        )
        if form.is_valid():
            form.save()
            messages.success(
                request,
                "Your donor profile, contact details, and consent preferences have been updated.",
            )
            return redirect("donor_dashboard")
    else:
        form = DonorProfileUpdateForm(instance=donor, user=request.user)

    return render(
        request,
        "donors/profile_edit.html",
        {
            "donor": donor,
            "form": form,
        },
    )


@donor_required
@require_POST
def donor_availability_toggle(request):
    donor = request.donor_profile
    requested = request.POST.get("availability", "").strip().lower()

    if requested == "available":
        new_state = True
    elif requested == "unavailable":
        new_state = False
    else:
        new_state = not donor.is_available

    donor.is_available = new_state
    donor.availability_updated_at = timezone.now()
    donor.save(
        update_fields=["is_available", "availability_updated_at", "updated_at"]
    )

    status_word = "available" if donor.is_available else "unavailable"
    messages.success(
        request,
        f"Your donation availability is now marked as {status_word}.",
    )
    return redirect("donor_dashboard")


@donor_required
def donor_eligibility(request):
    donor = request.donor_profile
    selected_type = request.GET.get(
        "type", DonationRecord.DonationType.WHOLE_BLOOD
    ).strip()
    if selected_type not in DonationRecord.DonationType.values:
        selected_type = DonationRecord.DonationType.WHOLE_BLOOD

    eligibility = calculate_donor_eligibility(
        donor, target_donation_type=selected_type
    )

    return render(
        request,
        "donors/eligibility.html",
        {
            "donor": donor,
            "eligibility": eligibility,
            "selected_type": selected_type,
            "donation_type_choices": DonationRecord.DonationType.choices,
        },
    )


@donor_required
def donor_donation_history(request):
    donor = request.donor_profile
    search_query = request.GET.get("q", "").strip()
    selected_status = request.GET.get("status", "").strip()
    selected_type = request.GET.get("type", "").strip()

    if selected_status not in DonationRecord.VerificationStatus.values:
        selected_status = ""
    if selected_type not in DonationRecord.DonationType.values:
        selected_type = ""

    records_qs = DonationRecord.objects.filter(donor=donor).select_related(
        "hospital"
    )
    if search_query:
        records_qs = records_qs.filter(
            Q(certificate_number__icontains=search_query)
            | Q(hospital__hospital_name__icontains=search_query)
            | Q(hospital__city__icontains=search_query)
        )
    if selected_status:
        records_qs = records_qs.filter(verification_status=selected_status)
    if selected_type:
        records_qs = records_qs.filter(donation_type=selected_type)

    records_qs = records_qs.order_by("-donation_date", "-id")
    page_obj = Paginator(records_qs, 10).get_page(request.GET.get("page"))

    params = QueryDict("", mutable=True)
    if search_query:
        params["q"] = search_query
    if selected_status:
        params["status"] = selected_status
    if selected_type:
        params["type"] = selected_type

    all_records = DonationRecord.objects.filter(donor=donor)
    stats = all_records.aggregate(
        total=Count("id"),
        verified=Count(
            "id",
            filter=Q(
                verification_status=DonationRecord.VerificationStatus.VERIFIED
            ),
        ),
        units=Sum(
            "units_donated",
            filter=Q(
                verification_status=DonationRecord.VerificationStatus.VERIFIED
            ),
        ),
        pending=Count(
            "id",
            filter=Q(
                verification_status=DonationRecord.VerificationStatus.PENDING
            ),
        ),
    )

    return render(
        request,
        "donors/donation_history.html",
        {
            "donor": donor,
            "records": page_obj.object_list,
            "page_obj": page_obj,
            "filtered_count": records_qs.count(),
            "pagination_query": params.urlencode(),
            "search_query": search_query,
            "selected_status": selected_status,
            "selected_type": selected_type,
            "status_choices": DonationRecord.VerificationStatus.choices,
            "donation_type_choices": DonationRecord.DonationType.choices,
            "total_records": stats["total"] or 0,
            "verified_count": stats["verified"] or 0,
            "total_units_donated": stats["units"] or 0,
            "pending_count": stats["pending"] or 0,
        },
    )


@donor_required
def donor_donation_certificate(request, record_id):
    donor = request.donor_profile
    record = get_object_or_404(
        DonationRecord.objects.select_related("hospital", "donor__user"),
        id=record_id,
        donor=donor,
    )

    if not record.is_certificate_available:
        messages.error(
            request,
            "Donation certificates are available only for verified donation records.",
        )
        return redirect("donor_donation_history")

    verify_url = request.build_absolute_uri(
        reverse("donor_certificate_verify", args=[record.verification_token])
    )
    qr_svg = build_verification_qr_svg(verify_url)
    verification_signature = get_record_verification_signature(record)

    context = {
        "donor": donor,
        "record": record,
        "verify_url": verify_url,
        "qr_svg": qr_svg,
        "verification_signature": verification_signature,
    }

    if request.GET.get("download") == "1":
        html = render_to_string(
            "donors/certificate_download.html", context, request=request
        )
        response = HttpResponse(html, content_type="text/html; charset=utf-8")
        response["Content-Disposition"] = (
            f'attachment; filename="LifeLink-Certificate-{record.certificate_number}.html"'
        )
        return response

    return render(request, "donors/certificate.html", context)


@donor_required
def donor_alert_list(request):
    donor = request.donor_profile
    selected_status = request.GET.get("status", "").strip()
    if selected_status not in DonorAlert.ResponseStatus.values:
        selected_status = ""

    alerts_qs = DonorAlert.objects.filter(donor=donor).select_related(
        "hospital", "blood_request"
    )
    if selected_status:
        alerts_qs = alerts_qs.filter(response_status=selected_status)
    alerts_qs = alerts_qs.order_by("-created_at", "-id")

    page_obj = Paginator(alerts_qs, 10).get_page(request.GET.get("page"))

    counts = DonorAlert.objects.filter(donor=donor).aggregate(
        total=Count("id"),
        pending=Count(
            "id",
            filter=Q(response_status=DonorAlert.ResponseStatus.PENDING),
        ),
        accepted=Count(
            "id",
            filter=Q(response_status=DonorAlert.ResponseStatus.ACCEPTED),
        ),
        declined=Count(
            "id",
            filter=Q(response_status=DonorAlert.ResponseStatus.DECLINED),
        ),
    )

    return render(
        request,
        "donors/alerts.html",
        {
            "donor": donor,
            "alerts": page_obj.object_list,
            "page_obj": page_obj,
            "selected_status": selected_status,
            "status_choices": DonorAlert.ResponseStatus.choices,
            "total_alerts": counts["total"] or 0,
            "pending_alerts": counts["pending"] or 0,
            "accepted_alerts": counts["accepted"] or 0,
            "declined_alerts": counts["declined"] or 0,
        },
    )


@donor_required
@require_POST
def donor_alert_respond(request, alert_id):
    donor = request.donor_profile
    get_object_or_404(DonorAlert, id=alert_id, donor=donor)
    status_choice = request.POST.get("response_status", "").strip()
    response_note = request.POST.get("response_note", "").strip()

    try:
        alert = respond_to_donor_alert(
            alert_id=alert_id,
            donor=donor,
            status=status_choice,
            response_note=response_note,
        )
        messages.success(
            request,
            f"Your response ({alert.get_response_status_display()}) was sent to "
            f"{alert.hospital.hospital_name}.",
        )
    except DonorAlertError as exc:
        messages.error(request, str(exc))

    next_target = request.POST.get("next", "").strip()
    if next_target == "dashboard":
        return redirect("donor_dashboard")
    return redirect("donor_alert_list")


@login_required
def donor_certificate_verify(request, token):
    """Authorized QR/token verification page for verified hospitals and staff admins."""
    user = request.user
    is_admin = user.role == User.Role.ADMIN and user.is_staff
    resolved_hospital, _, _, _, _ = resolve_hospital_access(user)
    is_verified_hospital = (
        resolved_hospital is not None
        and resolved_hospital.verification_status
        == HospitalProfile.VerificationStatus.VERIFIED
    )
    record = DonationRecord.objects.select_related(
        "donor", "donor__user", "hospital"
    ).filter(verification_token=token).first()
    is_owning_donor = (
        record is not None
        and user.role == User.Role.INDIVIDUAL
        and record.donor.user_id == user.id
    )

    if not (is_admin or is_verified_hospital or is_owning_donor):
        messages.error(
            request,
            "Only verified hospitals, administrators, or the certificate holder may verify donation QR records.",
        )
        return redirect("home")

    if record is None or not record.is_certificate_available:
        return render(
            request,
            "donors/certificate_verify.html",
            {"is_valid": False, "record": record},
            status=404 if record is None else 200,
        )

    signature = get_record_verification_signature(record)
    return render(
        request,
        "donors/certificate_verify.html",
        {
            "is_valid": True,
            "record": record,
            "donor": record.donor,
            "verification_signature": signature,
        },
    )


@donor_required
def donor_recognition(request):
    donor = request.donor_profile
    summary = get_donor_recognition_summary(donor)
    leaderboard = get_public_recognition_leaderboard()

    return render(
        request,
        "donors/recognition.html",
        {
            "donor": donor,
            "recognition": summary,
            "leaderboard": leaderboard,
        },
    )


@donor_required
@require_POST
def donor_recognition_privacy_toggle(request):
    donor = request.donor_profile
    donor.public_recognition_opt_in = not donor.public_recognition_opt_in
    donor.save(update_fields=["public_recognition_opt_in", "updated_at"])
    if donor.public_recognition_opt_in:
        messages.success(
            request,
            "You opted in to appear on the public voluntary donor recognition leaderboard.",
        )
    else:
        messages.info(
            request,
            "You opted out of public donor recognition leaderboard display.",
        )
    return redirect("donor_recognition")


@donor_required
def donor_camp_list(request):
    donor = request.donor_profile
    today = timezone.localdate()
    search_query = request.GET.get("q", "").strip()

    camps_qs = (
        DonationCamp.objects.filter(
            status__in=[
                DonationCamp.CampStatus.UPCOMING,
                DonationCamp.CampStatus.ONGOING,
            ],
            camp_date__gte=today,
        )
        .select_related("hospital")
        .prefetch_related("registrations")
    )
    if search_query:
        camps_qs = camps_qs.filter(
            Q(title__icontains=search_query)
            | Q(city__icontains=search_query)
            | Q(district__icontains=search_query)
            | Q(venue__icontains=search_query)
            | Q(hospital__hospital_name__icontains=search_query)
        )

    my_regs = {
        reg.camp_id: reg
        for reg in CampRegistration.objects.filter(donor=donor)
    }

    donor_district = (donor.district or "").strip().lower()
    use_coords = (
        donor.location_sharing_consent
        and donor.latitude is not None
        and donor.longitude is not None
    )

    camps = []
    for camp in camps_qs:
        distance_km = None
        if use_coords and camp.latitude is not None and camp.longitude is not None:
            distance_km = haversine_km(
                donor.latitude, donor.longitude, camp.latitude, camp.longitude
            )
        reg = my_regs.get(camp.id)
        camps.append({
            "camp": camp,
            "distance_km": distance_km,
            "registration": reg,
            "is_registered": (
                reg is not None
                and reg.status != CampRegistration.RegistrationStatus.CANCELLED
            ),
            "remaining_spots": camp.remaining_spots,
            "sort_key": (
                distance_km is None,
                distance_km if distance_km is not None else 999999.0,
                0
                if donor_district
                and (camp.district or "").strip().lower() == donor_district
                else 1,
                camp.camp_date,
                camp.id,
            ),
        })

    camps.sort(key=lambda item: item["sort_key"])
    return render(
        request,
        "donors/camps.html",
        {
            "donor": donor,
            "camps": camps,
            "search_query": search_query,
        },
    )


@donor_required
@require_POST
def donor_camp_register(request, camp_id):
    donor = request.donor_profile
    today = timezone.localdate()

    with transaction.atomic():
        camp = get_object_or_404(
            DonationCamp.objects.select_for_update(),
            pk=camp_id,
        )
        if (
            camp.status
            not in {
                DonationCamp.CampStatus.UPCOMING,
                DonationCamp.CampStatus.ONGOING,
            }
            or camp.camp_date < today
        ):
            messages.error(request, "This donation camp is no longer open for registration.")
            return redirect("donor_camp_list")

        existing = CampRegistration.objects.filter(
            camp=camp, donor=donor
        ).first()
        if (
            existing is not None
            and existing.status != CampRegistration.RegistrationStatus.CANCELLED
        ):
            messages.info(request, "You are already registered for this camp.")
            return redirect("donor_camp_list")

        if camp.remaining_spots <= 0:
            messages.error(request, "This donation camp has reached full capacity.")
            return redirect("donor_camp_list")

        if existing is None:
            CampRegistration.objects.create(
                camp=camp,
                donor=donor,
                status=CampRegistration.RegistrationStatus.REGISTERED,
            )
        else:
            existing.status = CampRegistration.RegistrationStatus.REGISTERED
            existing.save(update_fields=["status", "updated_at"])

    messages.success(
        request,
        f"Registered successfully for donation camp \"{camp.title}\" on "
        f"{camp.camp_date.strftime('%d %b %Y')}.",
    )
    return redirect("donor_camp_list")


@donor_required
@require_POST
def donor_camp_cancel(request, camp_id):
    donor = request.donor_profile
    reg = get_object_or_404(CampRegistration, camp_id=camp_id, donor=donor)
    if reg.status == CampRegistration.RegistrationStatus.ATTENDED:
        messages.error(
            request, "Completed camp attendance records cannot be cancelled."
        )
        return redirect("donor_camp_list")

    reg.status = CampRegistration.RegistrationStatus.CANCELLED
    reg.save(update_fields=["status", "updated_at"])
    messages.success(
        request, f"Cancelled registration for \"{reg.camp.title}\"."
    )
    return redirect("donor_camp_list")


@donor_required
def donor_appointments(request):
    donor = request.donor_profile
    send_due_appointment_reminders(donor=donor)
    slot_capacity = int(
        getattr(settings, "LIFELINK_APPOINTMENT_SLOT_CAPACITY", 3)
    )

    if request.method == "POST":
        form = DonationAppointmentForm(request.POST)
        if form.is_valid():
            hospital = form.cleaned_data["hospital"]
            appt_date = form.cleaned_data["appointment_date"]
            time_slot = form.cleaned_data["time_slot"]

            with transaction.atomic():
                booked_in_slot = (
                    DonationAppointment.objects.select_for_update()
                    .filter(
                        hospital=hospital,
                        appointment_date=appt_date,
                        time_slot=time_slot,
                        status=DonationAppointment.AppointmentStatus.BOOKED,
                    )
                    .count()
                )
                duplicate = DonationAppointment.objects.filter(
                    donor=donor,
                    hospital=hospital,
                    appointment_date=appt_date,
                    time_slot=time_slot,
                    status=DonationAppointment.AppointmentStatus.BOOKED,
                ).exists()
                if duplicate:
                    messages.error(
                        request,
                        "You already have a booked appointment for this hospital and time slot.",
                    )
                    return redirect("donor_appointments")

                if booked_in_slot >= slot_capacity:
                    messages.error(
                        request,
                        "Selected time slot is full. Please choose another available slot.",
                    )
                    return redirect("donor_appointments")

                appt = form.save(commit=False)
                appt.donor = donor
                appt.save()

            create_notification(
                recipient=request.user,
                notification_type=Notification.NotificationType.APPOINTMENT_REMINDER,
                title=f"Appointment Confirmed: {appt.appointment_date.strftime('%d %b %Y')}",
                message=(
                    f"Your {appt.get_donation_type_display()} donation appointment "
                    f"at {hospital.hospital_name} ({appt.get_time_slot_display()}) is booked."
                ),
            )
            messages.success(
                request,
                f"Appointment booked at {hospital.hospital_name} for "
                f"{appt.appointment_date.strftime('%d %b %Y')} ({appt.get_time_slot_display()}).",
            )
            return redirect("donor_appointments")
    else:
        form = DonationAppointmentForm()

    appointments = (
        DonationAppointment.objects.filter(donor=donor)
        .select_related("hospital")
        .order_by("-appointment_date", "-id")
    )

    # Preview slot availability for chosen/today date across verified hospitals
    preview_date = timezone.localdate()
    raw_date = request.GET.get("date", "").strip()
    if raw_date:
        try:
            preview_date = timezone.datetime.strptime(
                raw_date, "%Y-%m-%d"
            ).date()
        except ValueError:
            pass

    slot_counts = {
        (row["hospital_id"], row["time_slot"]): row["cnt"]
        for row in DonationAppointment.objects.filter(
            appointment_date=preview_date,
            status=DonationAppointment.AppointmentStatus.BOOKED,
        )
        .values("hospital_id", "time_slot")
        .annotate(cnt=Count("id"))
    }
    verified_hospitals = HospitalProfile.objects.filter(
        verification_status=HospitalProfile.VerificationStatus.VERIFIED
    ).order_by("hospital_name")[:6]
    hospital_slots = [
        {
            "hospital": hosp,
            "slots": [
                {
                    "value": slot_val,
                    "label": slot_label,
                    "remaining": max(
                        0,
                        slot_capacity
                        - slot_counts.get((hosp.id, slot_val), 0),
                    ),
                }
                for slot_val, slot_label in DonationAppointment.TimeSlot.choices
            ],
        }
        for hosp in verified_hospitals
    ]

    return render(
        request,
        "donors/appointments.html",
        {
            "donor": donor,
            "form": form,
            "appointments": appointments,
            "hospital_slots": hospital_slots,
            "preview_date": preview_date,
            "slot_capacity": slot_capacity,
        },
    )


@donor_required
@require_POST
def donor_appointment_cancel(request, appointment_id):
    donor = request.donor_profile
    appt = get_object_or_404(
        DonationAppointment, pk=appointment_id, donor=donor
    )
    if appt.status != DonationAppointment.AppointmentStatus.BOOKED:
        messages.error(request, "Only booked appointments can be cancelled.")
        return redirect("donor_appointments")

    appt.status = DonationAppointment.AppointmentStatus.CANCELLED
    appt.save(update_fields=["status", "updated_at"])
    messages.success(
        request,
        f"Cancelled appointment on {appt.appointment_date.strftime('%d %b %Y')}.",
    )
    return redirect("donor_appointments")


@donor_required
def donor_wallet(request):
    donor = request.donor_profile
    summary = get_donor_wallet_summary(donor)
    family_links = (
        FamilyLink.objects.filter(donor=donor)
        .select_related("patient", "patient__user", "verifying_hospital")
        .order_by("-created_at", "-id")
    )
    verified_hospitals = HospitalProfile.objects.filter(
        verification_status=HospitalProfile.VerificationStatus.VERIFIED
    ).order_by("hospital_name")

    return render(
        request,
        "donors/wallet.html",
        {
            "donor": donor,
            "wallet": summary,
            "transactions": summary["transactions"][:30],
            "family_links": family_links,
            "relationship_choices": FamilyLink.RelationshipType.choices,
            "verified_hospitals": verified_hospitals,
        },
    )


@donor_required
@require_POST
def donor_family_link_request(request):
    donor = request.donor_profile
    patient_identifier = request.POST.get("patient_identifier", "").strip()
    relationship = request.POST.get("relationship", "").strip()
    hospital_id = request.POST.get("hospital_id") or None
    hospital = None
    if hospital_id:
        hospital = HospitalProfile.objects.filter(pk=hospital_id).first()

    try:
        link = request_family_link(
            donor=donor,
            patient_identifier=patient_identifier,
            relationship=relationship,
            hospital=hospital,
        )
    except WalletError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(
            request,
            f"Family link request sent to {link.patient.user.username} for consent.",
        )
    return redirect("donor_wallet")


@donor_required
@require_POST
def donor_family_link_revoke(request, link_id):
    donor = request.donor_profile
    link = get_object_or_404(FamilyLink, pk=link_id, donor=donor)
    reason = request.POST.get("reason", "").strip() or "Revoked by donor."
    try:
        revoke_family_link(link_id=link.id, actor=request.user, reason=reason)
    except WalletError as exc:
        messages.error(request, str(exc))
    else:
        messages.info(request, "Family link has been revoked.")
    return redirect("donor_wallet")
