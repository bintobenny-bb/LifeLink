# LifeLink – Master Development Tracker

> **Purpose:** Authoritative living engineering tracker verifying every module against actual repository code and test execution across Phases 1–16.

---

## 1. Project Overview

**LifeLink** is a Django 6.1 Blood Bank Management & Coordination Platform serving four roles:
- **Administrator** (`/lifelink-admin/` custom operations console; `/admin/` retained as internal maintenance interface)
- **Individual (Patient & Donor)** (`/accounts/dashboard/`, `/patients/`, `/donors/`)
- **Hospital** (`/hospitals/`)
- **Public Portal & AI Assistant** (`/`, `/api/ai/`)

Primary runtime DB: **MySQL / MariaDB 10.11.11 (XAMPP)** on port `3307`; secondary CI/test DB: **SQLite** (`DB_ENGINE=sqlite`).

---

## 2. Verified Existing Architecture

| Django App | Core Models | Primary Responsibilities |
|---|---|---|
| `accounts` | `User`, `AuditLog` | Custom role-based auth (`ADMIN`, `INDIVIDUAL`, `HOSPITAL`), login/AI cache rate limiting, audit trail, password reset UI, `en`/`ml` context processor (`bilingual_ui`), JSON `backup_database` command. |
| `patients` | `PatientProfile` | Patient onboarding, request dashboard, submission, tracking, eligible pending cancellation, Haversine verified-hospital discovery (`patients/services.py`). |
| `donors` | `DonorProfile`, `DonationRecord`, `DonorAlert`, `DonationCamp`, `CampRegistration`, `DonationAppointment` | Eligibility calculation (`donors/eligibility.py`), consent-guarded nearby alerts (`donors/services.py`), milestone badges & opt-in leaderboard (`donors/recognition.py`), camp registration, slot appointments, certificate HTML & token verification. |
| `hospitals` | `HospitalProfile` | Hospital verification gating (`PENDING`/`VERIFIED`/`REJECTED`), hospital-scoped batch CRUD, request management, reservation/issuance UI, camp & appointment management, donor finder & alerts, stock transfers. |
| `inventory` | `BloodInventory`, `InventoryAllocation`, `StockAdjustmentLog`, `BloodStockTransfer` | Server-side availability validation, component ABO/Rh compatibility (`inventory/compatibility.py`), `select_for_update()` reservation/issue (`inventory/services.py`), inter-hospital transfers & critical threshold alerts (`inventory/transfers.py`). |
| `requests_app` | `BloodRequest`, `EmergencyBroadcast`, `EmergencyHospitalTarget`, `EmergencyActivityLog` | Blood requests (`LL-*`), 25/75/200 km tiered emergency broadcasting, anti-spam waves, hospital acceptance tracking. |
| `notifications` | `Notification` | Per-recipient inbox isolation, role-filtered notification categories, unread badge context processor, env-configured SMTP/console email dispatch. |
| `ai_assistant` | *(uses `BloodInventory`, `BloodRequest`)* | Rate-limited Gemini Q&A endpoint (`/api/ai/chat/`), historical weighted moving average + backtest demand forecasting (`demand_forecast.py`). |
| `config` | *(orchestrator)* | Root URL routing, custom `/lifelink-admin/` views, protected certificate streaming (`hospital_certificate_download`), `/lifelink-admin/audit-logs/`, `/manifest.json`, `/sw.js`, `/offline/`. |

---

## 3. Code-Verified Baseline Audit vs. 101-Test Baseline

- **Baseline Verification:** `python manage.py check` = `0` issues; `makemigrations --check --dry-run` = `No changes detected`; SQLite suite = **101/101 OK (`10.411s`)**; MySQL suite = **101/101 OK**.
- **Audit Statuses (`IMPLEMENTED` / `PARTIALLY IMPLEMENTED` / `NOT IMPLEMENTED` / `NEEDS VERIFICATION`):**

