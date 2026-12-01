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
        "toggle_user_status": {"user_id": 1},
        "donor_details": {"donor_id": 1},
        "update_donor_availability": {"donor_id": 1},
        "patient_details": {"patient_id": 1},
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
        ):
            with self.subTest(route_name=route_name):
                page = self.client.get(reverse(route_name))
                self.assertEqual(page.status_code, 200)
                self.assertNotContains(page, 'href="#"')

        self.assertEqual(
            self.client.get(reverse("admin:index")).status_code,
            200,
        )

    def test_home_dashboard_link_uses_admin_route(self):
        self.client.force_login(self.admin)
        response = self.client.get(reverse("home"))
        self.assertContains(response, reverse("admin_dashboard"))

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
            ("user_details", "GET", {"user_id": 1}),
            ("toggle_user_status", "POST", {"user_id": 1}),
            ("donor_management", "GET", None),
            ("donor_details", "GET", {"donor_id": 1}),
            ("donor_export", "GET", None),
            ("update_donor_availability", "POST", {"donor_id": 1}),
            ("patient_management", "GET", None),
            ("patient_details", "GET", {"patient_id": 1}),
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
