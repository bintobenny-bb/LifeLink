
from django.test import TestCase, override_settings
from django.urls import reverse

from accounts.models import AuditLog, User
from datetime import date, timedelta

from django.utils import timezone

from donors.models import (
    CampRegistration,
    DonationAppointment,
    DonationCamp,
    DonationRecord,
    DonorProfile,
)
from hospitals.donation_services import (
    DonationIntakeError,
    record_hospital_donation,
    verify_hospital_donation,
)
from hospitals.models import HospitalProfile, HospitalStaffMembership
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


class PhaseTwelveHospitalStaffAndDonationsTests(TestCase):
    def setUp(self):
        self.today = timezone.localdate()
        self.hosp_a_owner = User.objects.create_user(
            username="p12-hosp-a",
            email="p12-hosp-a@example.com",
            password="test-password",
            role=User.Role.HOSPITAL,
        )
        self.hosp_a = HospitalProfile.objects.create(
            user=self.hosp_a_owner,
            hospital_name="Hospital Alpha Medical",
            registration_number="P12-HOSP-A",
            hospital_type=HospitalProfile.HospitalType.GOVERNMENT,
            contact_person="Dr. Alpha",
            contact_email="alpha@example.com",
            contact_phone="9876500101",
            address="10 Alpha Rd",
            city="Kochi",
            district="Ernakulam",
            state="Kerala",
            postal_code="682001",
            verification_status=HospitalProfile.VerificationStatus.VERIFIED,
        )
        self.hosp_b_owner = User.objects.create_user(
            username="p12-hosp-b",
            email="p12-hosp-b@example.com",
            password="test-password",
            role=User.Role.HOSPITAL,
        )
        self.hosp_b = HospitalProfile.objects.create(
            user=self.hosp_b_owner,
            hospital_name="Hospital Beta Medical",
            registration_number="P12-HOSP-B",
            hospital_type=HospitalProfile.HospitalType.PRIVATE,
            contact_person="Dr. Beta",
            contact_email="beta@example.com",
            contact_phone="9876500102",
            address="20 Beta Rd",
            city="Thrissur",
            district="Thrissur",
            state="Kerala",
            postal_code="680001",
            verification_status=HospitalProfile.VerificationStatus.VERIFIED,
        )
        self.donor_user = User.objects.create_user(
            username="p12-donor",
            email="p12-donor@example.com",
            password="test-password",
            role=User.Role.INDIVIDUAL,
        )
        self.donor = DonorProfile.objects.create(
            user=self.donor_user,
            date_of_birth=date(1994, 4, 10),
            gender=DonorProfile.Gender.MALE,
            blood_group="O+",
            address="50 Donor Lane",
            city="Kochi",
            district="Ernakulam",
            state="Kerala",
            postal_code="682001",
            is_available=True,
        )

    def _create_staff(self, username, staff_role, hospital=None):
        hospital = hospital or self.hosp_a
        u = User.objects.create_user(
            username=username,
            email=f"{username}@example.com",
            password="test-password",
            role=User.Role.HOSPITAL,
            first_name=username.title(),
        )
        m = HospitalStaffMembership.objects.create(
            user=u,
            hospital=hospital,
            staff_role=staff_role,
            created_by=hospital.user,
        )
        return u, m

    def test_staff_management_rbac_deactivation_and_cross_hospital_isolation(self):
        # Primary owner creates Medical Officer, Lab Tech, Issue Officer, Camp Coordinator via UI
        self.client.force_login(self.hosp_a_owner)
        create_resp = self.client.post(
            reverse("hospital_staff_create"),
            {
                "username": "p12-mo-ui",
                "first_name": "Meera",
                "last_name": "Nair",
                "email": "p12-mo-ui@example.com",
                "phone_number": "9876512345",
                "staff_role": HospitalStaffMembership.StaffRole.MEDICAL_OFFICER,
                "designation": "Chief Blood Bank Officer",
                "password1": "StaffPass#2026!",
                "password2": "StaffPass#2026!",
            },
        )
        self.assertRedirects(create_resp, reverse("hospital_staff_list"))
        mo_membership = HospitalStaffMembership.objects.get(
            user__username="p12-mo-ui"
        )
        self.assertEqual(mo_membership.hospital, self.hosp_a)
        self.assertTrue(
            AuditLog.objects.filter(
                action=AuditLog.ActionType.STAFF_CREATED,
                target_id=str(mo_membership.id),
            ).exists()
        )

        lab_user, _ = self._create_staff(
            "p12-lab", HospitalStaffMembership.StaffRole.LAB_TECHNICIAN
        )
        camp_user, _ = self._create_staff(
            "p12-camp", HospitalStaffMembership.StaffRole.CAMP_COORDINATOR
        )
        issue_user, _ = self._create_staff(
            "p12-issue", HospitalStaffMembership.StaffRole.ISSUE_OFFICER
        )

        # Medical Officer cannot access Staff Management (403)
        self.client.force_login(mo_membership.user)
        self.assertEqual(
            self.client.get(reverse("hospital_staff_list")).status_code, 403
        )
        self.assertEqual(
            self.client.get(reverse("hospital_dashboard")).status_code, 200
        )

        # Camp Coordinator can manage camps, CANNOT access requests or staff (403)
        self.client.force_login(camp_user)
        self.assertEqual(
            self.client.get(reverse("hospital_camp_list")).status_code, 200
        )
        self.assertEqual(
            self.client.get(reverse("hospital_request_list")).status_code, 403
        )
        self.assertEqual(
            self.client.get(reverse("hospital_staff_list")).status_code, 403
        )

        # Issue Officer can manage requests & inventory, CANNOT manage camps or donations (403)
        self.client.force_login(issue_user)
        self.assertEqual(
            self.client.get(reverse("hospital_request_list")).status_code, 200
        )
        self.assertEqual(
            self.client.get(reverse("hospital_donation_list")).status_code, 403
        )

        # Lab Tech can view inventory, CANNOT manage staff (403)
        self.client.force_login(lab_user)
        self.assertEqual(
            self.client.get(reverse("hospital_inventory_list")).status_code, 200
        )
        self.assertEqual(
            self.client.get(reverse("hospital_staff_list")).status_code, 403
        )

        # Cross-hospital isolation: Hospital B cannot edit or toggle Hospital A staff (404)
        self.client.force_login(self.hosp_b_owner)
        self.assertEqual(
            self.client.get(
                reverse("hospital_staff_edit", args=[mo_membership.id])
            ).status_code,
            404,
        )
        self.assertEqual(
            self.client.post(
                reverse("hospital_staff_toggle", args=[mo_membership.id])
            ).status_code,
            404,
        )

        # Primary Hospital A owner deactivates Lab Tech -> login blocked cleanly
        self.client.force_login(self.hosp_a_owner)
        self.client.post(
            reverse("hospital_staff_toggle", args=[lab_user.hospital_staff_membership.id])
        )
        lab_user.refresh_from_db()
        self.assertFalse(lab_user.is_active)

    def test_donation_intake_verification_rejection_certificates_and_no_inventory_mutation(self):
        mo_user, _ = self._create_staff(
            "p12-mo-ver", HospitalStaffMembership.StaffRole.MEDICAL_OFFICER
        )
        lab_user, _ = self._create_staff(
            "p12-lab-int", HospitalStaffMembership.StaffRole.LAB_TECHNICIAN
        )

        # Lab Tech records pending donation intake via UI
        self.client.force_login(lab_user)
        intake_resp = self.client.post(
            reverse("hospital_donation_intake"),
            {
                "donor": self.donor.id,
                "donation_date": self.today.isoformat(),
                "donation_type": DonationRecord.DonationType.WHOLE_BLOOD,
                "units_donated": 1,
                "notes": "Bag #WB-991 collected cleanly.",
            },
        )
        rec = DonationRecord.objects.get(donor=self.donor, hospital=self.hosp_a)
        self.assertRedirects(
            intake_resp, reverse("hospital_donation_detail", args=[rec.id])
        )
        self.assertEqual(rec.verification_status, DonationRecord.VerificationStatus.PENDING)
        self.assertEqual(rec.recorded_by, lab_user)
        # BloodInventory MUST remain untouched by donation intake
        self.assertEqual(BloodInventory.objects.filter(hospital=self.hosp_a).count(), 0)

        # Duplicate manual intake for same donor/hospital/date/type rejected
        with self.assertRaises(DonationIntakeError):
            record_hospital_donation(
                hospital=self.hosp_a,
                donor=self.donor,
                donation_date=self.today,
                donation_type=DonationRecord.DonationType.WHOLE_BLOOD,
                units_donated=1,
                recorded_by=lab_user,
            )

        # Lab Tech CANNOT verify donation (403)
        self.assertEqual(
            self.client.post(
                reverse("hospital_donation_verify", args=[rec.id]),
                {"decision": DonationRecord.VerificationStatus.VERIFIED},
            ).status_code,
            403,
        )

        # Cross-hospital B owner CANNOT view or verify Hospital A record (404)
        self.client.force_login(self.hosp_b_owner)
        self.assertEqual(
            self.client.get(
                reverse("hospital_donation_detail", args=[rec.id])
            ).status_code,
            404,
        )

        # Medical Officer verifies -> certificate & scannable QR + deduplicated notification + zero stock change
        self.client.force_login(mo_user)
        verify_resp = self.client.post(
            reverse("hospital_donation_verify", args=[rec.id]),
            {
                "decision": DonationRecord.VerificationStatus.VERIFIED,
                "notes": "Screening passed and confirmed.",
            },
        )
        self.assertRedirects(
            verify_resp, reverse("hospital_donation_detail", args=[rec.id])
        )
        rec.refresh_from_db()
        self.assertEqual(rec.verification_status, DonationRecord.VerificationStatus.VERIFIED)
        self.assertEqual(rec.verified_by, mo_user)
        self.assertIsNotNone(rec.verified_at)
        self.assertTrue(rec.certificate_number)
        self.assertTrue(rec.verification_token)
        self.assertEqual(BloodInventory.objects.filter(hospital=self.hosp_a).count(), 0)
        self.assertEqual(
            Notification.objects.filter(
                recipient=self.donor_user,
                title__contains=rec.certificate_number,
            ).count(),
            1,
        )

        # Cannot re-verify an already verified record
        with self.assertRaises(DonationIntakeError):
            verify_hospital_donation(
                hospital=self.hosp_a,
                record_id=rec.id,
                actor=mo_user,
                decision=DonationRecord.VerificationStatus.REJECTED,
                reason="Invalid retry",
            )

        # Medical Officer can verify QR certificate cleanly
        qr_resp = self.client.get(
            reverse("donor_certificate_verify", args=[rec.verification_token])
        )
        self.assertEqual(qr_resp.status_code, 200)
        self.assertTrue(qr_resp.context["is_valid"])

        # Rejection / Deferral workflow requires reason
        rec_rej = record_hospital_donation(
            hospital=self.hosp_a,
            donor=self.donor,
            donation_date=self.today - timedelta(days=10),
            donation_type=DonationRecord.DonationType.PLASMA,
            units_donated=1,
            recorded_by=lab_user,
        )
        with self.assertRaises(DonationIntakeError):
            verify_hospital_donation(
                hospital=self.hosp_a,
                record_id=rec_rej.id,
                actor=mo_user,
                decision=DonationRecord.VerificationStatus.REJECTED,
                reason="",
            )
        verify_hospital_donation(
            hospital=self.hosp_a,
            record_id=rec_rej.id,
            actor=mo_user,
            decision=DonationRecord.VerificationStatus.DEFERRED,
            reason="Low hemoglobin on pre-check",
            deferral_days=30,
        )
        rec_rej.refresh_from_db()
        self.assertEqual(rec_rej.verification_status, DonationRecord.VerificationStatus.DEFERRED)
        self.assertEqual(rec_rej.deferral_days, 30)
        self.assertFalse(rec_rej.certificate_number)

    def test_appointment_and_camp_conversion_prevents_duplicates(self):
        camp_user, _ = self._create_staff(
            "p12-camp-conv", HospitalStaffMembership.StaffRole.CAMP_COORDINATOR
        )
        self.client.force_login(camp_user)

        # 1. Booked appointment CANNOT be converted until COMPLETED
        appt = DonationAppointment.objects.create(
            donor=self.donor,
            hospital=self.hosp_a,
            appointment_date=self.today,
            time_slot=DonationAppointment.TimeSlot.SLOT_09,
            donation_type=DonationRecord.DonationType.WHOLE_BLOOD,
            status=DonationAppointment.AppointmentStatus.BOOKED,
        )
        with self.assertRaises(DonationIntakeError):
            record_hospital_donation(
                hospital=self.hosp_a,
                donor=self.donor,
                donation_date=self.today,
                donation_type=DonationRecord.DonationType.WHOLE_BLOOD,
                units_donated=1,
                recorded_by=camp_user,
                appointment=appt,
            )

        appt.status = DonationAppointment.AppointmentStatus.COMPLETED
        appt.save(update_fields=["status"])

        self.client.post(
            reverse("hospital_donation_intake"),
            {
                "appointment_id": appt.id,
                "donor": self.donor.id,
                "donation_date": self.today.isoformat(),
                "donation_type": DonationRecord.DonationType.WHOLE_BLOOD,
                "units_donated": 1,
                "notes": "Converted from completed appointment.",
            },
        )
        self.assertEqual(DonationRecord.objects.filter(appointment=appt).count(), 1)

        # Duplicate conversion of same appointment blocked
        with self.assertRaises(DonationIntakeError):
            record_hospital_donation(
                hospital=self.hosp_a,
                donor=self.donor,
                donation_date=self.today,
                donation_type=DonationRecord.DonationType.WHOLE_BLOOD,
                units_donated=1,
                recorded_by=camp_user,
                appointment=appt,
            )

        # 2. Camp registration conversion requires ATTENDED and prevents duplicates
        camp = DonationCamp.objects.create(
            hospital=self.hosp_a,
            title="Campus Voluntary Drive",
            venue="Auditorium",
            city="Kochi",
            district="Ernakulam",
            state="Kerala",
            camp_date=self.today,
            start_time="09:00",
            end_time="15:00",
            capacity=50,
            status=DonationCamp.CampStatus.ONGOING,
        )
        reg = CampRegistration.objects.create(
            camp=camp,
            donor=self.donor,
            status=CampRegistration.RegistrationStatus.REGISTERED,
        )
        with self.assertRaises(DonationIntakeError):
            record_hospital_donation(
                hospital=self.hosp_a,
                donor=self.donor,
                donation_date=self.today,
                donation_type=DonationRecord.DonationType.WHOLE_BLOOD,
                units_donated=1,
                recorded_by=camp_user,
                camp_registration=reg,
            )


