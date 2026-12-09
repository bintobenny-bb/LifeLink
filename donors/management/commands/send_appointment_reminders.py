from django.core.management.base import BaseCommand

from donors.recognition import send_due_appointment_reminders


class Command(BaseCommand):
    help = "Dispatch upcoming donation appointment reminders without duplicates."

    def add_arguments(self, parser):
        parser.add_argument(
            "--hours",
            type=int,
            default=48,
            help="Lookahead window in hours for booked donation appointments.",
        )

    def handle(self, *args, **options):
        window_hours = max(1, int(options.get("hours") or 48))
        sent = send_due_appointment_reminders(window_hours=window_hours)
        self.stdout.write(
            self.style.SUCCESS(
                f"Appointment reminder job finished: {sent} reminder(s) dispatched."
            )
        )
