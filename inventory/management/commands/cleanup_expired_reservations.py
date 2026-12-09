from django.core.management.base import BaseCommand

from inventory.services import release_expired_reservations


class Command(BaseCommand):
    help = "Release expired inventory reservations back into unreserved hospital pools."

    def handle(self, *args, **options):
        released_count = release_expired_reservations()
        self.stdout.write(
            self.style.SUCCESS(
                f"Reservation cleanup completed: {released_count} expired reservation(s) released."
            )
        )