class PhaseSixteenAutomationAndIntegrationsTests(TestCase):
    def setUp(self):
        self.today = timezone.localdate()
        self.hospital_user = User.objects.create_user(
            username="p16-hosp",
            email="p16hosp@example.com",
            password="StrongPassword#123",
            role=User.Role.HOSPITAL,
        )
        self.hospital = HospitalProfile.objects.create(
            user=self.hospital_user,
            hospital_name="Integrated LIMS Hospital",
            registration_number="LIC-P16-001",
            contact_phone="9876543210",
            address="100 API Road",
            city="Kochi",
            district="Ernakulam",
            state="Kerala",
            postal_code="682001",
            latitude=9.9312,
            longitude=76.2673,
            verification_status=HospitalProfile.VerificationStatus.VERIFIED,
        )
        self.other_hospital_user = User.objects.create_user(
            username="p16-hosp2",
            email="p16hosp2@example.com",
            password="StrongPassword#123",
            role=User.Role.HOSPITAL,
        )
        self.other_hospital = HospitalProfile.objects.create(
            user=self.other_hospital_user,
            hospital_name="Other LIMS Hospital",
            registration_number="LIC-P16-002",
            contact_phone="9876543211",
            address="200 API Road",
            city="Thrissur",
            district="Thrissur",
            state="Kerala",
            postal_code="680001",
            verification_status=HospitalProfile.VerificationStatus.VERIFIED,
        )
        self.donor_user = User.objects.create_user(
            username="p16-donor",
            email="p16donor@example.com",
            phone_number="9876511111",
            password="StrongPassword#123",
            role=User.Role.INDIVIDUAL,
        )
        self.donor = DonorProfile.objects.create(
            user=self.donor_user,
            date_of_birth=date(1993, 4, 15),
            gender=DonorProfile.Gender.MALE,
            blood_group=DonorProfile.BloodGroup.O_POSITIVE,
            address="10 Donor Lane",
            city="Kochi",
            district="Ernakulam",
            state="Kerala",
            postal_code="682001",
            is_available=True,
            contact_consent=True,
            sms_opt_in=True,
            whatsapp_opt_in=False,
        )

    def test_celery_beat_schedule_and_eager_tasks(self):
        from django.conf import settings
        from config.tasks import (
            task_cleanup_expired_reservations,
            task_dispatch_ai_shortage_alerts,
            task_monitor_blood_expiry,
        )

        self.assertIn("monitor-blood-expiry-hourly", settings.CELERY_BEAT_SCHEDULE)
        self.assertIn("cleanup-expired-reservations-30m", settings.CELERY_BEAT_SCHEDULE)
        self.assertIn("send-appointment-reminders-hourly", settings.CELERY_BEAT_SCHEDULE)
        self.assertIn("check-critical-stock-alerts-2h", settings.CELERY_BEAT_SCHEDULE)
        self.assertIn("dispatch-ai-shortage-alerts-daily", settings.CELERY_BEAT_SCHEDULE)

        res1 = task_monitor_blood_expiry.delay().get()
        res2 = task_cleanup_expired_reservations.delay().get()
        res3 = task_dispatch_ai_shortage_alerts.delay().get()
        self.assertIsInstance(res1, str)
        self.assertIsInstance(res2, str)
        self.assertIsInstance(res3, int)

    def test_sms_whatsapp_consent_gating_and_opt_out(self):
        from notifications.channels import dispatch_emergency_donor_channels
        from notifications.models import CommunicationDispatchLog

        results = dispatch_emergency_donor_channels(
            donor=self.donor,
            message="Urgent O+ blood needed at Kochi.",
        )
        self.assertTrue(results[CommunicationDispatchLog.Channel.SMS]["sent"])
        self.assertFalse(results[CommunicationDispatchLog.Channel.WHATSAPP]["sent"])
        self.assertEqual(
            results[CommunicationDispatchLog.Channel.WHATSAPP]["status"],
            CommunicationDispatchLog.DeliveryStatus.SKIPPED_OPT_OUT,
        )

        # Revoking contact_consent blocks both channels
        self.donor.contact_consent = False
        self.donor.save(update_fields=["contact_consent"])
        blocked = dispatch_emergency_donor_channels(
            donor=self.donor, message="Second test"
        )
        self.assertFalse(blocked[CommunicationDispatchLog.Channel.SMS]["sent"])
        self.assertEqual(
            blocked[CommunicationDispatchLog.Channel.SMS]["status"],
            CommunicationDispatchLog.DeliveryStatus.SKIPPED_OPT_OUT,
        )

    def test_route_aware_discovery_malayalam_i18n_and_pwa_assets(self):
        from accounts.i18n import get_localized_notification_text
        from inventory.models import BloodInventory
        from patients.services import discover_hospitals_with_inventory

        BloodInventory.objects.create(
            hospital=self.hospital,
            blood_group=BloodInventory.BloodGroup.O_POSITIVE,
            component=BloodInventory.Component.WHOLE_BLOOD,
            batch_number="P16-B1",
            units_available=5,
            units_reserved=2,
            collection_date=self.today,
            expiry_date=self.today + timedelta(days=20),
            testing_status=BloodInventory.TestingStatus.CLEARED,
            inventory_status=BloodInventory.InventoryStatus.AVAILABLE,
        )
        found = discover_hospitals_with_inventory(
            blood_group="O+",
            origin_lat=10.0,
            origin_lng=76.3,
        )
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0]["total_units"], 3)
        self.assertIsNotNone(found[0]["route_km"])
        self.assertIsNotNone(found[0]["eta_minutes"])

        ml_msg = get_localized_notification_text(
            "emergency_alert",
            lang="ml",
            hospital="Kochi Hospital",
            blood_group="O+",
            units=2,
        )
        self.assertIn("Kochi Hospital", ml_msg)
        self.assertIn("അടിയന്തര", ml_msg)

        manifest_resp = self.client.get(reverse("pwa_manifest"))
        self.assertEqual(manifest_resp.status_code, 200)
        manifest_data = manifest_resp.json()
        sizes = {icon["sizes"] for icon in manifest_data["icons"]}
        self.assertIn("192x192", sizes)
        self.assertIn("512x512", sizes)

        offline_resp = self.client.get(reverse("pwa_offline"))
        self.assertEqual(offline_resp.status_code, 200)
        self.assertContains(offline_resp, "112")
        self.assertContains(offline_resp, "104")

    def test_versioned_api_v1_keys_scopes_lims_tti_and_isolation(self):
        import json
        from donors.models import DonationRecord
        from hospitals.models import HospitalAPIKey
        from inventory.models import BloodInventory, BloodUnit
        from inventory.unit_tracker import create_units_from_verified_donation
        from requests_app.models import BloodRequest

        # Unauthenticated request rejected
        self.assertEqual(self.client.get("/api/v1/inventory/").status_code, 401)

        read_key, read_raw = HospitalAPIKey.issue_key(
            hospital=self.hospital,
            name="Read Only Key",
            created_by=self.hospital_user,
            can_read_inventory=True,
            can_write_lims=False,
            can_read_his=True,
        )
        lims_key, lims_raw = HospitalAPIKey.issue_key(
            hospital=self.hospital,
            name="LIMS Full Key",
            created_by=self.hospital_user,
            can_read_inventory=True,
            can_write_lims=True,
            can_read_his=True,
        )

        # Create a verified donation & BloodUnit for self.hospital
        rec = DonationRecord.objects.create(
            donor=self.donor,
            hospital=self.hospital,
            donation_date=self.today,
            donation_type=DonationRecord.DonationType.WHOLE_BLOOD,
            units_donated=1,
            verification_status=DonationRecord.VerificationStatus.VERIFIED,
        )
        unit = create_units_from_verified_donation(
            hospital=self.hospital,
            donation_record_id=rec.id,
            actor=self.hospital_user,
        )[0]
        other_rec = DonationRecord.objects.create(
            donor=self.donor,
            hospital=self.other_hospital,
            donation_date=self.today,
            donation_type=DonationRecord.DonationType.WHOLE_BLOOD,
            units_donated=1,
            verification_status=DonationRecord.VerificationStatus.VERIFIED,
        )
        other_unit = create_units_from_verified_donation(
            hospital=self.other_hospital,
            donation_record_id=other_rec.id,
            actor=self.other_hospital_user,
        )[0]

        # Read-only key can list units but cannot POST TTI screening
        units_resp = self.client.get(
            "/api/v1/units/",
            HTTP_X_API_KEY=read_raw,
        )
        self.assertEqual(units_resp.status_code, 200)
        self.assertEqual(units_resp.json()["count"], 1)

        forbidden_resp = self.client.post(
            f"/api/v1/units/{unit.unit_code}/tti/",
            data=json.dumps({}),
            content_type="application/json",
            HTTP_X_API_KEY=read_raw,
        )
        self.assertEqual(forbidden_resp.status_code, 403)

        # LIMS key cannot access another hospital's unit
        cross_resp = self.client.post(
            f"/api/v1/units/{other_unit.unit_code}/tti/",
            data=json.dumps({}),
            content_type="application/json",
            HTTP_X_API_KEY=lims_raw,
        )
        self.assertEqual(cross_resp.status_code, 404)

        # LIMS key records 5-marker TTI panel
        tti_resp = self.client.post(
            f"/api/v1/units/{unit.unit_code}/tti/",
            data=json.dumps({
                "hiv_result": "NON_REACTIVE",
                "hbsag_result": "NON_REACTIVE",
                "hcv_result": "NON_REACTIVE",
                "syphilis_result": "NON_REACTIVE",
                "malaria_result": "NON_REACTIVE",
                "assay_method": "ELISA",
                "reagent_lot": "LOT-API-01",
            }),
            content_type="application/json",
            HTTP_X_API_KEY=lims_raw,
        )
        self.assertEqual(tti_resp.status_code, 201)
        self.assertEqual(tti_resp.json()["overall_status"], BloodInventory.TestingStatus.CLEARED)

        # Revoking key via portal blocks subsequent API calls
        self.client.force_login(self.hospital_user)
        self.client.post(reverse("hospital_api_key_revoke", args=[lims_key.id]))
        self.assertEqual(
            self.client.get("/api/v1/inventory/", HTTP_X_API_KEY=lims_raw).status_code,
            401,
        )

    @override_settings(
        LIFELINK_API_READ_RATE_LIMIT=2,
        LIFELINK_API_WRITE_RATE_LIMIT=1,
        LIFELINK_API_RATE_WINDOW_SECONDS=60,
    )
    def test_api_v1_per_key_rate_limiting_retry_after_and_isolation(self):
        from django.core.cache import cache
        from hospitals.models import HospitalAPIKey

        cache.clear()
        _, key_a_raw = HospitalAPIKey.issue_key(
            hospital=self.hospital,
            name="Key A",
            created_by=self.hospital_user,
            can_read_inventory=True,
        )
        _, key_b_raw = HospitalAPIKey.issue_key(
            hospital=self.other_hospital,
            name="Key B",
            created_by=self.other_hospital_user,
            can_read_inventory=True,
        )

        self.assertEqual(
            self.client.get("/api/v1/inventory/", HTTP_X_API_KEY=key_a_raw).status_code,
            200,
        )
        self.assertEqual(
            self.client.get("/api/v1/inventory/", HTTP_X_API_KEY=key_a_raw).status_code,
            200,
        )
        blocked = self.client.get("/api/v1/inventory/", HTTP_X_API_KEY=key_a_raw)
        self.assertEqual(blocked.status_code, 429)
        self.assertEqual(blocked["Retry-After"], "60")

        # Separate hospital key retains its own independent rate-limit bucket
        other_ok = self.client.get("/api/v1/inventory/", HTTP_X_API_KEY=key_b_raw)
        self.assertEqual(other_ok.status_code, 200)
        self.assertEqual(other_ok.json()["hospital_id"], self.other_hospital.id)
        cache.clear()

        reg.status = CampRegistration.RegistrationStatus.ATTENDED
        reg.save(update_fields=["status"])
        record_hospital_donation(
            hospital=self.hosp_a,
            donor=self.donor,
            donation_date=self.today,
            donation_type=DonationRecord.DonationType.WHOLE_BLOOD,
            units_donated=1,
            recorded_by=camp_user,
            camp_registration=reg,
        )
        self.assertEqual(
            DonationRecord.objects.filter(camp_registration=reg).count(), 1
        )
        with self.assertRaises(DonationIntakeError):
            record_hospital_donation(
                hospital=self.hosp_a,
                donor=self.donor,
                donation_date=self.today,
                donation_type=DonationRecord.DonationType.WHOLE_BLOOD,
                units_donated=1,
                recorded_by=camp_user,
                camp_registration=reg,
            )


