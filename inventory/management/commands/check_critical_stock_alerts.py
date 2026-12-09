from django.core.management.base import BaseCommand

from inventory.transfers import evaluate_and_dispatch_critical_stock_alerts


class Command(BaseCommand):
    help = "Evaluate verified hospital stock against critical thresholds and dispatch alerts."

    def handle(self, *args, **options):
        result = evaluate_and_dispatch_critical_stock_alerts(
            send_admin_summary=True
        )
        self.stdout.write(
            self.style.SUCCESS(
                f"Critical stock check completed: {result['notifications_sent']} alert(s) sent "
                f"across {len(result['hospital_alerts'])} hospital(s)."
            )
        )
