
from unittest.mock import patch

from datetime import date, timedelta

from django.core.cache import cache
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from accounts.models import AuditLog, User
from ai_assistant.services.demand_forecast import generate_blood_demand_insights
from ai_assistant.services.gemini_service import AIServiceUnavailable
from hospitals.models import HospitalProfile
from inventory.models import BloodInventory
from notifications.models import Notification
from patients.models import PatientProfile
from requests_app.models import BloodRequest


class ChatApiTests(TestCase):
    def setUp(self):
        cache.clear()
        self.url = reverse("chat_api")

    def tearDown(self):
        cache.clear()

    def test_rejects_non_object_and_invalid_messages(self):
        invalid_payloads = (
            ("{", "Invalid JSON request."),
            ("[]", "The request body must be a JSON object."),
            ('{"message": 12}', "Message cannot be empty."),
            ('{"message": "   "}', "Message cannot be empty."),
            ('{"message": "' + ("x" * 2001) + '"}', "Message is too long."),
        )

        for payload, expected_error in invalid_payloads:
            with self.subTest(payload=payload[:40]):
                response = self.client.post(
                    self.url,
                    data=payload,
                    content_type="application/json",
                )
                self.assertEqual(response.status_code, 400)
                self.assertIn(expected_error, response.json()["error"])

    def test_returns_service_unavailable_when_ai_provider_fails(self):
        with self.assertLogs("ai_assistant.views", level="ERROR"):
            with patch(
                "ai_assistant.views.generate_response",
                side_effect=AIServiceUnavailable("provider unavailable"),
            ):
                response = self.client.post(
                    self.url,
                    data='{"message": "Can I donate?"}',
                    content_type="application/json",
                )

        self.assertEqual(response.status_code, 503)
        self.assertFalse(response.json()["success"])

    def test_api_requires_csrf_token(self):
        client = Client(enforce_csrf_checks=True)
        client.get(reverse("home"))

        response = client.post(
            self.url,
            data='{"message": "Can I donate?"}',
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 403)

    def test_api_accepts_csrf_protected_message(self):
        client = Client(enforce_csrf_checks=True)
        client.get(reverse("home"))
        csrf_token = client.cookies["csrftoken"].value

        with patch(
            "ai_assistant.views.generate_response",
            return_value="Donation information.",
        ):
            response = client.post(
                self.url,
                data='{"message": "Can I donate?"}',
                content_type="application/json",
                HTTP_X_CSRFTOKEN=csrf_token,
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["response"], "Donation information.")

    @override_settings(LIFELINK_AI_RATE_LIMIT=2, LIFELINK_AI_RATE_WINDOW_SECONDS=60)
    def test_chat_api_rate_limit_enforced_and_audited(self):
        with patch(
            "ai_assistant.views.generate_response",
            return_value="Helpful response.",
        ):
            for _ in range(2):
                ok_resp = self.client.post(
                    self.url,
                    data='{"message": "Can I donate?"}',
                    content_type="application/json",
                )
                self.assertEqual(ok_resp.status_code, 200)

        limited_resp = self.client.post(
            self.url,
            data='{"message": "Can I donate?"}',
            content_type="application/json",
        )
        self.assertEqual(limited_resp.status_code, 429)
        self.assertFalse(limited_resp.json()["success"])
        self.assertTrue(
            AuditLog.objects.filter(
                action=AuditLog.ActionType.AI_RATE_LIMITED
            ).exists()
        )


