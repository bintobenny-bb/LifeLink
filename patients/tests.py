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
