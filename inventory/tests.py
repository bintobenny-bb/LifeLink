
from datetime import timedelta

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import User
from hospitals.models import HospitalProfile
from inventory.models import BloodInventory
from ai_assistant.services.inventory_service import get_available_inventory


class AvailableInventoryTests(TestCase):
    def create_hospital(self, username, verification_status):
        user = User.objects.create_user(
            username=username,
            email=f"{username}@example.com",
            password="test-password",
            role=User.Role.HOSPITAL,
        )
        return HospitalProfile.objects.create(
            user=user,
            hospital_name=f"{username.title()} Hospital",
            registration_number=f"HOSP-{username.upper()}",
            hospital_type=HospitalProfile.HospitalType.GOVERNMENT,
            contact_person="Hospital Contact",
            contact_email=f"contact-{username}@example.com",
            contact_phone="5550001000",
            address="1 Hospital Road",
            city="Northfield",
            district="North",
            state="Example State",
            postal_code="12345",
            verification_status=verification_status,
        )

    def add_available_inventory(self, hospital, batch_number):
        return BloodInventory.objects.create(
            hospital=hospital,
            blood_group=BloodInventory.BloodGroup.O_POSITIVE,
            component=BloodInventory.Component.RED_CELLS,
            batch_number=batch_number,
            units_available=3,
            collection_date=timezone.localdate(),
            expiry_date=timezone.localdate() + timedelta(days=10),
            testing_status=BloodInventory.TestingStatus.CLEARED,
            inventory_status=BloodInventory.InventoryStatus.AVAILABLE,
        )

    def test_available_inventory_excludes_unverified_hospitals(self):
        verified_hospital = self.create_hospital(
            "verified",
            HospitalProfile.VerificationStatus.VERIFIED,
        )
        pending_hospital = self.create_hospital(
            "pending",
            HospitalProfile.VerificationStatus.PENDING,
        )
        self.add_available_inventory(verified_hospital, "BATCH-VERIFIED")
        self.add_available_inventory(pending_hospital, "BATCH-PENDING")

        inventory = get_available_inventory()

        self.assertEqual(len(inventory), 1)
        self.assertEqual(
            inventory[0]["hospital__hospital_name"],
            verified_hospital.hospital_name,
        )


