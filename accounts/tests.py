import re
from pathlib import Path

from django.conf import settings
from django.test import SimpleTestCase, TestCase
from django.urls import reverse

from .models import User


class AdminUrlConfigurationTests(SimpleTestCase):
    detail_route_kwargs = {
        "hospital_details": {"hospital_id": 1},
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
