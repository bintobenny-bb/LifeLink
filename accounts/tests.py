from datetime import date, timedelta
import json
import re
import tempfile
from pathlib import Path

from django.conf import settings
from django.core import mail
from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.test import SimpleTestCase, TestCase, TransactionTestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from donors.models import DonationRecord, DonorAlert, DonorProfile
from donors.services import DonorAlertError, send_donor_emergency_alert
from hospitals.models import HospitalProfile
from inventory.models import BloodInventory
from notifications.models import Notification
from patients.models import PatientProfile
from requests_app.models import BloodRequest
from .models import AuditLog, User


class AdminUrlConfigurationTests(SimpleTestCase):
    detail_route_kwargs = {
        "hospital_details": {"hospital_id": 1},
        "hospital_certificate_download": {"hospital_id": 1},
        "update_hospital_verification": {
            "hospital_id": 1,
            "status": "VERIFIED",
        },
        "user_details": {"user_id": 1},
        "user_edit": {"user_id": 1},
        "user_delete": {"user_id": 1},
        "toggle_user_status": {"user_id": 1},
        "donor_details": {"donor_id": 1},
        "update_donor_availability": {"donor_id": 1},
        "patient_details": {"patient_id": 1},
        "inventory_detail": {"inventory_id": 1},
        "inventory_edit": {"inventory_id": 1},
        "inventory_delete": {"inventory_id": 1},
        "update_inventory_testing_status": {"inventory_id": 1},
        "update_inventory_status": {"inventory_id": 1},
        "request_detail": {"request_id": 1},
        "request_edit": {"request_id": 1},
        "request_delete": {"request_id": 1},
        "update_request_status": {"request_id": 1},
        "notification_detail": {"notification_id": 1},
        "notification_edit": {"notification_id": 1},
        "notification_toggle_read": {"notification_id": 1},
        "notification_delete": {"notification_id": 1},
        "patient_request_detail": {"request_id": 1},
        "patient_request_cancel": {"request_id": 1},
        "hospital_inventory_detail": {"inventory_id": 1},
        "hospital_inventory_edit": {"inventory_id": 1},
        "hospital_inventory_testing": {"inventory_id": 1},
        "hospital_inventory_status": {"inventory_id": 1},
        "hospital_request_detail": {"request_id": 1},
        "hospital_request_review": {"request_id": 1},
        "donor_donation_certificate": {"record_id": 1},
        "notification_inbox_detail": {"notification_id": 1},
        "notification_inbox_toggle_read": {"notification_id": 1},
        "hospital_request_allocate": {"request_id": 1},
        "hospital_staff_edit": {"membership_id": 1},
        "hospital_staff_toggle": {"membership_id": 1},
        "hospital_donation_detail": {"record_id": 1},
        "hospital_donation_verify": {"record_id": 1},
        "hospital_unit_create_from_donation": {"record_id": 1},
        "hospital_unit_detail": {"unit_id": 1},
        "hospital_unit_action": {"unit_id": 1},
        "hospital_unit_tti_screen": {"unit_id": 1},
        "hospital_wastage_witness": {"wastage_id": 1},
        "hospital_family_link_verify": {"link_id": 1},
        "hospital_api_key_revoke": {"key_id": 1},
        "donor_family_link_revoke": {"link_id": 1},
        "patient_family_link_respond": {"link_id": 1},
        "patient_family_link_revoke": {"link_id": 1},
        "admin_wallet_reverse": {"tx_id": 1},
        "public_unit_journey": {"token": "sample-token"},
        "hospital_allocation_issue": {"request_id": 1, "allocation_id": 1},
        "hospital_allocation_release": {"request_id": 1, "allocation_id": 1},
        "hospital_send_donor_alert": {"donor_id": 1},
        "donor_alert_respond": {"alert_id": 1},
        "hospital_emergency_respond": {"target_id": 1},
        "emergency_launch": {"request_id": 1},
        "emergency_detail": {"broadcast_id": 1},
        "emergency_escalate": {"broadcast_id": 1},
        "donor_certificate_verify": {"token": "sampletoken"},
        "donor_camp_register": {"camp_id": 1},
        "donor_camp_cancel": {"camp_id": 1},
        "donor_appointment_cancel": {"appointment_id": 1},
        "hospital_camp_detail": {"camp_id": 1},
        "hospital_camp_attendance": {"camp_id": 1, "reg_id": 1},
        "hospital_appointment_status": {"appointment_id": 1},
        "hospital_transfer_action": {"transfer_id": 1},
    }

    def test_all_template_url_names_are_registered(self):
        template_dir = Path(settings.BASE_DIR) / "templates"
        url_tag = re.compile(r"{%\s*url\s+['\"]([\w:.-]+)['\"]")
        route_names = set()

        for template_path in template_dir.rglob("*.html"):
            route_names.update(url_tag.findall(
                template_path.read_text(encoding="utf-8")
            ))

        self.assertTrue(route_names)
        for route_name in sorted(route_names):
            with self.subTest(route_name=route_name):
                reverse(
                    route_name,
                    kwargs=self.detail_route_kwargs.get(route_name),
                )

        self.assertEqual(reverse("admin:index"), "/admin/")


class AdminLoginRedirectTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_user(
            username="staff-admin",
            email="admin@example.com",
            password="test-password",
            role=User.Role.ADMIN,
            is_staff=True,
        )

    def test_staff_admin_login_redirects_to_custom_admin_dashboard(self):
        response = self.client.post(
            f"{reverse('login')}?next={reverse('dashboard')}",
            {
                "username": self.admin.username,
                "password": "test-password",
            },
        )

        self.assertRedirects(
            response,
            reverse("admin_dashboard"),
            fetch_redirect_response=False,
        )

        for route_name in (
            "admin_dashboard",
            "hospital_management",
            "user_management",
            "donor_management",
            "patient_management",
            "inventory_management",
            "request_management",
            "notification_management",
            "reports_analytics",
            "admin_settings",
        ):
            with self.subTest(route_name=route_name):
                page = self.client.get(reverse(route_name))
                self.assertEqual(page.status_code, 200)
                self.assertNotContains(page, 'href="#"')

        self.assertEqual(
            self.client.get(reverse("admin:index")).status_code,
            200,
        )
        for route_name in (
            "admin:requests_app_bloodrequest_changelist",
            "admin:inventory_bloodinventory_changelist",
        ):
            with self.subTest(route_name=route_name):
                self.assertEqual(
                    self.client.get(reverse(route_name)).status_code,
                    200,
                )

    def test_home_dashboard_link_uses_admin_route(self):
        self.client.force_login(self.admin)
        response = self.client.get(reverse("home"))
        self.assertContains(response, reverse("admin_dashboard"))

    def test_dashboard_and_user_stat_cards_link_to_filtered_management_pages(self):
        individual = User.objects.create_user(
            username="card-individual",
            email="card-individual@example.com",
            password="test-password",
            role=User.Role.INDIVIDUAL,
        )
        hospital = User.objects.create_user(
            username="card-hospital",
            email="card-hospital@example.com",
            password="test-password",
            role=User.Role.HOSPITAL,
        )
        self.client.force_login(self.admin)

        dashboard = self.client.get(reverse("admin_dashboard"))
        for route_name in (
            "hospital_management",
            "user_management",
            "donor_management",
            "patient_management",
        ):
            self.assertContains(dashboard, reverse(route_name))
        self.assertContains(
            dashboard,
            reverse("inventory_management") + "?scope=available",
        )
        self.assertContains(
            dashboard,
            reverse("request_management") + "?status=PENDING",
        )
        self.assertContains(
            dashboard,
            reverse("request_management") + "?priority=EMERGENCY",
        )

        user_page = self.client.get(reverse("user_management"))
        for role in ("INDIVIDUAL", "HOSPITAL", "ADMIN"):
            self.assertContains(
                user_page,
                f'{reverse("user_management")}?role={role}',
            )

        for role, expected_user in (
            (User.Role.INDIVIDUAL, individual),
            (User.Role.HOSPITAL, hospital),
            (User.Role.ADMIN, self.admin),
        ):
            with self.subTest(role=role):
                response = self.client.get(
                    reverse("user_management"),
                    {"role": role},
                )
                self.assertEqual(list(response.context["users"]), [expected_user])

    def test_non_admin_cannot_access_custom_admin_dashboard(self):
        regular_user = User.objects.create_user(
            username="regular-user",
            email="user@example.com",
            password="test-password",
            role=User.Role.INDIVIDUAL,
        )
        self.client.force_login(regular_user)

        response = self.client.get(reverse("admin_dashboard"))

        self.assertRedirects(response, reverse("home"))

    def test_non_admin_cannot_access_admin_management_views(self):
        regular_user = User.objects.create_user(
            username="regular-user",
            email="user@example.com",
            password="test-password",
            role=User.Role.INDIVIDUAL,
        )
        self.client.force_login(regular_user)
        admin_views = (
            ("hospital_management", "GET", None),
            ("hospital_details", "GET", {"hospital_id": 1}),
            (
                "update_hospital_verification",
                "POST",
                {"hospital_id": 1, "status": "VERIFIED"},
            ),
            ("user_management", "GET", None),
            ("user_add", "GET", None),
            ("user_details", "GET", {"user_id": 1}),
            ("user_edit", "GET", {"user_id": 1}),
            ("user_delete", "POST", {"user_id": 1}),
            ("toggle_user_status", "POST", {"user_id": 1}),
            ("donor_management", "GET", None),
            ("donor_details", "GET", {"donor_id": 1}),
            ("donor_export", "GET", None),
            ("update_donor_availability", "POST", {"donor_id": 1}),
            ("patient_management", "GET", None),
            ("patient_details", "GET", {"patient_id": 1}),
            ("request_management", "GET", None),
            ("request_add", "GET", None),
            ("request_detail", "GET", {"request_id": 1}),
            ("notification_management", "GET", None),
            ("notification_add", "GET", None),
            ("reports_analytics", "GET", None),
            ("admin_settings", "GET", None),
        )

        for route_name, method, kwargs in admin_views:
            with self.subTest(route_name=route_name):
                url = reverse(route_name, kwargs=kwargs)
                response = getattr(self.client, method.lower())(url)
                self.assertRedirects(
                    response,
                    reverse("home"),
                    fetch_redirect_response=False,
                )


