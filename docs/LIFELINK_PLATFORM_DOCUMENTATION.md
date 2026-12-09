# LifeLink Blood Bank Management & Intelligent Coordination Platform Documentation

## 1. Platform Overview

**LifeLink** is a Django-based multi-role blood bank management and coordination platform backed by **MySQL (XAMPP)** and supplemented with a SQLite test mode (`DB_ENGINE=sqlite`). It connects four roles cleanly without mixing role experiences:

1. **Administrator** (`/lifelink-admin/` custom admin dashboard; `/admin/` retained for maintenance)
2. **Individual – Patient & Donor** (`/accounts/dashboard/`, `/patients/`, `/donors/`)
3. **Hospital** (`/hospitals/`)
4. **AI Assistant & Public Portal** (`/`, `/api/ai/`)

---

## 2. Implemented Phases Summary (Phases 1–10)

- **Phase 1 — Patient Portal & Blood Request Submission**:
  - Patient dashboard statistics (`total`, `pending`, `approved`, `fulfilled`), request submission (`BloodRequestForm`), lifecycle tracking (`Pending -> Under Review -> Approved -> Fulfilled`, plus `Rejected` and `Cancelled`), eligible pending cancellation, and verified hospital stock discovery.
- **Phase 2 — Hospital Portal & Inventory Management**:
  - Hospital verification status gating, dashboard metrics (`total inventory`, `available units`, `low-stock`, `expiring`), batch CRUD with server-side validation, testing/quarantine/discard workflows, and hospital-isolated blood request management.
- **Phase 3 — Donor Self-Service & Donation History**:
  - Donor profile & availability toggle, location-sharing consent, configurable medical eligibility rules (`donors/eligibility.py` covering donation types & deferral intervals), and verified donation history (`DonationRecord`).
- **Phase 4 — Unified Notifications & Email Integration**:
  - Role-filtered in-app inbox (`notifications/`), unread count context processor, mark-read / mark-all-read, and environment-configured email notifications (`send_notification_email`).
- **Phase 5 — Inventory Allocation & Fulfillment**:
  - Transactional stock reservation and clinical crossmatch-gated issuance (`inventory/services.py` using `transaction.atomic()` and `select_for_update()`), component-specific compatibility rules (`inventory/compatibility.py`), multi-batch partial fulfillment, reservation expiry release, and immutable stock ledger (`StockAdjustmentLog`).
- **Phase 6 — Nearby Hospital & Donor Finder**:
  - MapLibre integration with Haversine distance sorting, blood-group and component filtering for verified hospitals, and privacy-respecting consent-gated eligible donor alerts (`DonorAlert`).
- **Phase 7 — Emergency Blood Request Broadcasting**:
  - Dedicated emergency command center (`EmergencyBroadcast`, `EmergencyActivityLog`), escalation workflow, anti-spam notification cooldowns, hospital/donor response tracking, and prominent dashboard emergency surfacing.
- **Phase 8 — AI Blood Demand Prediction & Analytics**:
  - Separate historical forecasting service (`ai_assistant/services/demand_forecast.py`) computing blood group & component trends, shortage risk classification, replenishment guidance, and automated admin shortage alerts while keeping Gemini conversational Q&A isolated in `/api/ai/`.
- **Phase 9 — Camps, Appointments, QR Verification, Rewards & Transfers**:
  - Blood donation camps & donor camp registration (`DonationCamp`, `CampRegistration`), time-slot booking & cancellation (`DonationAppointment`), QR-backed verification tokens (`DonationRecord.verification_token`), privacy-controlled milestones/badges/leaderboard, hospital-to-hospital stock transfers (`BloodStockTransfer`), and configurable critical stock threshold alerts (`evaluate_and_dispatch_critical_stock_alerts`).
- **Phase 10 — Security Audit, Multilingual (`en`/`ml`), PWA Support & Production Readiness**:
  - **Security Headers & Cookies**: `X_FRAME_OPTIONS = "DENY"`, `SECURE_CONTENT_TYPE_NOSNIFF = True`, `SECURE_REFERRER_POLICY = "same-origin"`, `SESSION_COOKIE_HTTPONLY = True`, and configurable `CSRF_TRUSTED_ORIGINS`.
  - **Protected Hospital Certificates**: Authenticated download/view endpoint (`/lifelink-admin/hospitals/<hospital_id>/certificate/`) restricted strictly to staff admins or the owning hospital user (`403 Forbidden` otherwise), validated within `MEDIA_ROOT`, and audit-logged.
  - **Rate Limiting**: Cache-backed fixed-window rate limiter (`accounts/rate_limit.py`) returning HTTP `429` on excessive failed login attempts (`RoleBasedLoginView`) and excessive `/api/ai/` chat requests (`chat_api`).
  - **Immutable Security & Operational Audit Trail**: `AuditLog` model (`accounts/models.py`, migration `accounts.0003_auditlog`), helper (`accounts/audit.py`), read-only searchable admin viewer (`/lifelink-admin/audit-logs/`), logging logins, rate limits, password resets, hospital verification/rejection, certificate access, stock allocation/issue, stock transfers, and backups.
  - **Password Reset Flow**: Custom styled views and templates (`/accounts/password-reset/`, `/accounts/password-reset/done/`, `/accounts/reset/<uidb64>/<token>/`, `/accounts/reset/done/`).
  - **Database Backup Utility**: Management command `python manage.py backup_database [--output PATH]` exporting clean JSON snapshots to `backups/` (ignored in `.gitignore`) and wired into Admin Settings.
  - **Multilingual UI (`en` / `ml`) & PWA Support**: Session-based English & Malayalam switcher via `/i18n/setlang/` + `accounts.i18n.bilingual_ui`, web app manifest (`/manifest.json`), static-only service worker (`/sw.js`) avoiding caching of authenticated/API routes, and offline fallback (`/offline/`).