| Feature / Area | Audit Status | Verified Evidence & Discrepancies Found |
|---|---|---|
| Custom Admin Dashboard & Role Routing | **IMPLEMENTED** | `/lifelink-admin/` enforces `staff_admin_required`; zero unintended `/admin/` links in portals or CRUD modules. |
| Patient Portal & Request Lifecycle | **IMPLEMENTED** | Request lifecycle, cancellation, & hospital discovery work; Phase 11.1 fixed `patients/services.py` to subtract `units_reserved`. |
| AI Assistant & Demand Forecasting | **PARTIALLY IMPLEMENTED** | Backtested MAE/RMSE forecast (`demand_forecast.py`) and live stock context (`inventory_service.py`) both subtract `units_reserved`, and `GEMINI_MODEL_NAME` + `check_gemini_availability()` are configurable (Phase 11.4); live Gemini API call in production still requires real API key verification (**NEEDS VERIFICATION**). |
| Inventory Reservation, Issuance & Transfers | **IMPLEMENTED** | Two-phase `select_for_update()` reservation + crossmatch-gated issuance + post-reservation expiry/quarantine/reactive re-checks + atomic hospital stock transfers + unreserved dashboard KPIs verified by tests. |
| Certificate QR Verification | **IMPLEMENTED** | Upgraded `donors/recognition.py` (`build_qr_svg` / `build_verification_qr_svg`) to ISO/IEC 18004 `qrcode.image.svg.SvgPathImage` alongside HMAC/token validation (`Phase 11.3`). |
| Donation Record Hospital Intake & Staff RBAC | **IMPLEMENTED** | `HospitalStaffMembership` supports 5 role-scoped hospital roles (`HOSPITAL_ADMIN`, `MEDICAL_OFFICER`, `LAB_TECHNICIAN`, `ISSUE_OFFICER`, `CAMP_COORDINATOR`) with backend RBAC (`hospitals/permissions.py`); `/hospitals/donations/` handles donor intake, appointment/camp conversion (`OneToOneField` dedupe), and Medical Officer/Admin verification/rejection/deferral with auto certificates & deduplicated notifications without altering `BloodInventory`. (`Phase 12`) |
| Unit-Level Traceability & Component Split | **IMPLEMENTED** | Serialized `BloodUnit` (`unit_code`, `public_tracking_token`, `parent_unit`) & immutable append-only `UnitEvent` ledger integrated with `BloodInventory` batches, Whole Blood separation (`RED_CELLS`/`PLASMA`/`PLATELETS`/`CRYOPRECIPITATE`), ISO QR labels, privacy-preserving public `/units/track/<token>/` timeline, patient request timeline, transfer sync, and anonymized donor thank-you notifications (`Phase 13`). |
| TTI Assay Panel, Wastage Governance & Reconciliation | **IMPLEMENTED** | `TTIScreeningPanel` (5-marker HIV/HBsAg/HCV/Syphilis/Malaria, assay method, reagent lot, timestamp, `screened_by`, auto-quarantine of reactive units/batches), `WastageRecord` (mandatory reasons, second-person witness sign-off enforcing `witness != recorded_by`), `run_hospital_stock_reconciliation` (missing/duplicate/mismatched detection + 7-day expiry warnings), and NBTC monthly CSV export `/hospitals/quality/nbtc-export/` (`Phase 14`). |
| Scheduled Maintenance Commands | **IMPLEMENTED** | Idempotent management commands `monitor_blood_expiry`, `cleanup_expired_reservations`, `send_appointment_reminders`, and `check_critical_stock_alerts` implemented and wrapped in Celery + Redis beat tasks (`config/celery.py`, `config/tasks.py`) with `CELERY_BEAT_SCHEDULE` (`Phase 11.6` / `Phase 16`). |
| Shared Cache, WSGI & Static Serving | **IMPLEMENTED** | Configured `WhiteNoiseMiddleware` + `CompressedStaticFilesStorage` (`DEBUG=False`), env-selectable `RedisCache`/`DatabaseCache`/`LocMemCache`, `waitress` & `gunicorn` dependencies in `requirements.txt` (`Phase 11.2 / 11.5`). |
| Multilingual Support (`en`/`ml`) & PWA | **IMPLEMENTED** | `/i18n/setlang/` & `accounts/i18n.py` (`ll_text` + `get_localized_notification_text`) across public + inner portals, `192x192` & `512x512` PNG icons in `/manifest.json` & `/sw.js`, and offline emergency helpline directory on `/offline/` (`Phase 16`). |
| Donor Credit Wallet & Family Links | **IMPLEMENTED** | Immutable `CreditTransaction` ledger (`EARNED`/`REDEEMED`/`EXPIRED`/`REVERSED`), automatic non-monetary credit awards on verified donations (`hospitals/donation_services.py`), duplicate-credit prevention, expiry & audited admin reversals (`/lifelink-admin/wallet/`), donor wallet UI (`/donors/wallet/`), and mutually consented + hospital-verified `FamilyLink` workflows across donor/patient/hospital portals with VNRBD non-monetary safeguards (`Phase 15`). |
| SMS/WhatsApp, Stock Map & REST API v1 | **IMPLEMENTED** | Consent-gated SMS/WhatsApp channel dispatcher (`notifications/channels.py`, `CommunicationDispatchLog`, `sms_opt_in`/`whatsapp_opt_in`), MapLibre unreserved stock + route-aware distance/ETA (`patients/services.py`), and hospital-scoped `/api/v1/` HIS/LIMS REST API (`hospitals/api_v1.py`, `HospitalAPIKey`, `/hospitals/api-keys/`) (`Phase 16`). |