class RoleBasedLoginRedirectTests(TestCase):
    """Each role must land on its own dashboard, ignoring a ``next`` that
    points at a page the user cannot open (the old behaviour bounced
    individuals to the home page after a failed permission check)."""

    password = "test-password"

    def create_user(self, username, role, is_staff=False):
        return User.objects.create_user(
            username=username,
            email=f"{username}@example.com",
            password=self.password,
            role=role,
            is_staff=is_staff,
        )

    def login(self, username, next_url=None):
        url = reverse("login")
        if next_url:
            url = f"{url}?next={next_url}"
        return self.client.post(
            url,
            {"username": username, "password": self.password},
        )

    def test_individual_ignores_next_pointing_to_admin_page(self):
        self.create_user("plain-user", User.Role.INDIVIDUAL)

        response = self.login(
            "plain-user", next_url=reverse("admin_dashboard"))

        self.assertRedirects(
            response, reverse("dashboard"), fetch_redirect_response=False)

    def test_hospital_user_lands_on_hospital_dashboard(self):
        self.create_user("hospital-login", User.Role.HOSPITAL)

        response = self.login("hospital-login")

        self.assertRedirects(
            response, reverse("hospital_dashboard"),
            fetch_redirect_response=False,
        )

    def test_admin_lands_on_custom_admin_dashboard(self):
        self.create_user("staff-person", User.Role.ADMIN, is_staff=True)

        response = self.login("staff-person")

        self.assertRedirects(
            response, reverse("admin_dashboard"),
            fetch_redirect_response=False,
        )


