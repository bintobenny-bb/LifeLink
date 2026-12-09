
from datetime import timedelta

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import User
from hospitals.models import HospitalProfile
from inventory.models import BloodInventory
from datetime import date, timedelta
from io import StringIO

from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from accounts.models import User
from donors.models import DonationRecord, DonorProfile
from hospitals.models import HospitalProfile, HospitalStaffMembership
from inventory.compatibility import is_component_blood_compatible
from inventory.clinical_quality import (
    ClinicalQualityError,
    record_tti_screening,
    record_wastage_disposal,
    run_hospital_stock_reconciliation,
    witness_wastage_disposal,
)
from inventory.models import (
    BloodInventory,
    BloodStockTransfer,
    BloodUnit,
    InventoryAllocation,
    StockAdjustmentLog,
    TTIScreeningPanel,
    UnitEvent,
    WastageRecord,
)
from inventory.transfers import process_stock_transfer, request_stock_transfer
from inventory.unit_tracker import (
    UnitTrackingError,
    create_units_from_verified_donation,
    discard_blood_unit,
    record_unit_testing,
    separate_blood_unit,
    store_cleared_unit,
)
from inventory.services import (
    AllocationError,
    issue_allocated_stock,
    release_expired_reservations,
    reserve_inventory_for_request,
)
from notifications.models import Notification
from patients.models import PatientProfile
from requests_app.models import BloodRequest
from ai_assistant.services.inventory_service import get_available_inventory
from patients.services import discover_hospitals_with_inventory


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