---

## 4. Complete Phase 11–16 Checklist

### Phase 11 – Data Integrity & Infrastructure (`COMPLETED`)
- [x] **11.1** Fix reserved-stock calculation (`units_available - units_reserved`) in `patients/services.py`, `ai_assistant/services/inventory_service.py`, `hospitals/views.py`, and `config/views.py` + regression tests
- [x] **11.2** Install `qrcode>=8.0,<9`, `whitenoise>=6.8,<7`, `waitress>=3.0,<4` cleanly in `.venv` & update `requirements.txt` (including Linux `gunicorn` marker)
- [x] **11.3** Replace synthetic QR SVG in `donors/recognition.py` with genuine ISO/IEC 18004 `qrcode` (`SvgPathImage`) + verification test
- [x] **11.4** Make Gemini model configurable (`GEMINI_MODEL_NAME`), add model availability check helper (`check_gemini_availability`) + Admin Settings UI check
- [x] **11.5** Configure shared-cache option in `config/settings.py` (env-driven `DatabaseCache` / `RedisCache` with `LocMemCache` fallback for tests/dev) and `WhiteNoiseMiddleware`
- [x] **11.6** Add scheduled maintenance management commands (`monitor_blood_expiry`, `cleanup_expired_reservations`, `send_appointment_reminders`, `check_critical_stock_alerts`) + tests

### Phase 12 – Hospital Staff & Donation Management (`COMPLETED`)
- [x] `HospitalStaffMembership` model (roles: `HOSPITAL_ADMIN`, `MEDICAL_OFFICER`, `LAB_TECHNICIAN`, `ISSUE_OFFICER`, `CAMP_COORDINATOR`) + backend RBAC (`hospitals/permissions.py`)
- [x] Hospital staff management dashboard & CRUD (`/hospitals/staff/`) with `AuditLog` tracking
- [x] Hospital donation intake, verification, rejection & deferral workflow (`/hospitals/donations/`)
- [x] Appointment-to-donation & camp-attendance-to-donation conversion with DB `OneToOneField` duplicate prevention
- [x] Automatic verified donation certificate (Phase 11 ISO QR) & deduplicated donor notifications

### Phase 13 – Blood Unit Journey Tracker (`Module K`) (`COMPLETED`)
- [x] `BloodUnit` & immutable `UnitEvent` models linked to `BloodInventory` & `DonationRecord` (`inventory.0004_bloodunit_unitevent`)
- [x] Whole Blood -> `RED_CELLS` / `PLASMA` / `PLATELETS` / `CRYOPRECIPITATE` parent–child separation & stock sync (`inventory/unit_tracker.py`)
- [x] Real ISO QR generation per unit + privacy-preserving `/units/track/<token>/` page + patient timeline
- [x] Integration with allocation, hospital transfers, transfusion confirmation & anonymized donor thank-you notifications

### Phase 14 – Clinical Quality & Safety (`COMPLETED`)
- [x] Detailed TTI screening (`TTIScreeningPanel`: HIV, HBsAg, HCV, Syphilis, Malaria, assay method, reagent lot, dual auth, auto-quarantine)
- [x] Structured `WastageRecord` with mandatory reasons & second-person disposal sign-off (`witness != recorded_by`)
- [x] Physical vs digital reconciliation (missing/duplicate/mismatched detection) & 7-day expiry warning sweep
- [x] Hospital compliance & NBTC monthly CSV reports (`/hospitals/quality/nbtc-export/`)

