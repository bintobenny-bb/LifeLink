import hashlib
import os
from datetime import datetime
from pathlib import Path

from cryptography.fernet import Fernet
from django.conf import settings
from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError

from accounts.audit import record_audit_event
from accounts.models import AuditLog


class Command(BaseCommand):
    help = "Export a JSON (optionally Fernet-encrypted) backup snapshot with SHA-256 integrity."

    def add_arguments(self, parser):
        parser.add_argument(
            "--output",
            type=str,
            default="",
            help="Optional custom output file path for the backup.",
        )
        parser.add_argument(
            "--encrypt",
            action="store_true",
            help="Encrypt the backup with Fernet using LIFELINK_BACKUP_ENCRYPTION_KEY.",
        )

    def handle(self, *args, **options):
        encrypt = bool(options.get("encrypt"))
        output_arg = (options.get("output") or "").strip()
        if output_arg:
            output_path = Path(output_arg)
            output_path.parent.mkdir(parents=True, exist_ok=True)
        else:
            backup_dir = Path(settings.BASE_DIR) / "backups"
            backup_dir.mkdir(parents=True, exist_ok=True)
            timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            ext = ".json.enc" if encrypt else ".json"
            output_path = backup_dir / f"lifelink_backup_{timestamp}{ext}"

        if encrypt:
            raw_key = os.getenv("LIFELINK_BACKUP_ENCRYPTION_KEY", "").strip()
            if not raw_key:
                raise CommandError(
                    "LIFELINK_BACKUP_ENCRYPTION_KEY environment variable is required with --encrypt."
                )
            fernet = Fernet(raw_key.encode("utf-8"))
            tmp_plain = output_path.with_suffix(".tmp.json")
            try:
                call_command(
                    "dumpdata",
                    exclude=["contenttypes", "auth.permission", "sessions", "admin.logentry"],
                    natural_foreign=True,
                    natural_primary=True,
                    indent=2,
                    output=str(tmp_plain),
                )
                encrypted_bytes = fernet.encrypt(tmp_plain.read_bytes())
                output_path.write_bytes(encrypted_bytes)
            finally:
                if tmp_plain.exists():
                    tmp_plain.unlink()
        else:
            call_command(
                "dumpdata",
                exclude=["contenttypes", "auth.permission", "sessions", "admin.logentry"],
                natural_foreign=True,
                natural_primary=True,
                indent=2,
                output=str(output_path),
            )

        sha256_hex = hashlib.sha256(output_path.read_bytes()).hexdigest()
        checksum_path = Path(f"{output_path}.sha256")
        checksum_path.write_text(f"{sha256_hex}  {output_path.name}\n", encoding="utf-8")

        record_audit_event(
            action=AuditLog.ActionType.BACKUP_CREATED,
            target_model="Database",
            target_id=os.path.basename(output_path),
            details=(
                f"Database {'encrypted ' if encrypt else ''}backup written to "
                f"{output_path.name} (sha256={sha256_hex[:12]}...)."
            ),
        )
        self.stdout.write(
            self.style.SUCCESS(f"Database backup written to {output_path}")
        )
