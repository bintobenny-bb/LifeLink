from datetime import timedelta

from django.core.management.base import BaseCommand
from django.utils import timezone

from accounts.models import User
from hospitals.models import HospitalProfile
from inventory.models import BloodInventory
from notifications.models import Notification
from notifications.services import create_notification


class Command(BaseCommand):
    help = "Notify verified hospitals and administrators about expiring or expired blood batches."

    def add_arguments(self, parser):
        parser.add_argument(
            "--days",
            type=int,
            default=7,
            help="Lookahead window in days for upcoming blood batch expiry alerts.",
        )

    def handle(self, *args, **options):
        days = max(1, int(options.get("days") or 7))
        today = timezone.localdate()
        soon_cutoff = today + timedelta(days=days)
        dedupe_cutoff = timezone.now() - timedelta(hours=24)

        batches = (
            BloodInventory.objects.filter(
                hospital__verification_status=HospitalProfile.VerificationStatus.VERIFIED,
                units_available__gt=0,
            )
            .exclude(inventory_status=BloodInventory.InventoryStatus.DISCARDED)
            .filter(expiry_date__lte=soon_cutoff)
            .select_related("hospital", "hospital__user")
            .order_by("expiry_date", "id")
        )

        by_hospital = {}
        for batch in batches:
            by_hospital.setdefault(batch.hospital, []).append(batch)

        alerts_sent = 0
        flagged_hospitals = 0
        for hospital, hosp_batches in by_hospital.items():
            flagged_hospitals += 1
            expired_list = [b for b in hosp_batches if b.expiry_date <= today]
            expiring_list = [b for b in hosp_batches if b.expiry_date > today]
            title = f"Blood Expiry Monitor: {len(hosp_batches)} Batch(es) Attention Needed"
            already = Notification.objects.filter(
                recipient=hospital.user,
                notification_type=Notification.NotificationType.INVENTORY_ALERT,
                title=title,
                created_at__gte=dedupe_cutoff,
            ).exists()
            if already:
                continue

            parts = []
            if expired_list:
                parts.append(
                    f"Expired ({len(expired_list)}): "
                    + ", ".join(b.batch_number for b in expired_list[:5])
                )
            if expiring_list:
                parts.append(
                    f"Expiring within {days}d ({len(expiring_list)}): "
                    + ", ".join(
                        f"{b.batch_number} ({b.expiry_date})" for b in expiring_list[:5]
                    )
                )
            create_notification(
                recipient=hospital.user,
                notification_type=Notification.NotificationType.INVENTORY_ALERT,
                title=title,
                message=" | ".join(parts),
            )
            alerts_sent += 1

        if flagged_hospitals:
            admin_title = (
                f"Platform Expiry Sweep: {flagged_hospitals} Hospital(s) With Expiring/Expired Stock"
            )
            for admin_user in User.objects.filter(
                role=User.Role.ADMIN, is_staff=True, is_active=True
            ):
                already_admin = Notification.objects.filter(
                    recipient=admin_user,
                    notification_type=Notification.NotificationType.INVENTORY_ALERT,
                    title=admin_title,
                    created_at__gte=dedupe_cutoff,
                ).exists()
                if already_admin:
                    continue
                create_notification(
                    recipient=admin_user,
                    notification_type=Notification.NotificationType.INVENTORY_ALERT,
                    title=admin_title,
                    message=(
                        f"Scheduled expiry check flagged {flagged_hospitals} verified hospital(s) "
                        f"with stock expiring within {days} day(s) or already expired."
                    ),
                )
                alerts_sent += 1

        self.stdout.write(
            self.style.SUCCESS(
                f"Expiry check finished: {flagged_hospitals} hospital(s) flagged, {alerts_sent} alert(s) sent."
            )
        )