### Phase 15 – Donor Recognition Wallet & Family Links (`Module L`) (`COMPLETED`)
- [x] Immutable `CreditTransaction` ledger with duplicate-credit prevention, expiry, reversals & audit history (`/lifelink-admin/wallet/`, `/donors/wallet/`)
- [x] Consented `FamilyLink` (donor + patient consent + hospital verification + revocation across `/donors/wallet/`, `/patients/family-links/`, `/hospitals/family-links/`)
- [x] Non-monetary safeguard enforcement (never gates blood access/emergency priority) + Indian VNRBD compliance notice

### Phase 16 – Automation & Integrations (`COMPLETED`)
- [x] Celery + Redis beat tasks (`config/celery.py`, `config/tasks.py`) for expiry, reservations, reminders, critical stock & AI alerts
- [x] Pluggable SMS / WhatsApp emergency alerts (`notifications/channels.py`, `CommunicationDispatchLog`) with `contact_consent` & `sms_opt_in`/`whatsapp_opt_in` gating
- [x] MapLibre verified unreserved stock visualization & route-aware distance/ETA matching (`patients/services.py`, `hospital_discovery.html`)
- [x] Malayalam (`ml`) UI & notification templates (`accounts/i18n.py`), `192x192`/`512x512` PWA icons, offline helplines (`/offline/`), and `/api/v1/` versioned Hospital LIMS/HIS REST API (`HospitalAPIKey`, `hospitals/api_v1.py`)

---

## 5. Production-Readiness Checklist
- [x] `SECRET_KEY`, `GEMINI_API_KEY`, DB & email secrets externalized in `.env`
- [x] `X_FRAME_OPTIONS = "DENY"`, `SECURE_CONTENT_TYPE_NOSNIFF`, `SECURE_REFERRER_POLICY`, `SESSION_COOKIE_HTTPONLY`
- [x] HTTPS flags (`SECURE_SSL_REDIRECT`, `SESSION_COOKIE_SECURE`, `CSRF_COOKIE_SECURE`, `SECURE_HSTS_SECONDS`) enabled automatically when `DEBUG=False`
- [x] Protected hospital certificate route (`/lifelink-admin/hospitals/<id>/certificate/`) + `AuditLog`
- [x] JSON backup (`backup_database`) + verified `loaddata` restore round-trip
- [x] Shared multi-worker cache (`Redis` / `DatabaseCache`) configured for production (Phase 11.5)
- [x] Static serving middleware (`WhiteNoise`) + WSGI dependencies (`waitress`/`gunicorn`) configured (Phase 11.2 / 11.5)
- [ ] Production `DEBUG=False`, TLS proxy, off-site automated backups & SMTP credentials provisioned (Ops / Pre-Launch)
- [ ] Legal/SBTC written sign-off before enabling any donor credit fee-waiver/redemption rules (Regulatory Gate)

---

## 6. Dependencies Between Features
1. **Phase 11 (Unreserved stock, genuine QR, shared cache, scheduled commands)** -> Foundation for Phase 12–16 accuracy & deployment.
2. **Phase 12 (`HospitalStaffMembership` & Hospital `DonationRecord` verification)** -> Prerequisite for Phase 13 (`BloodUnit` creation & accountable actors) and Phase 15 (`CreditTransaction` awards on verified donations).
3. **Phase 13 (`BloodUnit` + `UnitEvent`)** -> Prerequisite for Phase 14 unit-level TTI panels, physical reconciliation, and wastage/disposal witness verification.

---

## 7. Completed Implementations (Baseline + Phase 11)
- **Phases 1–10** (Patient portal, Hospital inventory & request portal, Donor eligibility/history/camps/appointments/QR verification, Unified notification + email system, Transactional allocation/issuance, MapLibre Haversine finder, Emergency 3-tier broadcasting, AI statistical forecasting, Recognition milestones & hospital transfers, Security hardening, `AuditLog`, Password Reset, `en`/`ml` header switcher, PWA shell, JSON backup/restore).
- **Phase 11** (Unreserved stock parity across Discovery/AI/Hospital/Admin, ISO/IEC 18004 `qrcode` SVG certificates, configurable `GEMINI_MODEL_NAME` + live availability diagnostic, `WhiteNoise` static middleware + `waitress`/`gunicorn`, shared `DatabaseCache`/`RedisCache` configuration, 4 scheduled maintenance management commands).