class InventoryAllocationPhaseFiveTests(TestCase):
    def setUp(self):
        self.today = timezone.localdate()
        self.hospital_user = User.objects.create_user(
            username="p5-hosp",
            email="p5-hosp@example.com",
            password="test-password",
            role=User.Role.HOSPITAL,
        )
        self.hospital = HospitalProfile.objects.create(
            user=self.hospital_user,
            hospital_name="Metro Blood Center",
            registration_number="HOSP-P5-001",
            hospital_type=HospitalProfile.HospitalType.PRIVATE,
            contact_person="Dr. Metro",
            contact_email="metro@example.com",
            contact_phone="9847200001",
            address="10 Health Park",
            city="Kochi",
            district="Ernakulam",
            state="Kerala",
            postal_code="682001",
            verification_status=HospitalProfile.VerificationStatus.VERIFIED,
        )

        self.other_hospital_user = User.objects.create_user(
            username="p5-hosp-other",
            email="p5-hosp-other@example.com",
            password="test-password",
            role=User.Role.HOSPITAL,
        )
        self.other_hospital = HospitalProfile.objects.create(
            user=self.other_hospital_user,
            hospital_name="Other Blood Center",
            registration_number="HOSP-P5-002",
            hospital_type=HospitalProfile.HospitalType.GOVERNMENT,
            contact_person="Dr. Other",
            contact_email="other@example.com",
            contact_phone="9847200002",
            address="20 Other Park",
            city="Thrissur",
            district="Thrissur",
            state="Kerala",
            postal_code="680001",
            verification_status=HospitalProfile.VerificationStatus.VERIFIED,
        )

        self.patient_user = User.objects.create_user(
            username="p5-patient",
            email="p5-patient@example.com",
            password="test-password",
            role=User.Role.INDIVIDUAL,
        )
        self.patient = PatientProfile.objects.create(
            user=self.patient_user,
            date_of_birth=date(1992, 6, 15),
            gender=PatientProfile.Gender.FEMALE,
            address="Patient Home 10",
            city="Kochi",
            district="Ernakulam",
            state="Kerala",
            postal_code="682002",
            emergency_contact_name="Kiran",
            emergency_contact_phone="9847200099",
        )

    def _create_batch(self, batch_number, **overrides):
        defaults = {
            "hospital": self.hospital,
            "blood_group": BloodInventory.BloodGroup.O_NEGATIVE,
            "component": BloodInventory.Component.RED_CELLS,
            "batch_number": batch_number,
            "units_available": 4,
            "collection_date": self.today - timedelta(days=2),
            "expiry_date": self.today + timedelta(days=25),
            "testing_status": BloodInventory.TestingStatus.CLEARED,
            "inventory_status": BloodInventory.InventoryStatus.AVAILABLE,
        }
        defaults.update(overrides)
        return BloodInventory.objects.create(**defaults)

    def _create_request(self, **overrides):
        defaults = {
            "requested_by": self.patient_user,
            "patient": self.patient,
            "requesting_hospital": self.hospital,
            "blood_group": BloodRequest.BloodGroup.AB_POSITIVE,
            "component": BloodRequest.Component.RED_CELLS,
            "units_required": 5,
            "priority": BloodRequest.Priority.URGENT,
            "required_by": timezone.now() + timedelta(days=1),
            "reason": "Perioperative transfusion",
        }
        defaults.update(overrides)
        return BloodRequest.objects.create(**defaults)

    def test_component_specific_compatibility_rules(self):
        # RED_CELLS: O- is compatible with AB+
        ok_rbc, tier_rbc = is_component_blood_compatible(
            donor_blood_group="O-",
            donor_component=BloodInventory.Component.RED_CELLS,
            recipient_blood_group="AB+",
            recipient_component=BloodInventory.Component.RED_CELLS,
        )
        self.assertTrue(ok_rbc)
        self.assertEqual(tier_rbc, "COMPATIBLE")

        # WHOLE_BLOOD: O- cannot be given to AB+ (plasma anti-A/B antibodies)
        ok_wb, _ = is_component_blood_compatible(
            donor_blood_group="O-",
            donor_component=BloodInventory.Component.WHOLE_BLOOD,
            recipient_blood_group="AB+",
            recipient_component=BloodInventory.Component.WHOLE_BLOOD,
        )
        self.assertFalse(ok_wb)

        # PLASMA: reverse ABO compatibility (AB+ universal plasma for O-, but O- cannot give plasma to AB+)
        ok_plasma, _ = is_component_blood_compatible(
            donor_blood_group="AB+",
            donor_component=BloodInventory.Component.PLASMA,
            recipient_blood_group="O-",
            recipient_component=BloodInventory.Component.PLASMA,
        )
        bad_plasma, _ = is_component_blood_compatible(
            donor_blood_group="O-",
            donor_component=BloodInventory.Component.PLASMA,
            recipient_blood_group="AB+",
            recipient_component=BloodInventory.Component.PLASMA,
        )
        self.assertTrue(ok_plasma)
        self.assertFalse(bad_plasma)

        # Component mismatch rejected
        bad_comp, _ = is_component_blood_compatible(
            donor_blood_group="AB+",
            donor_component=BloodInventory.Component.PLASMA,
            recipient_blood_group="AB+",
            recipient_component=BloodInventory.Component.RED_CELLS,
        )
        self.assertFalse(bad_comp)

    def test_multi_batch_reservation_crossmatch_partial_and_full_issue(self):
        batch1 = self._create_batch(
            "P5-BATCH-1",
            blood_group=BloodInventory.BloodGroup.AB_POSITIVE,
            units_available=3,
            expiry_date=self.today + timedelta(days=5),
        )
        batch2 = self._create_batch(
            "P5-BATCH-2",
            blood_group=BloodInventory.BloodGroup.O_NEGATIVE,
            units_available=4,
            expiry_date=self.today + timedelta(days=12),
        )
        req = self._create_request(units_required=5)

        self.client.force_login(self.hospital_user)
        detail = self.client.get(reverse("hospital_request_detail", args=[req.id]))
        self.assertEqual(detail.status_code, 200)
        self.assertContains(detail, "ABO/Rh compatibility matching alone is not sufficient")

        # Auto-reserve 5 units across batch1 (3u) + batch2 (2u) without deducting physical units_available
        alloc_resp = self.client.post(
            reverse("hospital_request_allocate", args=[req.id]),
            {
                "mode": "auto",
                "reservation_hours": "24",
                "clinical_notes": "Crossmatch specimen queued.",
            },
        )
        self.assertRedirects(
            alloc_resp,
            reverse("hospital_request_detail", args=[req.id]),
            fetch_redirect_response=False,
        )

        batch1.refresh_from_db()
        batch2.refresh_from_db()
        req.refresh_from_db()

        self.assertEqual(batch1.units_available, 3)
        self.assertEqual(batch1.units_reserved, 3)
        self.assertEqual(batch2.units_available, 4)
        self.assertEqual(batch2.units_reserved, 2)
        self.assertEqual(req.status, BloodRequest.RequestStatus.APPROVED)

        alloc1 = InventoryAllocation.objects.get(
            blood_request=req, inventory_batch=batch1
        )
        alloc2 = InventoryAllocation.objects.get(
            blood_request=req, inventory_batch=batch2
        )

        # Duplicate / over-allocation is rejected cleanly
        with self.assertRaises(AllocationError):
            reserve_inventory_for_request(
                hospital=self.hospital,
                request_id=req.id,
                user=self.hospital_user,
                auto_allocate=True,
            )

        # Issuing without crossmatch confirmation is rejected
        self.client.post(
            reverse("hospital_allocation_issue", args=[req.id, alloc1.id]),
            {"units_to_issue": "3"},
        )
        batch1.refresh_from_db()
        self.assertEqual(batch1.units_available, 3)

        # Issue alloc1 (3 units) -> status becomes PARTIALLY_FULFILLED and batch1 deducts 3
        self.client.post(
            reverse("hospital_allocation_issue", args=[req.id, alloc1.id]),
            {
                "units_to_issue": "3",
                "crossmatch_verified": "1",
                "clinical_notes": "First 3 units transfused cleanly.",
            },
        )
        batch1.refresh_from_db()
        req.refresh_from_db()
        alloc1.refresh_from_db()
        self.assertEqual(batch1.units_available, 0)
        self.assertEqual(batch1.units_reserved, 0)
        self.assertEqual(alloc1.status, InventoryAllocation.AllocationStatus.ISSUED)
        self.assertTrue(alloc1.crossmatch_verified)
        self.assertEqual(req.status, BloodRequest.RequestStatus.PARTIALLY_FULFILLED)

        # Issue alloc2 (2 units) -> status becomes FULFILLED and batch2 deducts 2
        self.client.post(
            reverse("hospital_allocation_issue", args=[req.id, alloc2.id]),
            {
                "units_to_issue": "2",
                "crossmatch_verified": "1",
            },
        )
        batch2.refresh_from_db()
        req.refresh_from_db()
        self.assertEqual(batch2.units_available, 2)
        self.assertEqual(batch2.units_reserved, 0)
        self.assertEqual(req.status, BloodRequest.RequestStatus.FULFILLED)
        self.assertEqual(
            StockAdjustmentLog.objects.filter(
                blood_request=req,
                action_type=StockAdjustmentLog.ActionType.ISSUE_DEDUCTION,
            ).count(),
            2,
        )
        self.assertTrue(
            Notification.objects.filter(
                recipient=self.patient_user, related_request=req
            ).count()
            >= 2
        )

    def test_concurrent_over_allocation_prevention_release_expiry_and_isolation(self):
        batch = self._create_batch(
            "P5-LIMITED",
            blood_group=BloodInventory.BloodGroup.O_NEGATIVE,
            units_available=2,
        )
        req_one = self._create_request(units_required=2)
        req_two = self._create_request(units_required=2)

        # Request 1 reserves both unreserved units
        reserve_inventory_for_request(
            hospital=self.hospital,
            request_id=req_one.id,
            user=self.hospital_user,
            batch_quantities={batch.id: 2},
        )
        batch.refresh_from_db()
        self.assertEqual(batch.unreserved_units, 0)

        # Request 2 attempting to allocate from the same exhausted batch is blocked
        with self.assertRaises(AllocationError):
            reserve_inventory_for_request(
                hospital=self.hospital,
                request_id=req_two.id,
                user=self.hospital_user,
                batch_quantities={batch.id: 1},
            )

        # Cross-hospital isolation returns 404
        self.client.force_login(self.other_hospital_user)
        alloc = InventoryAllocation.objects.get(blood_request=req_one)
        self.assertEqual(
            self.client.post(
                reverse("hospital_request_allocate", args=[req_one.id]),
                {"mode": "auto"},
            ).status_code,
            404,
        )
        self.assertEqual(
            self.client.post(
                reverse(
                    "hospital_allocation_release", args=[req_one.id, alloc.id]
                )
            ).status_code,
            404,
        )

        # Expired reservation returns units back to available pool automatically
        InventoryAllocation.objects.filter(pk=alloc.pk).update(
            reserved_until=timezone.now() - timedelta(hours=1)
        )
        released = release_expired_reservations(hospital=self.hospital)
        self.assertEqual(released, 1)
        batch.refresh_from_db()
        alloc.refresh_from_db()
        self.assertEqual(batch.units_reserved, 0)
        self.assertEqual(batch.unreserved_units, 2)
        self.assertEqual(alloc.status, InventoryAllocation.AllocationStatus.EXPIRED)

        # Request 2 can now reserve from released stock and release manually
        created = reserve_inventory_for_request(
            hospital=self.hospital,
            request_id=req_two.id,
            user=self.hospital_user,
            batch_quantities={batch.id: 2},
        )
        self.client.force_login(self.hospital_user)
        self.client.post(
            reverse(
                "hospital_allocation_release", args=[req_two.id, created[0].id]
            )
        )
        batch.refresh_from_db()
        self.assertEqual(batch.units_reserved, 0)
        self.assertEqual(batch.units_available, 2)