class BloodDemandForecastPhaseEightTests(TestCase):
    def setUp(self):
        self.today = timezone.localdate()
        self.admin = User.objects.create_superuser(
            username="p8-admin",
            email="p8-admin@example.com",
            password="test-password",
        )
        self.patient_user = User.objects.create_user(
            username="p8-patient",
            email="p8-patient@example.com",
            password="test-password",
            role=User.Role.INDIVIDUAL,
        )
        self.patient = PatientProfile.objects.create(
            user=self.patient_user,
            date_of_birth=date(1992, 1, 1),
            gender=PatientProfile.Gender.FEMALE,
            address="10 Care Road",
            city="Kochi",
            district="Ernakulam",
            state="Kerala",
            postal_code="682001",
            emergency_contact_name="Rel",
            emergency_contact_phone="9847500000",
        )
        self.hosp_user = User.objects.create_user(
            username="p8-hosp",
            email="p8-hosp@example.com",
            password="test-password",
            role=User.Role.HOSPITAL,
        )
        self.hospital = HospitalProfile.objects.create(
            user=self.hosp_user,
            hospital_name="Coastal Blood Center",
            registration_number="HOSP-P8-001",
            hospital_type=HospitalProfile.HospitalType.PRIVATE,
            contact_person="Dr. Coast",
            contact_email="coast@example.com",
            contact_phone="9847500001",
            address="5 Harbor Way",
            city="Kochi",
            district="Ernakulam",
            state="Kerala",
            postal_code="682002",
            verification_status=HospitalProfile.VerificationStatus.VERIFIED,
        )

    def test_empty_history_does_not_fabricate_predictions(self):
        report = generate_blood_demand_insights(as_of_date=self.today)
        self.assertFalse(report["has_data"])
        self.assertEqual(report["total_requests_analyzed"], 0)
        self.assertEqual(
            report["evaluation"]["reliability_status"], "INSUFFICIENT_HISTORY"
        )
        for row in report["blood_group_forecasts"]:
            self.assertEqual(row["predicted_demand"], 0.0)
        self.assertEqual(report["shortage_alerts"], [])

    def test_historical_backtest_shortage_forecast_and_admin_integration(self):
        # Seed 5 monthly demand points for O+ with zero current O+ stock -> Critical risk + backtest metrics
        now = timezone.now()
        month_offsets = [125, 95, 65, 35, 5]
        for idx, days_ago in enumerate(month_offsets):
            req = BloodRequest.objects.create(
                requested_by=self.patient_user,
                patient=self.patient,
                requesting_hospital=self.hospital,
                blood_group=BloodRequest.BloodGroup.O_POSITIVE,
                component=BloodRequest.Component.RED_CELLS,
                units_required=3 + idx,
                priority=BloodRequest.Priority.URGENT,
                required_by=now + timedelta(days=2),
                reason=f"Historical case {idx}",
            )
            BloodRequest.objects.filter(pk=req.pk).update(
                created_at=now - timedelta(days=days_ago)
            )

        # Sufficient B+ stock so contrast is verifiable
        BloodInventory.objects.create(
            hospital=self.hospital,
            blood_group=BloodRequest.BloodGroup.B_POSITIVE,
            component=BloodRequest.Component.RED_CELLS,
            batch_number="P8-BPOS-SAFE",
            units_available=20,
            collection_date=self.today - timedelta(days=2),
            expiry_date=self.today + timedelta(days=20),
            testing_status=BloodInventory.TestingStatus.CLEARED,
            inventory_status=BloodInventory.InventoryStatus.AVAILABLE,
        )

        report = generate_blood_demand_insights(as_of_date=self.today)
        self.assertTrue(report["has_data"])
        self.assertGreater(report["evaluation"]["holdout_points"], 0)
        self.assertIsNotNone(report["evaluation"]["mae"])
        self.assertIsNotNone(report["evaluation"]["rmse"])

        o_pos_row = next(
            r for r in report["blood_group_forecasts"] if r["blood_group"] == "O+"
        )
        self.assertGreater(o_pos_row["predicted_demand"], 0)
        self.assertEqual(o_pos_row["current_stock"], 0)
        self.assertEqual(o_pos_row["shortage_risk"], "CRITICAL")
        self.assertEqual(o_pos_row["trend"], "RISING")
        self.assertGreaterEqual(len(report["monthly_demand"]), 2)
        self.assertEqual(report["component_demand"][0]["component"], "RED_CELLS")

        # Non-admin blocked
        self.client.force_login(self.patient_user)
        self.assertRedirects(
            self.client.get(reverse("ai_insights")),
            reverse("home"),
            fetch_redirect_response=False,
        )

        # Admin views Overview AI Insights widget and dedicated AI Insights page
        self.client.force_login(self.admin)
        overview = self.client.get(reverse("admin_dashboard"))
        self.assertContains(overview, "AI Insights: Predicted Demand &amp; Shortage Risk")

        insights_page = self.client.get(reverse("ai_insights"))
        self.assertEqual(insights_page.status_code, 200)
        self.assertContains(insights_page, "Critical Risk")
        self.assertContains(insights_page, "MAE")

        # Dispatch shortage alert once; repeated press respects 24h anti-spam cooldown
        self.client.post(reverse("ai_insights_notify"))
        self.assertEqual(
            Notification.objects.filter(
                recipient=self.admin,
                notification_type=Notification.NotificationType.INVENTORY_ALERT,
                title__startswith="AI Demand Shortage Alert",
            ).count(),
            1,
        )
        self.client.post(reverse("ai_insights_notify"))
        self.assertEqual(
            Notification.objects.filter(
                recipient=self.admin,
                notification_type=Notification.NotificationType.INVENTORY_ALERT,
                title__startswith="AI Demand Shortage Alert",
            ).count(),
            1,
        )