- **Phase 12** (`HospitalStaffMembership` 5-role hospital RBAC, staff management `/hospitals/staff/`, donation intake & verification `/hospitals/donations/`, completed-appointment & attended-camp conversions, auto certificates & deduplicated notifications without altering `BloodInventory`).

- **Phase 13** (Module K `BloodUnit` & immutable `UnitEvent`, Whole Blood component separation, `BloodInventory` synchronization, ISO QR unit labels, privacy-preserving public `/units/track/<token>/` timeline, patient request journey timeline, allocation/transfer/transfusion hooks, and anonymized donor thank-you notifications).

- **Phase 14** (`TTIScreeningPanel` 5-marker lab assay panel with auto-quarantine, `WastageRecord` with dual-person witness disposal verification, `run_hospital_stock_reconciliation` for missing/duplicate/mismatched unit detection & 7-day expiry warnings, and `build_nbtc_monthly_summary` + `/hospitals/quality/nbtc-export/` CSV report).

- **Phase 15** (Module L `CreditTransaction` immutable non-monetary ledger, automatic credits on verified donations, expiry & audited reversals, `/donors/wallet/` & `/lifelink-admin/wallet/`, mutually consented `FamilyLink` with hospital verification & revocation across `/patients/family-links/` and `/hospitals/family-links/`, and Indian VNRBD non-monetary safeguards).

- **Phase 16** (Celery + Redis beat automation `config/celery.py` & `config/tasks.py`, consent-gated SMS/WhatsApp `notifications/channels.py` & `CommunicationDispatchLog`, MapLibre unreserved stock + route-aware ETA matching, Malayalam `ml` portal/notification localization, `192x192`/`512x512` PWA icons + `/offline/` helplines, and `/api/v1/` versioned HIS/LIMS REST API with `HospitalAPIKey`).

## 8. Partially Completed Implementations
- Live production Gemini API health verification (`check_gemini_availability()` ready; requires production API call under valid billing/quota).

## 9. Pending Implementations
- Pre-launch Ops & Legal sign-off items in Section 5 (`DEBUG=False` TLS proxy, off-site automated backups, SMTP credentials, and SBTC/legal review before enabling any future wallet redemption rules).

## 10. Test Results Log
- **Baseline Pre-Phase-11 (SQLite / MySQL):** `101/101 tests passed`.
- **Post-Phase-11 Verification (SQLite / MySQL):** `106/106 tests passed`.
- **Post-Phase-12 Verification (SQLite / MySQL):** `109/109 tests passed`.
- **Post-Phase-13 Verification (SQLite):** `manage.py check` (0 issues), `makemigrations --check --dry-run` (No changes), `manage.py test -v 2` = **111/111 tests passed (`10.196s`)**.
- **Post-Phase-13 Verification (MySQL 10.11.11-MariaDB):** `manage.py test --noinput -v 2` = **111/111 tests passed (`15.731s`)**.
- **Post-Phase-14 Verification (SQLite):** `manage.py check` (0 issues), `makemigrations --check --dry-run` (No changes), `manage.py test -v 2` = **113/113 tests passed (`6.458s`)**.
- **Post-Phase-14 Verification (MySQL 10.11.11-MariaDB):** `manage.py check` (0 issues), `manage.py migrate --check` (OK), `manage.py test --noinput -v 2` = **113/113 tests passed (`15.193s`)**.
- **Post-Phase-15 Verification (SQLite):** `manage.py check` (0 issues), `makemigrations --check --dry-run` (No changes), `manage.py test -v 2` = **115/115 tests passed (`7.096s`)**.
- **Post-Phase-15 Verification (MySQL 10.11.11-MariaDB):** `manage.py check` (0 issues), `manage.py migrate --check` (OK), `manage.py test --noinput -v 2` = **115/115 tests passed (`13.556s`)**.
- **Post-Phase-16 Verification (SQLite):** `manage.py check` (0 issues), `makemigrations --check --dry-run` (No changes), `manage.py test -v 2` = **119/119 tests passed (`15.599s`)**.
- **Post-Phase-16 Verification (MySQL 10.11.11-MariaDB):** `manage.py test --noinput -v 2` = **119/119 tests passed (`26.752s`)**.
- **Post-Phase-17 Verification (SQLite):** `manage.py check` (0 issues), `makemigrations --check --dry-run` (No changes), `manage.py test -v 2` = **125/125 tests passed (`19.124s`)**.
- **Post-Phase-17 Verification (MySQL 10.11.11-MariaDB):** `manage.py test --noinput -v 2` = **125/125 tests passed (`24.614s`)**.
- **Post-Phase-18 Staging Validation:** `manage.py check --deploy` (`DEBUG=false`) = **0 issues**, `makemigrations --check --dry-run` = **No changes**, Waitress WSGI HTTP smoke test = **PASS**, Gemini `check_gemini_availability()` = **Reachable (`models/gemini-2.5-flash`)**, SQLite = **125/125 (`9.694s`)**, MySQL = **125/125 (`20.553s`)**.
- **Post-Phase-23 UI/UX Revamp (`ui/premium-redesign`):** `collectstatic` + `check --deploy` = **0 issues**, `makemigrations --check --dry-run` = **No changes**, SQLite = **125/125 (`10.863s`)**, MySQL = **125/125 (`20.448s`)**.