---

## 3. Core Models Across Apps

- **`accounts`**: `User` (roles: `ADMIN`, `INDIVIDUAL`, `HOSPITAL`), `AuditLog`
- **`hospitals`**: `HospitalProfile`, `DonationCamp`, `CampRegistration`
- **`patients`**: `PatientProfile`
- **`donors`**: `DonorProfile`, `DonationRecord`, `DonorAlert`, `DonationAppointment`
- **`inventory`**: `BloodInventory`, `InventoryAllocation`, `StockAdjustmentLog`, `BloodStockTransfer`
- **`requests_app`**: `BloodRequest`, `EmergencyBroadcast`, `EmergencyActivityLog`
- **`notifications`**: `Notification`

---

## 4. Key Phase 10 Routes

| URL Pattern | Route Name | Purpose / Access Control |
|---|---|---|
| `/accounts/password-reset/` | `password_reset` | Audited password reset request |
| `/accounts/password-reset/done/` | `password_reset_done` | Password reset dispatched confirmation |
| `/accounts/reset/<uidb64>/<token>/` | `password_reset_confirm` | Tokenized new password form |
| `/accounts/reset/done/` | `password_reset_complete` | Password reset completion confirmation |
| `/lifelink-admin/hospitals/<hospital_id>/certificate/` | `hospital_certificate_download` | Protected hospital registration certificate (`ADMIN` staff or owning `HOSPITAL`) |
| `/lifelink-admin/audit-logs/` | `audit_logs` | Searchable & action-filterable audit trail (`ADMIN` staff only) |
| `/i18n/setlang/` | `set_language` | Switch UI language between English (`en`) and Malayalam (`ml`) |
| `/manifest.json` | `pwa_manifest` | Installable PWA manifest |
| `/sw.js` | `pwa_service_worker` | Root-scoped service worker caching public static assets & `/offline/` only |
| `/offline/` | `pwa_offline` | Offline PWA fallback view |

---

## 5. Migrations Summary

Latest migrations verified applied on both MySQL and SQLite:
- `accounts`: `0001_initial`, `0002_alter_user_role`, `0003_auditlog`
- `donors`: `0001_initial` through `0005_donationrecord_verification_token_and_more`
- `hospitals`: `0001_initial`, `0002_hospitalprofile_latitude_hospitalprofile_longitude_and_more`
- `inventory`: `0001_initial`, `0002_bloodinventory_units_reserved_inventoryallocation_and_more`, `0003_bloodstocktransfer`
- `notifications`: `0001_initial`, `0002_alter_notification_notification_type`
- `patients`: `0001_initial`, `0002_patientprofile_latitude_patientprofile_longitude`
- `requests_app`: `0001_initial`, `0002_bloodrequest_additional_info`, `0003_emergencybroadcast_emergencyactivitylog_and_more`

---

## 6. Environment Configuration & Production Notes

Sensitive configuration values must be provided via environment variables / `.env` and never committed:
- `SECRET_KEY`
- `DEBUG` (`False` in HTTPS production)
- `ALLOWED_HOSTS`, `CSRF_TRUSTED_ORIGINS`
- `DB_ENGINE`, `DB_NAME`, `DB_USER`, `DB_PASSWORD`, `DB_HOST`, `DB_PORT`
- `GEMINI_API_KEY`
- `EMAIL_BACKEND`, `EMAIL_HOST`, `EMAIL_PORT`, `EMAIL_HOST_USER`, `EMAIL_HOST_PASSWORD`, `DEFAULT_FROM_EMAIL`
- `LIFELINK_LOGIN_RATE_LIMIT`, `LIFELINK_LOGIN_RATE_WINDOW_SECONDS`
- `LIFELINK_AI_RATE_LIMIT`, `LIFELINK_AI_RATE_WINDOW_SECONDS`

**Known Environment Notes**:
- Local XAMPP MySQL (`10.11.11-MariaDB`) does not include populated MySQL timezone tables; admin views avoid MySQL `CONVERT_TZ` dependencies (e.g., `notifications/admin.py` omits `date_hierarchy` on `DateTimeField`).
- `gettext` / `msgfmt.exe` is not required on Windows because English/Malayalam UI dictionaries are served via `accounts.i18n.bilingual_ui` integrated with Django's `LocaleMiddleware` and `/i18n/setlang/`.