class IndividualDashboardTests(TestCase):
    def test_missing_auth_dashboard_template_blocks_none(self):
        user = User.objects.create_user(
            username="dash-user",
            email="dash@example.com",
            password="test-password",
            role=User.Role.INDIVIDUAL,
        )
        self.client.force_login(user)

        response = self.client.get(reverse("dashboard"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, reverse("register_donor"))
        self.assertNotContains(response, reverse("donor_dashboard"))

    def test_non_individual_users_are_sent_home(self):
        user = User.objects.create_user(
            username="dash-hospital",
            email="dash-hospital@example.com",
            password="test-password",
            role=User.Role.HOSPITAL,
        )
        self.client.force_login(user)

        response = self.client.get(reverse("dashboard"))

        self.assertRedirects(response, reverse("home"))


class PublicPageNavigationTests(TestCase):
    """The shared navbar used to disappear on every page except home and
    login, leaving the dashboard pages without an account shortcut."""

    def test_login_page_hides_public_navigation(self):
        response = self.client.get(reverse("login"))

        self.assertNotContains(response, reverse("home") + "#about")

    def test_dashboard_keeps_public_navigation(self):
        user = User.objects.create_user(
            username="nav-user",
            email="nav@example.com",
            password="test-password",
            role=User.Role.INDIVIDUAL,
        )
        self.client.force_login(user)

        response = self.client.get(reverse("dashboard"))

        self.assertContains(response, reverse("home") + "#about")
        self.assertContains(response, 'class="logout-btn"')


class CustomUserManagerTests(TestCase):
    def test_create_superuser_sets_admin_role(self):
        superuser = User.objects.create_superuser(
            username="root", email="root@example.com", password="test-password"
        )

        self.assertEqual(superuser.role, User.Role.ADMIN)
        self.assertTrue(superuser.is_staff)
        self.assertTrue(superuser.is_superuser)



class CustomAdminUserCrudReportsSettingsTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_user(
            username="master-admin",
            email="master-admin@example.com",
            password="test-password-123",
            role=User.Role.ADMIN,
            is_staff=True,
        )
        self.client.force_login(self.admin)

    def test_admin_can_create_edit_and_delete_user_with_self_guard(self):
        create_resp = self.client.post(
            reverse("user_add"),
            {
                "username": "staff-new",
                "email": "staff-new@example.com",
                "first_name": "Alex",
                "last_name": "Morgan",
                "phone_number": "5551112222",
                "role": User.Role.INDIVIDUAL,
                "is_staff": False,
                "is_active": True,
                "password1": "a-strong-pass-987",
                "password2": "a-strong-pass-987",
            },
        )
        created = User.objects.get(username="staff-new")
        self.assertRedirects(
            create_resp, reverse("user_details", args=[created.id])
        )

        edit_resp = self.client.post(
            reverse("user_edit", args=[created.id]),
            {
                "username": "staff-new",
                "email": "staff-new@example.com",
                "first_name": "Alexandra",
                "last_name": "Morgan",
                "phone_number": "5553334444",
                "role": User.Role.HOSPITAL,
                "is_staff": False,
                "is_active": True,
            },
        )
        self.assertRedirects(
            edit_resp, reverse("user_details", args=[created.id])
        )
        created.refresh_from_db()
        self.assertEqual(created.first_name, "Alexandra")
        self.assertEqual(created.role, User.Role.HOSPITAL)

        # Cannot delete self
        self_del = self.client.post(
            reverse("user_delete", args=[self.admin.id])
        )
        self.assertRedirects(
            self_del, reverse("user_details", args=[self.admin.id])
        )
        self.assertTrue(User.objects.filter(pk=self.admin.id).exists())

        # Can delete other unreferenced user
        del_resp = self.client.post(reverse("user_delete", args=[created.id]))
        self.assertRedirects(del_resp, reverse("user_management"))
        self.assertFalse(User.objects.filter(pk=created.id).exists())

    def test_reports_analytics_and_settings_profile_password_update(self):
        reports = self.client.get(reverse("reports_analytics"))
        self.assertEqual(reports.status_code, 200)
        self.assertContains(reports, "Reports &amp; Analytics")
        self.assertContains(reports, reverse("inventory_export"))
        self.assertContains(reports, reverse("request_export"))

        profile_resp = self.client.post(
            reverse("admin_settings"),
            {
                "action": "update_profile",
                "first_name": "Lead",
                "last_name": "Admin",
                "email": "master-admin@example.com",
                "phone_number": "5559990000",
            },
        )
        self.assertRedirects(profile_resp, reverse("admin_settings"))
        self.admin.refresh_from_db()
        self.assertEqual(self.admin.first_name, "Lead")
        self.assertEqual(self.admin.phone_number, "5559990000")

        pw_resp = self.client.post(
            reverse("admin_settings"),
            {
                "action": "change_password",
                "old_password": "test-password-123",
                "new_password1": "new-secure-pass-456",
                "new_password2": "new-secure-pass-456",
            },
        )
        self.assertRedirects(pw_resp, reverse("admin_settings"))
        self.admin.refresh_from_db()
        self.assertTrue(self.admin.check_password("new-secure-pass-456"))


class PhaseTenSecurityProductionTests(TestCase):
    def setUp(self):
        cache.clear()
        self.admin = User.objects.create_superuser(
            username="p10-admin",
            email="p10-admin@example.com",
            password="test-password-123",
        )
        self.hospital_owner = User.objects.create_user(
            username="p10-hosp1",
            email="p10-hosp1@example.com",
            password="test-password-123",
            role=User.Role.HOSPITAL,
        )
        self.other_hospital_user = User.objects.create_user(
            username="p10-hosp2",
            email="p10-hosp2@example.com",
            password="test-password-123",
            role=User.Role.HOSPITAL,
        )
        self.individual_user = User.objects.create_user(
            username="p10-indiv",
            email="p10-indiv@example.com",
            password="test-password-123",
            role=User.Role.INDIVIDUAL,
        )

    def tearDown(self):
        cache.clear()

    def test_protected_hospital_certificate_access_control_and_audit(self):
        with tempfile.TemporaryDirectory() as tmp_media:
            with override_settings(MEDIA_ROOT=tmp_media):
                cert_file = SimpleUploadedFile(
                    "license_cert.pdf",
                    b"%PDF-1.4\n%LifeLink Test Certificate\n",
                    content_type="application/pdf",
                )
                hospital = HospitalProfile.objects.create(
                    user=self.hospital_owner,
                    hospital_name="Protected Cert Hospital",
                    registration_number="REG-P10-001",
                    hospital_type=HospitalProfile.HospitalType.PRIVATE,
                    contact_person="Dr. Alice",
                    contact_email="p10-hosp1@example.com",
                    contact_phone="9876543210",
                    registration_certificate=cert_file,
                    address="123 Medical Road",
                    district="Ernakulam",
                    city="Kochi",
                    state="Kerala",
                    postal_code="682001",
                )
                other_hospital = HospitalProfile.objects.create(
                    user=self.other_hospital_user,
                    hospital_name="Other Hospital",
                    registration_number="REG-P10-002",
                    hospital_type=HospitalProfile.HospitalType.PRIVATE,
                    contact_person="Dr. Bob",
                    contact_email="p10-hosp2@example.com",
                    contact_phone="9876543211",
                    address="456 Health Road",
                    district="Ernakulam",
                    city="Kochi",
                    state="Kerala",
                    postal_code="682002",
                )
                self.assertTrue(other_hospital.id)

                cert_url = reverse(
                    "hospital_certificate_download",
                    kwargs={"hospital_id": hospital.id},
                )

                # Anonymous user redirected to login
                anon_resp = self.client.get(cert_url)
                self.assertEqual(anon_resp.status_code, 302)

                # Individual user denied (403)
                self.client.force_login(self.individual_user)
                indiv_resp = self.client.get(cert_url)
                self.assertEqual(indiv_resp.status_code, 403)

                # Different hospital denied (403)
                self.client.force_login(self.other_hospital_user)
                other_resp = self.client.get(cert_url)
                self.assertEqual(other_resp.status_code, 403)

                # Owning hospital allowed (200)
                self.client.force_login(self.hospital_owner)
                owner_resp = self.client.get(cert_url)
                self.assertEqual(owner_resp.status_code, 200)
                owner_bytes = b"".join(owner_resp.streaming_content)
                self.assertIn(b"%PDF-1.4", owner_bytes)
                if getattr(owner_resp, "file_to_stream", None):
                    owner_resp.file_to_stream.close()

                # Staff admin allowed (200) + audit logged
                self.client.force_login(self.admin)
                admin_resp = self.client.get(f"{cert_url}?download=1")
                self.assertEqual(admin_resp.status_code, 200)
                admin_bytes = b"".join(admin_resp.streaming_content)
                self.assertIn(b"%PDF-1.4", admin_bytes)
                if getattr(admin_resp, "file_to_stream", None):
                    admin_resp.file_to_stream.close()

                self.assertEqual(
                    AuditLog.objects.filter(
                        action=AuditLog.ActionType.CERTIFICATE_ACCESSED,
                        target_id=str(hospital.id),
                    ).count(),
                    2,
                )

    @override_settings(LIFELINK_LOGIN_RATE_LIMIT=3, LIFELINK_LOGIN_RATE_WINDOW_SECONDS=300)
    def test_login_rate_limiting_and_audit_logging(self):
        login_url = reverse("login")
        for _ in range(3):
            resp = self.client.post(
                login_url,
                {"username": "p10-indiv", "password": "wrong-password"},
            )
            self.assertEqual(resp.status_code, 200)

        blocked_resp = self.client.post(
            login_url,
            {"username": "p10-indiv", "password": "wrong-password"},
        )
        self.assertEqual(blocked_resp.status_code, 429)
        self.assertContains(blocked_resp, "Too many failed login attempts", status_code=429)
        self.assertTrue(
            AuditLog.objects.filter(
                action=AuditLog.ActionType.LOGIN_FAILED
            ).exists()
        )
        self.assertTrue(
            AuditLog.objects.filter(
                action=AuditLog.ActionType.LOGIN_RATE_LIMITED
            ).exists()
        )

    @override_settings(
        TRUSTED_PROXY_IPS=["10.0.0.1", "10.0.1.0/24"],
        LIFELINK_LOGIN_RATE_LIMIT=2,
        LIFELINK_LOGIN_RATE_WINDOW_SECONDS=300,
    )
    def test_trusted_proxy_ip_extraction_and_spoof_resistance(self):
        from django.test import RequestFactory
        from accounts.rate_limit import get_client_ip

        rf = RequestFactory()
        # Untrusted REMOTE_ADDR cannot spoof X-Forwarded-For
        untrusted = rf.get(
            "/",
            REMOTE_ADDR="198.51.100.77",
            HTTP_X_FORWARDED_FOR="1.1.1.1",
        )
        self.assertEqual(get_client_ip(untrusted), "198.51.100.77")

        # Trusted proxy uses rightmost non-trusted IP (resists left-side spoof)
        trusted_chain = rf.get(
            "/",
            REMOTE_ADDR="10.0.0.1",
            HTTP_X_FORWARDED_FOR="9.9.9.9, 203.0.113.50, 10.0.1.42",
        )
        self.assertEqual(get_client_ip(trusted_chain), "203.0.113.50")

        # Malformed X-Forwarded-For falls back safely to REMOTE_ADDR
        malformed = rf.get(
            "/",
            REMOTE_ADDR="10.0.0.1",
            HTTP_X_FORWARDED_FOR="not-an-ip, <script>",
        )
        self.assertEqual(get_client_ip(malformed), "10.0.0.1")

        # Missing REMOTE_ADDR returns None safely
        missing = rf.get("/")
        missing.META["REMOTE_ADDR"] = ""
        self.assertIsNone(get_client_ip(missing))

        # Spoofed X-Forwarded-For cannot bypass login rate limit when REMOTE_ADDR is untrusted
        login_url = reverse("login")
        for idx in range(2):
            self.client.post(
                login_url,
                {"username": "p10-spoof", "password": "wrong"},
                REMOTE_ADDR="198.51.100.88",
                HTTP_X_FORWARDED_FOR=f"1.2.3.{idx + 1}",
            )
        blocked = self.client.post(
            login_url,
            {"username": "p10-spoof", "password": "wrong"},
            REMOTE_ADDR="198.51.100.88",
            HTTP_X_FORWARDED_FOR="1.2.3.99",
        )
        self.assertEqual(blocked.status_code, 429)

    def test_password_reset_flow_and_audit_log(self):
        resp = self.client.get(reverse("password_reset"))
        self.assertEqual(resp.status_code, 200)

        post_resp = self.client.post(
            reverse("password_reset"),
            {"email": "p10-indiv@example.com"},
        )
        self.assertRedirects(post_resp, reverse("password_reset_done"))
        self.assertEqual(len(mail.outbox), 1)
        self.assertTrue(
            AuditLog.objects.filter(
                action=AuditLog.ActionType.PASSWORD_RESET_REQUESTED
            ).exists()
        )

        # Extract uid/token link from reset email and complete reset
        match = re.search(
            r"(/accounts/reset/[^/]+/[^/\s]+/)",
            mail.outbox[0].body,
        )
        self.assertIsNotNone(match)
        confirm_page = self.client.get(match.group(1), follow=True)
        self.assertEqual(confirm_page.status_code, 200)

        confirm_url = confirm_page.redirect_chain[-1][0]
        save_resp = self.client.post(
            confirm_url,
            {
                "new_password1": "ResetStrongPass#2026",
                "new_password2": "ResetStrongPass#2026",
            },
        )
        self.assertRedirects(save_resp, reverse("password_reset_complete"))
        self.individual_user.refresh_from_db()
        self.assertTrue(
            self.individual_user.check_password("ResetStrongPass#2026")
        )

    def test_audit_log_viewer_and_database_backup_command(self):
        self.client.force_login(self.individual_user)
        denied = self.client.get(reverse("audit_logs"))
        self.assertEqual(denied.status_code, 302)

        with tempfile.TemporaryDirectory() as tmp_backup_dir:
            out_path = Path(tmp_backup_dir) / "test_backup.json"
            call_command("backup_database", output=str(out_path), verbosity=0)
            self.assertTrue(out_path.exists())
            parsed = json.loads(out_path.read_text(encoding="utf-8"))
            self.assertIsInstance(parsed, list)
            self.assertTrue(len(parsed) > 0)

        self.client.force_login(self.admin)
        viewer = self.client.get(
            reverse("audit_logs"),
            {"action": AuditLog.ActionType.BACKUP_CREATED},
        )
        self.assertEqual(viewer.status_code, 200)
        self.assertContains(viewer, "Database Backup Exported")

    def test_multilingual_switching_and_pwa_endpoints(self):
        # Switch to Malayalam
        lang_resp = self.client.post(
            reverse("set_language"),
            {"language": "ml", "next": reverse("home")},
            follow=True,
        )
        self.assertEqual(lang_resp.status_code, 200)
        self.assertContains(lang_resp, "ലോഗിൻ")

        # Switch back to English
        en_resp = self.client.post(
            reverse("set_language"),
            {"language": "en", "next": reverse("home")},
            follow=True,
        )
        self.assertEqual(en_resp.status_code, 200)
        self.assertContains(en_resp, "Login")

        # PWA endpoints
        manifest_resp = self.client.get(reverse("pwa_manifest"))
        self.assertEqual(manifest_resp.status_code, 200)
        self.assertEqual(manifest_resp.json()["short_name"], "LifeLink")

        sw_resp = self.client.get(reverse("pwa_service_worker"))
        self.assertEqual(sw_resp.status_code, 200)
        self.assertEqual(sw_resp["Service-Worker-Allowed"], "/")
        self.assertIn("lifelink-static-v24", sw_resp.content.decode("utf-8"))

        offline_resp = self.client.get(reverse("pwa_offline"))
        self.assertEqual(offline_resp.status_code, 200)
        self.assertContains(offline_resp, "LIFELINK PWA")
        self.assertEqual(offline_resp["X-Frame-Options"], "DENY")


class FinalIntegrationAuditTests(TestCase):
    def setUp(self):
        cache.clear()
        self.today = timezone.localdate()
        self.admin = User.objects.create_superuser(
            username="int-admin",
            email="int-admin@example.com",
            password="test-password-123",
        )
        self.hosp_user = User.objects.create_user(
            username="int-hosp",
            email="int-hosp@example.com",
            password="test-password-123",
            role=User.Role.HOSPITAL,
        )
        self.hospital = HospitalProfile.objects.create(
            user=self.hosp_user,
            hospital_name="Integration Medical Center",
            registration_number="INT-HOSP-01",
            hospital_type=HospitalProfile.HospitalType.GOVERNMENT,
            contact_person="Dr. Rao",
            contact_email="int-hosp@example.com",
            contact_phone="9876511111",
            address="10 Health Ave",
            city="Kochi",
            district="Ernakulam",
            state="Kerala",
            postal_code="682001",
        )
        self.patient_user = User.objects.create_user(
            username="int-patient",
            email="int-patient@example.com",
            password="test-password-123",
            role=User.Role.INDIVIDUAL,
        )
        self.patient = PatientProfile.objects.create(
            user=self.patient_user,
            date_of_birth=date(1994, 3, 15),
            gender=PatientProfile.Gender.FEMALE,
            address="20 Main St",
            city="Kochi",
            district="Ernakulam",
            state="Kerala",
            postal_code="682001",
            emergency_contact_name="Contact A",
            emergency_contact_phone="9876522222",
        )
        self.donor_user = User.objects.create_user(
            username="int-donor",
            email="int-donor@example.com",
            password="test-password-123",
            role=User.Role.INDIVIDUAL,
        )
        self.donor = DonorProfile.objects.create(
            user=self.donor_user,
            date_of_birth=date(1993, 7, 20),
            gender=DonorProfile.Gender.MALE,
            blood_group="O-",
            address="30 Donor Rd",
            city="Kochi",
            district="Ernakulam",
            state="Kerala",
            postal_code="682001",
            is_available=True,
            location_sharing_consent=True,
            contact_consent=True,
        )

    def test_cross_role_lifecycle_permissions_cooldown_and_no_unintended_admin_links(self):
        # 1. Patient submits blood request targeting hospital
        self.client.force_login(self.patient_user)
        sub_resp = self.client.post(
            reverse("patient_request_create"),
            {
                "blood_group": "O-",
                "component": BloodRequest.Component.WHOLE_BLOOD,
                "units_required": 2,
                "required_by": (self.today + timedelta(days=1)).isoformat(),
                "priority": BloodRequest.Priority.EMERGENCY,
                "reason": "Trauma surgery",
                "requesting_hospital": "",
                "additional_info": "Audit e2e lifecycle",
            },
        )
        self.assertEqual(sub_resp.status_code, 302)
        blood_req = BloodRequest.objects.get(patient=self.patient)

        # Patient portal pages must never expose /admin/ navigation
        pat_dash = self.client.get(reverse("patient_dashboard"))
        self.assertEqual(pat_dash.status_code, 200)
        self.assertNotContains(pat_dash, 'href="/admin/"')

        # 2. Donor portal check & no /admin/ links
        self.client.force_login(self.donor_user)
        donor_dash = self.client.get(reverse("donor_dashboard"))
        self.assertEqual(donor_dash.status_code, 200)
        self.assertNotContains(donor_dash, 'href="/admin/"')

        # 3. Admin verifies hospital via custom dashboard (creates audit log + notification)
        self.client.force_login(self.admin)
        self.client.post(
            reverse(
                "update_hospital_verification",
                args=[self.hospital.id, HospitalProfile.VerificationStatus.VERIFIED],
            )
        )
        self.hospital.refresh_from_db()
        self.assertEqual(
            self.hospital.verification_status,
            HospitalProfile.VerificationStatus.VERIFIED,
        )
        self.assertTrue(
            AuditLog.objects.filter(
                action=AuditLog.ActionType.HOSPITAL_VERIFIED,
                target_id=str(self.hospital.id),
            ).exists()
        )

        # Custom admin pages render custom routes (only explicit maintenance panel links to /admin/)
        req_page = self.client.get(reverse("request_management"))
        self.assertEqual(req_page.status_code, 200)
        self.assertNotContains(req_page, "/admin/requests_app/bloodrequest/")

        # Assign hospital to request and verify donor emergency alert cooldown
        blood_req.requesting_hospital = self.hospital
        blood_req.save(update_fields=["requesting_hospital", "updated_at"])

        alert = send_donor_emergency_alert(
            hospital=self.hospital,
            donor=self.donor,
            sent_by=self.hosp_user,
            message="Urgent O- blood needed at Integration Medical Center.",
            blood_request=blood_req,
        )
        self.assertEqual(DonorAlert.objects.filter(id=alert.id).count(), 1)
        with self.assertRaises(DonorAlertError):
            send_donor_emergency_alert(
                hospital=self.hospital,
                donor=self.donor,
                sent_by=self.hosp_user,
                message="Duplicate spam alert test.",
                blood_request=blood_req,
            )

        # 4. Hospital adds stock, portal has zero /admin/ links, reserves & issues stock
        self.client.force_login(self.hosp_user)
        hosp_dash = self.client.get(reverse("hospital_dashboard"))
        self.assertEqual(hosp_dash.status_code, 200)
        self.assertNotContains(hosp_dash, 'href="/admin/"')

        batch = BloodInventory.objects.create(
            hospital=self.hospital,
            blood_group="O-",
            component=BloodInventory.Component.WHOLE_BLOOD,
            batch_number="INT-BATCH-01",
            units_available=5,
            collection_date=self.today,
            expiry_date=self.today + timedelta(days=30),
            testing_status=BloodInventory.TestingStatus.CLEARED,
            inventory_status=BloodInventory.InventoryStatus.AVAILABLE,
        )
        self.client.post(
            reverse("hospital_request_allocate", args=[blood_req.id]),
            {"mode": "auto", "clinical_notes": "Reserved O- WB"},
        )
        allocation = blood_req.allocations.get()
        self.client.post(
            reverse(
                "hospital_allocation_issue",
                args=[blood_req.id, allocation.id],
            ),
            {"units_to_issue": 2, "crossmatch_verified": "on"},
        )
        blood_req.refresh_from_db()
        batch.refresh_from_db()
        self.assertEqual(blood_req.status, BloodRequest.RequestStatus.FULFILLED)
        self.assertEqual(batch.units_available, 3)
        self.assertTrue(
            Notification.objects.filter(
                recipient=self.patient_user, related_request=blood_req
            ).exists()
        )
        self.assertTrue(
            AuditLog.objects.filter(action=AuditLog.ActionType.STOCK_ALLOCATED).exists()
        )
        self.assertTrue(
            AuditLog.objects.filter(action=AuditLog.ActionType.STOCK_ISSUED).exists()
        )


class FinalBackupRecoveryTransactionTests(TransactionTestCase):
    def test_backup_database_and_loaddata_recovery_roundtrip(self):
        restored_user = User.objects.create_user(
            username="backup-recover-user",
            email="recover@example.com",
            password="RecoverPassword#123",
            role=User.Role.INDIVIDUAL,
        )
        AuditLog.objects.create(
            actor=restored_user,
            action=AuditLog.ActionType.LOGIN_SUCCESS,
            target_model="User",
            target_id=str(restored_user.id),
            details="Backup recovery check entry",
        )

        with tempfile.TemporaryDirectory() as tmp_dir:
            backup_file = Path(tmp_dir) / "recovery_snapshot.json"
            call_command("backup_database", output=str(backup_file), verbosity=0)
            self.assertTrue(backup_file.exists())

            call_command("flush", verbosity=0, interactive=False)
            self.assertEqual(User.objects.count(), 0)

            call_command("loaddata", str(backup_file), verbosity=0)
            loaded = User.objects.filter(username="backup-recover-user").first()
            self.assertIsNotNone(loaded)
            self.assertEqual(
                AuditLog.objects.filter(
                    actor=loaded, details="Backup recovery check entry"
                ).count(),
                1,
            )

    def test_encrypted_backup_checksum_and_isolated_restore_roundtrip(self):
        import hashlib
        import os
        from unittest.mock import patch
        from cryptography.fernet import Fernet

        key = Fernet.generate_key().decode("utf-8")
        restored_user = User.objects.create_user(
            username="enc-recover-user",
            email="encrecover@example.com",
            password="RecoverPassword#123",
            role=User.Role.INDIVIDUAL,
        )

        with tempfile.TemporaryDirectory() as tmp_dir:
            enc_file = Path(tmp_dir) / "recovery_snapshot.json.enc"
            plain_file = Path(tmp_dir) / "decrypted.json"
            with patch.dict(os.environ, {"LIFELINK_BACKUP_ENCRYPTION_KEY": key}):
                call_command("backup_database", output=str(enc_file), encrypt=True, verbosity=0)

            self.assertTrue(enc_file.exists())
            sha_file = Path(f"{enc_file}.sha256")
            self.assertTrue(sha_file.exists())
            expected_hash = hashlib.sha256(enc_file.read_bytes()).hexdigest()
            self.assertIn(expected_hash, sha_file.read_text(encoding="utf-8"))

            # Verify ciphertext does not contain plaintext username
            raw_bytes = enc_file.read_bytes()
            self.assertNotIn(b"enc-recover-user", raw_bytes)

            # Decrypt & restore into flushed isolated test DB
            plain_file.write_bytes(Fernet(key.encode("utf-8")).decrypt(raw_bytes))
            call_command("flush", verbosity=0, interactive=False)
            self.assertEqual(User.objects.count(), 0)
            call_command("loaddata", str(plain_file), verbosity=0)
            self.assertIsNotNone(
                User.objects.filter(username="enc-recover-user").first()
            )
