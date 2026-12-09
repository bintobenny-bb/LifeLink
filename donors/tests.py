import csv
from datetime import date, timedelta
from io import StringIO

from django.core.management import call_command
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import User
from donors.forms import DonorProfileForm
from django.test import override_settings

from donors.eligibility import calculate_donor_eligibility
from donors.recognition import build_verification_qr_svg
from donors.models import (
    CampRegistration,
    DonationAppointment,
    DonationCamp,
    DonationRecord,
    DonorAlert,
    DonorProfile,
)
from donors.services import DonorAlertError, send_donor_emergency_alert
from hospitals.models import HospitalProfile
from notifications.models import Notification
from patients.models import PatientProfile
from requests_app.models import BloodRequest


class DonorManagementTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_user(
            username="admin",
            email="admin@example.com",
            password="test-password",
            role=User.Role.ADMIN,
            is_staff=True,
        )
        self.client.force_login(self.admin)

    def test_registration_form_does_not_allow_editing_availability_timestamp(self):
        self.assertNotIn(
            "availability_updated_at",
            DonorProfileForm().fields,
        )

    def create_donor(
        self,
        username,
        *,
        email=None,
        phone_number="5551234567",
        blood_group=DonorProfile.BloodGroup.O_POSITIVE,
        city="Northfield",
        district="North",
        is_available=False,
    ):
        user = User.objects.create_user(
            username=username,
            email=email or f"{username}@example.com",
            password="test-password",
            phone_number=phone_number,
            role=User.Role.INDIVIDUAL,
        )
        return DonorProfile.objects.create(
            user=user,
            date_of_birth=date(1990, 1, 1),
            gender=DonorProfile.Gender.OTHER,
            blood_group=blood_group,
            address="10 Example Street",
            city=city,
            district=district,
            state="Example State",
            postal_code="12345",
            is_available=is_available,
            contact_consent=True,
            location_sharing_consent=False,
        )

    def test_list_combines_search_and_filters_and_shows_live_statistics(self):
        alice = self.create_donor(
            "alice",
            email="alice@example.com",
            phone_number="5551111111",
            blood_group=DonorProfile.BloodGroup.O_POSITIVE,
            district="North",
        )
        self.create_donor(
            "bob",
            blood_group=DonorProfile.BloodGroup.O_POSITIVE,
            is_available=True,
            district="South",
        )
        self.create_donor(
            "carol",
            blood_group=DonorProfile.BloodGroup.A_NEGATIVE,
            district="North",
        )

        response = self.client.get(
            reverse("donor_management"),
            {
                "q": "alice",
                "blood_group": DonorProfile.BloodGroup.O_POSITIVE,
                "availability": "unavailable",
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(list(response.context["donors"]), [alice])
        self.assertEqual(response.context["total_donors"], 3)
        self.assertEqual(response.context["available_donors"], 1)
        self.assertEqual(response.context["unavailable_donors"], 2)
        self.assertEqual(
            response.context["available_filter_query"],
            "q=alice&blood_group=O%2B&availability=available&sort=name_asc&per_page=10",
        )
        distribution = {
            group["value"]: (group["count"], group["percentage"])
            for group in response.context["blood_group_distribution"]
        }
        self.assertEqual(distribution["O+"], (2, 67))
        self.assertEqual(distribution["A-"], (1, 33))

    def test_donor_stat_cards_link_to_all_and_each_availability_filter(self):
        response = self.client.get(reverse("donor_management"))
        management_url = reverse("donor_management")

        for href in (
            management_url,
            f"{management_url}?availability=available",
            f"{management_url}?availability=unavailable",
        ):
            with self.subTest(href=href):
                self.assertContains(response, f'href="{href}"')

    def test_search_matches_email_phone_and_location(self):
        donor = self.create_donor(
            "field-search",
            email="field-search@example.com",
            phone_number="5559876543",
            city="Riverton",
            district="West County",
        )

        for query in (
            "field-search@example.com",
            "5559876543",
            "Riverton",
            "West County",
            "Example Street",
            "Example State",
            "12345",
        ):
            with self.subTest(query=query):
                response = self.client.get(
                    reverse("donor_management"),
                    {"q": query},
                )
                self.assertEqual(list(response.context["donors"]), [donor])

    def test_list_is_alphabetical_and_paginates(self):
        for index in range(21):
            self.create_donor(
                f"Donor {index:02}",
                blood_group=DonorProfile.BloodGroup.B_POSITIVE,
            )

        first_page = self.client.get(reverse("donor_management"))
        second_page = self.client.get(
            reverse("donor_management"),
            {"page": 2, "blood_group": DonorProfile.BloodGroup.B_POSITIVE},
        )

        self.assertEqual(first_page.context["page_obj"].paginator.count, 21)
        self.assertEqual(first_page.context["page_obj"].number, 1)
        self.assertEqual(first_page.context["page_size"], 10)
        self.assertEqual(len(first_page.context["donors"]), 10)
        self.assertEqual(second_page.context["page_obj"].number, 2)
        self.assertEqual(len(second_page.context["donors"]), 10)
        self.assertEqual(
            second_page.context["selected_blood_group"],
            DonorProfile.BloodGroup.B_POSITIVE,
        )
        self.assertEqual(
            second_page.context["pagination_query"],
            "blood_group=B%2B&sort=name_asc&per_page=10",
        )

        fifteen_per_page = self.client.get(
            reverse("donor_management"),
            {"page": 2, "per_page": 15},
        )
        self.assertEqual(fifteen_per_page.context["page_size"], 15)
        self.assertEqual(len(fifteen_per_page.context["donors"]), 6)

    def test_registration_date_sorting_and_empty_state(self):
        older_donor = self.create_donor("older")
        newer_donor = self.create_donor("newer")
        now = timezone.now()
        DonorProfile.objects.filter(pk=older_donor.pk).update(
            created_at=now - timedelta(days=2)
        )
        DonorProfile.objects.filter(pk=newer_donor.pk).update(
            created_at=now - timedelta(days=1)
        )

        newest = self.client.get(
            reverse("donor_management"),
            {"sort": "newest"},
        )
        oldest = self.client.get(
            reverse("donor_management"),
            {"sort": "oldest"},
        )
        self.assertEqual(list(newest.context["donors"]), [newer_donor, older_donor])
        self.assertEqual(list(oldest.context["donors"]), [older_donor, newer_donor])

        empty = self.client.get(
            reverse("donor_management"),
            {"q": "no-such-donor"},
        )
        self.assertContains(empty, "No matching donors")
        self.assertContains(empty, "Reset Filters")

    def test_details_show_profile_and_availability_post_updates_status(self):
        donor = self.create_donor("donor-detail")
        details_url = reverse("donor_details", args=[donor.id])

        response = self.client.get(details_url)
        self.assertContains(response, "Contact Consent")
        self.assertContains(response, "Location-Sharing Consent")
        self.assertContains(response, "not a medical assessment")
        self.assertContains(response, "Last Availability Update")
        self.assertContains(response, 'id="availabilityConfirmDialog"')
        self.assertContains(response, 'data-confirm-title="Mark donor available?"')
        self.assertContains(response, "availabilityCancelButton")
        self.assertContains(response, "availabilityConfirmButton")

        update_url = reverse("update_donor_availability", args=[donor.id])
        self.assertEqual(self.client.get(update_url).status_code, 405)
        response = self.client.post(
            update_url,
            {"availability": "available"},
            follow=True,
        )
        self.assertContains(response, "is now marked as available.")
        donor.refresh_from_db()
        self.assertTrue(donor.is_available)
        self.assertIsNotNone(donor.availability_updated_at)
        self.assertContains(
            response,
            donor.availability_updated_at.strftime("%d %b %Y"),
        )

        response = self.client.post(
            update_url,
            {"availability": "invalid"},
            follow=True,
        )
        self.assertContains(response, "Invalid donor availability status.")
        donor.refresh_from_db()
        self.assertTrue(donor.is_available)

    def test_csv_export_uses_filters_and_exports_all_matching_records(self):
        available = self.create_donor(
            "csv-available",
            is_available=True,
            blood_group=DonorProfile.BloodGroup.A_POSITIVE,
        )
        self.create_donor(
            "csv-unavailable",
            is_available=False,
            blood_group=DonorProfile.BloodGroup.A_POSITIVE,
        )

        response = self.client.get(
            reverse("donor_export"),
            {
                "availability": "available",
                "blood_group": DonorProfile.BloodGroup.A_POSITIVE,
                "page": 99,
                "per_page": 10,
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "text/csv; charset=utf-8")
        rows = list(csv.reader(StringIO(response.content.decode("utf-8"))))
        self.assertEqual(len(rows), 2)
        self.assertIn(available.user.username, rows[1])

    def test_availability_update_requires_csrf_and_admin_staff_access(self):
        donor = self.create_donor("donor-security")
        update_url = reverse("update_donor_availability", args=[donor.id])

        csrf_client = self.client.__class__(enforce_csrf_checks=True)
        csrf_client.force_login(self.admin)
        response = csrf_client.post(update_url, {"availability": "available"})
        self.assertEqual(response.status_code, 403)

        restricted_users = (
            {
                "username": "nonstaff-admin",
                "email": "nonstaff@example.com",
                "role": User.Role.ADMIN,
                "is_staff": False,
            },
            {
                "username": "staff-individual",
                "email": "staff-individual@example.com",
                "role": User.Role.INDIVIDUAL,
                "is_staff": True,
            },
        )
        for user_data in restricted_users:
            with self.subTest(user=user_data["username"]):
                user = User.objects.create_user(
                    password="test-password",
                    **user_data,
                )
                self.client.force_login(user)
                response = self.client.get(reverse("donor_management"))
                self.assertRedirects(response, reverse("home"))


class DonorAvailabilityFieldTests(TestCase):
    def test_availability_update_refreshes_profile_updated_at(self):
        admin = User.objects.create_user(
            username="avail-admin",
            email="avail-admin@example.com",
            password="test-password",
            role=User.Role.ADMIN,
            is_staff=True,
        )
        donor_user = User.objects.create_user(
            username="avail-donor",
            email="avail-donor@example.com",
            password="test-password",
            role=User.Role.INDIVIDUAL,
        )
        donor = DonorProfile.objects.create(
            user=donor_user,
            date_of_birth=date(1990, 1, 1),
            gender=DonorProfile.Gender.OTHER,
            blood_group=DonorProfile.BloodGroup.O_POSITIVE,
            address="10 Example Street",
            city="Northfield",
            district="North",
            state="Example State",
            postal_code="12345",
        )
        original_updated_at = donor.updated_at

        self.client.force_login(admin)
        self.client.post(
            reverse("update_donor_availability", args=[donor.id]),
            {"availability": "available"},
        )

        donor.refresh_from_db()
        self.assertTrue(donor.is_available)
        self.assertGreater(donor.updated_at, original_updated_at)


class DonorPortalPhaseThreeTests(TestCase):
    def setUp(self):
        self.today = timezone.localdate()
        self.donor_user = User.objects.create_user(
            username="donor-p3",
            email="donor-p3@example.com",
            password="test-password",
            first_name="Meera",
            last_name="Nair",
            phone_number="9847000001",
            role=User.Role.INDIVIDUAL,
        )
        self.donor = DonorProfile.objects.create(
            user=self.donor_user,
            date_of_birth=date(1995, 4, 15),
            gender=DonorProfile.Gender.FEMALE,
            blood_group=DonorProfile.BloodGroup.O_NEGATIVE,
            address="12 Donor Avenue",
            city="Kochi",
            district="Ernakulam",
            state="Kerala",
            postal_code="682001",
            is_available=True,
            contact_consent=True,
            location_sharing_consent=True,
            latitude="9.931233",
            longitude="76.267304",
        )

        self.other_donor_user = User.objects.create_user(
            username="donor-other",
            email="donor-other@example.com",
            password="test-password",
            role=User.Role.INDIVIDUAL,
        )
        self.other_donor = DonorProfile.objects.create(
            user=self.other_donor_user,
            date_of_birth=date(1990, 2, 10),
            gender=DonorProfile.Gender.MALE,
            blood_group=DonorProfile.BloodGroup.A_POSITIVE,
            address="99 Other Street",
            city="Calicut",
            district="Kozhikode",
            state="Kerala",
            postal_code="673001",
        )

        self.hospital_user = User.objects.create_user(
            username="hosp-p3",
            email="hosp-p3@example.com",
            password="test-password",
            role=User.Role.HOSPITAL,
        )
        self.hospital = HospitalProfile.objects.create(
            user=self.hospital_user,
            hospital_name="Sunrise Medical Blood Bank",
            registration_number="HOSP-P3-001",
            hospital_type=HospitalProfile.HospitalType.PRIVATE,
            contact_person="Dr. Surya",
            contact_email="surya@sunrise.example",
            contact_phone="9847000009",
            address="50 Hospital Way",
            city="Kochi",
            district="Ernakulam",
            state="Kerala",
            postal_code="682002",
            latitude="9.939093",
            longitude="76.270523",
            verification_status=HospitalProfile.VerificationStatus.VERIFIED,
        )

        self.patient_user = User.objects.create_user(
            username="patient-p3",
            email="patient-p3@example.com",
            password="test-password",
            role=User.Role.INDIVIDUAL,
        )
        self.patient = PatientProfile.objects.create(
            user=self.patient_user,
            date_of_birth=date(1988, 8, 20),
            gender=PatientProfile.Gender.MALE,
            address="Hidden Private House 77",
            city="Kochi",
            district="Ernakulam",
            state="Kerala",
            postal_code="682003",
            emergency_contact_name="Anand",
            emergency_contact_phone="9847000055",
        )

    def test_role_and_profile_gating_across_donor_portal_routes(self):
        protected = [
            reverse("donor_dashboard"),
            reverse("donor_profile_edit"),
            reverse("donor_eligibility"),
            reverse("donor_donation_history"),
        ]

        # Hospital role blocked from donor portal
        self.client.force_login(self.hospital_user)
        for url in protected:
            resp = self.client.get(url)
            self.assertRedirects(
                resp, reverse("home"), fetch_redirect_response=False
            )

        # Individual without DonorProfile redirects to register_donor
        self.client.force_login(self.patient_user)
        for url in protected:
            resp = self.client.get(url)
            self.assertRedirects(
                resp, reverse("register_donor"), fetch_redirect_response=False
            )

    def test_donor_dashboard_shows_metrics_nearby_emergency_and_notifications(self):
        record = DonationRecord.objects.create(
            donor=self.donor,
            hospital=self.hospital,
            donation_date=self.today - timedelta(days=30),
            donation_type=DonationRecord.DonationType.WHOLE_BLOOD,
            units_donated=1,
            verification_status=DonationRecord.VerificationStatus.VERIFIED,
        )
        emergency_req = BloodRequest.objects.create(
            requested_by=self.patient_user,
            patient=self.patient,
            requesting_hospital=self.hospital,
            blood_group=BloodRequest.BloodGroup.A_POSITIVE,
            component=BloodRequest.Component.RED_CELLS,
            units_required=2,
            priority=BloodRequest.Priority.EMERGENCY,
            required_by=timezone.now() + timedelta(hours=8),
            reason="Emergency trauma requirement",
        )
        Notification.objects.create(
            recipient=self.donor_user,
            notification_type=Notification.NotificationType.DONOR_ALERT,
            title="Urgent O- Donor Needed",
            message="Kochi blood bank needs emergency donors.",
        )

        self.client.force_login(self.donor_user)
        response = self.client.get(reverse("donor_dashboard"))

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "donors/dashboard.html")
        self.assertContains(response, record.hospital.hospital_name)
        self.assertContains(response, emergency_req.request_number)
        self.assertContains(response, "Urgent O- Donor Needed")
        self.assertContains(response, "not a substitute for on-site clinical")
        self.assertNotContains(response, self.patient.address)

    def test_donor_profile_edit_and_availability_toggle(self):
        self.client.force_login(self.donor_user)

        toggle_url = reverse("donor_availability_toggle")
        self.assertEqual(self.client.get(toggle_url).status_code, 405)

        toggle_resp = self.client.post(toggle_url)
        self.assertRedirects(
            toggle_resp,
            reverse("donor_dashboard"),
            fetch_redirect_response=False,
        )
        self.donor.refresh_from_db()
        self.assertFalse(self.donor.is_available)
        self.assertIsNotNone(self.donor.availability_updated_at)

        edit_resp = self.client.post(
            reverse("donor_profile_edit"),
            {
                "first_name": "Meera",
                "last_name": "Menon",
                "phone_number": "9999900000",
                "date_of_birth": "1995-04-15",
                "gender": DonorProfile.Gender.FEMALE,
                "blood_group": DonorProfile.BloodGroup.O_NEGATIVE,
                "address": "Updated Donor Residence",
                "city": "Aluva",
                "district": "Ernakulam",
                "state": "Kerala",
                "postal_code": "683101",
                "is_available": "on",
                "contact_consent": "on",
                "latitude": "10.107600",
                "longitude": "76.351600",
            },
        )
        self.assertRedirects(
            edit_resp,
            reverse("donor_dashboard"),
            fetch_redirect_response=False,
        )
        self.donor_user.refresh_from_db()
        self.donor.refresh_from_db()
        self.assertEqual(self.donor_user.last_name, "Menon")
        self.assertEqual(self.donor_user.phone_number, "9999900000")
        self.assertEqual(self.donor.city, "Aluva")
        self.assertTrue(self.donor.is_available)
        self.assertFalse(self.donor.location_sharing_consent)

    def test_configurable_eligibility_rules_vary_by_type_gender_and_deferral(self):
        # 100 days after WHOLE_BLOOD: MALE (90d rule) eligible, FEMALE (120d rule) deferred
        donation_day = self.today - timedelta(days=100)
        DonationRecord.objects.create(
            donor=self.donor,
            hospital=self.hospital,
            donation_date=donation_day,
            donation_type=DonationRecord.DonationType.WHOLE_BLOOD,
            verification_status=DonationRecord.VerificationStatus.VERIFIED,
        )
        DonationRecord.objects.create(
            donor=self.other_donor,
            hospital=self.hospital,
            donation_date=donation_day,
            donation_type=DonationRecord.DonationType.WHOLE_BLOOD,
            verification_status=DonationRecord.VerificationStatus.VERIFIED,
        )

        female_whole = calculate_donor_eligibility(
            self.donor,
            target_donation_type=DonationRecord.DonationType.WHOLE_BLOOD,
            as_of_date=self.today,
        )
        male_whole = calculate_donor_eligibility(
            self.other_donor,
            target_donation_type=DonationRecord.DonationType.WHOLE_BLOOD,
            as_of_date=self.today,
        )
        self.assertFalse(female_whole["is_eligible"])
        self.assertEqual(female_whole["required_interval_days"], 120)
        self.assertEqual(female_whole["days_remaining"], 20)
        self.assertTrue(male_whole["is_eligible"])

        # Same female donor IS eligible for PLATELETS after >56d cross-donation min wait
        female_platelets = calculate_donor_eligibility(
            self.donor,
            target_donation_type=DonationRecord.DonationType.PLATELETS,
            as_of_date=self.today,
        )
        self.assertTrue(female_platelets["is_eligible"])

        # Runtime settings override is honored without changing code
        with override_settings(
            LIFELINK_DONOR_ELIGIBILITY_RULES={
                "INTERVAL_DAYS": {"WHOLE_BLOOD": {"DEFAULT": 90, "FEMALE": 95}}
            }
        ):
            overridden = calculate_donor_eligibility(
                self.donor,
                target_donation_type=DonationRecord.DonationType.WHOLE_BLOOD,
                as_of_date=self.today,
            )
            self.assertTrue(overridden["is_eligible"])

        # Active medical deferral blocks eligibility until deferral_until passes
        DonationRecord.objects.create(
            donor=self.other_donor,
            hospital=self.hospital,
            donation_date=self.today - timedelta(days=5),
            donation_type=DonationRecord.DonationType.WHOLE_BLOOD,
            verification_status=DonationRecord.VerificationStatus.DEFERRED,
            deferral_days=30,
            deferral_reason="Low hemoglobin screening",
        )
        deferred_eval = calculate_donor_eligibility(
            self.other_donor, as_of_date=self.today
        )
        self.assertFalse(deferred_eval["is_eligible"])
        self.assertEqual(deferred_eval["status"], "DEFERRED_MEDICAL")

    def test_donation_history_isolation_and_certificate_download(self):
        verified_rec = DonationRecord.objects.create(
            donor=self.donor,
            hospital=self.hospital,
            donation_date=self.today - timedelta(days=15),
            donation_type=DonationRecord.DonationType.PLASMA,
            units_donated=1,
            verification_status=DonationRecord.VerificationStatus.VERIFIED,
        )
        pending_rec = DonationRecord.objects.create(
            donor=self.donor,
            hospital=self.hospital,
            donation_date=self.today - timedelta(days=2),
            donation_type=DonationRecord.DonationType.WHOLE_BLOOD,
            units_donated=1,
            verification_status=DonationRecord.VerificationStatus.PENDING,
        )
        other_rec = DonationRecord.objects.create(
            donor=self.other_donor,
            hospital=self.hospital,
            donation_date=self.today - timedelta(days=10),
            donation_type=DonationRecord.DonationType.WHOLE_BLOOD,
            units_donated=1,
            verification_status=DonationRecord.VerificationStatus.VERIFIED,
        )

        self.assertTrue(verified_rec.certificate_number)
        self.assertFalse(pending_rec.certificate_number)

        self.client.force_login(self.donor_user)

        history_resp = self.client.get(reverse("donor_donation_history"))
        self.assertContains(history_resp, verified_rec.certificate_number)
        self.assertNotContains(history_resp, other_rec.certificate_number)

        # View & download verified certificate
        cert_url = reverse("donor_donation_certificate", args=[verified_rec.id])
        view_resp = self.client.get(cert_url)
        self.assertEqual(view_resp.status_code, 200)
        self.assertContains(view_resp, verified_rec.certificate_number)

        dl_resp = self.client.get(cert_url, {"download": "1"})
        self.assertEqual(dl_resp.status_code, 200)
        self.assertIn("attachment;", dl_resp["Content-Disposition"])
        self.assertContains(dl_resp, verified_rec.certificate_number)

        # Pending record has no downloadable certificate
        pending_cert = self.client.get(
            reverse("donor_donation_certificate", args=[pending_rec.id])
        )
        self.assertRedirects(
            pending_cert,
            reverse("donor_donation_history"),
            fetch_redirect_response=False,
        )

        # Cross-donor isolation returns 404
        other_cert = self.client.get(
            reverse("donor_donation_certificate", args=[other_rec.id])
        )
        self.assertEqual(other_cert.status_code, 404)


class NearbyDonorFinderAndAlertsPhaseSixTests(TestCase):
    def setUp(self):
        self.hospital_user = User.objects.create_user(
            username="p6-hosp",
            email="p6-hosp@example.com",
            password="test-password",
            role=User.Role.HOSPITAL,
        )
        self.hospital = HospitalProfile.objects.create(
            user=self.hospital_user,
            hospital_name="Ernakulam Emergency Hospital",
            registration_number="HOSP-P6-001",
            hospital_type=HospitalProfile.HospitalType.GOVERNMENT,
            contact_person="Dr. Finder",
            contact_email="finder@hospital.example",
            contact_phone="9847300001",
            address="1 Hospital Square",
            city="Kochi",
            district="Ernakulam",
            state="Kerala",
            postal_code="682001",
            latitude="9.931233",
            longitude="76.267304",
            verification_status=HospitalProfile.VerificationStatus.VERIFIED,
        )

        # Near consented O- donor (~1 km from hospital)
        self.near_user = User.objects.create_user(
            username="p6-near",
            email="near@donor.example",
            password="test-password",
            first_name="Near",
            last_name="Donor",
            phone_number="9847300010",
            role=User.Role.INDIVIDUAL,
        )
        self.near_donor = DonorProfile.objects.create(
            user=self.near_user,
            date_of_birth=date(1993, 5, 1),
            gender=DonorProfile.Gender.MALE,
            blood_group=DonorProfile.BloodGroup.O_NEGATIVE,
            address="PRIVATE-NEAR-STREET-101",
            city="Kochi",
            district="Ernakulam",
            state="Kerala",
            postal_code="682002",
            is_available=True,
            contact_consent=True,
            location_sharing_consent=True,
            latitude="9.939093",
            longitude="76.270523",
        )

        # Farther consented O- donor (~55 km away in Thrissur), contact_consent=False
        self.far_user = User.objects.create_user(
            username="p6-far",
            email="secretfar@donor.example",
            password="test-password",
            first_name="Far",
            last_name="Private",
            phone_number="9847300020",
            role=User.Role.INDIVIDUAL,
        )
        self.far_donor = DonorProfile.objects.create(
            user=self.far_user,
            date_of_birth=date(1991, 3, 12),
            gender=DonorProfile.Gender.FEMALE,
            blood_group=DonorProfile.BloodGroup.O_NEGATIVE,
            address="PRIVATE-FAR-HOUSE-202",
            city="Thrissur",
            district="Thrissur",
            state="Kerala",
            postal_code="680001",
            is_available=True,
            contact_consent=False,
            location_sharing_consent=True,
            latitude="10.527642",
            longitude="76.214435",
        )

        # Opted-out of location sharing (coordinates exist in DB but must NOT be used/shared)
        self.unconsented_loc_user = User.objects.create_user(
            username="p6-noloc",
            email="noloc@donor.example",
            password="test-password",
            first_name="Hidden",
            last_name="Location",
            phone_number="9847300030",
            role=User.Role.INDIVIDUAL,
        )
        self.unconsented_loc_donor = DonorProfile.objects.create(
            user=self.unconsented_loc_user,
            date_of_birth=date(1994, 7, 7),
            gender=DonorProfile.Gender.MALE,
            blood_group=DonorProfile.BloodGroup.AB_POSITIVE,
            address="PRIVATE-NOLOC-LANE-303",
            city="Kochi",
            district="Ernakulam",
            state="Kerala",
            postal_code="682003",
            is_available=True,
            contact_consent=True,
            location_sharing_consent=False,
            latitude="9.932000",
            longitude="76.268000",
        )

    def test_finder_haversine_sorting_compatible_filter_and_privacy_consent(self):
        self.client.force_login(self.hospital_user)

        resp = self.client.get(
            reverse("hospital_donor_finder"),
            {"blood_group": "AB+", "compatible": "1"},
        )
        self.assertEqual(resp.status_code, 200)
        self.assertContains(
            resp, "Do not treat a donor as medically eligible without on-site clinical screening"
        )

        # Exact residential addresses & raw coordinates never exposed
        for secret in (
            self.near_donor.address,
            self.far_donor.address,
            self.unconsented_loc_donor.address,
            str(self.near_donor.latitude),
            str(self.unconsented_loc_donor.latitude),
        ):
            self.assertNotContains(resp, secret)

        # Unconsented contact details masked
        self.assertContains(resp, self.near_user.phone_number)
        self.assertNotContains(resp, self.far_user.phone_number)
        self.assertNotContains(resp, self.far_user.email)

        # Near donor appears before far donor; unconsented_loc_donor has distance_km=None
        matches = resp.context["donors_list"]
        ordered_donors = [row["donor"] for row in matches]
        self.assertEqual(ordered_donors[0], self.near_donor)
        self.assertEqual(ordered_donors[1], self.far_donor)
        self.assertIsNotNone(matches[0]["distance_km"])
        self.assertIsNone(
            next(r for r in matches if r["donor"] == self.unconsented_loc_donor)[
                "distance_km"
            ]
        )

        # Max radius excludes location-opted-out donor & far donor
        radius_resp = self.client.get(
            reverse("hospital_donor_finder"),
            {"blood_group": "AB+", "compatible": "1", "max_km": "10"},
        )
        self.assertEqual(
            [r["donor"] for r in radius_resp.context["donors_list"]],
            [self.near_donor],
        )

    def test_emergency_alert_cooldown_donor_response_and_isolation(self):
        # Verified hospital sends alert
        self.client.force_login(self.hospital_user)
        send_resp = self.client.post(
            reverse("hospital_send_donor_alert", args=[self.near_donor.id]),
            {"message": "Urgent O- units required within 2 hours."},
        )
        self.assertRedirects(
            send_resp,
            reverse("hospital_donor_alerts"),
            fetch_redirect_response=False,
        )
        alert = DonorAlert.objects.get(
            hospital=self.hospital, donor=self.near_donor
        )
        self.assertTrue(
            Notification.objects.filter(
                recipient=self.near_user,
                notification_type=Notification.NotificationType.DONOR_ALERT,
            ).exists()
        )

        # Cooldown prevents spam / duplicate alerts
        with self.assertRaises(DonorAlertError):
            send_donor_emergency_alert(
                hospital=self.hospital,
                donor=self.near_donor,
                sent_by=self.hospital_user,
                message="Repeated duplicate alert",
            )

        # Far donor cannot respond to Near donor's alert (404 isolation)
        self.client.force_login(self.far_user)
        self.assertEqual(
            self.client.post(
                reverse("donor_alert_respond", args=[alert.id]),
                {"response_status": DonorAlert.ResponseStatus.ACCEPTED},
            ).status_code,
            404,
        )

        # Near donor accepts alert -> hospital notified
        self.client.force_login(self.near_user)
        resp = self.client.post(
            reverse("donor_alert_respond", args=[alert.id]),
            {
                "response_status": DonorAlert.ResponseStatus.ACCEPTED,
                "response_note": "Arriving in 30 minutes.",
            },
        )
        self.assertRedirects(
            resp, reverse("donor_alert_list"), fetch_redirect_response=False
        )
        alert.refresh_from_db()
        self.assertEqual(
            alert.response_status, DonorAlert.ResponseStatus.ACCEPTED
        )
        self.assertEqual(alert.response_note, "Arriving in 30 minutes.")
        self.assertIsNotNone(alert.responded_at)
        self.assertTrue(
            Notification.objects.filter(
                recipient=self.hospital_user,
                notification_type=Notification.NotificationType.DONOR_ALERT,
                title__icontains="accepted alert",
            ).exists()
        )


class PhaseNineRecognitionCampsAppointmentsQrTests(TestCase):
    def setUp(self):
        self.today = timezone.localdate()
        self.admin = User.objects.create_superuser(
            username="p9-admin",
            email="p9-admin@example.com",
            password="test-password",
        )
        self.hospital_user = User.objects.create_user(
            username="p9-hosp",
            email="p9-hosp@example.com",
            password="test-password",
            role=User.Role.HOSPITAL,
        )
        self.hospital = HospitalProfile.objects.create(
            user=self.hospital_user,
            hospital_name="Mercy Blood Bank",
            registration_number="HOSP-P9-001",
            hospital_type=HospitalProfile.HospitalType.PRIVATE,
            contact_person="Dr. Mercy",
            contact_email="mercy@example.com",
            contact_phone="9847600001",
            address="1 Mercy Street",
            city="Kochi",
            district="Ernakulam",
            state="Kerala",
            postal_code="682001",
            latitude="9.931233",
            longitude="76.267304",
            verification_status=HospitalProfile.VerificationStatus.VERIFIED,
        )
        self.donor_user = User.objects.create_user(
            username="p9-donor",
            email="p9-donor@example.com",
            password="test-password",
            first_name="Lakshmi",
            last_name="Pillai",
            role=User.Role.INDIVIDUAL,
        )
        self.donor = DonorProfile.objects.create(
            user=self.donor_user,
            date_of_birth=date(1993, 2, 2),
            gender=DonorProfile.Gender.FEMALE,
            blood_group=DonorProfile.BloodGroup.A_POSITIVE,
            address="12 Donor Lane",
            city="Kochi",
            district="Ernakulam",
            state="Kerala",
            postal_code="682002",
            public_recognition_opt_in=False,
        )
        self.other_user = User.objects.create_user(
            username="p9-other",
            email="p9-other@example.com",
            password="test-password",
            role=User.Role.INDIVIDUAL,
        )
        self.other_donor = DonorProfile.objects.create(
            user=self.other_user,
            date_of_birth=date(1991, 9, 9),
            gender=DonorProfile.Gender.MALE,
            blood_group=DonorProfile.BloodGroup.O_POSITIVE,
            address="99 Other Lane",
            city="Kochi",
            district="Ernakulam",
            state="Kerala",
            postal_code="682003",
        )

    def test_verified_only_recognition_leaderboard_privacy_and_qr_verification(self):
        # 2 PENDING + 1 VERIFIED -> only 1 verified donation contributes to badges
        verified_rec = DonationRecord.objects.create(
            donor=self.donor,
            hospital=self.hospital,
            donation_date=self.today - timedelta(days=10),
            donation_type=DonationRecord.DonationType.WHOLE_BLOOD,
            units_donated=1,
            verification_status=DonationRecord.VerificationStatus.VERIFIED,
        )
        for days in (20, 30):
            DonationRecord.objects.create(
                donor=self.donor,
                hospital=self.hospital,
                donation_date=self.today - timedelta(days=days),
                donation_type=DonationRecord.DonationType.WHOLE_BLOOD,
                units_donated=1,
                verification_status=DonationRecord.VerificationStatus.PENDING,
            )

        self.assertTrue(verified_rec.verification_token)
        self.client.force_login(self.donor_user)

        recog = self.client.get(reverse("donor_recognition"))
        self.assertEqual(recog.status_code, 200)
        self.assertEqual(recog.context["recognition"]["verified_count"], 1)
        self.assertEqual(
            recog.context["recognition"]["highest_badge"]["code"],
            "FIRST_LIFESAVER",
        )
        # Opted out by default -> not listed on public leaderboard
        self.assertEqual(recog.context["leaderboard"], [])
        self.assertContains(recog, "no monetary rewards")

        # Toggle opt-in -> appears publicly on leaderboard
        self.client.post(reverse("donor_recognition_privacy_toggle"))
        recog_after = self.client.get(reverse("donor_recognition"))
        self.assertEqual(len(recog_after.context["leaderboard"]), 1)
        self.assertEqual(
            recog_after.context["leaderboard"][0]["verified_donations"], 1
        )

        # Certificate includes inline QR SVG & verify URL
        cert_resp = self.client.get(
            reverse("donor_donation_certificate", args=[verified_rec.id])
        )
        self.assertContains(cert_resp, "<svg")
        self.assertContains(cert_resp, verified_rec.verification_token)

        verify_url = reverse(
            "donor_certificate_verify", args=[verified_rec.verification_token]
        )
        # Unauthorized other donor cannot access QR verification page
        self.client.force_login(self.other_user)
        self.assertRedirects(
            self.client.get(verify_url),
            reverse("home"),
            fetch_redirect_response=False,
        )

        # Verified hospital and admin can verify certificate cleanly
        for authorized in (self.hospital_user, self.admin):
            self.client.force_login(authorized)
            v_resp = self.client.get(verify_url)
            self.assertEqual(v_resp.status_code, 200)
            self.assertTrue(v_resp.context["is_valid"])
            self.assertContains(v_resp, verified_rec.certificate_number)

    def test_donation_camps_and_appointment_slots_lifecycle(self):
        # Hospital publishes a camp
        self.client.force_login(self.hospital_user)
        camp_date = (self.today + timedelta(days=5)).isoformat()
        camp_resp = self.client.post(
            reverse("hospital_camp_list"),
            {
                "title": "Community Life Drive",
                "description": "Annual voluntary blood camp.",
                "venue": "Town Hall",
                "city": "Kochi",
                "district": "Ernakulam",
                "state": "Kerala",
                "camp_date": camp_date,
                "start_time": "09:00",
                "end_time": "14:00",
                "capacity": "25",
            },
        )
        camp = DonationCamp.objects.get(title="Community Life Drive")
        self.assertRedirects(
            camp_resp,
            reverse("hospital_camp_detail", args=[camp.id]),
            fetch_redirect_response=False,
        )

        # Donor discovers camp & registers
        self.client.force_login(self.donor_user)
        self.assertContains(
            self.client.get(reverse("donor_camp_list")), camp.title
        )
        self.client.post(reverse("donor_camp_register", args=[camp.id]))
        reg = CampRegistration.objects.get(camp=camp, donor=self.donor)
        self.assertEqual(reg.status, CampRegistration.RegistrationStatus.REGISTERED)

        # Hospital marks donor attended
        self.client.force_login(self.hospital_user)
        self.client.post(
            reverse("hospital_camp_attendance", args=[camp.id, reg.id]),
            {"status": CampRegistration.RegistrationStatus.ATTENDED},
        )
        reg.refresh_from_db()
        self.assertEqual(reg.status, CampRegistration.RegistrationStatus.ATTENDED)

        # Donor books an appointment with slot capacity limit = 1 via override_settings
        appt_date = (self.today + timedelta(days=2)).isoformat()
        with override_settings(LIFELINK_APPOINTMENT_SLOT_CAPACITY=1):
            self.client.force_login(self.donor_user)
            self.client.post(
                reverse("donor_appointments"),
                {
                    "hospital": self.hospital.id,
                    "appointment_date": appt_date,
                    "time_slot": DonationAppointment.TimeSlot.SLOT_10,
                    "donation_type": DonationRecord.DonationType.WHOLE_BLOOD,
                    "notes": "Morning visit",
                },
            )
            appt = DonationAppointment.objects.get(
                donor=self.donor, hospital=self.hospital
            )
            self.assertTrue(
                Notification.objects.filter(
                    recipient=self.donor_user,
                    notification_type=Notification.NotificationType.APPOINTMENT_REMINDER,
                ).exists()
            )

            # Second donor attempting same full slot is blocked
            self.client.force_login(self.other_user)
            self.client.post(
                reverse("donor_appointments"),
                {
                    "hospital": self.hospital.id,
                    "appointment_date": appt_date,
                    "time_slot": DonationAppointment.TimeSlot.SLOT_10,
                    "donation_type": DonationRecord.DonationType.WHOLE_BLOOD,
                },
            )
            self.assertFalse(
                DonationAppointment.objects.filter(donor=self.other_donor).exists()
            )

            # Cross-donor cancel returns 404; owner cancel succeeds
            self.assertEqual(
                self.client.post(
                    reverse("donor_appointment_cancel", args=[appt.id])
                ).status_code,
                404,
            )
            self.client.force_login(self.donor_user)
            self.client.post(reverse("donor_appointment_cancel", args=[appt.id]))
            appt.refresh_from_db()
            self.assertEqual(
                appt.status, DonationAppointment.AppointmentStatus.CANCELLED
            )


class PhaseElevenQrAndReminderCommandTests(TestCase):
    def setUp(self):
        self.today = timezone.localdate()
        self.donor_user = User.objects.create_user(
            username="p11-donor",
            email="p11-donor@example.com",
            password="test-password",
            role=User.Role.INDIVIDUAL,
        )
        self.donor = DonorProfile.objects.create(
            user=self.donor_user,
            date_of_birth=date(1995, 5, 1),
            gender=DonorProfile.Gender.MALE,
            blood_group="A+",
            address="12 Lane",
            city="Kochi",
            district="Ernakulam",
            state="Kerala",
            postal_code="682001",
            is_available=True,
        )
        self.hosp_user = User.objects.create_user(
            username="p11-hosp",
            email="p11-hosp@example.com",
            password="test-password",
            role=User.Role.HOSPITAL,
        )
        self.hospital = HospitalProfile.objects.create(
            user=self.hosp_user,
            hospital_name="Phase 11 Care Hospital",
            registration_number="P11-HOSP-01",
            hospital_type=HospitalProfile.HospitalType.PRIVATE,
            contact_person="Dr. Eleven",
            contact_email="p11-hosp@example.com",
            contact_phone="9876543000",
            address="100 Main St",
            city="Kochi",
            district="Ernakulam",
            state="Kerala",
            postal_code="682001",
            verification_status=HospitalProfile.VerificationStatus.VERIFIED,
        )

    def test_qr_code_generation_uses_iso_svg_path_and_differs_by_payload(self):
        svg1 = build_verification_qr_svg("https://lifelink.local/donors/verify/token-one/")
        svg2 = build_verification_qr_svg("https://lifelink.local/donors/verify/token-two/")

        self.assertIn("<svg", svg1)
        self.assertIn("<path ", svg1)
        self.assertIn('viewBox="0 0 ', svg1)
        self.assertIn('data-verify-payload="https://lifelink.local/donors/verify/token-one/"', svg1)
        self.assertNotEqual(svg1, svg2)

    def test_send_appointment_reminders_command_is_idempotent(self):
        DonationAppointment.objects.create(
            donor=self.donor,
            hospital=self.hospital,
            appointment_date=self.today + timedelta(days=1),
            time_slot=DonationAppointment.TimeSlot.SLOT_10,
            donation_type=DonationRecord.DonationType.WHOLE_BLOOD,
            status=DonationAppointment.AppointmentStatus.BOOKED,
        )

        out1 = StringIO()
        call_command("send_appointment_reminders", hours=48, stdout=out1)
        self.assertIn("1 reminder(s) dispatched", out1.getvalue())
        self.assertEqual(
            Notification.objects.filter(
                recipient=self.donor_user,
                notification_type=Notification.NotificationType.APPOINTMENT_REMINDER,
            ).count(),
            1,
        )

        # Second invocation within 24h must not duplicate
        out2 = StringIO()
        call_command("send_appointment_reminders", hours=48, stdout=out2)
        self.assertIn("0 reminder(s) dispatched", out2.getvalue())


class PhaseFifteenWalletAndFamilyLinkTests(TestCase):
    def setUp(self):
        self.today = timezone.localdate()
        self.admin_user = User.objects.create_user(
            username="p15-admin",
            email="p15admin@example.com",
            password="StrongPassword#123",
            role=User.Role.ADMIN,
            is_staff=True,
        )
        self.hospital_user = User.objects.create_user(
            username="p15-hosp",
            email="p15hosp@example.com",
            password="StrongPassword#123",
            role=User.Role.HOSPITAL,
        )
        self.hospital = HospitalProfile.objects.create(
            user=self.hospital_user,
            hospital_name="VNRBD Care Hospital",
            registration_number="LIC-P15-001",
            contact_phone="9876543210",
            address="100 Main Road",
            city="Kochi",
            district="Ernakulam",
            state="Kerala",
            postal_code="682001",
            verification_status=HospitalProfile.VerificationStatus.VERIFIED,
        )
        self.other_hospital_user = User.objects.create_user(
            username="p15-hosp2",
            email="p15hosp2@example.com",
            password="StrongPassword#123",
            role=User.Role.HOSPITAL,
        )
        self.other_hospital = HospitalProfile.objects.create(
            user=self.other_hospital_user,
            hospital_name="Other Verified Hospital",
            registration_number="LIC-P15-002",
            contact_phone="9876543211",
            address="200 Side Road",
            city="Thrissur",
            district="Thrissur",
            state="Kerala",
            postal_code="680001",
            verification_status=HospitalProfile.VerificationStatus.VERIFIED,
        )
        self.donor_user = User.objects.create_user(
            username="p15-donor",
            email="p15donor@example.com",
            password="StrongPassword#123",
            role=User.Role.INDIVIDUAL,
        )
        self.donor = DonorProfile.objects.create(
            user=self.donor_user,
            date_of_birth=date(1994, 5, 10),
            gender=DonorProfile.Gender.MALE,
            blood_group=DonorProfile.BloodGroup.O_POSITIVE,
            address="12 Donor St",
            city="Kochi",
            district="Ernakulam",
            state="Kerala",
            postal_code="682001",
            is_available=True,
        )
        self.patient_user = User.objects.create_user(
            username="p15-patient",
            email="p15patient@example.com",
            password="StrongPassword#123",
            role=User.Role.INDIVIDUAL,
        )
        self.patient = PatientProfile.objects.create(
            user=self.patient_user,
            date_of_birth=date(1998, 8, 20),
            gender=PatientProfile.Gender.FEMALE,
            address="45 Patient Ave",
            city="Kochi",
            district="Ernakulam",
            state="Kerala",
            postal_code="682001",
            emergency_contact_name="Guardian",
            emergency_contact_phone="9876500000",
        )

    def test_verified_donation_credits_immutability_dedupe_expiry_and_admin_reversal(self):
        from django.core.exceptions import ValidationError
        from accounts.models import AuditLog
        from donors.models import CreditTransaction
        from donors.wallet import (
            WalletError,
            award_donation_credits,
            get_donor_wallet_summary,
        )
        from hospitals.donation_services import (
            record_hospital_donation,
            verify_hospital_donation,
        )

        # Pending intake awards zero credits
        pending_rec = record_hospital_donation(
            hospital=self.hospital,
            donor=self.donor,
            donation_date=self.today,
            donation_type=DonationRecord.DonationType.WHOLE_BLOOD,
            units_donated=1,
            recorded_by=self.hospital_user,
        )
        self.assertEqual(CreditTransaction.objects.filter(donor=self.donor).count(), 0)

        # Hospital verification awards +100 non-monetary credits once
        verified_rec = verify_hospital_donation(
            hospital=self.hospital,
            record_id=pending_rec.id,
            actor=self.hospital_user,
            decision=DonationRecord.VerificationStatus.VERIFIED,
        )
        self.assertEqual(CreditTransaction.objects.filter(donor=self.donor).count(), 1)
        tx = CreditTransaction.objects.get(donor=self.donor)
        self.assertEqual(tx.amount, 100)
        self.assertTrue(tx.is_non_monetary)
        self.assertTrue(
            AuditLog.objects.filter(action=AuditLog.ActionType.CREDIT_AWARDED).exists()
        )

        # Duplicate award call is idempotent
        self.assertIsNone(award_donation_credits(record=verified_rec, actor=self.hospital_user))
        self.assertEqual(CreditTransaction.objects.filter(donor=self.donor).count(), 1)

        # Immutable ledger blocks edit & delete
        tx.amount = 9999
        with self.assertRaises(ValidationError):
            tx.save()
        with self.assertRaises(ValidationError):
            tx.delete()

        # Donor wallet page renders VNRBD notice and balance
        self.client.force_login(self.donor_user)
        wallet_resp = self.client.get(reverse("donor_wallet"))
        self.assertEqual(wallet_resp.status_code, 200)
        self.assertContains(wallet_resp, "Indian VNRBD Compliance Notice")
        self.assertContains(wallet_resp, "100")

        # Non-admin cannot reverse credits
        reverse_url = reverse("admin_wallet_reverse", args=[tx.id])
        self.assertEqual(
            self.client.post(reverse_url, {"reason": "Unauthorized"}).status_code, 302
        )
        self.assertEqual(get_donor_wallet_summary(self.donor)["active_balance"], 100)

        # Admin reverses credit with audit reason
        self.client.force_login(self.admin_user)
        resp = self.client.post(
            reverse_url, {"reason": "Duplicate intake correction"}, follow=True
        )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(get_donor_wallet_summary(self.donor)["active_balance"], 0)
        self.assertTrue(
            AuditLog.objects.filter(action=AuditLog.ActionType.CREDIT_REVERSED).exists()
        )

        # Past-due EARNED credits expire automatically into EXPIRED ledger entry
        past_rec = DonationRecord.objects.create(
            donor=self.donor,
            hospital=self.hospital,
            donation_date=self.today - timedelta(days=800),
            donation_type=DonationRecord.DonationType.PLASMA,
            units_donated=1,
            verification_status=DonationRecord.VerificationStatus.VERIFIED,
        )
        award_donation_credits(record=past_rec, actor=self.hospital_user)
        summary = get_donor_wallet_summary(self.donor)
        self.assertEqual(summary["active_balance"], 0)
        self.assertEqual(summary["total_expired"], 80)

        # VNRBD safeguard: Patient with zero wallet/family credits can submit emergency request
        self.client.force_login(self.patient_user)
        req_resp = self.client.post(
            reverse("patient_request_create"),
            {
                "blood_group": BloodRequest.BloodGroup.O_POSITIVE,
                "component": BloodRequest.Component.WHOLE_BLOOD,
                "units_required": 1,
                "required_by": (timezone.now() + timedelta(hours=6)).strftime(
                    "%Y-%m-%dT%H:%M"
                ),
                "priority": BloodRequest.Priority.EMERGENCY,
                "reason": "Urgent trauma care",
                "requesting_hospital": self.hospital.id,
            },
        )
        self.assertEqual(req_resp.status_code, 302)
        self.assertTrue(
            BloodRequest.objects.filter(
                patient=self.patient, priority=BloodRequest.Priority.EMERGENCY
            ).exists()
        )

    def test_consented_family_link_workflow_hospital_isolation_and_revocation(self):
        from accounts.models import AuditLog
        from donors.models import FamilyLink
        from donors.wallet import WalletError, verify_family_link_by_hospital

        # Donor requests link via portal
        self.client.force_login(self.donor_user)
        self.client.post(
            reverse("donor_family_link_request"),
            {
                "patient_identifier": self.patient_user.username,
                "relationship": FamilyLink.RelationshipType.SIBLING,
                "hospital_id": self.hospital.id,
            },
        )
        link = FamilyLink.objects.get(donor=self.donor, patient=self.patient)
        self.assertEqual(link.status, FamilyLink.LinkStatus.PENDING_CONSENT)
        self.assertTrue(link.donor_consented)
        self.assertFalse(link.patient_consented)

        # Hospital cannot verify before patient consents
        with self.assertRaises(WalletError):
            verify_family_link_by_hospital(
                link_id=link.id,
                hospital=self.hospital,
                actor=self.hospital_user,
                decision=FamilyLink.LinkStatus.APPROVED,
            )

        # Patient confirms consent
        self.client.force_login(self.patient_user)
        self.client.post(
            reverse("patient_family_link_respond", args=[link.id]),
            {"decision": "accept"},
        )
        link.refresh_from_db()
        self.assertEqual(link.status, FamilyLink.LinkStatus.PENDING_VERIFICATION)
        self.assertTrue(link.patient_consented)

        # Different hospital cannot verify link assigned to self.hospital
        with self.assertRaises(WalletError):
            verify_family_link_by_hospital(
                link_id=link.id,
                hospital=self.other_hospital,
                actor=self.other_hospital_user,
                decision=FamilyLink.LinkStatus.APPROVED,
            )

        # Assigned hospital approves link
        self.client.force_login(self.hospital_user)
        self.client.post(
            reverse("hospital_family_link_verify", args=[link.id]),
            {"decision": "APPROVED", "notes": "IDs checked"},
        )
        link.refresh_from_db()
        self.assertEqual(link.status, FamilyLink.LinkStatus.APPROVED)
        self.assertTrue(
            AuditLog.objects.filter(action=AuditLog.ActionType.FAMILY_LINK_VERIFIED).exists()
        )

        # Patient revokes link
        self.client.force_login(self.patient_user)
        self.client.post(
            reverse("patient_family_link_revoke", args=[link.id]),
            {"reason": "Privacy preference"},
        )
        link.refresh_from_db()
        self.assertEqual(link.status, FamilyLink.LinkStatus.REVOKED)
        self.assertTrue(
            AuditLog.objects.filter(action=AuditLog.ActionType.FAMILY_LINK_REVOKED).exists()
        )