class PhaseSixteenAutomationAndIntegrationsTests(TestCase):
    def setUp(self):
        self.today = timezone.localdate()
        self.hospital_user = User.objects.create_user(
            username="p16-hosp",
            email="p16hosp@example.com",
            password="StrongPassword#123",
            role=User.Role.HOSPITAL,
        )
        self.hospital = HospitalProfile.objects.create(
            user=self.hospital_user,
            hospital_name="Integrated LIMS Hospital",
            registration_number="LIC-P16-001",
            contact_phone="9876543210",
            address="100 API Road",
            city="Kochi",
            district="Ernakulam",
            state="Kerala",
            postal_code="682001",
            latitude=9.9312,
            longitude=76.2673,
            verification_status=HospitalProfile.VerificationStatus.VERIFIED,
        )
        self.other_hospital_user = User.objects.create_user(
            username="p16-hosp2",
            email="p16hosp2@example.com",
            password="StrongPassword#123",
            role=User.Role.HOSPITAL,
        )
        self.other_hospital = HospitalProfile.objects.create(
            user=self.other_hospital_user,
            hospital_name="Other LIMS Hospital",
            registration_number="LIC-P16-002",
            contact_phone="9876543211",
            address="200 API Road",
            city="Thrissur",
            district="Thrissur",
            state="Kerala",
            postal_code="680001",
            verification_status=HospitalProfile.VerificationStatus.VERIFIED,
        )
        self.donor_user = User.objects.create_user(
            username="p16-donor",
            email="p16donor@example.com",
            phone_number="9876511111",
            password="StrongPassword#123",
            role=User.Role.INDIVIDUAL,
        )
        self.donor = DonorProfile.objects.create(
            user=self.donor_user,
            date_of_birth=date(1993, 4, 15),
            gender=DonorProfile.Gender.MALE,
            blood_group=DonorProfile.BloodGroup.O_POSITIVE,
            address="10 Donor Lane",
            city="Kochi",
            district="Ernakulam",
            state="Kerala",
            postal_code="682001",
            is_available=True,
            contact_consent=True,
            sms_opt_in=True,
            whatsapp_opt_in=False,
        )

    def test_celery_beat_schedule_and_eager_tasks(self):
        from django.conf import settings
        from config.tasks import (
            task_cleanup_expired_reservations,
            task_dispatch_ai_shortage_alerts,
            task_monitor_blood_expiry,
        )

        self.assertIn("monitor-blood-expiry-hourly", settings.CELERY_BEAT_SCHEDULE)
        self.assertIn("cleanup-expired-reservations-30m", settings.CELERY_BEAT_SCHEDULE)
        self.assertIn("send-appointment-reminders-hourly", settings.CELERY_BEAT_SCHEDULE)
        self.assertIn("check-critical-stock-alerts-2h", settings.CELERY_BEAT_SCHEDULE)
        self.assertIn("dispatch-ai-shortage-alerts-daily", settings.CELERY_BEAT_SCHEDULE)

        res1 = task_monitor_blood_expiry.delay().get()
        res2 = task_cleanup_expired_reservations.delay().get()
        res3 = task_dispatch_ai_shortage_alerts.delay().get()
        self.assertIsInstance(res1, str)
        self.assertIsInstance(res2, str)
        self.assertIsInstance(res3, int)

    def test_sms_whatsapp_consent_gating_and_opt_out(self):
        from notifications.channels import dispatch_emergency_donor_channels
        from notifications.models import CommunicationDispatchLog

        results = dispatch_emergency_donor_channels(
            donor=self.donor,
            message="Urgent O+ blood needed at Kochi.",
        )
        self.assertTrue(results[CommunicationDispatchLog.Channel.SMS]["sent"])
        self.assertFalse(results[CommunicationDispatchLog.Channel.WHATSAPP]["sent"])
        self.assertEqual(
            results[CommunicationDispatchLog.Channel.WHATSAPP]["status"],
            CommunicationDispatchLog.DeliveryStatus.SKIPPED_OPT_OUT,
        )

        # Revoking contact_consent blocks both channels
        self.donor.contact_consent = False
        self.donor.save(update_fields=["contact_consent"])
        blocked = dispatch_emergency_donor_channels(
            donor=self.donor, message="Second test"
        )
        self.assertFalse(blocked[CommunicationDispatchLog.Channel.SMS]["sent"])
        self.assertEqual(
            blocked[CommunicationDispatchLog.Channel.SMS]["status"],
            CommunicationDispatchLog.DeliveryStatus.SKIPPED_OPT_OUT,
        )

    def test_route_aware_discovery_malayalam_i18n_and_pwa_assets(self):
        from accounts.i18n import get_localized_notification_text
        from inventory.models import BloodInventory
        from patients.services import discover_hospitals_with_inventory

        BloodInventory.objects.create(
            hospital=self.hospital,
            blood_group=BloodInventory.BloodGroup.O_POSITIVE,
            component=BloodInventory.Component.WHOLE_BLOOD,
            batch_number="P16-B1",
            units_available=5,
            units_reserved=2,
            collection_date=self.today,
            expiry_date=self.today + timedelta(days=20),
            testing_status=BloodInventory.TestingStatus.CLEARED,
            inventory_status=BloodInventory.InventoryStatus.AVAILABLE,
        )
        found = discover_hospitals_with_inventory(
            blood_group="O+",
            origin_lat=10.0,
            origin_lng=76.3,
        )
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0]["total_units"], 3)
        self.assertIsNotNone(found[0]["route_km"])
        self.assertIsNotNone(found[0]["eta_minutes"])

        ml_msg = get_localized_notification_text(
            "emergency_alert",
            lang="ml",
            hospital="Kochi Hospital",
            blood_group="O+",
            units=2,
        )
        self.assertIn("Kochi Hospital", ml_msg)
        self.assertIn("അടിയന്തര", ml_msg)

        manifest_resp = self.client.get(reverse("pwa_manifest"))
        self.assertEqual(manifest_resp.status_code, 200)
        manifest_data = manifest_resp.json()
        sizes = {icon["sizes"] for icon in manifest_data["icons"]}
        self.assertIn("192x192", sizes)
        self.assertIn("512x512", sizes)

        offline_resp = self.client.get(reverse("pwa_offline"))
        self.assertEqual(offline_resp.status_code, 200)
        self.assertContains(offline_resp, "112")
        self.assertContains(offline_resp, "104")

    def test_versioned_api_v1_keys_scopes_lims_tti_and_isolation(self):
        import json
        from donors.models import DonationRecord
        from hospitals.models import HospitalAPIKey
        from inventory.models import BloodInventory, BloodUnit
        from inventory.unit_tracker import create_units_from_verified_donation
        from requests_app.models import BloodRequest

        # Unauthenticated request rejected
        self.assertEqual(self.client.get("/api/v1/inventory/").status_code, 401)

        read_key, read_raw = HospitalAPIKey.issue_key(
            hospital=self.hospital,
            name="Read Only Key",
            created_by=self.hospital_user,
            can_read_inventory=True,
            can_write_lims=False,
            can_read_his=True,
        )
        lims_key, lims_raw = HospitalAPIKey.issue_key(
            hospital=self.hospital,
            name="LIMS Full Key",
            created_by=self.hospital_user,
            can_read_inventory=True,
            can_write_lims=True,
            can_read_his=True,
        )

        # Create a verified donation & BloodUnit for self.hospital
        rec = DonationRecord.objects.create(
            donor=self.donor,
            hospital=self.hospital,
            donation_date=self.today,
            donation_type=DonationRecord.DonationType.WHOLE_BLOOD,
            units_donated=1,
            verification_status=DonationRecord.VerificationStatus.VERIFIED,
        )
        unit = create_units_from_verified_donation(
            hospital=self.hospital,
            donation_record_id=rec.id,
            actor=self.hospital_user,
        )[0]
        other_rec = DonationRecord.objects.create(
            donor=self.donor,
            hospital=self.other_hospital,
            donation_date=self.today,
            donation_type=DonationRecord.DonationType.WHOLE_BLOOD,
            units_donated=1,
            verification_status=DonationRecord.VerificationStatus.VERIFIED,
        )
        other_unit = create_units_from_verified_donation(
            hospital=self.other_hospital,
            donation_record_id=other_rec.id,
            actor=self.other_hospital_user,
        )[0]

        # Read-only key can list units but cannot POST TTI screening
        units_resp = self.client.get(
            "/api/v1/units/",
            HTTP_X_API_KEY=read_raw,
        )
        self.assertEqual(units_resp.status_code, 200)
        self.assertEqual(units_resp.json()["count"], 1)

        forbidden_resp = self.client.post(
            f"/api/v1/units/{unit.unit_code}/tti/",
            data=json.dumps({}),
            content_type="application/json",
            HTTP_X_API_KEY=read_raw,
        )
        self.assertEqual(forbidden_resp.status_code, 403)

        # LIMS key cannot access another hospital's unit
        cross_resp = self.client.post(
            f"/api/v1/units/{other_unit.unit_code}/tti/",
            data=json.dumps({}),
            content_type="application/json",
            HTTP_X_API_KEY=lims_raw,
        )
        self.assertEqual(cross_resp.status_code, 404)

        # LIMS key records 5-marker TTI panel
        tti_resp = self.client.post(
            f"/api/v1/units/{unit.unit_code}/tti/",
            data=json.dumps({
                "hiv_result": "NON_REACTIVE",
                "hbsag_result": "NON_REACTIVE",
                "hcv_result": "NON_REACTIVE",
                "syphilis_result": "NON_REACTIVE",
                "malaria_result": "NON_REACTIVE",
                "assay_method": "ELISA",
                "reagent_lot": "LOT-API-01",
            }),
            content_type="application/json",
            HTTP_X_API_KEY=lims_raw,
        )
        self.assertEqual(tti_resp.status_code, 201)
        self.assertEqual(tti_resp.json()["overall_status"], BloodInventory.TestingStatus.CLEARED)

        # Revoking key via portal blocks subsequent API calls
        self.client.force_login(self.hospital_user)
        self.client.post(reverse("hospital_api_key_revoke", args=[lims_key.id]))
        self.assertEqual(
            self.client.get("/api/v1/inventory/", HTTP_X_API_KEY=lims_raw).status_code,
            401,
        )

    @override_settings(
        LIFELINK_API_READ_RATE_LIMIT=2,
        LIFELINK_API_WRITE_RATE_LIMIT=1,
        LIFELINK_API_RATE_WINDOW_SECONDS=60,
    )
    def test_api_v1_per_key_rate_limiting_retry_after_and_isolation(self):
        from django.core.cache import cache
        from hospitals.models import HospitalAPIKey

        cache.clear()
        _, key_a_raw = HospitalAPIKey.issue_key(
            hospital=self.hospital,
            name="Key A",
            created_by=self.hospital_user,
            can_read_inventory=True,
        )
        _, key_b_raw = HospitalAPIKey.issue_key(
            hospital=self.other_hospital,
            name="Key B",
            created_by=self.other_hospital_user,
            can_read_inventory=True,
        )

        self.assertEqual(
            self.client.get("/api/v1/inventory/", HTTP_X_API_KEY=key_a_raw).status_code,
            200,
        )
        self.assertEqual(
            self.client.get("/api/v1/inventory/", HTTP_X_API_KEY=key_a_raw).status_code,
            200,
        )
        blocked = self.client.get("/api/v1/inventory/", HTTP_X_API_KEY=key_a_raw)
        self.assertEqual(blocked.status_code, 429)
        self.assertEqual(blocked["Retry-After"], "60")

        # Separate hospital key retains its own independent rate-limit bucket
        other_ok = self.client.get("/api/v1/inventory/", HTTP_X_API_KEY=key_b_raw)
        self.assertEqual(other_ok.status_code, 200)
        self.assertEqual(other_ok.json()["hospital_id"], self.other_hospital.id)
        cache.clear()