class AvailableInventoryRuleTests(TestCase):
    """``BloodInventory.objects.available()`` is the single source of truth
    shared by the AI assistant and the admin dashboard counters."""

    def setUp(self):
        user = User.objects.create_user(
            username="stock-hospital",
            email="stock@example.com",
            password="test-password",
            role=User.Role.HOSPITAL,
        )
        self.hospital = HospitalProfile.objects.create(
            user=user,
            hospital_name="Stock Hospital",
            registration_number="HOSP-STOCK",
            hospital_type=HospitalProfile.HospitalType.PRIVATE,
            contact_person="Contact",
            contact_email="contact@stock.example",
            contact_phone="5550001001",
            address="1 Road",
            city="Northfield",
            district="North",
            state="Example State",
            postal_code="12345",
            verification_status=HospitalProfile.VerificationStatus.VERIFIED,
        )

    def create_inventory(self, batch_number, **overrides):
        values = {
            "hospital": self.hospital,
            "blood_group": BloodInventory.BloodGroup.A_POSITIVE,
            "component": BloodInventory.Component.PLASMA,
            "batch_number": batch_number,
            "units_available": 2,
            "collection_date": timezone.localdate() - timedelta(days=1),
            "expiry_date": timezone.localdate() + timedelta(days=5),
            "testing_status": BloodInventory.TestingStatus.CLEARED,
            "inventory_status": BloodInventory.InventoryStatus.AVAILABLE,
        }
        values.update(overrides)
        return BloodInventory.objects.create(**values)

    def test_expired_quarantined_reactive_and_empty_stock_is_excluded(self):
        self.create_inventory("OK-BATCH")
        self.create_inventory(
            "EXPIRED",
            expiry_date=timezone.localdate() - timedelta(days=1),
        )
        self.create_inventory(
            "QUARANTINED",
            inventory_status=BloodInventory.InventoryStatus.QUARANTINED,
        )
        self.create_inventory(
            "REACTIVE",
            testing_status=BloodInventory.TestingStatus.REACTIVE,
        )
        self.create_inventory("EMPTY", units_available=0)

        batches = list(
            BloodInventory.objects.available().values_list(
                "batch_number", flat=True)
        )

        self.assertEqual(batches, ["OK-BATCH"])

    def test_available_inventory_admin_filter_matches_dashboard_card(self):
        admin = User.objects.create_superuser(
            username="inventory-admin",
            email="inventory-admin@example.com",
            password="test-password",
        )
        self.client.force_login(admin)
        available = self.create_inventory("ADMIN-AVAILABLE")
        self.create_inventory(
            "ADMIN-EXPIRED",
            expiry_date=timezone.localdate() - timedelta(days=1),
        )

        response = self.client.get(
            reverse("admin:inventory_bloodinventory_changelist"),
            {"inventory_scope": "available"},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(list(response.context["cl"].queryset), [available])
        dashboard = self.client.get(reverse("admin_dashboard"))
        self.assertContains(
            dashboard,
            reverse("inventory_management") + "?scope=available",
        )



class AdminInventoryManagementTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_user(
            username="inv-admin",
            email="inv-admin@example.com",
            password="test-password",
            role=User.Role.ADMIN,
            is_staff=True,
        )
        self.client.force_login(self.admin)

    def create_hospital(self, username, verification_status):
        user = User.objects.create_user(
            username=username,
            email=f"{username}@example.com",
            password="test-password",
            role=User.Role.HOSPITAL,
        )
        return HospitalProfile.objects.create(
            user=user,
            hospital_name=f"{username.replace('-', ' ').title()} Hospital",
            registration_number=f"HOSP-{username.upper()}",
            hospital_type=HospitalProfile.HospitalType.GOVERNMENT,
            contact_person="Hospital Contact",
            contact_email=f"contact-{username}@example.com",
            contact_phone="5550001000",
            address="1 Hospital Road",
            city="Northfield",
            district="North",
            state="Example State",
            postal_code="12345",
            verification_status=verification_status,
        )

    def create_batch(self, hospital, batch_number, **overrides):
        today = timezone.localdate()
        defaults = {
            "hospital": hospital,
            "blood_group": BloodInventory.BloodGroup.O_POSITIVE,
            "component": BloodInventory.Component.RED_CELLS,
            "batch_number": batch_number,
            "units_available": 4,
            "collection_date": today - timedelta(days=2),
            "expiry_date": today + timedelta(days=15),
            "testing_status": BloodInventory.TestingStatus.CLEARED,
            "inventory_status": BloodInventory.InventoryStatus.AVAILABLE,
            "storage_location": "Fridge A-1",
        }
        defaults.update(overrides)
        return BloodInventory.objects.create(**defaults)

    def test_admin_can_access_inventory_page_and_sidebar_links_to_it(self):
        response = self.client.get(reverse("inventory_management"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Blood Inventory Management")
        self.assertContains(response, reverse("inventory_management"))
        self.assertContains(response, reverse("inventory_add"))

    def test_non_admin_and_hospital_users_are_denied_access(self):
        hospital_user = User.objects.create_user(
            username="hosp-denied",
            email="hosp-denied@example.com",
            password="test-password",
            role=User.Role.HOSPITAL,
        )
        individual_user = User.objects.create_user(
            username="ind-denied",
            email="ind-denied@example.com",
            password="test-password",
            role=User.Role.INDIVIDUAL,
        )
        non_admin_staff = User.objects.create_user(
            username="staff-denied",
            email="staff-denied@example.com",
            password="test-password",
            role=User.Role.HOSPITAL,
            is_staff=True,
        )

        hospital = self.create_hospital(
            "verified-for-perm",
            HospitalProfile.VerificationStatus.VERIFIED,
        )
        batch = self.create_batch(hospital, "BATCH-PERM-1")

        protected_routes = [
            ("GET", reverse("inventory_management")),
            ("GET", reverse("inventory_add")),
            ("POST", reverse("inventory_add")),
            ("GET", reverse("inventory_detail", args=[batch.id])),
            ("GET", reverse("inventory_edit", args=[batch.id])),
            ("POST", reverse("inventory_edit", args=[batch.id])),
            ("POST", reverse("inventory_delete", args=[batch.id])),
            ("POST", reverse("update_inventory_testing_status", args=[batch.id])),
            ("POST", reverse("update_inventory_status", args=[batch.id])),
        ]

        for user in (hospital_user, individual_user, non_admin_staff):
            self.client.force_login(user)
            for method, url in protected_routes:
                with self.subTest(user=user.username, method=method, url=url):
                    response = getattr(self.client, method.lower())(url)
                    self.assertRedirects(
                        response,
                        reverse("home"),
                        fetch_redirect_response=False,
                    )

        self.client.logout()
        response = self.client.get(reverse("inventory_management"))
        self.assertEqual(response.status_code, 302)
        self.assertIn(reverse("login"), response.url)

    def test_statistics_display_and_update_correctly(self):
        verified_a = self.create_hospital(
            "verified-a", HospitalProfile.VerificationStatus.VERIFIED
        )
        verified_b = self.create_hospital(
            "verified-b", HospitalProfile.VerificationStatus.VERIFIED
        )
        pending_h = self.create_hospital(
            "pending-h", HospitalProfile.VerificationStatus.PENDING
        )
        today = timezone.localdate()

        self.create_batch(verified_a, "STAT-AVAIL", units_available=5)
        self.create_batch(
            verified_a,
            "STAT-QUAR",
            units_available=3,
            inventory_status=BloodInventory.InventoryStatus.QUARANTINED,
        )
        self.create_batch(
            verified_b,
            "STAT-EXP",
            units_available=2,
            expiry_date=today - timedelta(days=1),
            inventory_status=BloodInventory.InventoryStatus.AVAILABLE,
        )
        self.create_batch(
            verified_b,
            "STAT-DISC",
            units_available=4,
            inventory_status=BloodInventory.InventoryStatus.DISCARDED,
        )
        self.create_batch(
            verified_b,
            "STAT-PEND",
            units_available=2,
            testing_status=BloodInventory.TestingStatus.PENDING,
            inventory_status=BloodInventory.InventoryStatus.QUARANTINED,
        )
        self.create_batch(
            pending_h,
            "STAT-UNVER",
            units_available=6,
            inventory_status=BloodInventory.InventoryStatus.AVAILABLE,
        )

        response = self.client.get(reverse("inventory_management"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["total_records"], 6)
        self.assertEqual(response.context["available_units"], 5)
        self.assertEqual(response.context["testing_pending_count"], 1)
        self.assertEqual(response.context["quarantined_units"], 5)
        self.assertEqual(response.context["expired_count"], 1)

    def test_search_filters_sorting_and_pagination_work(self):
        hospital_a = self.create_hospital(
            "alpha", HospitalProfile.VerificationStatus.VERIFIED
        )
        hospital_b = self.create_hospital(
            "beta", HospitalProfile.VerificationStatus.VERIFIED
        )
        target = self.create_batch(
            hospital_a,
            "BATCH-TARGET-01",
            blood_group=BloodInventory.BloodGroup.AB_NEGATIVE,
            component=BloodInventory.Component.PLASMA,
            testing_status=BloodInventory.TestingStatus.CLEARED,
            inventory_status=BloodInventory.InventoryStatus.AVAILABLE,
            units_available=7,
        )
        self.create_batch(
            hospital_b,
            "BATCH-OTHER-02",
            blood_group=BloodInventory.BloodGroup.O_POSITIVE,
            component=BloodInventory.Component.WHOLE_BLOOD,
            testing_status=BloodInventory.TestingStatus.PENDING,
            inventory_status=BloodInventory.InventoryStatus.QUARANTINED,
            units_available=2,
        )

        filtered = self.client.get(
            reverse("inventory_management"),
            {
                "q": "TARGET",
                "blood_group": BloodInventory.BloodGroup.AB_NEGATIVE,
                "component": BloodInventory.Component.PLASMA,
                "hospital": str(hospital_a.id),
                "testing_status": BloodInventory.TestingStatus.CLEARED,
                "inventory_status": BloodInventory.InventoryStatus.AVAILABLE,
                "sort": "units_desc",
            },
        )
        self.assertEqual(filtered.status_code, 200)
        self.assertEqual(list(filtered.context["inventory_items"]), [target])

        for index in range(10):
            self.create_batch(hospital_a, f"PAGE-BATCH-{index:02}")

        page1 = self.client.get(reverse("inventory_management"))
        page2 = self.client.get(
            reverse("inventory_management"),
            {"page": 2, "per_page": 10},
        )
        self.assertEqual(page1.context["page_obj"].paginator.count, 12)
        self.assertEqual(len(page1.context["inventory_items"]), 10)
        self.assertEqual(len(page2.context["inventory_items"]), 2)

    def test_add_edit_and_delete_inventory_flow(self):
        verified = self.create_hospital(
            "verified-crud", HospitalProfile.VerificationStatus.VERIFIED
        )
        unverified = self.create_hospital(
            "pending-crud", HospitalProfile.VerificationStatus.PENDING
        )
        today = timezone.localdate()

        form_page = self.client.get(reverse("inventory_add"))
        self.assertEqual(form_page.status_code, 200)
        self.assertContains(form_page, verified.hospital_name)
        self.assertNotContains(form_page, unverified.hospital_name)

        bad_hospital_resp = self.client.post(
            reverse("inventory_add"),
            {
                "hospital": unverified.id,
                "blood_group": BloodInventory.BloodGroup.A_POSITIVE,
                "component": BloodInventory.Component.WHOLE_BLOOD,
                "batch_number": "BAD-HOSP-1",
                "units_available": 3,
                "collection_date": today.isoformat(),
                "expiry_date": (today + timedelta(days=10)).isoformat(),
                "testing_status": BloodInventory.TestingStatus.CLEARED,
                "inventory_status": BloodInventory.InventoryStatus.AVAILABLE,
                "storage_location": "Vault 1",
            },
        )
        self.assertEqual(bad_hospital_resp.status_code, 200)
        self.assertFalse(
            BloodInventory.objects.filter(batch_number="BAD-HOSP-1").exists()
        )

        create_resp = self.client.post(
            reverse("inventory_add"),
            {
                "hospital": verified.id,
                "blood_group": BloodInventory.BloodGroup.A_POSITIVE,
                "component": BloodInventory.Component.WHOLE_BLOOD,
                "batch_number": "GOOD-BATCH-1",
                "units_available": 5,
                "collection_date": today.isoformat(),
                "expiry_date": (today + timedelta(days=20)).isoformat(),
                "testing_status": BloodInventory.TestingStatus.CLEARED,
                "inventory_status": BloodInventory.InventoryStatus.AVAILABLE,
                "storage_location": "Vault 1",
            },
        )
        created = BloodInventory.objects.get(batch_number="GOOD-BATCH-1")
        self.assertRedirects(
            create_resp, reverse("inventory_detail", args=[created.id])
        )

        edit_resp = self.client.post(
            reverse("inventory_edit", args=[created.id]),
            {
                "hospital": verified.id,
                "blood_group": BloodInventory.BloodGroup.A_POSITIVE,
                "component": BloodInventory.Component.RED_CELLS,
                "batch_number": "GOOD-BATCH-1",
                "units_available": 8,
                "collection_date": today.isoformat(),
                "expiry_date": (today + timedelta(days=25)).isoformat(),
                "testing_status": BloodInventory.TestingStatus.CLEARED,
                "inventory_status": BloodInventory.InventoryStatus.AVAILABLE,
                "storage_location": "Vault 2",
            },
        )
        self.assertRedirects(
            edit_resp, reverse("inventory_detail", args=[created.id])
        )
        created.refresh_from_db()
        self.assertEqual(created.units_available, 8)
        self.assertEqual(created.component, BloodInventory.Component.RED_CELLS)
        self.assertEqual(created.storage_location, "Vault 2")

        get_delete = self.client.get(reverse("inventory_delete", args=[created.id]))
        self.assertEqual(get_delete.status_code, 405)
        self.assertTrue(BloodInventory.objects.filter(pk=created.id).exists())

        list_page = self.client.get(reverse("inventory_management"))
        self.assertContains(list_page, 'id="adminConfirmDialog"')
        self.assertContains(list_page, 'class="confirm-action"')

        post_delete = self.client.post(
            reverse("inventory_delete", args=[created.id])
        )
        self.assertRedirects(post_delete, reverse("inventory_management"))
        self.assertFalse(BloodInventory.objects.filter(pk=created.id).exists())

    def test_expired_reactive_negative_and_invalid_dates_cannot_be_available(self):
        verified = self.create_hospital(
            "rules-hosp", HospitalProfile.VerificationStatus.VERIFIED
        )
        today = timezone.localdate()

        invalid_dates = self.client.post(
            reverse("inventory_add"),
            {
                "hospital": verified.id,
                "blood_group": BloodInventory.BloodGroup.B_POSITIVE,
                "component": BloodInventory.Component.PLASMA,
                "batch_number": "INVALID-DATE-1",
                "units_available": 2,
                "collection_date": today.isoformat(),
                "expiry_date": (today - timedelta(days=1)).isoformat(),
                "testing_status": BloodInventory.TestingStatus.PENDING,
                "inventory_status": BloodInventory.InventoryStatus.QUARANTINED,
            },
        )
        self.assertEqual(invalid_dates.status_code, 200)
        self.assertContains(
            invalid_dates, "Expiry date must be after collection date."
        )

        negative_units = self.client.post(
            reverse("inventory_add"),
            {
                "hospital": verified.id,
                "blood_group": BloodInventory.BloodGroup.B_POSITIVE,
                "component": BloodInventory.Component.PLASMA,
                "batch_number": "NEG-UNITS-1",
                "units_available": -3,
                "collection_date": today.isoformat(),
                "expiry_date": (today + timedelta(days=5)).isoformat(),
                "testing_status": BloodInventory.TestingStatus.PENDING,
                "inventory_status": BloodInventory.InventoryStatus.QUARANTINED,
            },
        )
        self.assertEqual(negative_units.status_code, 200)
        self.assertFalse(
            BloodInventory.objects.filter(batch_number="NEG-UNITS-1").exists()
        )

        expired_batch = self.create_batch(
            verified,
            "EXPIRED-BATCH",
            collection_date=today - timedelta(days=20),
            expiry_date=today - timedelta(days=1),
            testing_status=BloodInventory.TestingStatus.CLEARED,
            inventory_status=BloodInventory.InventoryStatus.QUARANTINED,
        )
        resp_expired = self.client.post(
            reverse("update_inventory_status", args=[expired_batch.id]),
            {"inventory_status": BloodInventory.InventoryStatus.AVAILABLE},
        )
        self.assertRedirects(
            resp_expired, reverse("inventory_detail", args=[expired_batch.id])
        )
        expired_batch.refresh_from_db()
        self.assertEqual(
            expired_batch.inventory_status,
            BloodInventory.InventoryStatus.QUARANTINED,
        )

        reactive_batch = self.create_batch(
            verified,
            "REACTIVE-BATCH",
            testing_status=BloodInventory.TestingStatus.REACTIVE,
            inventory_status=BloodInventory.InventoryStatus.QUARANTINED,
        )
        resp_reactive = self.client.post(
            reverse("update_inventory_status", args=[reactive_batch.id]),
            {"inventory_status": BloodInventory.InventoryStatus.AVAILABLE},
        )
        self.assertRedirects(
            resp_reactive, reverse("inventory_detail", args=[reactive_batch.id])
        )
        reactive_batch.refresh_from_db()
        self.assertEqual(
            reactive_batch.inventory_status,
            BloodInventory.InventoryStatus.QUARANTINED,
        )

        available_batch = self.create_batch(
            verified,
            "BECOMES-REACTIVE",
            testing_status=BloodInventory.TestingStatus.CLEARED,
            inventory_status=BloodInventory.InventoryStatus.AVAILABLE,
        )
        resp_test_update = self.client.post(
            reverse("update_inventory_testing_status", args=[available_batch.id]),
            {"testing_status": BloodInventory.TestingStatus.REACTIVE},
        )
        self.assertRedirects(
            resp_test_update,
            reverse("inventory_detail", args=[available_batch.id]),
        )
        available_batch.refresh_from_db()
        self.assertEqual(
            available_batch.testing_status,
            BloodInventory.TestingStatus.REACTIVE,
        )
        self.assertEqual(
            available_batch.inventory_status,
            BloodInventory.InventoryStatus.QUARANTINED,
        )
