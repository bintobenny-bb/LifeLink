# LIFELINK – DISASTER RECOVERY & BACKUP PLAN

## 1. Recovery Objectives
- **Target RPO (Recovery Point Objective):** 24 hours (daily automated encrypted snapshots; hourly binlogs/replication recommended for multi-hospital production).
- **Target RTO (Recovery Time Objective):** 2 hours on a clean staging/production host.

## 2. Automated Backup Strategy

### 2.1 Application-Level Encrypted JSON Snapshot
LifeLink provides `manage.py backup_database --encrypt`:
- Uses `cryptography.fernet.Fernet` with key from `LIFELINK_BACKUP_ENCRYPTION_KEY` (never stored in the repository or database).
- Writes an encrypted `.json.enc` snapshot plus a `.sha256` integrity checksum file.
- Records an `AuditLog.ActionType.BACKUP_CREATED` entry.

Generate a backup encryption key:
```bash
python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

Run an encrypted backup:
```bash
python manage.py backup_database --encrypt
```

### 2.2 MySQL Native Physical/Logical Backup (Production)
For large datasets (>50k rows), pair `backup_database --encrypt` with automated daily `mysqldump`:
```bash
mysqldump --single-transaction --routines --triggers -h 127.0.0.1 -P 3307 -u lifelink -p "$DB_NAME" | gzip > lifelink_mysql_$(date +%F).sql.gz
```
Encrypt with GPG or age/Fernet before off-site transfer.

## 3. Retention & Off-Site Storage Policy
- **Daily backups:** Retain 14 days locally + off-site.
- **Weekly backups:** Retain 8 weeks off-site (encrypted object storage such as S3/GCS/Azure Blob with versioning & MFA delete).
- **Monthly backups:** Retain 12 months off-site for compliance/audit retention.
- **Key Management:** Store `LIFELINK_BACKUP_ENCRYPTION_KEY` in a separate secrets manager/vault—never in the same storage bucket as the `.json.enc` files.

## 4. Integrity Verification & Isolated Restore Drill Procedure
**CRITICAL:** Never run restore drills against live production or active development databases.

1. Verify SHA-256 checksum before restoring:
   ```bash
   sha256sum -c backups/lifelink_backup_YYYYMMDD_HHMMSS.json.enc.sha256
   ```
2. Decrypt to a temporary directory on an **isolated staging database**:
   ```python
   from pathlib import Path
   import os
   from cryptography.fernet import Fernet
   raw = Path("backups/lifelink_backup.json.enc").read_bytes()
   Path("/tmp/restore.json").write_bytes(
       Fernet(os.environ["LIFELINK_BACKUP_ENCRYPTION_KEY"].encode()).decrypt(raw)
   )
   ```
3. Run migrations on the empty isolated database, flush if needed, and load:
   ```bash
   python manage.py migrate --noinput
   python manage.py loaddata /tmp/restore.json
   ```
4. Immediately delete `/tmp/restore.json` after verification.
5. Verify row counts (`User`, `BloodInventory`, `BloodUnit`, `AuditLog`) and run `python manage.py check`.

## 5. Verified Test Evidence
- Verified in `accounts.tests.FinalBackupRecoveryTransactionTests.test_encrypted_backup_checksum_and_isolated_restore_roundtrip`:
  - Encrypted `.json.enc` output does not contain plaintext user strings.
  - `.sha256` checksum matches `hashlib.sha256` digest.
  - Decrypted `loaddata` into an isolated flushed test database restores records cleanly.
