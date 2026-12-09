from datetime import date, timedelta

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import User
from donors.models import DonorAlert, DonorProfile
from hospitals.models import HospitalProfile
from inventory.models import BloodInventory
from notifications.models import Notification
from patients.models import PatientProfile
from requests_app.models import (
    BloodRequest,
    EmergencyActivityLog,
    EmergencyBroadcast,
    EmergencyHospitalTarget,
    OPEN_REQUEST_STATUSES,
)


class BloodRequestAdminFilterTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser(
            username="request-admin",
            email="request-admin@example.com",
            password="test-password",
        )
        self.client.force_login(self.admin)
        patient_user = User.objects.create_user(
            username="request-patient",
            email="request-patient@example.com",
            password="test-password",
            role=User.Role.INDIVIDUAL,
        )
        self.patient = PatientProfile.objects.create(
            user=patient_user,
            date_of_birth=date(1990, 1, 1),
            gender=PatientProfile.Gender.OTHER,
            address="1 Example Road",
            city="Northfield",
            district="North",
            state="Example State",
            postal_code="12345",
            emergency_contact_name="Emergency Contact",
            emergency_contact_phone="5550001000",
        )

    def create_request(self, suffix, *, status, priority=BloodRequest.Priority.NORMAL):
        return BloodRequest.objects.create(
            requested_by=self.admin,
            patient=self.patient,
            blood_group=BloodRequest.BloodGroup.O_POSITIVE,
            component=BloodRequest.Component.RED_CELLS,
            units_required=1,
            priority=priority,
            required_by=timezone.now() + timedelta(days=1),
            reason=f"Test request {suffix}",
            status=status,
        )

    def test_open_filter_shows_only_open_requests_and_card_links_to_it(self):
        open_requests = [
            self.create_request(f"open-{index}", status=status)
            for index, status in enumerate(OPEN_REQUEST_STATUSES)
        ]
        self.create_request(
            "fulfilled",
            status=BloodRequest.RequestStatus.FULFILLED,
        )
        self.create_request(
            "rejected",
            status=BloodRequest.RequestStatus.REJECTED,
        )

        response = self.client.get(
            reverse("admin:requests_app_bloodrequest_changelist"),
            {"request_scope": "open"},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            set(response.context["cl"].queryset),
            set(open_requests),
        )

        patient_page = self.client.get(reverse("patient_management"))
        self.assertContains(
            patient_page,
            reverse("request_management") + "?scope=open",
        )

    def test_emergency_filter_is_directly_accessible_and_returns_only_emergencies(self):
        emergency = self.create_request(
            "emergency",
            status=BloodRequest.RequestStatus.PENDING,
            priority=BloodRequest.Priority.EMERGENCY,
        )
        self.create_request(
            "normal",
            status=BloodRequest.RequestStatus.PENDING,
        )

        response = self.client.get(
            reverse("admin:requests_app_bloodrequest_changelist"),
            {"priority__exact": BloodRequest.Priority.EMERGENCY},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(list(response.context["cl"].queryset), [emergency])
        patient_page = self.client.get(reverse("patient_management"))
        self.assertContains(
            patient_page,
            reverse("request_management") + "?priority=EMERGENCY",
        )



class BloodRequestAdminCrudTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser(
            username="req-crud-admin",
            email="req-crud-admin@example.com",
            password="test-password",
        )
        self.client.force_login(self.admin)

        self.patient_user = User.objects.create_user(
            username="req-crud-patient",
            email="req-crud-patient@example.com",
            password="test-password",
            first_name="Jane",
            last_name="Doe",
            role=User.Role.INDIVIDUAL,
        )
        self.patient = PatientProfile.objects.create(
            user=self.patient_user,
            date_of_birth=date(1992, 5, 10),
            gender=PatientProfile.Gender.FEMALE,
            address="12 Main Street",
            city="Northfield",
            district="North",
            state="Example State",
            postal_code="12345",
            emergency_contact_name="John Doe",
            emergency_contact_phone="5550002000",
        )

        from hospitals.models import HospitalProfile

        hospital_user = User.objects.create_user(
            username="req-crud-hospital",
            email="req-crud-hospital@example.com",
            password="test-password",
            role=User.Role.HOSPITAL,
        )
        self.hospital = HospitalProfile.objects.create(
            user=hospital_user,
            hospital_name="Mercy General Hospital",
            registration_number="HOSP-REQ-001",
            hospital_type=HospitalProfile.HospitalType.GOVERNMENT,
            contact_person="Dr. Smith",
            contact_email="mercy@example.com",
            contact_phone="5550003000",
            address="99 Care Ave",
            city="Northfield",
            district="North",
            state="Example State",
            postal_code="12345",
            verification_status=HospitalProfile.VerificationStatus.VERIFIED,
        )

    def create_request(self, **overrides):
        defaults = {
            "requested_by": self.admin,
            "patient": self.patient,
            "requesting_hospital": self.hospital,
            "blood_group": BloodRequest.BloodGroup.O_POSITIVE,
            "component": BloodRequest.Component.RED_CELLS,
            "units_required": 2,
            "priority": BloodRequest.Priority.NORMAL,
            "required_by": timezone.now() + timedelta(days=2),
            "reason": "Scheduled surgery",
            "status": BloodRequest.RequestStatus.PENDING,
        }
        defaults.update(overrides)
        return BloodRequest.objects.create(**defaults)

    def test_changelist_displays_columns_search_and_filters(self):
        target = self.create_request(
            blood_group=BloodRequest.BloodGroup.AB_NEGATIVE,
            component=BloodRequest.Component.PLASMA,
            priority=BloodRequest.Priority.URGENT,
            status=BloodRequest.RequestStatus.UNDER_REVIEW,
            reason="Critical plasma transfusion",
        )
        self.create_request(
            blood_group=BloodRequest.BloodGroup.A_POSITIVE,
            component=BloodRequest.Component.WHOLE_BLOOD,
            priority=BloodRequest.Priority.NORMAL,
            status=BloodRequest.RequestStatus.PENDING,
        )

        changelist_url = reverse("admin:requests_app_bloodrequest_changelist")
        page = self.client.get(changelist_url)
        self.assertEqual(page.status_code, 200)
        self.assertContains(
            page, reverse("admin:requests_app_bloodrequest_add")
        )
        self.assertContains(page, target.request_number)

        filtered = self.client.get(
            changelist_url,
            {
                "q": "Mercy General",
                "blood_group__exact": BloodRequest.BloodGroup.AB_NEGATIVE,
                "component__exact": BloodRequest.Component.PLASMA,
                "priority__exact": BloodRequest.Priority.URGENT,
                "status__exact": BloodRequest.RequestStatus.UNDER_REVIEW,
            },
        )
        self.assertEqual(filtered.status_code, 200)
        self.assertEqual(list(filtered.context["cl"].queryset), [target])

    def test_non_admin_cannot_access_blood_request_admin(self):
        self.client.force_login(self.patient_user)
        response = self.client.get(
            reverse("admin:requests_app_bloodrequest_changelist")
        )
        self.assertEqual(response.status_code, 302)

    def test_admin_add_edit_delete_and_validation(self):
        add_url = reverse("admin:requests_app_bloodrequest_add")
        add_page = self.client.get(add_url)
        self.assertEqual(add_page.status_code, 200)
        self.assertContains(add_page, "Request Information")
        self.assertContains(add_page, "Patient &amp; Hospital")
        self.assertContains(add_page, "Blood Requirement")

        required_dt = timezone.localtime(timezone.now() + timedelta(days=3))
        base_payload = {
            "requested_by": self.admin.id,
            "priority": BloodRequest.Priority.EMERGENCY,
            "required_by_0": required_dt.strftime("%Y-%m-%d"),
            "required_by_1": required_dt.strftime("%H:%M:%S"),
            "status": BloodRequest.RequestStatus.PENDING,
            "patient": self.patient.id,
            "requesting_hospital": self.hospital.id,
            "blood_group": BloodRequest.BloodGroup.O_NEGATIVE,
            "component": BloodRequest.Component.PLATELETS,
            "units_required": 3,
            "reason": "Trauma unit emergency",
            "admin_notes": "",
        }

        # Missing both patient and requesting_hospital fails clean()
        invalid_target = self.client.post(
            add_url,
            {**base_payload, "patient": "", "requesting_hospital": ""},
        )
        self.assertEqual(invalid_target.status_code, 200)
        self.assertContains(
            invalid_target,
            "A patient or requesting hospital must be specified.",
        )

        # Invalid units_required < 1 fails validation
        invalid_units = self.client.post(
            add_url,
            {**base_payload, "units_required": 0},
        )
        self.assertEqual(invalid_units.status_code, 200)
        self.assertEqual(BloodRequest.objects.count(), 0)

        # Valid POST creates BloodRequest
        create_resp = self.client.post(add_url, base_payload)
        self.assertEqual(create_resp.status_code, 302)
        created = BloodRequest.objects.get()
        self.assertTrue(created.request_number.startswith("LL-"))
        self.assertEqual(created.units_required, 3)

        # Edit existing BloodRequest
        change_url = reverse(
            "admin:requests_app_bloodrequest_change", args=[created.id]
        )
        edit_resp = self.client.post(
            change_url,
            {
                **base_payload,
                "status": BloodRequest.RequestStatus.APPROVED,
                "units_required": 4,
                "admin_notes": "Approved by admin",
            },
        )
        self.assertEqual(edit_resp.status_code, 302)
        created.refresh_from_db()
        self.assertEqual(created.status, BloodRequest.RequestStatus.APPROVED)
        self.assertEqual(created.units_required, 4)
        self.assertEqual(created.admin_notes, "Approved by admin")

        # Delete confirmation page & deletion POST
        delete_url = reverse(
            "admin:requests_app_bloodrequest_delete", args=[created.id]
        )
        confirm_page = self.client.get(delete_url)
        self.assertEqual(confirm_page.status_code, 200)
        self.assertContains(confirm_page, created.request_number)

        delete_resp = self.client.post(delete_url, {"post": "yes"})
        self.assertEqual(delete_resp.status_code, 302)
        self.assertFalse(BloodRequest.objects.filter(pk=created.id).exists())

    def test_bulk_status_actions(self):
        req = self.create_request(status=BloodRequest.RequestStatus.PENDING)
        changelist_url = reverse("admin:requests_app_bloodrequest_changelist")

        for action, expected_status in (
            ("mark_under_review", BloodRequest.RequestStatus.UNDER_REVIEW),
            ("approve_requests", BloodRequest.RequestStatus.APPROVED),
            ("mark_fulfilled", BloodRequest.RequestStatus.FULFILLED),
            ("reject_requests", BloodRequest.RequestStatus.REJECTED),
        ):
            with self.subTest(action=action):
                resp = self.client.post(
                    changelist_url,
                    {
                        "action": action,
                        "_selected_action": [str(req.id)],
                    },
                )
                self.assertEqual(resp.status_code, 302)
                req.refresh_from_db()
                self.assertEqual(req.status, expected_status)



class CustomBloodRequestDashboardTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_user(
            username="req-dash-admin",
            email="req-dash-admin@example.com",
            password="test-password",
            role=User.Role.ADMIN,
            is_staff=True,
        )
        self.client.force_login(self.admin)

        self.patient_user = User.objects.create_user(
            username="req-dash-patient",
            email="req-dash-patient@example.com",
            password="test-password",
            first_name="Maya",
            last_name="Nair",
            role=User.Role.INDIVIDUAL,
        )
        self.patient = PatientProfile.objects.create(
            user=self.patient_user,
            date_of_birth=date(1993, 4, 15),
            gender=PatientProfile.Gender.FEMALE,
            address="10 Care Road",
            city="Kochi",
            district="Ernakulam",
            state="Kerala",
            postal_code="682001",
            emergency_contact_name="Arun Nair",
            emergency_contact_phone="5550004000",
        )

        from hospitals.models import HospitalProfile

        hosp_user = User.objects.create_user(
            username="req-dash-hospital",
            email="req-dash-hospital@example.com",
            password="test-password",
            role=User.Role.HOSPITAL,
        )
        self.hospital = HospitalProfile.objects.create(
            user=hosp_user,
            hospital_name="Sunrise Medical Center",
            registration_number="HOSP-DASH-REQ-1",
            hospital_type=HospitalProfile.HospitalType.PRIVATE,
            contact_person="Dr. Rao",
            contact_email="sunrise@example.com",
            contact_phone="5550005000",
            address="22 Hospital Lane",
            city="Kochi",
            district="Ernakulam",
            state="Kerala",
            postal_code="682002",
            verification_status=HospitalProfile.VerificationStatus.VERIFIED,
        )

    def test_custom_request_list_search_filters_and_pagination(self):
        target = BloodRequest.objects.create(
            requested_by=self.patient_user,
            patient=self.patient,
            requesting_hospital=self.hospital,
            blood_group=BloodRequest.BloodGroup.B_NEGATIVE,
            component=BloodRequest.Component.PLATELETS,
            units_required=4,
            priority=BloodRequest.Priority.EMERGENCY,
            required_by=timezone.now() + timedelta(days=1),
            reason="Urgent surgery need",
            status=BloodRequest.RequestStatus.PENDING,
        )
        BloodRequest.objects.create(
            requested_by=self.admin,
            patient=self.patient,
            blood_group=BloodRequest.BloodGroup.O_POSITIVE,
            component=BloodRequest.Component.WHOLE_BLOOD,
            units_required=1,
            priority=BloodRequest.Priority.NORMAL,
            required_by=timezone.now() + timedelta(days=5),
            reason="Routine transfusion",
            status=BloodRequest.RequestStatus.FULFILLED,
        )

        response = self.client.get(
            reverse("request_management"),
            {
                "q": "Sunrise",
                "blood_group": BloodRequest.BloodGroup.B_NEGATIVE,
                "component": BloodRequest.Component.PLATELETS,
                "priority": BloodRequest.Priority.EMERGENCY,
                "status": BloodRequest.RequestStatus.PENDING,
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(list(response.context["blood_requests"]), [target])
        self.assertEqual(response.context["total_requests"], 2)
        self.assertEqual(response.context["pending_requests"], 1)
        self.assertEqual(response.context["emergency_requests"], 1)
        self.assertEqual(response.context["fulfilled_requests"], 1)

    def test_custom_request_add_edit_status_notification_export_and_delete(self):
        required_dt = timezone.localtime(timezone.now() + timedelta(days=2))
        add_url = reverse("request_add")

        invalid_resp = self.client.post(
            add_url,
            {
                "requested_by": self.patient_user.id,
                "patient": "",
                "requesting_hospital": "",
                "blood_group": BloodRequest.BloodGroup.A_POSITIVE,
                "component": BloodRequest.Component.RED_CELLS,
                "units_required": 2,
                "priority": BloodRequest.Priority.URGENT,
                "required_by": required_dt.strftime("%Y-%m-%dT%H:%M"),
                "reason": "Missing target",
                "status": BloodRequest.RequestStatus.PENDING,
            },
        )
        self.assertEqual(invalid_resp.status_code, 200)
        self.assertContains(
            invalid_resp, "A patient or requesting hospital must be specified."
        )

        create_resp = self.client.post(
            add_url,
            {
                "requested_by": self.patient_user.id,
                "patient": self.patient.id,
                "requesting_hospital": self.hospital.id,
                "blood_group": BloodRequest.BloodGroup.A_POSITIVE,
                "component": BloodRequest.Component.RED_CELLS,
                "units_required": 3,
                "priority": BloodRequest.Priority.URGENT,
                "required_by": required_dt.strftime("%Y-%m-%dT%H:%M"),
                "reason": "Cardiology procedure",
                "status": BloodRequest.RequestStatus.PENDING,
                "admin_notes": "",
            },
        )
        created = BloodRequest.objects.get(reason="Cardiology procedure")
        self.assertRedirects(
            create_resp, reverse("request_detail", args=[created.id])
        )

        edit_resp = self.client.post(
            reverse("request_edit", args=[created.id]),
            {
                "requested_by": self.patient_user.id,
                "patient": self.patient.id,
                "requesting_hospital": self.hospital.id,
                "blood_group": BloodRequest.BloodGroup.A_POSITIVE,
                "component": BloodRequest.Component.RED_CELLS,
                "units_required": 5,
                "priority": BloodRequest.Priority.EMERGENCY,
                "required_by": required_dt.strftime("%Y-%m-%dT%H:%M"),
                "reason": "Updated cardiology procedure",
                "status": BloodRequest.RequestStatus.UNDER_REVIEW,
                "admin_notes": "Checking inventory",
            },
        )
        self.assertRedirects(
            edit_resp, reverse("request_detail", args=[created.id])
        )
        created.refresh_from_db()
        self.assertEqual(created.units_required, 5)
        self.assertEqual(created.priority, BloodRequest.Priority.EMERGENCY)

        from notifications.models import Notification

        status_resp = self.client.post(
            reverse("update_request_status", args=[created.id]),
            {
                "status": BloodRequest.RequestStatus.APPROVED,
                "admin_notes": "Approved from custom dashboard",
            },
        )
        self.assertRedirects(
            status_resp, reverse("request_detail", args=[created.id])
        )
        created.refresh_from_db()
        self.assertEqual(created.status, BloodRequest.RequestStatus.APPROVED)
        self.assertTrue(
            Notification.objects.filter(
                recipient=self.patient_user,
                related_request=created,
            ).exists()
        )

        export_resp = self.client.get(reverse("request_export"))
        self.assertEqual(export_resp.status_code, 200)
        self.assertIn(created.request_number, export_resp.content.decode("utf-8"))

        self.assertEqual(
            self.client.get(
                reverse("request_delete", args=[created.id])
            ).status_code,
            405,
        )
        del_resp = self.client.post(
            reverse("request_delete", args=[created.id])
        )
        self.assertRedirects(del_resp, reverse("request_management"))
        self.assertFalse(BloodRequest.objects.filter(pk=created.id).exists())


    def test_sidebar_blood_requests_link_points_to_custom_requests_page(self):
        for route_name in (
            "admin_dashboard",
            "donor_management",
            "patient_management",
            "hospital_management",
            "inventory_management",
            "request_management",
            "notification_management",
            "reports_analytics",
            "user_management",
            "admin_settings",
        ):
            with self.subTest(route_name=route_name):
                page = self.client.get(reverse(route_name))
                self.assertEqual(page.status_code, 200)
                self.assertContains(
                    page,
                    f'href="{reverse("request_management")}"',
                )
                self.assertNotContains(
                    page,
                    reverse("admin:requests_app_bloodrequest_changelist"),
                )


class EmergencyBroadcastPhaseSevenTests(TestCase):
    def setUp(self):
        self.today = timezone.localdate()
        self.admin = User.objects.create_superuser(
            username="p7-admin",
            email="p7-admin@example.com",
            password="test-password",
        )
        self.patient_user = User.objects.create_user(
            username="p7-patient",
            email="p7-patient@example.com",
            password="test-password",
            role=User.Role.INDIVIDUAL,
        )
        self.patient = PatientProfile.objects.create(
            user=self.patient_user,
            date_of_birth=date(1991, 4, 10),
            gender=PatientProfile.Gender.FEMALE,
            address="Patient Hidden Address 12",
            city="Kochi",
            district="Ernakulam",
            state="Kerala",
            postal_code="682001",
            emergency_contact_name="Emergency Contact",
            emergency_contact_phone="9847400000",
            latitude="9.931233",
            longitude="76.267304",
        )

        # Tier-1 near verified hospital (~1 km away)
        self.hosp_near_user = User.objects.create_user(
            username="p7-hosp-near",
            email="p7-near@hospital.example",
            password="test-password",
            role=User.Role.HOSPITAL,
        )
        self.hosp_near = HospitalProfile.objects.create(
            user=self.hosp_near_user,
            hospital_name="Ernakulam General Blood Bank",
            registration_number="HOSP-P7-NEAR",
            hospital_type=HospitalProfile.HospitalType.GOVERNMENT,
            contact_person="Dr. Near",
            contact_email="near@hospital.example",
            contact_phone="9847400001",
            address="Hospital Road",
            city="Kochi",
            district="Ernakulam",
            state="Kerala",
            postal_code="682002",
            latitude="9.939093",
            longitude="76.270523",
            verification_status=HospitalProfile.VerificationStatus.VERIFIED,
        )
        self.near_batch = BloodInventory.objects.create(
            hospital=self.hosp_near,
            blood_group=BloodInventory.BloodGroup.O_NEGATIVE,
            component=BloodInventory.Component.RED_CELLS,
            batch_number="P7-NEAR-STOCK",
            units_available=5,
            collection_date=self.today - timedelta(days=2),
            expiry_date=self.today + timedelta(days=20),
            testing_status=BloodInventory.TestingStatus.CLEARED,
            inventory_status=BloodInventory.InventoryStatus.AVAILABLE,
        )

        # Tier-2 regional verified hospital (~55 km away in Thrissur)
        self.hosp_regional_user = User.objects.create_user(
            username="p7-hosp-reg",
            email="p7-reg@hospital.example",
            password="test-password",
            role=User.Role.HOSPITAL,
        )
        self.hosp_regional = HospitalProfile.objects.create(
            user=self.hosp_regional_user,
            hospital_name="Thrissur Medical Center",
            registration_number="HOSP-P7-REG",
            hospital_type=HospitalProfile.HospitalType.PRIVATE,
            contact_person="Dr. Reg",
            contact_email="reg@hospital.example",
            contact_phone="9847400002",
            address="Regional Avenue",
            city="Thrissur",
            district="Thrissur",
            state="Kerala",
            postal_code="680001",
            latitude="10.527642",
            longitude="76.214435",
            verification_status=HospitalProfile.VerificationStatus.VERIFIED,
        )

        # Consented eligible nearby O- donor + Unconsented donor
        self.donor_user = User.objects.create_user(
            username="p7-donor",
            email="p7-donor@example.com",
            password="test-password",
            phone_number="9847400010",
            role=User.Role.INDIVIDUAL,
        )
        self.donor = DonorProfile.objects.create(
            user=self.donor_user,
            date_of_birth=date(1994, 5, 12),
            gender=DonorProfile.Gender.MALE,
            blood_group=DonorProfile.BloodGroup.O_NEGATIVE,
            address="Donor Street 1",
            city="Kochi",
            district="Ernakulam",
            state="Kerala",
            postal_code="682003",
            is_available=True,
            contact_consent=True,
            location_sharing_consent=True,
            latitude="9.935000",
            longitude="76.269000",
        )
        self.unconsented_user = User.objects.create_user(
            username="p7-noconsent",
            email="p7-noconsent@example.com",
            password="test-password",
            role=User.Role.INDIVIDUAL,
        )
        self.unconsented_donor = DonorProfile.objects.create(
            user=self.unconsented_user,
            date_of_birth=date(1994, 5, 12),
            gender=DonorProfile.Gender.MALE,
            blood_group=DonorProfile.BloodGroup.O_NEGATIVE,
            address="Donor Street 2",
            city="Kochi",
            district="Ernakulam",
            state="Kerala",
            postal_code="682003",
            is_available=True,
            contact_consent=False,
            location_sharing_consent=False,
        )

    def test_patient_emergency_request_triggers_broadcast_prominence_and_workflow(self):
        self.client.force_login(self.patient_user)
        submit_resp = self.client.post(
            reverse("patient_request_create"),
            {
                "blood_group": BloodRequest.BloodGroup.O_NEGATIVE,
                "component": BloodRequest.Component.RED_CELLS,
                "units_required": 2,
                "priority": BloodRequest.Priority.EMERGENCY,
                "required_by": timezone.localtime(
                    timezone.now() + timedelta(days=1)
                ).strftime("%Y-%m-%dT%H:%M"),
                "reason": "Critical trauma hemorrhage",
                "requesting_hospital": "",
                "additional_info": "Trauma bay 1",
            },
        )
        self.assertEqual(
            submit_resp.status_code,
            302,
            getattr(submit_resp.context.get("form") if submit_resp.context else None, "errors", "No form errors"),
        )
        req = BloodRequest.objects.get(reason="Critical trauma hemorrhage")
        self.assertRedirects(
            submit_resp,
            reverse("patient_request_detail", args=[req.id]),
            fetch_redirect_response=False,
        )

        # Tier-1 broadcast created with near hospital + consented donor only
        broadcast = EmergencyBroadcast.objects.get(blood_request=req)
        self.assertEqual(
            broadcast.escalation_level,
            EmergencyBroadcast.EscalationLevel.LEVEL_1_LOCAL,
        )
        self.assertTrue(
            EmergencyHospitalTarget.objects.filter(
                broadcast=broadcast, hospital=self.hosp_near
            ).exists()
        )
        self.assertFalse(
            EmergencyHospitalTarget.objects.filter(
                broadcast=broadcast, hospital=self.hosp_regional
            ).exists()
        )
        self.assertTrue(
            DonorAlert.objects.filter(
                blood_request=req, donor=self.donor
            ).exists()
        )
        self.assertFalse(
            DonorAlert.objects.filter(
                blood_request=req, donor=self.unconsented_donor
            ).exists()
        )

        # Prominent display on Admin and Hospital dashboards
        self.client.force_login(self.admin)
        admin_dash = self.client.get(reverse("admin_dashboard"))
        self.assertContains(admin_dash, req.request_number)
        self.assertContains(admin_dash, "Active Emergency Broadcasts")

        # Escalate to Tier 2 -> regional hospital notified cleanly WITHOUT duplicating near hospital
        esc_resp = self.client.post(
            reverse("emergency_escalate", args=[broadcast.id]),
            {"notes": "Widening search to regional medical centers."},
        )
        self.assertRedirects(
            esc_resp,
            reverse("emergency_detail", args=[broadcast.id]),
            fetch_redirect_response=False,
        )
        broadcast.refresh_from_db()
        self.assertEqual(
            broadcast.escalation_level,
            EmergencyBroadcast.EscalationLevel.LEVEL_2_DISTRICT,
        )
        self.assertEqual(
            EmergencyHospitalTarget.objects.filter(
                broadcast=broadcast, hospital=self.hosp_near
            ).count(),
            1,
        )
        self.assertTrue(
            EmergencyHospitalTarget.objects.filter(
                broadcast=broadcast, hospital=self.hosp_regional
            ).exists()
        )
        # Cooldown prevented duplicate donor alert wave on Tier 1 donor
        self.assertEqual(
            DonorAlert.objects.filter(
                blood_request=req, donor=self.donor
            ).count(),
            1,
        )

        # Donor responds to alert -> recorded in EmergencyActivityLog
        alert = DonorAlert.objects.get(blood_request=req, donor=self.donor)
        self.client.force_login(self.donor_user)
        self.client.post(
            reverse("donor_alert_respond", args=[alert.id]),
            {
                "response_status": DonorAlert.ResponseStatus.ACCEPTED,
                "response_note": "En route now.",
            },
        )
        self.assertTrue(
            EmergencyActivityLog.objects.filter(
                broadcast=broadcast,
                event_type=EmergencyActivityLog.EventType.DONOR_RESPONDED,
            ).exists()
        )

        # Near hospital dashboard highlights pending target; accepts & claims request without stock deduction
        self.client.force_login(self.hosp_near_user)
        hosp_dash = self.client.get(reverse("hospital_dashboard"))
        self.assertContains(
            hosp_dash, "Urgent Emergency Broadcasts Awaiting Hospital Response"
        )
        target_near = EmergencyHospitalTarget.objects.get(
            broadcast=broadcast, hospital=self.hosp_near
        )

        # Regional hospital cannot respond to near hospital's target (404 isolation)
        self.client.force_login(self.hosp_regional_user)
        self.assertEqual(
            self.client.post(
                reverse("hospital_emergency_respond", args=[target_near.id]),
                {"response_status": EmergencyHospitalTarget.ResponseStatus.ACCEPTED},
            ).status_code,
            404,
        )

        self.client.force_login(self.hosp_near_user)
        acc_resp = self.client.post(
            reverse("hospital_emergency_respond", args=[target_near.id]),
            {
                "response_status": EmergencyHospitalTarget.ResponseStatus.ACCEPTED,
                "response_note": "Crossmatch lab standing by.",
            },
        )
        self.assertRedirects(
            acc_resp,
            reverse("hospital_request_detail", args=[req.id]),
            fetch_redirect_response=False,
        )
        req.refresh_from_db()
        broadcast.refresh_from_db()
        self.near_batch.refresh_from_db()
        self.assertEqual(req.requesting_hospital, self.hosp_near)
        self.assertEqual(
            broadcast.status, EmergencyBroadcast.BroadcastStatus.CLAIMED
        )
        self.assertEqual(self.near_batch.units_available, 5)
        self.assertTrue(
            EmergencyActivityLog.objects.filter(
                broadcast=broadcast,
                event_type=EmergencyActivityLog.EventType.HOSPITAL_RESPONDED,
            ).exists()
        )

    def test_admin_manual_broadcast_launch_and_security_guards(self):
        normal_req = BloodRequest.objects.create(
            requested_by=self.patient_user,
            patient=self.patient,
            blood_group=BloodRequest.BloodGroup.O_NEGATIVE,
            component=BloodInventory.Component.RED_CELLS,
            units_required=1,
            priority=BloodRequest.Priority.NORMAL,
            required_by=timezone.now() + timedelta(days=1),
            reason="Initial non-emergency request",
        )

        # Non-admin blocked from admin Emergency Center
        self.client.force_login(self.patient_user)
        self.assertRedirects(
            self.client.get(reverse("emergency_management")),
            reverse("home"),
            fetch_redirect_response=False,
        )

        # Admin launches manual broadcast -> upgrades request priority to EMERGENCY
        self.client.force_login(self.admin)
        launch_resp = self.client.post(
            reverse("emergency_launch", args=[normal_req.id]),
            {"notes": "Doctor escalated to emergency status."},
        )
        broadcast = EmergencyBroadcast.objects.get(blood_request=normal_req)
        self.assertRedirects(
            launch_resp,
            reverse("emergency_detail", args=[broadcast.id]),
            fetch_redirect_response=False,
        )
        normal_req.refresh_from_db()
        self.assertEqual(normal_req.priority, BloodRequest.Priority.EMERGENCY)

        # Duplicate manual launch prevented
        dup_resp = self.client.post(
            reverse("emergency_launch", args=[normal_req.id]),
            follow=True,
        )
        self.assertContains(dup_resp, "already exists")
