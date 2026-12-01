
from unittest.mock import patch

from django.test import Client, TestCase
from django.urls import reverse

from ai_assistant.services.gemini_service import AIServiceUnavailable


class ChatApiTests(TestCase):
    def setUp(self):
        self.url = reverse("chat_api")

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