class PhaseNineTransfersAndCriticalAlertsTests(TestCase):
    def setUp(self):
        self.today = timezone.localdate()
        self.admin = User.objects.create_superuser(
            username="p9inv-admin",
            email="p9inv-admin@example.com",
            password="test-password",
        )
        self.hosp_a_user = User.objects.create_user(
            username="p9inv-hosp-a",
            email="p9inv-a@example.com",
            password="test-password",
            role=User.Role.HOSPITAL,
        )
        self.hosp_a = HospitalProfile.objects.create(
            user=self.hosp_a_user,
            hospital_name="Alpha Hospital",
            registration_number="HOSP-P9-ALPHA",
            hospital_type=HospitalProfile.HospitalType.PRIVATE,
            contact_person="Dr. Alpha",
            contact_email="alpha@example.com",
            contact_phone="9847700001",
            address="1 Alpha Ave",
            city="Kochi",
            district="Ernakulam",
            state="Kerala",
            postal_code="682001",
            verification_status=HospitalProfile.VerificationStatus.VERIFIED,
        )
        self.hosp_b_user = User.objects.create_user(
            username="p9inv-hosp-b",
            email="p9inv-b@example.com",
            password="test-password",
            role=User.Role.HOSPITAL,
        )
        self.hosp_b = HospitalProfile.objects.create(
            user=self.hosp_b_user,
            hospital_name="Beta Hospital",
            registration_number="HOSP-P9-BETA",
            hospital_type=HospitalProfile.HospitalType.GOVERNMENT,
            contact_person="Dr. Beta",
            contact_email="beta@example.com",
            contact_phone="9847700002",
            address="2 Beta Ave",
            city="Thrissur",
            district="Thrissur",
            state="Kerala",
            postal_code="680001",
            verification_status=HospitalProfile.VerificationStatus.VERIFIED,
        )

    def test_hospital_to_hospital_stock_transfer_and_audit_logs(self):
        source_batch = BloodInventory.objects.create(
            hospital=self.hosp_a,
            blood_group=BloodInventory.BloodGroup.O_NEGATIVE,
            component=BloodInventory.Component.RED_CELLS,
            batch_number="ALPHA-ONEG-01",
            units_available=6,
            collection_date=self.today - timedelta(days=3),
            expiry_date=self.today + timedelta(days=25),
            testing_status=BloodInventory.TestingStatus.CLEARED,
            inventory_status=BloodInventory.InventoryStatus.AVAILABLE,
        )

        # Beta hospital requests 4 units from Alpha's batch
        self.client.force_login(self.hosp_b_user)
        self.client.post(
            reverse("hospital_stock_transfers"),
            {
                "source_batch_id": source_batch.id,
                "units_requested": "4",
                "notes": "Urgent O- backup needed at Beta.",
            },
        )
        transfer = BloodStockTransfer.objects.get(
            source_hospital=self.hosp_a, destination_hospital=self.hosp_b
        )
        self.assertEqual(
            transfer.status, BloodStockTransfer.TransferStatus.PENDING
        )
        self.assertTrue(
            Notification.objects.filter(
                recipient=self.hosp_a_user,
                notification_type=Notification.NotificationType.INVENTORY_ALERT,
            ).exists()
        )

        # Beta cannot approve Alpha's transfer (404 isolation)
        self.assertEqual(
            self.client.post(
                reverse("hospital_transfer_action", args=[transfer.id]),
                {"action": "APPROVE"},
            ).status_code,
            404,
        )

        # Alpha approves & completes transfer -> stock moves atomically with audit logs
        self.client.force_login(self.hosp_a_user)
        self.client.post(
            reverse("hospital_transfer_action", args=[transfer.id]),
            {"action": "APPROVE"},
        )
        transfer.refresh_from_db()
        source_batch.refresh_from_db()
        self.assertEqual(
            transfer.status, BloodStockTransfer.TransferStatus.COMPLETED
        )
        self.assertEqual(transfer.units_transferred, 4)
        self.assertEqual(source_batch.units_available, 2)
        self.assertIsNotNone(transfer.destination_batch)
        self.assertEqual(transfer.destination_batch.hospital, self.hosp_b)
        self.assertEqual(transfer.destination_batch.units_available, 4)
        self.assertEqual(
            StockAdjustmentLog.objects.filter(
                inventory_batch=source_batch
            ).count(),
            1,
        )
        self.assertEqual(
            StockAdjustmentLog.objects.filter(
                inventory_batch=transfer.destination_batch
            ).count(),
            1,
        )

    def test_configurable_critical_stock_alerts_for_hospitals_and_admins(self):
        with override_settings(
            LIFELINK_CRITICAL_STOCK_THRESHOLDS={"DEFAULT": 3, "O-": 5}
        ):
            self.client.force_login(self.hosp_a_user)
            self.client.post(reverse("hospital_check_critical_stock"))

            self.assertTrue(
                Notification.objects.filter(
                    recipient=self.hosp_a_user,
                    notification_type=Notification.NotificationType.INVENTORY_ALERT,
                    title__startswith="Critical Stock Alert:",
                ).exists()
            )
            self.assertTrue(
                Notification.objects.filter(
                    recipient=self.admin,
                    notification_type=Notification.NotificationType.INVENTORY_ALERT,
                    title__startswith="Platform Critical Stock Summary",
                ).exists()
            )

            # Admin critical alerts page renders thresholds cleanly
            self.client.force_login(self.admin)
            admin_resp = self.client.get(reverse("admin_critical_stock_alerts"))
            self.assertEqual(admin_resp.status_code, 200)
            self.assertContains(admin_resp, "O-: &le; 5 units")


