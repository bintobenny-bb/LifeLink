from django.core import mail
from django.test import TestCase, override_settings
from django.urls import reverse

from accounts.models import User
from hospitals.models import HospitalProfile
from notifications.models import Notification
from notifications.services import create_notification


class CustomNotificationDashboardTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_user(
            username="notif-admin",
            email="notif-admin@example.com",
            password="test-password",
            role=User.Role.ADMIN,
            is_staff=True,
        )
        self.recipient = User.objects.create_user(
            username="notif-user",
            email="notif-user@example.com",
            password="test-password",
            role=User.Role.INDIVIDUAL,
        )
        self.client.force_login(self.admin)

    def test_notification_crud_filters_toggle_and_mark_all_read(self):
        add_resp = self.client.post(
            reverse("notification_add"),
            {
                "recipient": self.recipient.id,
                "notification_type": Notification.NotificationType.EMERGENCY,
                "title": "Urgent O- Blood Needed",
                "message": "Immediate donation needed at City Hospital.",
                "related_request": "",
                "is_read": False,
            },
        )
        created = Notification.objects.get(title="Urgent O- Blood Needed")
        self.assertRedirects(
            add_resp, reverse("notification_detail", args=[created.id])
        )

        list_resp = self.client.get(
            reverse("notification_management"),
            {
                "q": "Urgent O-",
                "notification_type": Notification.NotificationType.EMERGENCY,
                "read_status": "unread",
            },
        )
        self.assertEqual(list_resp.status_code, 200)
        self.assertEqual(list(list_resp.context["notifications_list"]), [created])
        self.assertEqual(list_resp.context["unread_notifications"], 1)
        self.assertEqual(list_resp.context["alert_notifications"], 1)

        edit_resp = self.client.post(
            reverse("notification_edit", args=[created.id]),
            {
                "recipient": self.recipient.id,
                "notification_type": Notification.NotificationType.DONOR_ALERT,
                "title": "Updated Donor Alert",
                "message": "Updated message content.",
                "related_request": "",
                "is_read": False,
            },
        )
        self.assertRedirects(
            edit_resp, reverse("notification_detail", args=[created.id])
        )
        created.refresh_from_db()
        self.assertEqual(created.title, "Updated Donor Alert")

        toggle_resp = self.client.post(
            reverse("notification_toggle_read", args=[created.id])
        )
        self.assertRedirects(
            toggle_resp, reverse("notification_detail", args=[created.id])
        )
        created.refresh_from_db()
        self.assertTrue(created.is_read)

        Notification.objects.create(
            recipient=self.recipient,
            notification_type=Notification.NotificationType.SYSTEM,
            title="Second Unread",
            message="Please review.",
            is_read=False,
        )
        mark_all_resp = self.client.post(reverse("notification_mark_all_read"))
        self.assertRedirects(mark_all_resp, reverse("notification_management"))
        self.assertEqual(Notification.objects.filter(is_read=False).count(), 0)

        del_resp = self.client.post(
            reverse("notification_delete", args=[created.id])
        )
        self.assertRedirects(del_resp, reverse("notification_management"))
        self.assertFalse(Notification.objects.filter(pk=created.id).exists())

    def test_non_admin_cannot_access_notification_dashboard(self):
        self.client.force_login(self.recipient)
        response = self.client.get(reverse("notification_management"))
        self.assertRedirects(response, reverse("home"))


class UnifiedNotificationSystemTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_user(
            username="p4-admin",
            email="p4-admin@example.com",
            password="test-password",
            role=User.Role.ADMIN,
            is_staff=True,
        )
        self.user_a = User.objects.create_user(
            username="p4-user-a",
            email="p4-user-a@example.com",
            password="test-password",
            role=User.Role.INDIVIDUAL,
        )
        self.user_b = User.objects.create_user(
            username="p4-user-b",
            email="p4-user-b@example.com",
            password="test-password",
            role=User.Role.INDIVIDUAL,
        )
        self.hospital_user = User.objects.create_user(
            username="p4-hospital",
            email="p4-hospital@example.com",
            password="test-password",
            role=User.Role.HOSPITAL,
        )
        self.hospital = HospitalProfile.objects.create(
            user=self.hospital_user,
            hospital_name="Central LifeLink Hospital",
            registration_number="HOSP-P4-001",
            hospital_type=HospitalProfile.HospitalType.GOVERNMENT,
            contact_person="Dr. Central",
            contact_email="central@hospital.example",
            contact_phone="9847100000",
            address="100 Main Road",
            city="Kochi",
            district="Ernakulam",
            state="Kerala",
            postal_code="682001",
        )

    def test_user_inbox_filters_unread_badge_toggle_and_isolation(self):
        n1 = Notification.objects.create(
            recipient=self.user_a,
            notification_type=Notification.NotificationType.DONATION_CAMP,
            title="Weekend Blood Donation Camp",
            message="Join the camp at Town Hall this Saturday.",
            is_read=False,
        )
        n2 = Notification.objects.create(
            recipient=self.user_a,
            notification_type=Notification.NotificationType.APPOINTMENT_REMINDER,
            title="Pre-Donation Appointment",
            message="Remember your appointment tomorrow at 10 AM.",
            is_read=True,
        )
        other_notif = Notification.objects.create(
            recipient=self.user_b,
            notification_type=Notification.NotificationType.SYSTEM,
            title="Private User B Notice",
            message="Secret message for user B only.",
            is_read=False,
        )

        self.client.force_login(self.user_a)
        inbox = self.client.get(reverse("notification_inbox"))
        self.assertEqual(inbox.status_code, 200)
        self.assertEqual(inbox.context["total_notifications"], 2)
        self.assertEqual(inbox.context["unread_notifications"], 1)
        self.assertEqual(inbox.context["portal_unread_notifications_count"], 1)
        self.assertContains(inbox, n1.title)
        self.assertContains(inbox, n2.title)
        self.assertNotContains(inbox, other_notif.title)

        # Role-based filter choices include donation camp / appointment for Individual
        type_values = {v for v, _ in inbox.context["type_choices"]}
        self.assertIn(Notification.NotificationType.DONATION_CAMP, type_values)
        self.assertIn(
            Notification.NotificationType.APPOINTMENT_REMINDER, type_values
        )

        # Isolation: user A cannot open or toggle user B notification
        self.assertEqual(
            self.client.get(
                reverse("notification_inbox_detail", args=[other_notif.id])
            ).status_code,
            404,
        )
        self.assertEqual(
            self.client.post(
                reverse("notification_inbox_toggle_read", args=[other_notif.id])
            ).status_code,
            404,
        )

        # Toggle read on n1
        self.client.post(
            reverse("notification_inbox_toggle_read", args=[n1.id])
        )
        n1.refresh_from_db()
        self.assertTrue(n1.is_read)

        # Mark all read only affects user A, never user B
        n3 = Notification.objects.create(
            recipient=self.user_a,
            notification_type=Notification.NotificationType.DONATION_REMINDER,
            title="Eligible Again",
            message="You may donate again.",
            is_read=False,
        )
        self.client.post(reverse("notification_inbox_mark_all_read"))
        n3.refresh_from_db()
        other_notif.refresh_from_db()
        self.assertTrue(n3.is_read)
        self.assertFalse(other_notif.is_read)

    def test_hospital_role_filter_verification_notification_and_email_delivery(self):
        mail.outbox.clear()
        self.client.force_login(self.admin)

        self.client.post(
            reverse(
                "update_hospital_verification",
                args=[
                    self.hospital.id,
                    HospitalProfile.VerificationStatus.VERIFIED,
                ],
            )
        )

        notif = Notification.objects.get(
            recipient=self.hospital_user,
            notification_type=Notification.NotificationType.HOSPITAL_VERIFICATION,
        )
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn(notif.title, mail.outbox[0].subject)
        self.assertEqual(mail.outbox[0].to, [self.hospital_user.email])

        # Hospital inbox filters include inventory alerts & hospital verification
        self.client.force_login(self.hospital_user)
        hosp_inbox = self.client.get(reverse("notification_inbox"))
        hosp_types = {v for v, _ in hosp_inbox.context["type_choices"]}
        self.assertIn(
            Notification.NotificationType.HOSPITAL_VERIFICATION, hosp_types
        )
        self.assertIn(Notification.NotificationType.INVENTORY_ALERT, hosp_types)

        # Email delivery respects LIFELINK_EMAIL_NOTIFICATIONS_ENABLED
        mail.outbox.clear()
        with override_settings(LIFELINK_EMAIL_NOTIFICATIONS_ENABLED=False):
            create_notification(
                recipient=self.user_a,
                notification_type=Notification.NotificationType.SYSTEM,
                title="Silent In-App Notice",
                message="Email disabled for this notice.",
            )
        self.assertEqual(len(mail.outbox), 0)
        self.assertTrue(
            Notification.objects.filter(
                recipient=self.user_a, title="Silent In-App Notice"
            ).exists()
        )