## 11. Known Bugs
1. **Test fixture naive datetime warning:** `PatientPortalPhaseOneTests` / `FinalIntegrationAuditTests` passes naive date string to `BloodRequest.required_by` (`DateTimeField`), emitting Django `RuntimeWarning`. *(Non-blocking)*
2. *(Resolved in Phase 11)* Reserved stock over-reporting across discovery/AI/dashboards.
3. *(Resolved in Phase 11)* Synthetic non-ISO QR pattern on certificates.

## 12. Technical Decisions
- Keep `BloodInventory` as the single authoritative stock pool ledger; Module K `BloodUnit` links via `ForeignKey(BloodInventory)` and synchronizes with `BloodInventory` inside atomic transactions rather than duplicating stock counters.
- Implement Phase 11 maintenance automations first as idempotent Django management commands (zero extra daemon dependencies on Windows/XAMPP) ready for Celery/cron wrappers in Phase 16.
- Add `DatabaseCache` + optional `REDIS_URL` support in `CACHES` alongside `LocMemCache` default for unit tests so multi-worker deployments share rate-limit state immediately even before provisioning Redis.
- Treat Module L strictly as non-monetary VNRBD recognition credits under Indian MoHFW/NACO/NBTC rules until written SBTC/legal review approves any external benefits.

## 13. Important Files Modified
- Created: `LIFELINK_MASTER_DEVELOPMENT_TRACKER.md`, `inventory/management/commands/monitor_blood_expiry.py`, `inventory/management/commands/cleanup_expired_reservations.py`, `inventory/management/commands/check_critical_stock_alerts.py`, `donors/management/commands/send_appointment_reminders.py`
- Updated: `patients/services.py`, `ai_assistant/services/inventory_service.py`, `ai_assistant/services/gemini_service.py`, `hospitals/views.py`, `config/views.py`, `config/settings.py`, `donors/recognition.py`, `templates/admin_dashboard/settings.html`, `requirements.txt`, `.env.example`, `inventory/tests.py`, `donors/tests.py`, `ai_assistant/tests.py`

- Created (Phase 12): `hospitals/permissions.py`, `hospitals/context_processors.py`, `hospitals/donation_services.py`, `hospitals/migrations/0003_hospitalstaffmembership.py`, `donors/migrations/0006_donationrecord_appointment_and_more.py`, `accounts/migrations/0004_alter_auditlog_action.py`, `templates/hospitals/staff_list.html`, `templates/hospitals/staff_form.html`, `templates/hospitals/donation_list.html`, `templates/hospitals/donation_intake.html`, `templates/hospitals/donation_detail.html`
- Updated (Phase 12): `accounts/models.py`, `hospitals/models.py`, `donors/models.py`, `hospitals/forms.py`, `hospitals/views.py`, `hospitals/urls.py`, `donors/views.py`, `config/settings.py`, `templates/hospitals/_portal_sidebar.html`, `templates/hospitals/dashboard.html`, `templates/hospitals/appointments.html`, `templates/hospitals/camp_detail.html`, `hospitals/tests.py`, `accounts/tests.py`