class FinalAuditInventorySafetyTests(TestCase):
    def setUp(self):
        self.today = timezone.localdate()
        self.hospital_user = User.objects.create_user(
            username="audit-hosp",
            email="audit-hosp@example.com",
            password="test-password",
            role=User.Role.HOSPITAL,
        )
        self.hospital = HospitalProfile.objects.create(
            user=self.hospital_user,
            hospital_name="Audit General Hospital",
            registration_number="AUD-HOSP-001",
            hospital_type=HospitalProfile.HospitalType.PRIVATE,
            contact_person="Dr. Audit",
            contact_email="audit@example.com",
            contact_phone="9876500001",
            address="100 Audit Way",
            city="Kochi",
            district="Ernakulam",
            state="Kerala",
            postal_code="682001",
            verification_status=HospitalProfile.VerificationStatus.VERIFIED,
        )
        self.patient_user_1 = User.objects.create_user(
            username="audit-pat1",
            email="audit-pat1@example.com",
            password="test-password",
            role=User.Role.INDIVIDUAL,
        )
        self.patient_user_2 = User.objects.create_user(
            username="audit-pat2",
            email="audit-pat2@example.com",
            password="test-password",
            role=User.Role.INDIVIDUAL,
        )
        self.patient_1 = PatientProfile.objects.create(
            user=self.patient_user_1,
            date_of_birth=date(1992, 5, 1),
            gender=PatientProfile.Gender.FEMALE,
            address="12 River View",
            city="Kochi",
            district="Ernakulam",
            state="Kerala",
            postal_code="682001",
            emergency_contact_name="Rel One",
            emergency_contact_phone="9876500002",
        )
        self.patient_2 = PatientProfile.objects.create(
            user=self.patient_user_2,
            date_of_birth=date(1990, 8, 12),
            gender=PatientProfile.Gender.MALE,
            address="34 Lake View",
            city="Kochi",
            district="Ernakulam",
            state="Kerala",
            postal_code="682001",
            emergency_contact_name="Rel Two",
            emergency_contact_phone="9876500003",
        )

    def _create_request(self, patient, user, units=2):
        return BloodRequest.objects.create(
            patient=patient,
            requested_by=user,
            blood_group="O+",
            component=BloodRequest.Component.RED_CELLS,
            units_required=units,
            required_by=self.today + timedelta(days=2),
            priority=BloodRequest.Priority.URGENT,
            reason="Clinical procedure",
            requesting_hospital=self.hospital,
            status=BloodRequest.RequestStatus.APPROVED,
        )

    def test_rejects_issue_if_reserved_batch_becomes_expired_quarantined_reactive_or_unverified(self):
        batch = BloodInventory.objects.create(
            hospital=self.hospital,
            blood_group="O+",
            component=BloodInventory.Component.RED_CELLS,
            batch_number="AUD-SAFETY-1",
            units_available=4,
            collection_date=self.today - timedelta(days=2),
            expiry_date=self.today + timedelta(days=10),
            testing_status=BloodInventory.TestingStatus.CLEARED,
            inventory_status=BloodInventory.InventoryStatus.AVAILABLE,
        )
        req = self._create_request(self.patient_1, self.patient_user_1, units=2)
        allocations = reserve_inventory_for_request(
            hospital=self.hospital,
            request_id=req.id,
            user=self.hospital_user,
            batch_quantities={batch.id: 2},
        )
        alloc = allocations[0]

        # 1. Batch expires post-reservation -> issuance blocked
        BloodInventory.objects.filter(pk=batch.id).update(
            expiry_date=self.today - timedelta(days=1)
        )
        with self.assertRaises(AllocationError):
            issue_allocated_stock(
                hospital=self.hospital,
                request_id=req.id,
                allocation_id=alloc.id,
                user=self.hospital_user,
                units_to_issue=2,
                crossmatch_verified=True,
            )

        # 2. Batch quarantined post-reservation -> issuance blocked
        BloodInventory.objects.filter(pk=batch.id).update(
            expiry_date=self.today + timedelta(days=10),
            inventory_status=BloodInventory.InventoryStatus.QUARANTINED,
        )
        with self.assertRaises(AllocationError):
            issue_allocated_stock(
                hospital=self.hospital,
                request_id=req.id,
                allocation_id=alloc.id,
                user=self.hospital_user,
                units_to_issue=2,
                crossmatch_verified=True,
            )

        # 3. Batch becomes reactive -> issuance blocked
        BloodInventory.objects.filter(pk=batch.id).update(
            inventory_status=BloodInventory.InventoryStatus.AVAILABLE,
            testing_status=BloodInventory.TestingStatus.REACTIVE,
        )
        with self.assertRaises(AllocationError):
            issue_allocated_stock(
                hospital=self.hospital,
                request_id=req.id,
                allocation_id=alloc.id,
                user=self.hospital_user,
                units_to_issue=2,
                crossmatch_verified=True,
            )

        # 4. Hospital becomes unverified -> issuance blocked
        BloodInventory.objects.filter(pk=batch.id).update(
            testing_status=BloodInventory.TestingStatus.CLEARED,
        )
        HospitalProfile.objects.filter(pk=self.hospital.id).update(
            verification_status=HospitalProfile.VerificationStatus.REJECTED
        )
        self.hospital.refresh_from_db()
        with self.assertRaises(AllocationError):
            issue_allocated_stock(
                hospital=self.hospital,
                request_id=req.id,
                allocation_id=alloc.id,
                user=self.hospital_user,
                units_to_issue=2,
                crossmatch_verified=True,
            )

        # Stock remained untouched through all blocked attempts
        batch.refresh_from_db()
        self.assertEqual(batch.units_available, 4)
        self.assertEqual(batch.units_reserved, 2)

    def test_stock_is_never_deducted_twice_and_simultaneous_requests_cannot_overalllocate(self):
        batch = BloodInventory.objects.create(
            hospital=self.hospital,
            blood_group="O+",
            component=BloodInventory.Component.RED_CELLS,
            batch_number="AUD-DOUBLE-1",
            units_available=4,
            collection_date=self.today - timedelta(days=1),
            expiry_date=self.today + timedelta(days=14),
            testing_status=BloodInventory.TestingStatus.CLEARED,
            inventory_status=BloodInventory.InventoryStatus.AVAILABLE,
        )
        req1 = self._create_request(self.patient_1, self.patient_user_1, units=3)
        req2 = self._create_request(self.patient_2, self.patient_user_2, units=3)

        # Competing reservation 1 acquires 3 of 4 units
        allocs1 = reserve_inventory_for_request(
            hospital=self.hospital,
            request_id=req1.id,
            user=self.hospital_user,
            batch_quantities={batch.id: 3},
        )
        batch.refresh_from_db()
        self.assertEqual(batch.units_reserved, 3)
        self.assertEqual(batch.unreserved_units, 1)

        # Competing reservation 2 attempting 3 units cannot over-allocate
        with self.assertRaises(AllocationError):
            reserve_inventory_for_request(
                hospital=self.hospital,
                request_id=req2.id,
                user=self.hospital_user,
                batch_quantities={batch.id: 3},
            )

        # Issue req1 once -> physical stock drops by 3
        issue_allocated_stock(
            hospital=self.hospital,
            request_id=req1.id,
            allocation_id=allocs1[0].id,
            user=self.hospital_user,
            units_to_issue=3,
            crossmatch_verified=True,
        )
        batch.refresh_from_db()
        self.assertEqual(batch.units_available, 1)
        self.assertEqual(batch.units_reserved, 0)

        # Second issue call on same allocation fails and leaves stock at 1
        with self.assertRaises(AllocationError):
            issue_allocated_stock(
                hospital=self.hospital,
                request_id=req1.id,
                allocation_id=allocs1[0].id,
                user=self.hospital_user,
                units_to_issue=1,
                crossmatch_verified=True,
            )
        batch.refresh_from_db()
        self.assertEqual(batch.units_available, 1)

    def test_unreserved_stock_reported_consistently_across_discovery_ai_hospital_and_admin(self):
        batch = BloodInventory.objects.create(
            hospital=self.hospital,
            blood_group="O+",
            component=BloodInventory.Component.RED_CELLS,
            batch_number="AUD-RES-VIS-1",
            units_available=6,
            collection_date=self.today - timedelta(days=1),
            expiry_date=self.today + timedelta(days=14),
            testing_status=BloodInventory.TestingStatus.CLEARED,
            inventory_status=BloodInventory.InventoryStatus.AVAILABLE,
        )
        req = self._create_request(self.patient_1, self.patient_user_1, units=4)
        reserve_inventory_for_request(
            hospital=self.hospital,
            request_id=req.id,
            user=self.hospital_user,
            batch_quantities={batch.id: 4},
        )

        # Patient discovery must show 2 net unreserved units (not 6)
        discovered = discover_hospitals_with_inventory(blood_group="O+")
        self.assertEqual(len(discovered), 1)
        self.assertEqual(discovered[0]["total_units"], 2)

        # Expired and quarantined batches must never inflate availability
        BloodInventory.objects.create(
            hospital=self.hospital,
            blood_group="O+",
            component=BloodInventory.Component.RED_CELLS,
            batch_number="AUD-RES-VIS-EXPIRED",
            units_available=5,
            collection_date=self.today - timedelta(days=40),
            expiry_date=self.today - timedelta(days=1),
            testing_status=BloodInventory.TestingStatus.CLEARED,
            inventory_status=BloodInventory.InventoryStatus.AVAILABLE,
        )
        BloodInventory.objects.create(
            hospital=self.hospital,
            blood_group="O+",
            component=BloodInventory.Component.RED_CELLS,
            batch_number="AUD-RES-VIS-QUARANTINED",
            units_available=5,
            collection_date=self.today - timedelta(days=1),
            expiry_date=self.today + timedelta(days=14),
            testing_status=BloodInventory.TestingStatus.PENDING,
            inventory_status=BloodInventory.InventoryStatus.QUARANTINED,
        )

        # Gemini AI inventory service must report 2 net unreserved units
        ai_stock = get_available_inventory()
        self.assertEqual(len(ai_stock), 1)
        self.assertEqual(ai_stock[0]["units_available"], 2)

        # Hospital portal & dashboard KPI show 2 net available units
        self.client.force_login(self.hospital_user)
        hosp_inv_resp = self.client.get(reverse("hospital_inventory_list"))
        self.assertEqual(hosp_inv_resp.context["available_units"], 2)
        hosp_dash_resp = self.client.get(reverse("hospital_dashboard"))
        self.assertEqual(hosp_dash_resp.context["available_units"], 2)
        self.assertEqual(hosp_dash_resp.context["low_stock_alerts"][0]["units"], 2)

        # Admin dashboards, reports and request detail show 2 net available units
        admin = User.objects.create_superuser(
            username="p11-stock-admin",
            email="p11-admin@example.com",
            password="test-password",
        )
        self.client.force_login(admin)
        admin_inv_resp = self.client.get(reverse("inventory_management"))
        self.assertEqual(admin_inv_resp.context["available_units"], 2)
        admin_dash_resp = self.client.get(reverse("admin_dashboard"))
        self.assertEqual(admin_dash_resp.context["available_units"], 2)
        reports_resp = self.client.get(reverse("reports_analytics"))
        self.assertEqual(reports_resp.context["available_units"], 2)
        request_resp = self.client.get(reverse("request_detail", args=[req.id]))
        self.assertEqual(request_resp.context["matching_available_units"], 2)

    def test_scheduled_maintenance_commands_expiry_cleanup_and_critical_stock(self):
        admin = User.objects.create_superuser(
            username="p11-cmd-admin",
            email="p11-cmd@example.com",
            password="test-password",
        )
        expiring_batch = BloodInventory.objects.create(
            hospital=self.hospital,
            blood_group="A+",
            component=BloodInventory.Component.RED_CELLS,
            batch_number="P11-EXP-1",
            units_available=2,
            collection_date=self.today - timedelta(days=20),
            expiry_date=self.today + timedelta(days=3),
            testing_status=BloodInventory.TestingStatus.CLEARED,
            inventory_status=BloodInventory.InventoryStatus.AVAILABLE,
        )

        # 1. Monitor blood expiry sends once and deduplicates repeat run
        out_exp1 = StringIO()
        call_command("monitor_blood_expiry", days=7, stdout=out_exp1)
        self.assertIn("1 hospital(s) flagged", out_exp1.getvalue())
        self.assertTrue(
            Notification.objects.filter(
                recipient=self.hospital_user,
                notification_type=Notification.NotificationType.INVENTORY_ALERT,
                title__startswith="Blood Expiry Monitor",
            ).exists()
        )
        self.assertTrue(
            Notification.objects.filter(
                recipient=admin,
                notification_type=Notification.NotificationType.INVENTORY_ALERT,
                title__startswith="Platform Expiry Sweep",
            ).exists()
        )

        out_exp2 = StringIO()
        call_command("monitor_blood_expiry", days=7, stdout=out_exp2)
        self.assertIn("0 alert(s) sent", out_exp2.getvalue())

        # 2. Cleanup expired reservations releases expired locks
        req = self._create_request(self.patient_1, self.patient_user_1, units=1)
        # Compatible request group A+ matches expiring_batch (A+ Red Cells)
        req.blood_group = "A+"
        req.save(update_fields=["blood_group", "updated_at"])
        alloc = reserve_inventory_for_request(
            hospital=self.hospital,
            request_id=req.id,
            user=self.hospital_user,
            batch_quantities={expiring_batch.id: 1},
        )[0]
        InventoryAllocation.objects.filter(pk=alloc.id).update(
            reserved_until=timezone.now() - timedelta(hours=1)
        )

        out_clean = StringIO()
        call_command("cleanup_expired_reservations", stdout=out_clean)
        self.assertIn("1 expired reservation(s) released", out_clean.getvalue())
        expiring_batch.refresh_from_db()
        self.assertEqual(expiring_batch.units_reserved, 0)

        # 3. Critical stock alert management command runs cleanly
        out_crit = StringIO()
        call_command("check_critical_stock_alerts", stdout=out_crit)
        self.assertIn("Critical stock check completed", out_crit.getvalue())


