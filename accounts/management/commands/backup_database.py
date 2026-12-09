import os
from datetime import datetime
from pathlib import Path

from django.conf import settings
from django.core.management import call_command
from django.core.management.base import BaseCommand

from accounts.audit import record_audit_event
from accounts.models import AuditLog


class Command(BaseCommand):
    help = "Export a JSON backup snapshot of LifeLink database records to backups/."

    def add_arguments(self, parser):
        parser.add_argument(
            "--output",
            type=str,
            default="",
            help="Optional custom output file path for the JSON backup.",
        )

    def handle(self, *args, **options):
        output_arg = (options.get("output") or "").strip()
        if output_arg:
            output_path = Path(output_arg)
            output_path.parent.mkdir(parents=True, exist_ok=True)
        else:
            backup_dir = Path(settings.BASE_DIR) / "backups"
            backup_dir.mkdir(parents=True, exist_ok=True)
            timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            output_path = backup_dir / f"lifelink_backup_{timestamp}.json"

        call_command(
            "dumpdata",
            exclude=["contenttypes", "auth.permission", "sessions", "admin.logentry"],
            natural_foreign=True,
            natural_primary=True,
            indent=2,
            output=str(output_path),
        )

        record_audit_event(
            action=AuditLog.ActionType.BACKUP_CREATED,
            target_model="Database",
            target_id=os.path.basename(output_path),
            details=f"Database JSON backup written to {output_path.name}.",
        )
        self.stdout.write(
            self.style.SUCCESS(f"Database backup written to {output_path}")
        )
