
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
