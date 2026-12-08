from django.test import TestCase
from django.urls import reverse

from accounts.models import User
from notifications.models import Notification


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
