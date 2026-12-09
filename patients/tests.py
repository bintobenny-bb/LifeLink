from datetime import date, timedelta

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import User
from hospitals.models import HospitalProfile
from patients.models import PatientProfile
from requests_app.models import BloodRequest


class PatientManagementTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_user(
            username="admin",
            email="admin@example.com",
            password="test-password",
            role=User.Role.ADMIN,
            is_staff=True,
        )
        self.client.force_login(self.admin)

    def create_patient(self, username, *, gender=PatientProfile.Gender.FEMALE):
        user = User.objects.create_user(
            username=username,
            email=f"{username}@example.com",
            password="test-password",
            first_name=username.title(),
            last_name="Patient",
            phone_number="5551234567",
            role=User.Role.INDIVIDUAL,
        )
        return PatientProfile.objects.create(
            user=user,
            date_of_birth=date(1990, 1, 1),
            gender=gender,
            address="10 Example Street",
            city="Northfield",
            district="North",
            state="Example State",
            postal_code="12345",
            emergency_contact_name="Emergency Contact",
            emergency_contact_phone="5557654321",
        )

    def create_hospital(self):
        user = User.objects.create_user(
            username="hospital-account",
            email="hospital@example.com",
            password="test-password",
            role=User.Role.HOSPITAL,
        )
        return HospitalProfile.objects.create(
            user=user,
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

    def create_blood_request(
        self,
        patient,
        *,
        hospital=None,
        blood_group=BloodRequest.BloodGroup.O_POSITIVE,
        status=BloodRequest.RequestStatus.PENDING,
        priority=BloodRequest.Priority.NORMAL,
    ):
        return BloodRequest.objects.create(
            requested_by=self.admin,
            patient=patient,
            requesting_hospital=hospital,
            blood_group=blood_group,
            component=BloodRequest.Component.RED_CELLS,
            units_required=2,
            priority=priority,
            required_by=timezone.now() + timedelta(days=2),
            reason="Test request",
            status=status,
        )

    def test_list_combines_profile_and_request_filters_and_shows_statistics(self):
        matching_patient = self.create_patient("jane")
        other_patient = self.create_patient(
            "alex",
            gender=PatientProfile.Gender.MALE,
        )
        self.create_blood_request(
            matching_patient,
            blood_group=BloodRequest.BloodGroup.O_POSITIVE,
            status=BloodRequest.RequestStatus.PENDING,
            priority=BloodRequest.Priority.EMERGENCY,
        )
        self.create_blood_request(
            other_patient,
            blood_group=BloodRequest.BloodGroup.A_NEGATIVE,
            status=BloodRequest.RequestStatus.FULFILLED,
        )

        response = self.client.get(
            reverse("patient_management"),
            {
                "q": "jane",
                "gender": PatientProfile.Gender.FEMALE,
                "blood_group": BloodRequest.BloodGroup.O_POSITIVE,
                "request_status": BloodRequest.RequestStatus.PENDING,
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(list(response.context["patients"]), [matching_patient])
        self.assertEqual(response.context["total_patients"], 2)
        self.assertEqual(response.context["patients_with_requests"], 2)
        self.assertEqual(response.context["total_patient_requests"], 2)
        self.assertEqual(response.context["open_blood_requests"], 1)
        self.assertEqual(response.context["emergency_blood_requests"], 1)
        self.assertEqual(response.context["patients"][0].request_count, 1)

    def test_request_stat_filter_lists_linked_patients_and_admin_request_links(self):
        linked_patient = self.create_patient("linked-patient")
        unlinked_patient = self.create_patient("unlinked-patient")
        self.create_blood_request(
            linked_patient,
            status=BloodRequest.RequestStatus.PENDING,
        )
        hospital = self.create_hospital()
        BloodRequest.objects.create(
            requested_by=self.admin,
            requesting_hospital=hospital,
            blood_group=BloodRequest.BloodGroup.A_POSITIVE,
            component=BloodRequest.Component.PLASMA,
            units_required=1,
            priority=BloodRequest.Priority.EMERGENCY,
            required_by=timezone.now() + timedelta(days=1),
            reason="Hospital emergency request",
            status=BloodRequest.RequestStatus.APPROVED,
        )

        filtered = self.client.get(
            reverse("patient_management"),
            {"has_requests": "1"},
        )
        self.assertEqual(list(filtered.context["patients"]), [linked_patient])
        self.assertTrue(filtered.context["selected_has_requests"])
        self.assertContains(filtered, 'name="has_requests"')
        self.assertEqual(filtered.context["open_blood_requests"], 2)
        self.assertEqual(filtered.context["emergency_blood_requests"], 1)
        self.assertContains(
            filtered,
            f'href="{reverse("patient_management")}"',
        )
        self.assertContains(
            filtered,
            reverse("request_management") + "?scope=open",
        )
        self.assertContains(
            filtered,
            reverse("request_management") + "?priority=EMERGENCY",
        )

        empty = self.client.get(
            reverse("patient_management"),
            {"has_requests": "1", "q": "not-a-patient"},
        )
        self.assertEqual(list(empty.context["patients"]), [])
        self.assertContains(empty, "No matching patients")

        all_patients = self.client.get(reverse("patient_management"))
        self.assertEqual(
            set(all_patients.context["patients"]),
            {linked_patient, unlinked_patient},
        )

    def test_list_sorts_alphabetically_and_paginates(self):
        patients = [
            self.create_patient(f"patient-{index:02}")
            for index in range(11)
        ]

        first_page = self.client.get(reverse("patient_management"))
        second_page = self.client.get(
            reverse("patient_management"),
            {"page": 2, "per_page": 10},
        )

        self.assertEqual(first_page.context["page_obj"].paginator.count, 11)
        self.assertEqual(first_page.context["page_size"], 10)
        self.assertEqual(len(first_page.context["patients"]), 10)
        self.assertEqual(len(second_page.context["patients"]), 1)
        self.assertEqual(
            list(first_page.context["patients"]),
            sorted(patients, key=lambda patient: patient.user.username.lower())[:10],
        )

        fifteen_per_page = self.client.get(
            reverse("patient_management"),
            {"per_page": 15},
        )
        self.assertEqual(fifteen_per_page.context["page_size"], 15)
        self.assertEqual(len(fifteen_per_page.context["patients"]), 11)

    def test_patient_details_include_profile_and_linked_blood_request_history(self):
        patient = self.create_patient("patient-detail")
        hospital = self.create_hospital()
        blood_request = self.create_blood_request(
            patient,
            hospital=hospital,
            blood_group=BloodRequest.BloodGroup.AB_POSITIVE,
            priority=BloodRequest.Priority.EMERGENCY,
        )

        response = self.client.get(
            reverse("patient_details", args=[patient.id])
        )

        self.assertEqual(response.status_code, 200)
        for expected in (
            "Personal Information",
            "Contact Information",
            "Emergency Contact",
            "Address",
            "Registered On",
            "Blood Request History",
            blood_request.request_number,
            "AB Positive",
            "Red Blood Cells",
            "Emergency",
            "Northfield Hospital",
            self.admin.username,
            "Pending",
        ):
            self.assertContains(response, expected)

    def test_empty_request_history_and_admin_access_restrictions(self):
        patient = self.create_patient("patient-without-requests")
        response = self.client.get(
            reverse("patient_details", args=[patient.id])
        )
        self.assertContains(response, "No linked blood requests")

        non_admin_staff = User.objects.create_user(
            username="staff-user",
            email="staff@example.com",
            password="test-password",
            role=User.Role.INDIVIDUAL,
            is_staff=True,
        )
        self.client.force_login(non_admin_staff)
        response = self.client.get(reverse("patient_management"))
        self.assertRedirects(response, reverse("home"))



class PatientPortalPhaseOneTests(TestCase):
    def setUp(self):
        self.patient_user = User.objects.create_user(
            username="portal-patient",
            email="portal-patient@example.com",
            password="test-password",
            first_name="Asha",
            last_name="Menon",
            phone_number="5551002000",
            role=User.Role.INDIVIDUAL,
        )
        self.patient = PatientProfile.objects.create(
            user=self.patient_user,
            date_of_birth=date(1994, 6, 20),
            gender=PatientProfile.Gender.FEMALE,
            address="14 Lake View",
            city="Kochi",
            district="Ernakulam",
            state="Kerala",
            postal_code="682001",
            emergency_contact_name="Ravi Menon",
            emergency_contact_phone="5551002099",
            latitude="9.931233",
            longitude="76.267304",
        )

        self.other_patient_user = User.objects.create_user(
            username="other-patient",
            email="other-patient@example.com",
            password="test-password",
            role=User.Role.INDIVIDUAL,
        )
        self.other_patient = PatientProfile.objects.create(
            user=self.other_patient_user,
            date_of_birth=date(1991, 2, 10),
            gender=PatientProfile.Gender.MALE,
            address="22 Hill Road",
            city="Thrissur",
            district="Thrissur",
            state="Kerala",
            postal_code="680001",
            emergency_contact_name="Meera",
            emergency_contact_phone="5553004000",
        )

        hosp_user = User.objects.create_user(
            username="portal-hosp-verified",
            email="portal-hosp-v@example.com",
            password="test-password",
            role=User.Role.HOSPITAL,
        )
        self.verified_hospital = HospitalProfile.objects.create(
            user=hosp_user,
            hospital_name="Ernakulam Care Hospital",
            registration_number="HOSP-PORTAL-V1",
            hospital_type=HospitalProfile.HospitalType.PRIVATE,
            contact_person="Dr. Mathew",
            contact_email="care@example.com",
            contact_phone="5559001111",
            address="MG Road",
            city="Kochi",
            district="Ernakulam",
            state="Kerala",
            postal_code="682011",
            latitude="9.981636",
            longitude="76.299884",
            verification_status=HospitalProfile.VerificationStatus.VERIFIED,
        )

        far_user = User.objects.create_user(
            username="portal-hosp-far",
            email="portal-hosp-f@example.com",
            password="test-password",
            role=User.Role.HOSPITAL,
        )
        self.far_hospital = HospitalProfile.objects.create(
            user=far_user,
            hospital_name="Kozhikode Medical Center",
            registration_number="HOSP-PORTAL-V2",
            hospital_type=HospitalProfile.HospitalType.GOVERNMENT,
            contact_person="Dr. Iqbal",
            contact_email="kozhikode@example.com",
            contact_phone="5559002222",
            address="Beach Road",
            city="Kozhikode",
            district="Kozhikode",
            state="Kerala",
            postal_code="673001",
            latitude="11.258753",
            longitude="75.780411",
            verification_status=HospitalProfile.VerificationStatus.VERIFIED,
        )

        pending_user = User.objects.create_user(
            username="portal-hosp-pending",
            email="portal-hosp-p@example.com",
            password="test-password",
            role=User.Role.HOSPITAL,
        )
        self.pending_hospital = HospitalProfile.objects.create(
            user=pending_user,
            hospital_name="Unverified Clinic",
            registration_number="HOSP-PORTAL-P1",
            hospital_type=HospitalProfile.HospitalType.PRIVATE,
            contact_person="Pending Person",
            contact_email="pending@example.com",
            contact_phone="5559003333",
            address="Test Road",
            city="Kochi",
            district="Ernakulam",
            state="Kerala",
            postal_code="682012",
            verification_status=HospitalProfile.VerificationStatus.PENDING,
        )

        self.client.force_login(self.patient_user)

    def test_patient_dashboard_stats_and_role_restrictions(self):
        BloodRequest.objects.create(
            requested_by=self.patient_user,
            patient=self.patient,
            requesting_hospital=self.verified_hospital,
            blood_group=BloodRequest.BloodGroup.O_POSITIVE,
            component=BloodRequest.Component.RED_CELLS,
            units_required=2,
            priority=BloodRequest.Priority.URGENT,
            required_by=timezone.now() + timedelta(days=1),
            reason="Post-op recovery",
            status=BloodRequest.RequestStatus.PENDING,
        )
        BloodRequest.objects.create(
            requested_by=self.patient_user,
            patient=self.patient,
            blood_group=BloodRequest.BloodGroup.O_POSITIVE,
            component=BloodRequest.Component.PLASMA,
            units_required=1,
            priority=BloodRequest.Priority.NORMAL,
            required_by=timezone.now() + timedelta(days=3),
            reason="Routine",
            status=BloodRequest.RequestStatus.APPROVED,
        )
        BloodRequest.objects.create(
            requested_by=self.patient_user,
            patient=self.patient,
            blood_group=BloodRequest.BloodGroup.O_POSITIVE,
            component=BloodRequest.Component.WHOLE_BLOOD,
            units_required=1,
            priority=BloodRequest.Priority.NORMAL,
            required_by=timezone.now() + timedelta(days=4),
            reason="Completed",
            status=BloodRequest.RequestStatus.FULFILLED,
        )

        resp = self.client.get(reverse("patient_dashboard"))
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.context["total_requests"], 3)
        self.assertEqual(resp.context["pending_requests"], 1)
        self.assertEqual(resp.context["approved_requests"], 1)
        self.assertEqual(resp.context["fulfilled_requests"], 1)

        # Hospital user denied access to patient routes
        self.client.force_login(self.verified_hospital.user)
        for route in (
            reverse("patient_dashboard"),
            reverse("patient_request_list"),
            reverse("patient_request_create"),
            reverse("patient_hospital_discovery"),
        ):
            denied = self.client.get(route)
            self.assertRedirects(
                denied, reverse("home"), fetch_redirect_response=False
            )

        # Individual without PatientProfile redirected to register_patient
        no_profile_user = User.objects.create_user(
            username="no-patient-profile",
            email="noprof@example.com",
            password="test-password",
            role=User.Role.INDIVIDUAL,
        )
        self.client.force_login(no_profile_user)
        redir = self.client.get(reverse("patient_request_list"))
        self.assertRedirects(
            redir, reverse("register_patient"), fetch_redirect_response=False
        )

    def test_patient_blood_request_submission_validation_and_notifications(self):
        create_url = reverse("patient_request_create")
        future_dt = timezone.localtime(timezone.now() + timedelta(days=2))
        past_dt = timezone.localtime(timezone.now() - timedelta(hours=2))

        # Past date rejected
        past_resp = self.client.post(
            create_url,
            {
                "blood_group": BloodRequest.BloodGroup.A_POSITIVE,
                "component": BloodRequest.Component.RED_CELLS,
                "units_required": 2,
                "required_by": past_dt.strftime("%Y-%m-%dT%H:%M"),
                "priority": BloodRequest.Priority.URGENT,
                "requesting_hospital": self.verified_hospital.id,
                "reason": "Surgery",
                "additional_info": "",
            },
        )
        self.assertEqual(past_resp.status_code, 200)
        self.assertContains(
            past_resp, "Required date and time must be in the future."
        )

        # Unverified hospital rejected
        unverified_resp = self.client.post(
            create_url,
            {
                "blood_group": BloodRequest.BloodGroup.A_POSITIVE,
                "component": BloodRequest.Component.RED_CELLS,
                "units_required": 2,
                "required_by": future_dt.strftime("%Y-%m-%dT%H:%M"),
                "priority": BloodRequest.Priority.URGENT,
                "requesting_hospital": self.pending_hospital.id,
                "reason": "Surgery",
                "additional_info": "",
            },
        )
        self.assertEqual(unverified_resp.status_code, 200)
        self.assertEqual(BloodRequest.objects.count(), 0)

        # Valid submission succeeds and notifies patient & preferred hospital
        ok_resp = self.client.post(
            create_url,
            {
                "blood_group": BloodRequest.BloodGroup.A_POSITIVE,
                "component": BloodRequest.Component.RED_CELLS,
                "units_required": 2,
                "required_by": future_dt.strftime("%Y-%m-%dT%H:%M"),
                "priority": BloodRequest.Priority.EMERGENCY,
                "requesting_hospital": self.verified_hospital.id,
                "reason": "Emergency trauma surgery",
                "additional_info": "ICU Ward 4",
            },
        )
        created = BloodRequest.objects.get(patient=self.patient)
        self.assertRedirects(
            ok_resp, reverse("patient_request_detail", args=[created.id])
        )
        self.assertEqual(created.status, BloodRequest.RequestStatus.PENDING)
        self.assertEqual(created.additional_info, "ICU Ward 4")

        from notifications.models import Notification

        self.assertTrue(
            Notification.objects.filter(
                recipient=self.patient_user, related_request=created
            ).exists()
        )
        self.assertTrue(
            Notification.objects.filter(
                recipient=self.verified_hospital.user, related_request=created
            ).exists()
        )

    def test_patient_request_tracking_isolation_and_cancellation(self):
        own_req = BloodRequest.objects.create(
            requested_by=self.patient_user,
            patient=self.patient,
            requesting_hospital=self.verified_hospital,
            blood_group=BloodRequest.BloodGroup.B_POSITIVE,
            component=BloodRequest.Component.PLASMA,
            units_required=2,
            priority=BloodRequest.Priority.NORMAL,
            required_by=timezone.now() + timedelta(days=2),
            reason="Treatment",
            status=BloodRequest.RequestStatus.PENDING,
        )
        approved_req = BloodRequest.objects.create(
            requested_by=self.patient_user,
            patient=self.patient,
            blood_group=BloodRequest.BloodGroup.O_NEGATIVE,
            component=BloodRequest.Component.RED_CELLS,
            units_required=1,
            priority=BloodRequest.Priority.URGENT,
            required_by=timezone.now() + timedelta(days=2),
            reason="Approved surgery",
            status=BloodRequest.RequestStatus.APPROVED,
        )
        other_req = BloodRequest.objects.create(
            requested_by=self.other_patient_user,
            patient=self.other_patient,
            blood_group=BloodRequest.BloodGroup.AB_POSITIVE,
            component=BloodRequest.Component.WHOLE_BLOOD,
            units_required=1,
            priority=BloodRequest.Priority.NORMAL,
            required_by=timezone.now() + timedelta(days=2),
            reason="Private request",
            status=BloodRequest.RequestStatus.PENDING,
        )

        # Patient cannot access or cancel another patient's request
        self.assertEqual(
            self.client.get(
                reverse("patient_request_detail", args=[other_req.id])
            ).status_code,
            404,
        )
        self.assertEqual(
            self.client.post(
                reverse("patient_request_cancel", args=[other_req.id])
            ).status_code,
            404,
        )

        # Request list shows only own requests and filters properly
        list_resp = self.client.get(
            reverse("patient_request_list"),
            {"status": BloodRequest.RequestStatus.PENDING},
        )
        self.assertEqual(list(list_resp.context["blood_requests"]), [own_req])

        # Approved request cannot be cancelled
        cant_cancel = self.client.post(
            reverse("patient_request_cancel", args=[approved_req.id])
        )
        self.assertRedirects(
            cant_cancel,
            reverse("patient_request_detail", args=[approved_req.id]),
        )
        approved_req.refresh_from_db()
        self.assertEqual(
            approved_req.status, BloodRequest.RequestStatus.APPROVED
        )

        # Pending request can be cancelled via POST
        cancel_resp = self.client.post(
            reverse("patient_request_cancel", args=[own_req.id])
        )
        self.assertRedirects(
            cancel_resp,
            reverse("patient_request_detail", args=[own_req.id]),
        )
        own_req.refresh_from_db()
        self.assertEqual(own_req.status, BloodRequest.RequestStatus.CANCELLED)

        detail_page = self.client.get(
            reverse("patient_request_detail", args=[own_req.id])
        )
        self.assertContains(detail_page, "Cancelled")
        self.assertTrue(detail_page.context["is_terminal_state"])

    def test_hospital_discovery_filters_available_stock_and_sorts_by_distance(self):
        from inventory.models import BloodInventory

        today = timezone.localdate()
        # Near verified hospital has A+ RED_CELLS available
        BloodInventory.objects.create(
            hospital=self.verified_hospital,
            blood_group=BloodInventory.BloodGroup.A_POSITIVE,
            component=BloodInventory.Component.RED_CELLS,
            batch_number="DISC-NEAR-OK",
            units_available=4,
            collection_date=today - timedelta(days=1),
            expiry_date=today + timedelta(days=10),
            testing_status=BloodInventory.TestingStatus.CLEARED,
            inventory_status=BloodInventory.InventoryStatus.AVAILABLE,
        )
        # Far verified hospital also has A+ RED_CELLS available
        BloodInventory.objects.create(
            hospital=self.far_hospital,
            blood_group=BloodInventory.BloodGroup.A_POSITIVE,
            component=BloodInventory.Component.RED_CELLS,
            batch_number="DISC-FAR-OK",
            units_available=6,
            collection_date=today - timedelta(days=1),
            expiry_date=today + timedelta(days=10),
            testing_status=BloodInventory.TestingStatus.CLEARED,
            inventory_status=BloodInventory.InventoryStatus.AVAILABLE,
        )
        # Unverified hospital stock & expired/quarantined stock must never appear
        BloodInventory.objects.create(
            hospital=self.pending_hospital,
            blood_group=BloodInventory.BloodGroup.A_POSITIVE,
            component=BloodInventory.Component.RED_CELLS,
            batch_number="DISC-UNVER",
            units_available=10,
            collection_date=today - timedelta(days=1),
            expiry_date=today + timedelta(days=10),
            testing_status=BloodInventory.TestingStatus.CLEARED,
            inventory_status=BloodInventory.InventoryStatus.AVAILABLE,
        )
        BloodInventory.objects.create(
            hospital=self.verified_hospital,
            blood_group=BloodInventory.BloodGroup.AB_NEGATIVE,
            component=BloodInventory.Component.PLASMA,
            batch_number="DISC-QUAR",
            units_available=5,
            collection_date=today - timedelta(days=1),
            expiry_date=today + timedelta(days=10),
            testing_status=BloodInventory.TestingStatus.PENDING,
            inventory_status=BloodInventory.InventoryStatus.QUARANTINED,
        )

        resp = self.client.get(
            reverse("patient_hospital_discovery"),
            {
                "blood_group": BloodInventory.BloodGroup.A_POSITIVE,
                "component": BloodInventory.Component.RED_CELLS,
            },
        )
        self.assertEqual(resp.status_code, 200)
        hospitals = resp.context["hospitals"]
        self.assertEqual(
            [h["hospital_name"] for h in hospitals],
            [
                self.verified_hospital.hospital_name,
                self.far_hospital.hospital_name,
            ],
        )
        self.assertIsNotNone(hospitals[0]["distance_km"])
        self.assertLess(
            hospitals[0]["distance_km"], hospitals[1]["distance_km"]
        )
        self.assertNotContains(resp, self.pending_hospital.hospital_name)

        # Quarantined AB- stock is excluded
        ab_resp = self.client.get(
            reverse("patient_hospital_discovery"),
            {"blood_group": BloodInventory.BloodGroup.AB_NEGATIVE},
        )
        self.assertEqual(ab_resp.context["hospitals"], [])