class PhaseThirteenBloodUnitJourneyTests(TestCase):
    def setUp(self):
        self.today = timezone.localdate()
        self.hosp_a_user = User.objects.create_user(
            username="p13-hosp-a",
            email="p13-hosp-a@example.com",
            password="test-password",
            role=User.Role.HOSPITAL,
        )
        self.hosp_a = HospitalProfile.objects.create(
            user=self.hosp_a_user,
            hospital_name="Unit Alpha Medical",
            registration_number="P13-HOSP-A",
            hospital_type=HospitalProfile.HospitalType.GOVERNMENT,
            contact_person="Dr. Unit Alpha",
            contact_email="p13-a@example.com",
            contact_phone="9876541001",
            address="1 Unit Way",
            city="Kochi",
            district="Ernakulam",
            state="Kerala",
            postal_code="682001",
            verification_status=HospitalProfile.VerificationStatus.VERIFIED,
        )
        self.hosp_b_user = User.objects.create_user(
            username="p13-hosp-b",
            email="p13-hosp-b@example.com",
            password="test-password",
            role=User.Role.HOSPITAL,
        )
        self.hosp_b = HospitalProfile.objects.create(
            user=self.hosp_b_user,
            hospital_name="Unit Beta Medical",
            registration_number="P13-HOSP-B",
            hospital_type=HospitalProfile.HospitalType.PRIVATE,
            contact_person="Dr. Unit Beta",
            contact_email="p13-b@example.com",
            contact_phone="9876541002",
            address="2 Unit Way",
            city="Thrissur",
            district="Thrissur",
            state="Kerala",
            postal_code="680001",
            verification_status=HospitalProfile.VerificationStatus.VERIFIED,
        )
        self.donor_user = User.objects.create_user(
            username="p13-secret-donor",
            first_name="ConfidentialDonorName",
            email="p13-donor@example.com",
            password="test-password",
            role=User.Role.INDIVIDUAL,
        )
        self.donor = DonorProfile.objects.create(
            user=self.donor_user,
            date_of_birth=date(1993, 6, 15),
            gender=DonorProfile.Gender.MALE,
            blood_group="O-",
            address="Secret Donor Address 77",
            city="Kochi",
            district="Ernakulam",
            state="Kerala",
            postal_code="682001",
            is_available=True,
        )
        self.patient_user = User.objects.create_user(
            username="p13-secret-patient",
            first_name="ConfidentialPatientName",
            email="p13-patient@example.com",
            password="test-password",
            role=User.Role.INDIVIDUAL,
        )
        self.patient = PatientProfile.objects.create(
            user=self.patient_user,
            date_of_birth=date(1988, 2, 10),
            gender=PatientProfile.Gender.FEMALE,
            address="Secret Patient Ward 9",
            city="Kochi",
            district="Ernakulam",
            state="Kerala",
            postal_code="682001",
            emergency_contact_name="Emergency Relative",
            emergency_contact_phone="9876541009",
        )
        self.donation = DonationRecord.objects.create(
            donor=self.donor,
            hospital=self.hosp_a,
            donation_date=self.today,
            donation_type=DonationRecord.DonationType.WHOLE_BLOOD,
            units_donated=1,
            verification_status=DonationRecord.VerificationStatus.VERIFIED,
        )

    def test_unit_creation_component_separation_testing_immutability_and_stock_sync(self):
        self.client.force_login(self.hosp_a_user)
        # Generate parent Whole Blood unit from verified donation
        resp = self.client.post(
            reverse("hospital_unit_create_from_donation", args=[self.donation.id])
        )
        parent = BloodUnit.objects.get(donation_record=self.donation)
        self.assertRedirects(
            resp, reverse("hospital_unit_detail", args=[parent.id])
        )
        self.assertEqual(parent.unit_status, BloodUnit.UnitStatus.COLLECTED)
        self.assertEqual(parent.events.count(), 1)

        # Duplicate unit creation from same donation rejected
        with self.assertRaises(UnitTrackingError):
            create_units_from_verified_donation(
                hospital=self.hosp_a,
                donation_record_id=self.donation.id,
                actor=self.hosp_a_user,
            )

        # Invalid transition: cannot store COLLECTED unit before testing
        with self.assertRaises(UnitTrackingError):
            store_cleared_unit(
                hospital=self.hosp_a, unit_id=parent.id, actor=self.hosp_a_user
            )

        # Whole Blood component separation -> RBC + Plasma + Platelets
        sep_resp = self.client.post(
            reverse("hospital_unit_action", args=[parent.id]),
            {
                "action": "separate",
                "target_components": [
                    BloodInventory.Component.RED_CELLS,
                    BloodInventory.Component.PLASMA,
                    BloodInventory.Component.PLATELETS,
                ],
            },
        )
        self.assertRedirects(
            sep_resp, reverse("hospital_unit_detail", args=[parent.id])
        )
        parent.refresh_from_db()
        self.assertEqual(parent.unit_status, BloodUnit.UnitStatus.SEPARATED)
        children = list(parent.separated_components.order_by("id"))
        self.assertEqual(len(children), 3)

        # Cannot separate a terminal SEPARATED unit again
        with self.assertRaises(UnitTrackingError):
            separate_blood_unit(
                hospital=self.hosp_a,
                unit_id=parent.id,
                actor=self.hosp_a_user,
                target_components=[BloodInventory.Component.RED_CELLS],
            )

        # UnitEvent immutability enforced on save() and delete()
        first_event = parent.events.first()
        first_event.notes = "Tampered note"
        with self.assertRaises(ValidationError):
            first_event.save()
        with self.assertRaises(ValidationError):
            first_event.delete()

        # Issue Officer CANNOT perform lab testing (403)
        issue_user = User.objects.create_user(
            username="p13-issue-only",
            email="p13-issue@example.com",
            password="test-password",
            role=User.Role.HOSPITAL,
        )
        HospitalStaffMembership.objects.create(
            user=issue_user,
            hospital=self.hosp_a,
            staff_role=HospitalStaffMembership.StaffRole.ISSUE_OFFICER,
            created_by=self.hosp_a_user,
        )
        rbc_unit, plasma_unit, plt_unit = children
        self.client.force_login(issue_user)
        self.assertEqual(
            self.client.post(
                reverse("hospital_unit_action", args=[rbc_unit.id]),
                {"action": "test", "testing_status": BloodInventory.TestingStatus.CLEARED},
            ).status_code,
            403,
        )

        # Reactive unit cannot be stored in available BloodInventory
        self.client.force_login(self.hosp_a_user)
        record_unit_testing(
            hospital=self.hosp_a,
            unit_id=plt_unit.id,
            actor=self.hosp_a_user,
            testing_status=BloodInventory.TestingStatus.REACTIVE,
        )
        with self.assertRaises(UnitTrackingError):
            store_cleared_unit(
                hospital=self.hosp_a, unit_id=plt_unit.id, actor=self.hosp_a_user
            )

        # Cleared RBC & Plasma units store cleanly and sync authoritative BloodInventory
        record_unit_testing(
            hospital=self.hosp_a,
            unit_id=rbc_unit.id,
            actor=self.hosp_a_user,
            testing_status=BloodInventory.TestingStatus.CLEARED,
        )
        store_cleared_unit(
            hospital=self.hosp_a, unit_id=rbc_unit.id, actor=self.hosp_a_user
        )
        rbc_unit.refresh_from_db()
        self.assertEqual(rbc_unit.unit_status, BloodUnit.UnitStatus.STORED)
        self.assertEqual(rbc_unit.inventory_batch.units_available, 1)

        # Discard Plasma unit safely
        discard_blood_unit(
            hospital=self.hosp_a,
            unit_id=plasma_unit.id,
            actor=self.hosp_a_user,
            reason="Lipemic plasma discarded per QA",
        )
        plasma_unit.refresh_from_db()
        self.assertEqual(plasma_unit.unit_status, BloodUnit.UnitStatus.DISCARDED)

    def test_allocation_transfer_transfusion_donor_thanks_and_privacy_preserving_qr(self):
        parent = create_units_from_verified_donation(
            hospital=self.hosp_a,
            donation_record_id=self.donation.id,
            actor=self.hosp_a_user,
        )[0]
        _, children = separate_blood_unit(
            hospital=self.hosp_a,
            unit_id=parent.id,
            actor=self.hosp_a_user,
            target_components=[
                BloodInventory.Component.RED_CELLS,
                BloodInventory.Component.PLASMA,
            ],
        )
        rbc_unit, plasma_unit = children
        for u in (rbc_unit, plasma_unit):
            record_unit_testing(
                hospital=self.hosp_a,
                unit_id=u.id,
                actor=self.hosp_a_user,
                testing_status=BloodInventory.TestingStatus.CLEARED,
            )
            store_cleared_unit(
                hospital=self.hosp_a, unit_id=u.id, actor=self.hosp_a_user
            )
        rbc_unit.refresh_from_db()
        plasma_unit.refresh_from_db()

        # 1. Transfer Plasma unit from Hospital A -> Hospital B
        transfer = request_stock_transfer(
            destination_hospital=self.hosp_b,
            source_batch_id=plasma_unit.inventory_batch_id,
            units_requested=1,
            requested_by=self.hosp_b_user,
            notes="Need O- plasma",
        )
        process_stock_transfer(
            transfer_id=transfer.id,
            source_hospital=self.hosp_a,
            actor=self.hosp_a_user,
            action="APPROVE",
        )
        plasma_unit.refresh_from_db()
        self.assertEqual(plasma_unit.current_hospital, self.hosp_b)
        self.assertEqual(plasma_unit.unit_status, BloodUnit.UnitStatus.STORED)
        self.assertTrue(
            plasma_unit.events.filter(event_type=UnitEvent.EventType.IN_TRANSIT).exists()
        )

        # 2. Allocate & issue RBC unit to patient request -> Transfused + donor thank-you notification
        blood_req = BloodRequest.objects.create(
            patient=self.patient,
            requested_by=self.patient_user,
            blood_group="O-",
            component=BloodRequest.Component.RED_CELLS,
            units_required=1,
            required_by=timezone.now() + timedelta(days=2),
            priority=BloodRequest.Priority.URGENT,
            reason="Clinical anemia support",
            requesting_hospital=self.hosp_a,
            status=BloodRequest.RequestStatus.APPROVED,
        )
        alloc = reserve_inventory_for_request(
            hospital=self.hosp_a,
            request_id=blood_req.id,
            user=self.hosp_a_user,
            batch_quantities={rbc_unit.inventory_batch_id: 1},
        )[0]
        rbc_unit.refresh_from_db()
        self.assertEqual(rbc_unit.unit_status, BloodUnit.UnitStatus.ALLOCATED)
        self.assertEqual(rbc_unit.allocated_request, blood_req)

        issue_allocated_stock(
            hospital=self.hosp_a,
            request_id=blood_req.id,
            allocation_id=alloc.id,
            user=self.hosp_a_user,
            units_to_issue=1,
            crossmatch_verified=True,
        )
        rbc_unit.refresh_from_db()
        self.assertEqual(rbc_unit.unit_status, BloodUnit.UnitStatus.TRANSFUSED)
        self.assertEqual(rbc_unit.inventory_batch.units_available, 0)

        # Donor receives thank-you notification strictly WITHOUT patient identity
        thanks = Notification.objects.filter(
            recipient=self.donor_user,
            title__contains=rbc_unit.unit_code,
        ).first()
        self.assertIsNotNone(thanks)
        self.assertNotIn("ConfidentialPatientName", thanks.message)

        # Patient request detail displays allocated unit timeline WITHOUT donor identity
        self.client.force_login(self.patient_user)
        pat_detail = self.client.get(
            reverse("patient_request_detail", args=[blood_req.id])
        )
        self.assertEqual(pat_detail.status_code, 200)
        self.assertContains(pat_detail, rbc_unit.unit_code)
        self.assertNotContains(pat_detail, "ConfidentialDonorName")
        self.assertNotContains(pat_detail, "p13-secret-donor")

        # Public QR tracking URL works anonymously and reveals ZERO donor or patient PII
        self.client.logout()
        public_resp = self.client.get(
            reverse("public_unit_journey", args=[rbc_unit.public_tracking_token])
        )
        self.assertEqual(public_resp.status_code, 200)
        self.assertContains(public_resp, rbc_unit.unit_code)
        self.assertContains(public_resp, "Transfused")
        self.assertNotContains(public_resp, "ConfidentialDonorName")
        self.assertNotContains(public_resp, "ConfidentialPatientName")
        self.assertNotContains(public_resp, "Clinical anemia support")


