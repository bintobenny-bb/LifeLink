import csv
from datetime import date, timedelta
from io import StringIO

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import User
from donors.forms import DonorProfileForm
from donors.models import DonorProfile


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
