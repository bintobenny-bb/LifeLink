
from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.contrib.auth.views import LoginView, PasswordResetView
from django.shortcuts import redirect, render
from django.urls import reverse, reverse_lazy

from .audit import record_audit_event
from .forms import IndividualRegistrationForm
from .models import AuditLog, User
from .rate_limit import check_rate_limit, get_client_ip, reset_rate_limit


def register(request):
    if request.method == "POST":
        form = IndividualRegistrationForm(request.POST)

        if form.is_valid():
            form.save()
            messages.success(
                request,
                "Your LifeLink account has been created successfully!"
            )
            return redirect("login")
    else:
        form = IndividualRegistrationForm()

    return render(
        request,
        "accounts/register.html",
        {"form": form}
    )


class RoleBasedLoginView(LoginView):
    """Send each role to its own dashboard after signing in.

    A ``next`` parameter supplied by ``@login_required`` only makes sense for
    pages the user is allowed to open, so every user is routed to the
    dashboard that matches their role instead of blindly following it.
    """

    template_name = "accounts/login.html"

    def _rate_limit_identifier(self):
        ip = get_client_ip(self.request) or "unknown"
        username = (self.request.POST.get("username") or "").strip().lower()
        return f"{ip}:{username}"

    def post(self, request, *args, **kwargs):
        limit = getattr(settings, "LIFELINK_LOGIN_RATE_LIMIT", 10)
        window = getattr(settings, "LIFELINK_LOGIN_RATE_WINDOW_SECONDS", 300)
        ident = self._rate_limit_identifier()
        allowed, _ = check_rate_limit(
            scope="login",
            identifier=ident,
            limit=limit,
            window_seconds=window,
            increment=False,
        )
        if not allowed:
            record_audit_event(
                request=request,
                action=AuditLog.ActionType.LOGIN_RATE_LIMITED,
                target_model="User",
                target_id=(request.POST.get("username") or "")[:60],
                details="Exceeded maximum failed login attempts within rate-limit window.",
            )
            form = self.get_form()
            form.add_error(
                None,
                "Too many failed login attempts. Please wait a few minutes and try again.",
            )
            return self.render_to_response(self.get_context_data(form=form), status=429)
        return super().post(request, *args, **kwargs)

    def form_valid(self, form):
        ident = self._rate_limit_identifier()
        reset_rate_limit(scope="login", identifier=ident)
        response = super().form_valid(form)
        record_audit_event(
            request=self.request,
            actor=self.request.user,
            action=AuditLog.ActionType.LOGIN_SUCCESS,
            target_model="User",
            target_id=self.request.user.pk,
        )
        return response

    def form_invalid(self, form):
        limit = getattr(settings, "LIFELINK_LOGIN_RATE_LIMIT", 10)
        window = getattr(settings, "LIFELINK_LOGIN_RATE_WINDOW_SECONDS", 300)
        check_rate_limit(
            scope="login",
            identifier=self._rate_limit_identifier(),
            limit=limit,
            window_seconds=window,
            increment=True,
        )
        record_audit_event(
            request=self.request,
            action=AuditLog.ActionType.LOGIN_FAILED,
            target_model="User",
            target_id=(self.request.POST.get("username") or "")[:60],
            details="Invalid credentials submitted on login.",
        )
        return super().form_invalid(form)

    def get_success_url(self):
        return self.get_default_redirect_url()

    def get_default_redirect_url(self):
        user = self.request.user

        if user.role == User.Role.ADMIN and user.is_staff:
            return reverse("admin_dashboard")

        if user.role == User.Role.HOSPITAL:
            return reverse("hospital_dashboard")

        return reverse("dashboard")


@login_required
def dashboard(request):

    if request.user.role != User.Role.INDIVIDUAL:
        messages.error(
            request,
            "You are not authorized to access this dashboard."
        )
        return redirect("home")

    return render(
        request,
        "accounts/dashboard.html",
        {
            "has_donor_profile": hasattr(request.user, "donor_profile"),
            "has_patient_profile": hasattr(request.user, "patient_profile"),
        }
    )


class AuditedPasswordResetView(PasswordResetView):
    template_name = "accounts/password_reset_form.html"
    email_template_name = "accounts/password_reset_email.txt"
    subject_template_name = "accounts/password_reset_subject.txt"
    success_url = reverse_lazy("password_reset_done")

    def form_valid(self, form):
        record_audit_event(
            request=self.request,
            action=AuditLog.ActionType.PASSWORD_RESET_REQUESTED,
            target_model="User",
            details=f"Password reset initiated for email domain/address.",
        )
        return super().form_valid(form)