class PhaseFourteenClinicalQualityTests(TestCase):
    def setUp(self):
        self.today = timezone.localdate()
        self.hosp_user = User.objects.create_user(
            username="p14-hosp",
            email="p14-hosp@example.com",
            password="test-password",
            role=User.Role.HOSPITAL,
        )
        self.hospital = HospitalProfile.objects.create(
            user=self.hosp_user,
            hospital_name="Quality Care Blood Center",
            registration_number="P14-HOSP-01",
            hospital_type=HospitalProfile.HospitalType.GOVERNMENT,
            contact_person="Dr. Quality",
            contact_email="quality@example.com",
            contact_phone="9876542001",
            address="10 Quality Rd",
            city="Kochi",
            district="Ernakulam",
            state="Kerala",
            postal_code="682001",
            verification_status=HospitalProfile.VerificationStatus.VERIFIED,
        )
        self.lab_tech = User.objects.create_user(
            username="p14-lab",
            email="p14-lab@example.com",
            password="test-password",
            role=User.Role.HOSPITAL,
        )
        HospitalStaffMembership.objects.create(
            user=self.lab_tech,
            hospital=self.hospital,
            staff_role=HospitalStaffMembership.StaffRole.LAB_TECHNICIAN,
            created_by=self.hosp_user,
        )
        self.mo_user = User.objects.create_user(
            username="p14-mo",
            email="p14-mo@example.com",
            password="test-password",
            role=User.Role.HOSPITAL,
        )
        HospitalStaffMembership.objects.create(
            user=self.mo_user,
            hospital=self.hospital,
            staff_role=HospitalStaffMembership.StaffRole.MEDICAL_OFFICER,
            created_by=self.hosp_user,
        )
        self.issue_user = User.objects.create_user(
            username="p14-issue",
            email="p14-issue@example.com",
            password="test-password",
            role=User.Role.HOSPITAL,
        )
        HospitalStaffMembership.objects.create(
            user=self.issue_user,
            hospital=self.hospital,
            staff_role=HospitalStaffMembership.StaffRole.ISSUE_OFFICER,
            created_by=self.hosp_user,
        )
        self.donor_user = User.objects.create_user(
            username="p14-donor",
            email="p14-donor@example.com",
            password="test-password",
            role=User.Role.INDIVIDUAL,
        )
        self.donor = DonorProfile.objects.create(
            user=self.donor_user,
            date_of_birth=date(1992, 9, 12),
            gender=DonorProfile.Gender.FEMALE,
            blood_group="A+",
            address="5 Quality St",
            city="Kochi",
            district="Ernakulam",
            state="Kerala",
            postal_code="682001",
            is_available=True,
        )
        self.donation = DonationRecord.objects.create(
            donor=self.donor,
            hospital=self.hospital,
            donation_date=self.today,
            donation_type=DonationRecord.DonationType.RED_CELLS,
            units_donated=1,
            verification_status=DonationRecord.VerificationStatus.VERIFIED,
        )

    def test_tti_5_marker_screening_auto_quarantine_and_access_control(self):
        unit = create_units_from_verified_donation(
            hospital=self.hospital,
            donation_record_id=self.donation.id,
            actor=self.lab_tech,
        )[0]

        # Issue Officer CANNOT access TTI quality console or submit screening (403)
        self.client.force_login(self.issue_user)
        self.assertEqual(
            self.client.get(reverse("hospital_clinical_quality")).status_code, 403
        )
        self.assertEqual(
            self.client.post(
                reverse("hospital_unit_tti_screen", args=[unit.id]),
                {"assay_method": "ELISA", "reagent_lot_number": "LOT-1"},
            ).status_code,
            403,
        )

        # Lab Tech records reactive HCV marker -> unit flagged REACTIVE and cannot store
        self.client.force_login(self.lab_tech)
        resp = self.client.post(
            reverse("hospital_unit_tti_screen", args=[unit.id]),
            {
                "assay_method": TTIScreeningPanel.AssayMethod.ELISA,
                "reagent_lot_number": "LOT-ELISA-2026A",
                "hiv_result": TTIScreeningPanel.MarkerResult.NON_REACTIVE,
                "hbsag_result": TTIScreeningPanel.MarkerResult.NON_REACTIVE,
                "hcv_result": TTIScreeningPanel.MarkerResult.REACTIVE,
                "syphilis_result": TTIScreeningPanel.MarkerResult.NON_REACTIVE,
                "malaria_result": TTIScreeningPanel.MarkerResult.NON_REACTIVE,
            },
        )
        self.assertRedirects(resp, reverse("hospital_clinical_quality"))
        unit.refresh_from_db()
        self.assertEqual(unit.testing_status, BloodInventory.TestingStatus.REACTIVE)
        self.assertEqual(unit.tti_panels.count(), 1)
        with self.assertRaises(UnitTrackingError):
            store_cleared_unit(
                hospital=self.hospital, unit_id=unit.id, actor=self.lab_tech
            )

    def test_structured_wastage_dual_witness_reconciliation_and_nbtc_csv(self):
        unit_ok = BloodUnit.objects.create(
            blood_group="A+",
            component=BloodInventory.Component.RED_CELLS,
            collected_date=self.today,
            expiry_date=self.today + timedelta(days=5),
            testing_status=BloodInventory.TestingStatus.CLEARED,
            unit_status=BloodUnit.UnitStatus.TESTED,
            current_hospital=self.hospital,
        )
        store_cleared_unit(
            hospital=self.hospital, unit_id=unit_ok.id, actor=self.lab_tech
        )

        unit_bad = BloodUnit.objects.create(
            blood_group="B+",
            component=BloodInventory.Component.PLASMA,
            collected_date=self.today,
            expiry_date=self.today + timedelta(days=20),
            testing_status=BloodInventory.TestingStatus.REACTIVE,
            unit_status=BloodUnit.UnitStatus.TESTED,
            current_hospital=self.hospital,
        )

        # Lab Tech records structured wastage for reactive unit
        self.client.force_login(self.lab_tech)
        self.client.post(
            reverse("hospital_wastage_record"),
            {
                "unit_id": unit_bad.id,
                "reason": WastageRecord.WastageReason.SEROREACTIVE_TTI,
                "notes": "Autoclaved biohazard disposal",
            },
        )
        w_rec = WastageRecord.objects.get(blood_unit=unit_bad)
        self.assertFalse(w_rec.disposal_verified)

        # Lab Tech cannot witness their own disposal
        with self.assertRaises(ClinicalQualityError):
            witness_wastage_disposal(
                hospital=self.hospital, wastage_id=w_rec.id, witness=self.lab_tech
            )

        # Medical Officer completes second-person witness verification
        self.client.force_login(self.mo_user)
        wit_resp = self.client.post(
            reverse("hospital_wastage_witness", args=[w_rec.id])
        )
        self.assertRedirects(wit_resp, reverse("hospital_clinical_quality"))
        w_rec.refresh_from_db()
        self.assertTrue(w_rec.disposal_verified)
        self.assertEqual(w_rec.witnessed_by, self.mo_user)

        # Reconciliation detects missing unit gap & 7-day expiry warning
        unit_ok.refresh_from_db()
        BloodInventory.objects.filter(pk=unit_ok.inventory_batch_id).update(
            units_available=3
        )
        recon = run_hospital_stock_reconciliation(self.hospital)
        self.assertEqual(len(recon["missing_units"]), 1)
        self.assertEqual(recon["missing_units"][0]["gap"], 2)
        self.assertEqual(len(recon["expiring_units"]), 1)

        # NBTC Monthly Compliance CSV exports cleanly without donor PII
        csv_resp = self.client.get(reverse("hospital_nbtc_monthly_csv"))
        self.assertEqual(csv_resp.status_code, 200)
        self.assertEqual(csv_resp["Content-Type"], "text/csv")
        body = csv_resp.content.decode("utf-8")
        self.assertIn("Verified Voluntary Donations", body)
        self.assertIn("Total Wastage Units,1", body)
        self.assertNotIn("p14-donor", body)
