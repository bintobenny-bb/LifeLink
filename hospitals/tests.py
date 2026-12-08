
from django.test import TestCase
from django.urls import reverse

from accounts.models import User
from hospitals.models import HospitalProfile


class HospitalDashboardTests(TestCase):
    def create_hospital_user(self):
        return User.objects.create_user(
            username="hospital-user",
            email="hospital@example.com",
            password="test-password",
            role=User.Role.HOSPITAL,
        )

    def test_dashboard_handles_missing_hospital_profile(self):
        hospital_user = self.create_hospital_user()
        self.client.force_login(hospital_user)

        response = self.client.get(reverse("hospital_dashboard"))

        self.assertRedirects(
            response,
            reverse("home"),
            fetch_redirect_response=False,
        )

    def test_pending_hospital_can_open_pending_verification_page(self):
        hospital_user = self.create_hospital_user()
        hospital = HospitalProfile.objects.create(
            user=hospital_user,
            hospital_name="Northfield Hospital",
            registration_number="HOSP-TEST-001",
            hospital_type=HospitalProfile.HospitalType.GOVERNMENT,
            contact_person="Hospital Contact",
            contact_email="contact@hospital.example",
            contact_phone="5550001000",
            address="1 Hospital Road",
            city="Northfield",
            district="North",
            state="Example State",
            postal_code="12345",
        )
        self.client.force_login(hospital_user)

        response = self.client.get(reverse("hospital_dashboard"))

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "hospitals/pending_verification.html")
        self.assertEqual(response.context["hospital"], hospital)


class HospitalRegistrationFormTests(TestCase):
    """The map is optional, but coordinates must arrive as a pair."""

    valid_profile_data = {
        "hospital_name": "Form Hospital",
        "registration_number": "HOSP-FORM-1",
        "hospital_type": HospitalProfile.HospitalType.PRIVATE,
        "contact_person": "Contact Person",
        "contact_email": "contact@form.example",
        "contact_phone": "5550001234",
        "address": "1 Hospital Road",
        "city": "Northfield",
        "district": "North",
        "state": "Example State",
        "postal_code": "12345",
    }

    def test_profile_form_accepts_registration_without_coordinates(self):
        from hospitals.forms import HospitalProfileForm

        form = HospitalProfileForm(data=self.valid_profile_data)

        self.assertTrue(form.is_valid(), form.errors)

    def test_profile_form_rejects_partial_coordinates(self):
        from hospitals.forms import HospitalProfileForm

        form = HospitalProfileForm(
            data={**self.valid_profile_data, "latitude": "10.8505"}
        )

        self.assertFalse(form.is_valid())
        self.assertIn(
            "Please select your hospital location on the map.",
            form.non_field_errors(),
        )

    def test_profile_form_accepts_full_coordinates(self):
        from hospitals.forms import HospitalProfileForm

        form = HospitalProfileForm(
            data={
                **self.valid_profile_data,
                "latitude": "10.8505",
                "longitude": "76.2711",
            }
        )

        self.assertTrue(form.is_valid(), form.errors)


class HospitalRegistrationViewTests(TestCase):
    def test_registration_creates_user_with_hospital_role(self):
        response = self.client.post(
            reverse("hospital_register"),
            {
                "username": "new-hospital",
                "email": "new-hospital@example.com",
                "phone_number": "5550005678",
                "password1": "a-strong-pass-123",
                "password2": "a-strong-pass-123",
                **HospitalRegistrationFormTests.valid_profile_data,
            },
        )

        self.assertEqual(response.status_code, 302)
        user = User.objects.get(username="new-hospital")
        self.assertEqual(user.role, User.Role.HOSPITAL)
        self.assertEqual(user.hospital_profile.verification_status,
                         HospitalProfile.VerificationStatus.PENDING)


class HospitalManagementFilterTests(TestCase):
    def setUp(self):
        admin = User.objects.create_user(
            username="management-admin",
            email="management-admin@example.com",
            password="test-password",
            role=User.Role.ADMIN,
            is_staff=True,
        )
        self.client.force_login(admin)

    def create_hospital(self, suffix, status):
        user = User.objects.create_user(
            username=f"hospital-{suffix}",
            email=f"hospital-{suffix}@example.com",
            password="test-password",
            role=User.Role.HOSPITAL,
        )
        return HospitalProfile.objects.create(
            user=user,
            hospital_name=f"{suffix.title()} Hospital",
            registration_number=f"HOSP-MANAGEMENT-{suffix.upper()}",
            hospital_type=HospitalProfile.HospitalType.PRIVATE,
            contact_person="Hospital Contact",
            contact_email=f"contact-{suffix}@example.com",
            contact_phone="5550001000",
            address="1 Hospital Road",
            city="Northfield",
            district="North",
            state="Example State",
            postal_code="12345",
            verification_status=status,
        )

    def test_stat_cards_link_to_matching_hospital_status_lists(self):
        hospitals = {
            status: self.create_hospital(status.lower(), status)
            for status, _ in HospitalProfile.VerificationStatus.choices
        }
        management_url = reverse("hospital_management")

        overview = self.client.get(management_url)
        self.assertContains(overview, f'href="{management_url}"')

        for status, hospital in hospitals.items():
            with self.subTest(status=status):
                response = self.client.get(management_url, {"status": status})
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.context["selected_status"], status)
                self.assertEqual(list(response.context["hospitals"]), [hospital])
                self.assertContains(response, f"{management_url}?status={status}")

        empty = self.client.get(management_url, {"status": "REJECTED", "q": "missing"})
        self.assertEqual(list(empty.context["hospitals"]), [])
        self.assertContains(empty, "No hospitals found.")

    def test_invalid_status_shows_all_hospitals(self):
        hospitals = [
            self.create_hospital(status.lower(), status)
            for status, _ in HospitalProfile.VerificationStatus.choices
        ]

        response = self.client.get(
            reverse("hospital_management"),
            {"status": "NOT_A_STATUS"},
        )

        self.assertEqual(response.context["selected_status"], "")
        self.assertEqual(set(response.context["hospitals"]), set(hospitals))
