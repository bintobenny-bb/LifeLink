
from datetime import timedelta

from django.test import TestCase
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
