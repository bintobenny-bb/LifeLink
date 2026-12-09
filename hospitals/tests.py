
from django.test import TestCase
from django.urls import reverse

from accounts.models import User
from datetime import date, timedelta

from django.utils import timezone

from hospitals.models import HospitalProfile
from inventory.models import BloodInventory
from notifications.models import Notification
from patients.models import PatientProfile
from requests_app.models import BloodRequest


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


class HospitalPortalPhaseTwoTests(TestCase):
    def setUp(self):
        self.today = timezone.localdate()
        self.hospital_user_a = User.objects.create_user(
            username="hosp-a",
            email="hosp-a@example.com",
            password="test-password",
            role=User.Role.HOSPITAL,
        )
        self.hospital_a = HospitalProfile.objects.create(
            user=self.hospital_user_a,
            hospital_name="Apollo Blood Bank",
            registration_number="HOSP-PHASE2-A",
            hospital_type=HospitalProfile.HospitalType.PRIVATE,
            contact_person="Dr. A",
            contact_email="contact-a@example.com",
            contact_phone="9876500001",
            address="10 Medical Lane",
            city="Kochi",
            district="Ernakulam",
            state="Kerala",
            postal_code="682001",
            verification_status=HospitalProfile.VerificationStatus.VERIFIED,
        )

        self.hospital_user_b = User.objects.create_user(
            username="hosp-b",
            email="hosp-b@example.com",
            password="test-password",
            role=User.Role.HOSPITAL,
        )
        self.hospital_b = HospitalProfile.objects.create(
            user=self.hospital_user_b,
            hospital_name="City Care Hospital",
            registration_number="HOSP-PHASE2-B",
            hospital_type=HospitalProfile.HospitalType.GOVERNMENT,
            contact_person="Dr. B",
            contact_email="contact-b@example.com",
            contact_phone="9876500002",
            address="20 Care Road",
            city="Thrissur",
            district="Thrissur",
            state="Kerala",
            postal_code="680001",
            verification_status=HospitalProfile.VerificationStatus.VERIFIED,
        )

        self.pending_user = User.objects.create_user(
            username="hosp-pending",
            email="hosp-pending@example.com",
            password="test-password",
            role=User.Role.HOSPITAL,
        )
        self.pending_hospital = HospitalProfile.objects.create(
            user=self.pending_user,
            hospital_name="Pending Medical Center",
            registration_number="HOSP-PHASE2-P",
            hospital_type=HospitalProfile.HospitalType.PRIVATE,
            contact_person="Dr. P",
            contact_email="pending@example.com",
            contact_phone="9876500003",
            address="30 Trust St",
            city="Calicut",
            district="Kozhikode",
            state="Kerala",
            postal_code="673001",
            verification_status=HospitalProfile.VerificationStatus.PENDING,
        )

        self.patient_user = User.objects.create_user(
            username="patient-p2",
            email="patient-p2@example.com",
            password="test-password",
            first_name="Asha",
            last_name="Menon",
            role=User.Role.INDIVIDUAL,
        )
        self.patient_profile = PatientProfile.objects.create(
            user=self.patient_user,
            gender=PatientProfile.Gender.FEMALE,
            date_of_birth=date(1994, 5, 10),
            address="Secret Residential Street 99",
            city="Kochi",
            district="Ernakulam",
            state="Kerala",
            postal_code="682011",
            emergency_contact_name="Ravi Menon",
            emergency_contact_phone="9998887776",
        )

    def _create_batch(self, hospital, batch_number, **overrides):
        defaults = {
            "hospital": hospital,
            "blood_group": BloodInventory.BloodGroup.O_POSITIVE,
            "component": BloodInventory.Component.WHOLE_BLOOD,
            "batch_number": batch_number,
            "units_available": 5,
            "collection_date": self.today - timedelta(days=2),
            "expiry_date": self.today + timedelta(days=20),
            "testing_status": BloodInventory.TestingStatus.CLEARED,
            "inventory_status": BloodInventory.InventoryStatus.AVAILABLE,
            "storage_location": "Fridge 1 - Shelf A",
        }
        defaults.update(overrides)
        return BloodInventory.objects.create(**defaults)

    def _create_request(self, hospital, **overrides):
        defaults = {
            "requested_by": self.patient_user,
            "patient": self.patient_profile,
            "requesting_hospital": hospital,
            "blood_group": BloodRequest.BloodGroup.O_POSITIVE,
            "component": BloodRequest.Component.WHOLE_BLOOD,
            "units_required": 2,
            "priority": BloodRequest.Priority.URGENT,
            "required_by": timezone.now() + timedelta(days=2),
            "reason": "Scheduled surgical procedure",
        }
        defaults.update(overrides)
        return BloodRequest.objects.create(**defaults)

    def test_role_and_verification_gating_on_hospital_portal_routes(self):
        protected_urls = [
            reverse("hospital_inventory_list"),
            reverse("hospital_inventory_add"),
            reverse("hospital_request_list"),
        ]

        # Anonymous user redirects to login
        for url in protected_urls + [reverse("hospital_dashboard")]:
            resp = self.client.get(url)
            self.assertEqual(resp.status_code, 302)
            self.assertIn(reverse("login"), resp["Location"])

        # Pending hospital sees pending verification page across portal routes
        self.client.force_login(self.pending_user)
        for url in protected_urls + [reverse("hospital_dashboard")]:
            resp = self.client.get(url)
            self.assertEqual(resp.status_code, 200)
            self.assertTemplateUsed(resp, "hospitals/pending_verification.html")

        # Rejected hospital also cannot enter verified hospital portal views
        self.pending_hospital.verification_status = (
            HospitalProfile.VerificationStatus.REJECTED
        )
        self.pending_hospital.save(update_fields=["verification_status"])
        for url in protected_urls:
            resp = self.client.get(url)
            self.assertEqual(resp.status_code, 200)
            self.assertTemplateUsed(resp, "hospitals/pending_verification.html")

        # Patient role is blocked from hospital portal routes
        self.client.force_login(self.patient_user)
        for url in protected_urls + [reverse("hospital_dashboard")]:
            resp = self.client.get(url)
            self.assertRedirects(
                resp, reverse("home"), fetch_redirect_response=False
            )

    def test_verified_hospital_dashboard_metrics_and_alerts(self):
        self._create_batch(
            self.hospital_a,
            "HOSP-A-LOW",
            units_available=2,
            expiry_date=self.today + timedelta(days=3),
        )
        self._create_batch(
            self.hospital_b,
            "HOSP-B-OTHER",
            units_available=25,
        )
        req_a = self._create_request(
            self.hospital_a, status=BloodRequest.RequestStatus.PENDING
        )
        self._create_request(
            self.hospital_b, status=BloodRequest.RequestStatus.PENDING
        )

        self.client.force_login(self.hospital_user_a)
        response = self.client.get(reverse("hospital_dashboard"))

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "hospitals/dashboard.html")
        self.assertNotContains(response, "Coming Soon")
        self.assertEqual(response.context["available_units"], 2)
        self.assertEqual(response.context["low_stock_count"], 1)
        self.assertEqual(response.context["expiring_count"], 1)
        self.assertEqual(response.context["incoming_requests_count"], 1)
        self.assertContains(response, req_a.request_number)
        self.assertNotContains(response, "HOSP-B-OTHER")

    def test_hospital_inventory_crud_safety_rules_and_quarantine_discard(self):
        self.client.force_login(self.hospital_user_a)

        # Invalid: expired stock cannot be marked AVAILABLE
        bad_resp = self.client.post(
            reverse("hospital_inventory_add"),
            {
                "blood_group": BloodInventory.BloodGroup.A_POSITIVE,
                "component": BloodInventory.Component.RED_CELLS,
                "batch_number": "BAD-EXP-01",
                "units_available": 3,
                "collection_date": (self.today - timedelta(days=10)).isoformat(),
                "expiry_date": self.today.isoformat(),
                "testing_status": BloodInventory.TestingStatus.CLEARED,
                "inventory_status": BloodInventory.InventoryStatus.AVAILABLE,
                "storage_location": "Fridge 2",
            },
        )
        self.assertEqual(bad_resp.status_code, 200)
        self.assertFalse(
            BloodInventory.objects.filter(batch_number="BAD-EXP-01").exists()
        )

        # Valid create
        ok_resp = self.client.post(
            reverse("hospital_inventory_add"),
            {
                "blood_group": BloodInventory.BloodGroup.A_POSITIVE,
                "component": BloodInventory.Component.RED_CELLS,
                "batch_number": "HOSP-A-001",
                "units_available": 6,
                "collection_date": (self.today - timedelta(days=1)).isoformat(),
                "expiry_date": (self.today + timedelta(days=25)).isoformat(),
                "testing_status": BloodInventory.TestingStatus.CLEARED,
                "inventory_status": BloodInventory.InventoryStatus.AVAILABLE,
                "storage_location": "Fridge 1 - Top",
            },
        )
        batch = BloodInventory.objects.get(batch_number="HOSP-A-001")
        self.assertEqual(batch.hospital, self.hospital_a)
        self.assertRedirects(
            ok_resp,
            reverse("hospital_inventory_detail", args=[batch.id]),
            fetch_redirect_response=False,
        )

        # Changing testing away from CLEARED on AVAILABLE batch auto-quarantines it
        self.client.post(
            reverse("hospital_inventory_testing", args=[batch.id]),
            {"testing_status": BloodInventory.TestingStatus.REACTIVE},
        )
        batch.refresh_from_db()
        self.assertEqual(
            batch.inventory_status, BloodInventory.InventoryStatus.QUARANTINED
        )

        # Cannot mark REACTIVE batch AVAILABLE
        self.client.post(
            reverse("hospital_inventory_status", args=[batch.id]),
            {"inventory_status": BloodInventory.InventoryStatus.AVAILABLE},
        )
        batch.refresh_from_db()
        self.assertEqual(
            batch.inventory_status, BloodInventory.InventoryStatus.QUARANTINED
        )

        # Discard locks the batch permanently
        self.client.post(
            reverse("hospital_inventory_status", args=[batch.id]),
            {"inventory_status": BloodInventory.InventoryStatus.DISCARDED},
        )
        batch.refresh_from_db()
        self.assertEqual(
            batch.inventory_status, BloodInventory.InventoryStatus.DISCARDED
        )

        # Cannot restore or edit discarded batch
        self.client.post(
            reverse("hospital_inventory_status", args=[batch.id]),
            {"inventory_status": BloodInventory.InventoryStatus.QUARANTINED},
        )
        batch.refresh_from_db()
        self.assertEqual(
            batch.inventory_status, BloodInventory.InventoryStatus.DISCARDED
        )

        edit_resp = self.client.get(
            reverse("hospital_inventory_edit", args=[batch.id])
        )
        self.assertRedirects(
            edit_resp,
            reverse("hospital_inventory_detail", args=[batch.id]),
            fetch_redirect_response=False,
        )

    def test_hospital_isolation_and_request_review_without_stock_deduction(self):
        batch_a = self._create_batch(
            self.hospital_a, "HOSP-A-MATCH", units_available=8
        )
        batch_b = self._create_batch(
            self.hospital_b, "HOSP-B-SECRET", units_available=10
        )
        req_a = self._create_request(self.hospital_a, units_required=3)
        req_b = self._create_request(self.hospital_b, units_required=2)

        self.client.force_login(self.hospital_user_a)

        # Isolation: Hospital A gets 404 for Hospital B's inventory and requests
        self.assertEqual(
            self.client.get(
                reverse("hospital_inventory_detail", args=[batch_b.id])
            ).status_code,
            404,
        )
        self.assertEqual(
            self.client.post(
                reverse("hospital_inventory_status", args=[batch_b.id]),
                {"inventory_status": BloodInventory.InventoryStatus.DISCARDED},
            ).status_code,
            404,
        )
        self.assertEqual(
            self.client.get(
                reverse("hospital_request_detail", args=[req_b.id])
            ).status_code,
            404,
        )
        self.assertEqual(
            self.client.post(
                reverse("hospital_request_review", args=[req_b.id]),
                {"status": BloodRequest.RequestStatus.APPROVED},
            ).status_code,
            404,
        )

        # Request list and detail show only Hospital A request and never expose patient address
        list_resp = self.client.get(reverse("hospital_request_list"))
        self.assertContains(list_resp, req_a.request_number)
        self.assertNotContains(list_resp, req_b.request_number)

        detail_resp = self.client.get(
            reverse("hospital_request_detail", args=[req_a.id])
        )
        self.assertEqual(detail_resp.status_code, 200)
        self.assertEqual(detail_resp.context["matching_available_units"], 8)
        self.assertNotContains(detail_resp, self.patient_profile.address)

        # Approve request -> notifies requester and leaves batch_a.units_available untouched (Phase 5 handles deduction)
        review_resp = self.client.post(
            reverse("hospital_request_review", args=[req_a.id]),
            {
                "status": BloodRequest.RequestStatus.APPROVED,
                "admin_notes": "Units prepared at blood bank desk 2.",
            },
        )
        self.assertRedirects(
            review_resp,
            reverse("hospital_request_detail", args=[req_a.id]),
            fetch_redirect_response=False,
        )
        req_a.refresh_from_db()
        batch_a.refresh_from_db()
        self.assertEqual(req_a.status, BloodRequest.RequestStatus.APPROVED)
        self.assertEqual(
            req_a.admin_notes, "Units prepared at blood bank desk 2."
        )
        self.assertEqual(batch_a.units_available, 8)
        self.assertTrue(
            Notification.objects.filter(
                recipient=self.patient_user,
                related_request=req_a,
                notification_type=Notification.NotificationType.REQUEST_UPDATE,
            ).exists()
        )