- Created (Phase 13): `inventory/unit_tracker.py`, `inventory/migrations/0004_bloodunit_unitevent.py`, `templates/inventory/public_unit_journey.html`, `templates/hospitals/unit_list.html`, `templates/hospitals/unit_detail.html`
- Updated (Phase 13): `inventory/models.py`, `inventory/admin.py`, `inventory/services.py`, `inventory/transfers.py`, `inventory/views.py`, `patients/views.py`, `hospitals/views.py`, `hospitals/urls.py`, `config/urls.py`, `templates/hospitals/_portal_sidebar.html`, `templates/hospitals/donation_detail.html`, `templates/patients/request_detail.html`, `inventory/tests.py`, `accounts/tests.py`

- Created (Phase 14): `inventory/clinical_quality.py`, `inventory/migrations/0005_ttiscreeningpanel_wastagerecord.py`, `accounts/migrations/0005_alter_auditlog_action.py`, `templates/hospitals/clinical_quality.html`
- Updated (Phase 14): `accounts/models.py`, `inventory/models.py`, `inventory/admin.py`, `hospitals/views.py`, `hospitals/urls.py`, `templates/hospitals/_portal_sidebar.html`, `inventory/tests.py`, `accounts/tests.py`

- Created (Phase 15): `donors/wallet.py`, `donors/migrations/0007_credittransaction_familylink.py`, `accounts/migrations/0006_alter_auditlog_action.py`, `templates/donors/wallet.html`, `templates/patients/family_links.html`, `templates/hospitals/family_links.html`, `templates/admin_dashboard/wallet_audit.html`
- Updated (Phase 15): `accounts/models.py`, `donors/models.py`, `donors/admin.py`, `donors/views.py`, `donors/urls.py`, `hospitals/donation_services.py`, `hospitals/views.py`, `hospitals/urls.py`, `patients/views.py`, `patients/urls.py`, `config/views.py`, `config/urls.py`, `templates/donors/_portal_sidebar.html`, `templates/patients/_portal_sidebar.html`, `templates/hospitals/_portal_sidebar.html`, `templates/admin_dashboard/_sidebar.html`, `donors/tests.py`, `accounts/tests.py`

- Created (Phase 16): `config/celery.py`, `config/tasks.py`, `notifications/channels.py`, `notifications/migrations/0003_communicationdispatchlog.py`, `donors/migrations/0008_donorprofile_sms_opt_in_donorprofile_whatsapp_opt_in.py`, `hospitals/migrations/0004_hospitalapikey.py`, `accounts/migrations/0007_alter_auditlog_action.py`, `hospitals/api_v1.py`, `hospitals/api_urls.py`, `templates/hospitals/api_keys.html`, `static/icons/lifelink-192.png`, `static/icons/lifelink-512.png`
- Updated (Phase 16): `requirements.txt`, `.env.example`, `config/__init__.py`, `config/settings.py`, `config/urls.py`, `config/views.py`, `accounts/models.py`, `accounts/i18n.py`, `donors/models.py`, `donors/forms.py`, `donors/services.py`, `notifications/models.py`, `patients/services.py`, `patients/views.py`, `hospitals/models.py`, `hospitals/views.py`, `hospitals/urls.py`, `templates/offline.html`, `templates/patients/hospital_discovery.html`, `templates/donors/_portal_sidebar.html`, `templates/patients/_portal_sidebar.html`, `templates/hospitals/_portal_sidebar.html`, `hospitals/tests.py`, `accounts/tests.py`

## 14. Current Development Phase
**Phases 11–18 Complete** *(Verdict: Staging Ready With Limitations — awaiting target host Redis/Celery daemons & clinical/legal SOP sign-off)*

## 15. Exact Next Steps
1. Provision staging/production `.env` (`DEBUG=False`, `TRUSTED_PROXY_IPS`, `REDIS_URL`/`CELERY_BROKER_URL`, `LIFELINK_BACKUP_ENCRYPTION_KEY`, SMTP, `GEMINI_API_KEY`) and verify live Redis + Celery Worker/Beat daemons.
2. Enforce reverse-proxy `/media/` block (`deny all`) and obtain written legal/SBTC + hospital clinical SOP sign-offs before live hospital pilot cutover.
