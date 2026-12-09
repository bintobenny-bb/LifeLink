# LIFELINK – COMPREHENSIVE REAL-WORLD PRODUCT EXPANSION AUDIT & FEATURE ROADMAP

> **Audit Scope & Integrity Notice:** This document reflects an empirical, code-verified audit of the existing LifeLink Django + MySQL/SQLite repository across all 10 implemented phases (101/101 tests passing on SQLite and MySQL). All classifications distinguish directly observed production capabilities from proposed enhancements. No application code, models, migrations, database records, or dependencies were modified during this audit.

---

## 1. Executive Summary

LifeLink has evolved beyond a student CRUD application into a functional, multi-role **Blood Bank Management & Coordination Platform** connecting **Administrators**, **Individuals (Patients & Donors)**, **Verified Hospitals**, and a **Gemini AI Assistant**. Transactional reservation/allocation (`select_for_update()`), emergency mobilization, appointment booking, camp management, hospital stock transfers, bilingual UI (`en`/`ml`), PWA shell support, rate limiting, and audit trails already operate over a unified schema.

However, moving from an institution-grade prototype to a **real-world clinical blood bank network (specifically compliant with Indian NBTC/NACO/SBTC standards)** reveals six foundational gaps:

1. **Lack of Unit-Level Serialization & Component Separation Traceability:** `BloodInventory` tracks pooled batch counts (`batch_number`, `units_available`, `units_reserved`), not individually barcoded/QR-tagged blood bags (`BloodUnit`) or Whole Blood component fractionation (`RBC`, `FFP`, `Platelets`, `Cryo`) with immutable lifecycle events (`UnitEvent`).
2. **Missing Hospital Donation Intake & Verification UI:** `donors.DonationRecord` exists and donors can view/verify certificates, but **no view in `hospitals/views.py` or `config/views.py` allows hospitals or admins to record or verify a donor's donation inside the custom portals**.
3. **Unscannable Placeholder Certificate QR SVG:** `donors/recognition.py:build_verification_qr_svg()` generates a synthetic deterministic finder-box + SHA-256 SVG grid rather than an ISO/IEC 18004 QR code with Reed-Solomon error correction; standard mobile/clinical scanners cannot decode it.
4. **Single-User Hospital Model (No Hospital Staff Accounts / RBAC):** `HospitalProfile.user` is a `OneToOneField(User)`. Real blood banks require distinct staff credentials and clinical duties (Medical Officer, TTI Lab Technician, Crossmatch/Issue Technician, Phlebotomist, Camp Coordinator).
5. **Reserved-Stock Leakage in Public Views & AI Context + No Automated Scheduler:** Patient hospital discovery (`patients/services.py`) and Gemini live stock context (`ai_assistant/services/inventory_service.py`) read `units_available` rather than `units_available - units_reserved`. Meanwhile, expiry checks, reservation cleanups, critical stock alerts, and appointment reminders rely on manual page hits rather than scheduled background execution.
6. **Production Deployment & Multi-Worker Gaps:** `requirements.txt` lacks a WSGI server and static middleware (`whitenoise`/reverse proxy), caching uses single-process `LocMemCache` (unsafe for multi-worker rate limiting), and SMS/WhatsApp emergency dispatch is absent.

---

## 2. Existing System Capabilities (`ALREADY IMPLEMENTED`)

Each item below is directly implemented in the codebase and verified by automated tests across both SQLite and MySQL.

### A. Blood Bank & Inventory Operations
| Feature | Description & Real-World Purpose | Benefiting Roles | Models / Files Involved | Security / Testing & Priority |
|---|---|---|---|---|
| **Server-Validated Batch Inventory & Eligibility** | Enforces verified-hospital-only `AVAILABLE` stock, future expiry, testing `CLEARED`, and `> 0` units cleanly on admin & hospital portals. | Hospitals, Admins, Patients | `inventory/models.py` (`BloodInventory`, `BloodInventoryQuerySet.available`), `inventory/forms.py`, `hospitals/forms.py` | Object-level ownership checked in `hospitals/views.py`; tested in `inventory/tests.py`. **High (Core)** |
| **Transactional Reservation & Clinical Issuance** | Two-phase reservation (`units_reserved`, 48h TTL) -> clinical crossmatch confirmation -> physical issue deduction with `select_for_update()` row locks, partial fulfillment, and post-reservation safety re-checks. | Hospitals, Patients, Admins | `inventory/services.py` (`reserve_inventory_for_request`, `issue_allocated_stock`, `release_allocation`), `InventoryAllocation`, `StockAdjustmentLog` | Concurrent double-deduction and expired/quarantined/reactive post-reservation rejection tested in `FinalAuditInventorySafetyTests`. **Critical (Core)** |
| **Component-Specific Compatibility Matching** | Enforces exact-component matching (`RED_CELLS`, `WHOLE_BLOOD`, `PLASMA`, `PLATELETS`, `CRYOPRECIPITATE`) with component-specific ABO/Rh compatibility tables + mandatory clinical crossmatch notice. | Hospitals | `inventory/compatibility.py` | Tested in `InventoryAllocationPhaseFiveTests`. **Critical (Core)** |
| **Hospital-to-Hospital Stock Transfers** | Enables verified hospitals to request stock from partner verified hospitals and source hospitals to atomically approve/complete or reject transfers with source deduction and destination batch creation. | Hospitals, Admins | `inventory/models.py` (`BloodStockTransfer`), `inventory/transfers.py` (`request_stock_transfer`, `process_stock_transfer`), `hospitals/views.py` | Destination cannot approve source's transfer (404 isolation); audited via `AuditLog(TRANSFER_COMPLETED)`. **High** |

### B. Donor Management & Engagement
| Feature | Description & Real-World Purpose | Benefiting Roles | Models / Files Involved | Security / Testing & Priority |
|---|---|---|---|---|
| **Donor Registration, Profile & Consent Toggles** | Captures donor demographics, blood group, availability toggle, `location_sharing_consent`, `contact_consent`, and `public_recognition_opt_in`. | Donors, Hospitals | `donors/models.py` (`DonorProfile`), `donors/views.py` | Role-gated (`donor_required`). Contact/GPS fields masked when consent disabled. **High** |
| **Configurable Medical Donation Eligibility Guidance** | Evaluates age bounds (`18-65`), gender-differentiated intervals (Whole Blood 90/120d, Red Cells 112/168d, Plasma 28d, Platelets 7/14d), cross-component waiting periods, and explicit deferral overrides, with clinical disclaimer. | Donors | `donors/eligibility.py`, `config/settings.py` (`LIFELINK_DONOR_ELIGIBILITY_RULES`) | Tested across donation types & deferrals in `donors/tests.py`. **High** |
| **Voluntary Milestone Badges & Opt-In Leaderboard** | Celebrates verified milestones (1, 3, 5, 10 verified donations) strictly with non-monetary badges and opt-in leaderboard privacy controls. | Donors | `donors/recognition.py`, `donors/views.py` (`donor_recognition`) | Verified donations only; opt-out verified in `donors/tests.py`. **Medium** |
| **Donation Camps & Appointment Slots** | Verified hospitals publish camps & track `REGISTERED`/`ATTENDED`/`CANCELLED`; donors book capacity-limited time slots (`09:00-16:00`) at verified hospitals and can cancel. | Donors, Hospitals | `DonationCamp`, `CampRegistration`, `DonationAppointment`, `donors/views.py`, `hospitals/views.py` | Capacity enforcement & duplicate registration blocked via unique constraint & transactions. **High** |

### C. Patient Experience & D–E. Hospital & Emergency Coordination
| Feature | Description & Real-World Purpose | Benefiting Roles | Models / Files Involved | Security / Testing & Priority |
|---|---|---|---|---|
| **Patient Portal & Request Lifecycle** | Full lifecycle (`PENDING -> UNDER_REVIEW -> APPROVED -> PARTIALLY_FULFILLED -> FULFILLED`, plus `REJECTED`, `CANCELLED`), eligible cancellation releasing reservations, and dashboard stats. | Patients | `patients/views.py`, `requests_app/models.py` (`BloodRequest`) | Strict patient ownership checks; cancellation releases active allocations. **Critical** |
| **Hospital Verification & Portal Operations** | Admin hospital verification workflow (`PENDING -> VERIFIED / REJECTED`), custom admin CRUD (`donors`, `patients`, `hospitals`, `inventory`, `requests`, `notifications`, `users`, `reports`, `settings`, `audit-logs`), CSV exports. | Admins, Hospitals | `config/views.py`, `hospitals/views.py`, `templates/admin_dashboard/` | Separate custom `/lifelink-admin/` UI; original `/admin/` kept isolated as maintenance interface. **Critical** |
| **Tiered Emergency Broadcasting & Cooldowns** | Launches 25 km -> 75 km -> 200 km tiered broadcasts (`EmergencyBroadcast`), tracks `EmergencyHospitalTarget` responses, mobilizes consented nearby donors with `LIFELINK_DONOR_ALERT_COOLDOWN_HOURS` (24h default) anti-spam enforcement. | Patients, Hospitals, Donors, Admins | `requests_app/emergency_services.py`, `donors/services.py`, `DonorAlert`, `EmergencyActivityLog` | Cooldown & unauthorized escalation blocked (`EmergencyBroadcastError`, `DonorAlertError`). **Critical** |

### F–I. Forecasting, Location, Communication, Security & Platform Management
| Feature | Description & Real-World Purpose | Benefiting Roles | Models / Files Involved | Security / Testing & Priority |
|---|---|---|---|---|
| **Baseline Demand Forecasting & Out-of-Sample Backtesting** | Computes 30-day demand trends, seasonal demand buckets, backtested MAE/RMSE (`_evaluate_rolling_backtest`), and shortage risk per blood group strictly from real DB records. | Admins | `ai_assistant/services/demand_forecast.py`, `templates/admin_dashboard/ai_insights.html` | Kept separate from Gemini Q&A; includes `FORECAST_DISCLAIMER`. **Medium** |
| **Haversine Distance Matching & MapLibre Integration** | Ranks verified hospitals and consented donors by Haversine distance (`haversine_km`) and supports map selection cleanly. | Patients, Hospitals, Donors | `patients/services.py`, `donors/services.py`, `templates/_maplibre_init.html` | Donor coordinates/contact hidden unless explicit consents enabled. **High** |
| **Role-Filtered Notifications & Email Integration** | Isolated per-recipient notification inbox, unread badge context processor, mark-read/all-read, env-driven email copy (`send_notification_email`), and custom styled password reset templates. | All Roles | `notifications/`, `accounts/urls.py`, `templates/accounts/password_reset_*` | Strict user isolation and safe redirects verified in `notifications/tests.py` & `accounts/tests.py`. **High** |
| **Rate Limiting, Audit Logs, Protected Certificates & JSON Backups** | Cache-backed `429` throttling for login & `/api/ai/`, immutable `AuditLog` & admin viewer, protected `/lifelink-admin/hospitals/<id>/certificate/` (`403` to non-owners, `MEDIA_ROOT` path check), JSON `backup_database` + verified `loaddata` round-trip. | Admins, All Roles | `accounts/rate_limit.py`, `accounts/audit.py`, `config/views.py`, `accounts/management/commands/backup_database.py` | Verified in `PhaseTenSecurityProductionTests` & `FinalBackupRecoveryTransactionTests`. **Critical** |

---

## 3. Partially Implemented Features (`PARTIALLY IMPLEMENTED`)

These modules have active models/UI/tests, but real-world blood bank usage reveals concrete operational gaps.

| Feature | Current State | Specific Gaps / Required Development | Files Involved | Dependencies & Privacy/Security Risks | Priority |
|---|---|---|---|---|---|
| **Donor Certificate QR Generation** | `donors/recognition.py:build_verification_qr_svg()` generates an HMAC signature + inline SVG visual and `donor_certificate_verify` validates tokens cleanly. | **Gap:** The custom SVG renderer only draws finder corners and hashed rects without ISO/IEC 18004 format strings or Reed-Solomon error correction; real QR scanners cannot read it. **Work:** Replace SVG builder with `qrcode` (`SvgPathImage`). | `donors/recognition.py`, `requirements.txt` | Requires adding `qrcode`. Token verification already enforces `@login_required` + admin/verified-hospital/owner authorization. | **Critical** |
| **Inventory Disposals, Wastage & Reconciliation** | `BloodInventory.InventoryStatus` supports `QUARANTINED`, `AVAILABLE`, and `DISCARDED`, and `StockAdjustmentLog` logs reservations/issues/manual edits. | **Gap:** No mandatory wastage reason taxonomy (Expired, Haemolysed, Seroreactive/TTI, Broken Bag, Clotted, Cold-Chain Excursion), no quarantine-to-discard two-person sign-off, no expiry sweep command, and no physical-count reconciliation report. | `inventory/models.py`, `hospitals/views.py`, `config/views.py` | Preventing silent stock shrinkage and diversion requires immutable reason codes & actor timestamps. | **High** |
| **Inventory Testing & TTI Screening Workflow** | Batch-level `testing_status` (`PENDING`, `CLEARED`, `REACTIVE`) automatically quarantines reactive batches on transition. | **Gap:** No structured individual Transfusion-Transmitted Infection (TTI) panel results (HIV I/II, HBsAg, HCV, Syphilis/VDRL, Malaria), NAT vs ELISA assay recording, reagent lot numbers, or dual lab-tech/medical-officer sign-off. | `inventory/models.py`, `hospitals/views.py` | Storing reactive screening flags requires strict privacy separation (never leak TTI reactive reasons to unauthorized roles). | **High** |
| **Multilingual UI (`en` / `ml`)** | `/i18n/setlang/` + `accounts.i18n.bilingual_ui` switches public navbar/footer and `/offline/` cleanly between English and Malayalam. | **Gap:** Patient, donor, hospital, and admin portals, notification templates, validation messages, and AI forecast explanations remain English-only. | `accounts/i18n.py`, `templates/**` | Low privacy risk; expands clinical accessibility for regional blood donors and patients in Kerala. | **Medium** |
| **Operational Reports & CSV Exports** | `/lifelink-admin/reports/` displays KPIs, status distributions, and CSV exports (`inventory_export`, `request_export`, `donor_export`). | **Gap:** Hospital portals lack downloadable operational reports (monthly collection vs issue, expiry wastage rate, crossmatch-to-transfusion ratio, turnaround time), and admins lack NBTC/SBTC regulatory monthly compliance exports. | `config/views.py`, `hospitals/views.py` | Enforce per-hospital scoping on hospital-level exports; scrub donor PII on aggregate regulatory PDFs/CSVs. | **Medium** |
| **PWA Installation & Offline Support** | `/manifest.json`, `/sw.js`, and `/offline/` work and exclude authenticated/API routes from cache. | **Gap:** Uses a single SVG icon without raster PNG icons (`192x192`, `512x512`) required by some Chromium/iOS install prompts; no cached static donor digital card / emergency helpline directory offline view. | `config/views.py`, `static/icons/`, `templates/offline.html` | Keep private clinical data uncached on shared devices (`Cache-Control: no-store` on authenticated views). | **Low–Medium** |

---

## 4. Missing Features (`MISSING`)

These capabilities are either absent from portal workflows or exist only as unused/Django-admin-only constructs.

| Feature | Real-World Purpose | Benefiting Roles | Current Evidence in Codebase | Required Development | Priority |
|---|---|---|---|---|---|
| **Hospital Donation Intake & Verification Portal** | Without this, hospitals cannot actually log collected donations or verify `DonationRecord` rows inside their portal (currently only possible via raw Django Admin). | Hospitals, Donors | `grep` across `hospitals/` and `config/views.py` returned **zero** references to `DonationRecord`. | Add `/hospitals/donations/` intake & verification workflow, plus one-click "Convert Attended Camp / Completed Appointment -> Pending/Verified DonationRecord" and donor notification. | **Critical** |
| **Hospital Staff Accounts & Intra-Hospital RBAC** | Real blood banks cannot share one hospital admin login across doctors, phlebotomists, lab technicians, and dispatchers. | Hospitals, Hospital Staff, Admins | `HospitalProfile.user` is strictly a `OneToOneField` (`hospitals/models.py`). | Introduce `HospitalStaffMembership` linking multiple `User` accounts (`HOSPITAL_STAFF` role / permissions: `LAB_TECH`, `ISSUE_OFFICER`, `CAMP_COORDINATOR`, `MEDICAL_OFFICER`) to a `HospitalProfile` with staff management UI. | **Critical** |
| **Component Separation & Parent–Child Traceability** | One Whole Blood donation routinely splits into Packed RBC, FFP, Platelets, and Cryoprecipitate with different expiry windows and recipients. | Hospitals, Patients, Admins | `BloodInventory` is flat (`component` + quantity); zero parent/child bag or separation model exists. | Deliver via **Module K** (`BloodUnit` + `parent_unit` self-FK + component split workflow in hospital lab UI). | **Critical** |
| **Background Task Scheduler / Automated Sweeps** | Expiry alerts, reservation TTL releases, appointment reminders, and shortage forecasts must run automatically daily/hourly without someone manually clicking a page. | Admins, Hospitals, Donors | `send_due_appointment_reminders`, `release_expired_reservations`, `evaluate_and_dispatch_critical_stock_alerts`, and `dispatch_shortage_alerts_to_admins` run only when triggered synchronously. | Add idempotent Django management commands runnable via cron/Task Scheduler initially, with clean Celery + Redis task wrappers once Redis is provisioned. | **High** |
| **SMS / WhatsApp Emergency & Reminder Channel** | Emergency donor alerts and urgent request status changes fail to reach donors who do not actively open email/web notifications. | Donors, Patients, Hospitals | Only `django.core.mail` and in-app `Notification` exist (`notifications/services.py`). | Plug-in provider-agnostic notification gateway (e.g., Twilio / MSG91 / Gupshup adapter via env vars) with opt-in donor SMS consent and rate/cost controls. | **High** |
| **Live Map Stock Visualization & Route-Aware Matching** | Visualize verified hospital stock levels geographically and incorporate travel-time / district corridor awareness beyond straight-line Haversine. | Patients, Hospitals, Admins | MapLibre initializes point pickers/markers (`templates/_maplibre_init.html`), and discovery sorts only by Haversine straight-line km. | Add GeoJSON verified hospital inventory map endpoint (respecting unreserved units & verified status only) + optional routing API/ETA integration. | **Medium** |
| **External e-RaktKosh / HIS Integration APIs (REST + Webhooks)** | Hospitals frequently use existing LIMS/HIS platforms and state/national e-RaktKosh reporting portals. | Hospitals, Admins | All views return server-rendered HTML except `/api/ai/` and `/manifest.json`. | Add versioned token/OAuth2 REST API (`/api/v1/`) for verified hospitals to sync inventory/units/requests cleanly with idempotency keys. | **Medium** |

---

## 5. Needs Validation Findings (`NEEDS VALIDATION`)

Implementation exists in code and passes unit tests, **but subtle real-world behaviors need correction or empirical field validation**.

| Area / Symbol | Observed Behavior & Potential Pitfall | Files Involved | Required Validation / Remediation | Priority |
|---|---|---|---|---|
| **Reserved Stock Leaks in Patient Discovery & AI Context** | `BloodInventory.objects.available()` filters `units_available__gt=F("units_reserved")`, **but** `patients/services.py` (`Sum("units_available")`) and `ai_assistant/services/inventory_service.py` (`values("units_available")`) display **total** `units_available` instead of **unreserved** stock (`units_available - units_reserved`). A batch with 5 total and 4 reserved looks like 5 available units to patients and Gemini. | `patients/services.py:48`, `ai_assistant/services/inventory_service.py:10` | Annotate unreserved stock (`F("units_available") - F("units_reserved")`) consistently everywhere, matching `requests_app/emergency_services.py:88`. Add regression tests. | **Critical** |
| **Gemini Model Name & Live API Verification** | `ai_assistant/services/gemini_service.py:13` configures `MODEL_NAME = "gemini-3.5-flash-lite"`. Live API connectivity is mocked in unit tests (`patch("ai_assistant.views.generate_response")`), so valid model ID availability under the configured `GEMINI_API_KEY` has not been verified in CI. | `ai_assistant/services/gemini_service.py` | Validate configured model name against the Google Gemini API in staging and make `GEMINI_MODEL_NAME` configurable via `.env` with graceful fallback. | **High** |
| **AI Forecast Accuracy on Real Longitudinal Hospital Data** | `_evaluate_rolling_backtest` computes MAE/RMSE cleanly when `>= 3` monthly buckets exist per blood group, returning `"INSUFFICIENT_HISTORY"` otherwise. Real clinical utility depends on multi-month production history, emergency spikes, and hospital-level seasonality. | `ai_assistant/services/demand_forecast.py` | Validate forecast accuracy against anonymized 12+ month real blood-bank request logs before relying on automated replenishment triggers. | **Medium** |
| **Multi-Worker Rate Limiting (`LocMemCache`)** | `config/settings.py:168-172` uses in-memory `LocMemCache`. Under multi-process gunicorn (`workers >= 2`), login/AI rate-limit counters live per-worker rather than globally, allowing `N * workers` attempts. | `config/settings.py`, `accounts/rate_limit.py` | Validate with Redis or `DatabaseCache` in staging before production rollout. | **High** |
| **Clinical Blood Compatibility Scope** | `inventory/compatibility.py` models standard ABO/Rh component rules accurately, but real clinical transfusion requires Kell/Duffy/antibody screening, irradiated/leukoreduced flags, neonatal CMV-negative requirements, and RhIg/plasma titre edge cases. | `inventory/compatibility.py` | Keep system-level matching explicitly advisory (`CLINICAL_COMPATIBILITY_NOTICE`) and add special-requirement flags (`CMV-Neg`, `Irradiated`, `Leukoreduced`) on requests and Module K units. | **Medium** |

---

## 6. Mandatory New Module K – Blood Unit Journey Tracker Architecture

### 6.1 Architectural Principle: Extending Without Duplicating Inventory
`BloodInventory` MUST remain the authoritative **hospital stock ledger** (keeping Phases 1–10 patient discovery, reservation locks, transfers, and critical alerts intact). **Module K** layers **serialized physical unit traceability** underneath `BloodInventory` using FK links rather than building a second parallel stock counter.

### 6.2 Core Data Models (Proposed in `inventory` / `donors` integration)

1. **`DonationRecord`** (Existing in `donors/models.py` — **Reuse & Extend**):
   - Existing fields: `donor`, `hospital`, `donation_date`, `donation_type`, `units_donated`, `verification_status` (`PENDING`, `VERIFIED`, `DEFERRED`, `REJECTED`), `certificate_number`, `verification_token`.
   - Proposed additions:
     - `verified_by` (`FK -> accounts.User`, nullable)
     - `verified_at` (`DateTimeField`, nullable)
     - `collection_bag_serial` (`CharField(64)`, unique nullable — physical donor collection bag barcode)

2. **`BloodUnit`** (New model in `inventory/models.py`):
   - `unit_code`: `CharField(40, unique=True, db_index=True)` — Human- and ISBT/QR-friendly unique bag identifier (e.g. `LLU-YYYYMMDD-XXXXXX`).
   - `public_tracking_token`: `CharField(64, unique=True, editable=False)` — Unguessable token encoded into the public QR URL so incrementing IDs or unit patterns cannot be enumerated.
   - `donation_record`: `ForeignKey(DonationRecord, on_delete=PROTECT, related_name="blood_units", null=True, blank=True)`
   - `parent_unit`: `ForeignKey("self", on_delete=PROTECT, null=True, blank=True, related_name="separated_components")` — **Component Separation Parent–Child Traceability** (e.g., 1 `WHOLE_BLOOD` parent unit split into child `RED_CELLS`, `PLASMA`, `PLATELETS` units; parent transitions to `SEPARATED`).
   - `inventory_batch`: `ForeignKey(BloodInventory, on_delete=PROTECT, related_name="tracked_units")` — Links the physical bag to its `BloodInventory` pool so `units_available` & reservation locks stay synchronized.
   - `blood_group`, `component` (`TextChoices` matching `BloodInventory`).
   - `collected_date`, `expiry_date`.
   - `testing_status`: `PENDING`, `CLEARED`, `REACTIVE`.
   - `unit_status`: `COLLECTED`, `TESTED`, `STORED`, `ALLOCATED`, `IN_TRANSIT`, `TRANSFUSED`, `SEPARATED`, `DISCARDED`.
   - `current_hospital`: `ForeignKey(HospitalProfile, on_delete=PROTECT, related_name="blood_units")`.
   - `allocated_request`: `ForeignKey(BloodRequest, on_delete=SET_NULL, null=True, blank=True, related_name="allocated_blood_units")`.
   - `allocated_allocation`: `ForeignKey(InventoryAllocation, on_delete=SET_NULL, null=True, blank=True, related_name="blood_units")`.
   - `wastage_reason`: `CharField(30, choices=..., blank=True)` (required when transitioning to `DISCARDED`).

3. **`UnitEvent`** (New append-only immutable model in `inventory/models.py`):
   - `unit`: `ForeignKey(BloodUnit, on_delete=PROTECT, related_name="events")`
   - `event_type`: `COLLECTED`, `TESTED`, `STORED`, `ALLOCATED`, `IN_TRANSIT`, `TRANSFUSED`, `SEPARATED`, `DISCARDED`
   - `from_status`, `to_status`: `CharField(20)`
   - `hospital`: `ForeignKey(HospitalProfile, on_delete=PROTECT)`
   - `actor`: `ForeignKey(User, on_delete=SET_NULL, null=True)`
   - `related_request`: `ForeignKey(BloodRequest, on_delete=SET_NULL, null=True, blank=True)`
   - `related_transfer`: `ForeignKey(BloodStockTransfer, on_delete=SET_NULL, null=True, blank=True)`
   - `notes`: `TextField(blank=True)` (non-identifying operational/clinical notes)
   - `created_at`: `DateTimeField(auto_now_add=True)`
   - **Immutability Enforcement:** Override `save()` / `delete()` to reject updates or deletions outside initial creation (`IntegrityError` / `ValidationError`), and disallow edit/delete in Django Admin (`has_change_permission=False`, `has_delete_permission=False`).

### 6.3 Strict Lifecycle State Machine & Rules
Allowed transitions (enforced server-side in a dedicated `inventory/unit_tracker.py` service with `select_for_update()`):
- `COLLECTED` -> `TESTED` | `SEPARATED` | `DISCARDED`
- `SEPARATED` -> *(terminal for parent whole-blood bag once child components are created)*
- `TESTED` -> `STORED` (only if `testing_status == CLEARED` and `expiry_date > today`) | `DISCARDED` (mandatory if `REACTIVE`)
- `STORED` -> `ALLOCATED` | `IN_TRANSIT` | `DISCARDED`
- `ALLOCATED` -> `STORED` (on allocation release/expiry) | `IN_TRANSIT` | `TRANSFUSED` | `DISCARDED`
- `IN_TRANSIT` -> `STORED` (upon destination transfer receipt, updates `current_hospital`) | `DISCARDED`
- `TRANSFUSED` -> *(terminal)*
- `DISCARDED` -> *(terminal)*

**Integration Hooks with Existing Services:**
1. **Donation Intake -> Intake Verification:** When an authorized hospital verifies a `DonationRecord`, hospital staff select either single component (`BloodUnit` created in `COLLECTED`) or Whole Blood Component Separation (parent `WHOLE_BLOOD` -> `SEPARATED`, generating child component `BloodUnit` records with component-specific default expiry windows: e.g., RBC +35/42d, Platelets +5d, FFP +365d). Creating/clearing units into `STORED` updates or creates linked `BloodInventory` batch counts atomically.
2. **Reservation (`reserve_inventory_for_request`):** Assigns available `STORED` `BloodUnit` objects up to allocated quantity -> sets `allocated_request`, `allocated_allocation`, `unit_status=ALLOCATED`, appends `UnitEvent(ALLOCATED)`.
3. **Transfer (`process_stock_transfer`):** Moves specific selected `BloodUnit` records (`STORED` -> `IN_TRANSIT` at source -> `STORED` at `destination_hospital` linked to `destination_batch`), appending `UnitEvent(IN_TRANSIT)` and `UnitEvent(STORED)`.
4. **Issuance / Transfusion Confirmation (`issue_allocated_stock` + Post-Issue Transfusion Confirm):** Transitions allocated unit `ALLOCATED` -> `TRANSFUSED`, records `UnitEvent(TRANSFUSED)`, and **fires a milestone gratitude notification to the donor** (without revealing patient identity: *"A blood component from your verified donation on [Date] was utilized to support a patient in need at [Hospital Name] — thank you for saving a life."*).

### 6.4 QR Code Implementation & Privacy Architecture
- **Library Choice:** Standard PyPI **`qrcode`** library (`qrcode[pil]` or `qrcode` with `qrcode.image.svg.SvgPathImage` using `ERROR_CORRECT_M` or `ERROR_CORRECT_Q`). `SvgPathImage` outputs a crisp, scalable single-`<path>` SVG without rendering gaps, works cleanly in HTML templates and printable thermal labels without heavy PDF/C dependencies, and supports PNG fallback via Pillow (`pillow` is already installed in `.venv`).
- **Public QR Route (`/units/track/<str:public_tracking_token>/`):**
  - **Publicly accessible** (or read-only timeline) displaying **only**: `unit_code` (or masked short unit ID), `blood_group`, `component`, anonymized timeline of `UnitEvent` stages (`Collected at District A Hospital -> Tested Cleared -> Stored -> In Transit -> Transfused`), dates/timestamps, and validity badge.
  - **Strict Privacy Guarantees:** **NEVER** renders donor name, username, phone, address, patient name, diagnosis, hospital staff names, or request reason.
  - **Patient Portal View:** Patients viewing their `BloodRequest` detail page see an embedded link/timeline for `allocated_blood_units` showing unit progression *strictly without donor identity*.

---

## 7. Mandatory New Module L – Donor Credit and Recognition Wallet Architecture + Indian Regulatory Review

### 7.1 Mandatory Indian Regulatory & Legal Review (VNRBD Compliance)

Under India's **National Blood Policy (2002)**, the Supreme Court directive (*Common Cause v. Union of India*, banning paid/professional donation effective Jan 1, 1998), and **MoHFW / NACO / NBTC / SBTC** Voluntary Non-Remunerated Blood Donation (VNRBD) guidelines:

1. **Prohibition of Monetary Rewards & Material Inducements:** Blood donation cannot carry cash payouts, monetary vouchers, commercial discounts of significant value, or material inducements that could incentivize high-risk donors to conceal infectious or medical risk factors.
2. **Permissible Appreciation:** Non-commercial certificates, donor recognition badges, modest token mementos, and post-donation refreshments are permissible.
3. **Blood Donor / Credit Cards & Replacement Policy:** While traditional state/blood-center donor credit cards historically offered fee waivers or replacement credits for donors and close family members, **NBTC/NACO guidelines strictly instruct phasing out replacement donation systems** toward 100% VNRBD, and **SBTC orders heavily restrict donor card misuse** (black-marketing, transferring cards, or tying blood supply to prior donations).

> **Compliance Ruling for LifeLink Architecture (Mandatory Regulatory Gate):**
> - **Phase Design:** Module L MUST launch strictly as a **Non-Monetary Donor Recognition & Community Service Credit Ledger** paired with **Consented Family Circle Linking**.
> - **Strict Allocation Separation:** **Zero credit balance MUST NEVER delay, downgrade, or block blood access, reservation, or emergency fulfillment.** Every patient receives blood based purely on clinical urgency and compatible stock.
> - **Non-Tradable / Non-Transferable:** Credits carry zero cash value, cannot be bought/sold/gifted across users, and only accrue from hospital-verified voluntary donations.
> - **Redemption Legal Flag:** Any feature attempting to exchange credits for blood processing-fee waivers, priority allocation, hospital discounts, or partner benefits MUST remain **disabled by default behind a feature flag** until written legal/SBTC/hospital ethics clearance confirms compliance with the state's applicable Blood Transfusion Council directives. Initially support only non-monetary recognition unlocks (milestone digital certificates, Verified Voluntary Ambassador status, verified community impact summaries).

### 7.2 Core Models (Proposed in `donors/models.py`)

1. **`CreditTransaction`** (Immutable Append-Only Ledger — *No mutable `balance` column on `DonorProfile`*):
   - `class TransactionType`: `EARNED` ("Earned"), `REDEEMED` ("Redeemed"), `EXPIRED` ("Expired"), `REVERSAL` ("Audit Reversal")
   - `donor`: `ForeignKey(DonorProfile, on_delete=CASCADE, related_name="credit_transactions")`
   - `transaction_type`: `CharField(20)`
   - `signed_amount`: `IntegerField()` — Positive for `EARNED`, negative for `REDEEMED`/`EXPIRED`/`REVERSAL` (validated clean invariant matching `transaction_type`).
   - `linked_donation`: `OneToOneField(DonationRecord, on_delete=PROTECT, null=True, blank=True, related_name="credit_transaction")` — **Database-level `UniqueConstraint` guarantees duplicate credits can NEVER be awarded twice for the same donation** (e.g., partial/one donation = strictly one `EARNED` ledger row).
   - `activity_code`: `CharField(40, blank=True)` — For future verified non-monetary milestones or approved redemptions.
   - `approved_by`: `ForeignKey(User, on_delete=SET_NULL, null=True, blank=True)`
   - `expires_at`: `DateField(null=True, blank=True)` — Configurable non-monetary recognition validity (e.g., 12 months per state donor-card norms if enabled, cleanly tracked via `EXPIRED` debit transactions rather than mutating past rows).
   - `description`: `CharField(255)`
   - `created_at`: `DateTimeField(auto_now_add=True)`
   - **Balance Calculation:** Always computed dynamically via DB aggregation `CreditTransaction.objects.filter(donor=donor).aggregate(Sum("signed_amount"))["signed_amount__sum"] or 0` inside `transaction.atomic()` with row lock on `DonorProfile` before any `REDEEMED`/`EXPIRED` debit so balance can never go negative or be manually tampered with.

2. **`FamilyLink`** (Consented & Hospital-Verified Family Relationship):
   - `class RelationshipType`: `SPOUSE`, `PARENT`, `CHILD`, `SIBLING`, `OTHER_DEPENDENT`
   - `class ApprovalStatus`: `PENDING_CONSENT`, `PENDING_HOSPITAL`, `APPROVED`, `REJECTED`, `REVOKED`
   - `donor`: `ForeignKey(DonorProfile, on_delete=CASCADE, related_name="family_links")`
   - `patient`: `ForeignKey(PatientProfile, on_delete=CASCADE, related_name="family_donor_links")`
   - `relationship`: `CharField(20, choices=RelationshipType.choices)`
   - `status`: `CharField(20, choices=ApprovalStatus.choices, default=PENDING_CONSENT)`
   - `donor_consented_at`, `patient_consented_at`: `DateTimeField(null=True, blank=True)` — Dual mutual consent required before hospital verification.
   - `verified_by_hospital`: `ForeignKey(HospitalProfile, on_delete=SET_NULL, null=True, blank=True)`
   - `reviewed_by`: `ForeignKey(User, on_delete=SET_NULL, null=True, blank=True)`
   - `verification_notes`: `CharField(255, blank=True)` — Strictly metadata only (never store raw Aadhaar/government ID numbers unencrypted in plain text fields).
   - `UniqueConstraint(fields=["donor", "patient"], name="unique_donor_patient_family_link")`.

### 7.3 Safeguards & Workflows
1. **Verified-Only Issuance:** Signal/service runs exclusively inside the atomic block where a `DonationRecord` transitions to `VERIFIED`; `OneToOneField` prevents double award even on retries.
2. **Admin Immutable Audit View:** Admins inspect full ledger + family link approvals; cannot manually edit/delete ledger rows or directly overwrite a balance; only authorized audit `REVERSAL` transactions with mandatory justification are permitted.
3. **Notification Delivery:** Every `EARNED`, `EXPIRED`, `REDEEMED`, and `FamilyLink` status transition creates an in-app `Notification` for the affected donor (and patient on family consent events).

---

## 8. Additional Practical Feature Recommendations (`NEW ENHANCEMENT`)

Only high-value capabilities grounded in blood bank operations are recommended here:

1. **Hospital Staff Role Management (`HospitalStaffMembership`):** Allows verified hospitals to onboard clinical staff (`Medical Officer`, `TTI Lab Technician`, `Issue Officer`, `Camp Coordinator`) without sharing primary hospital credentials, binding every `UnitEvent`, `AuditLog`, and `InventoryAllocation` to an accountable human user.
2. **Structured Wastage, Expiry & Inventory Reconciliation Console:** Tracks discard reasons, flags batches expiring within 3/7 days proactively, logs witness/actor sign-off, and compares system batch stock vs physical unit counts cleanly.
3. **Automated Background Job Runner (`Django Cron Commands` -> `Celery + Redis`):** Automates daily execution of `release_expired_reservations`, expiry threshold alerts, critical stock evaluations, appointment reminders (`48h` / `24h` prior), credit expiry ledger posting, and weekly AI shortage risk digests.
4. **TTI Assay Panel & Special Antigen Flags:** Records ELISA/NAT test completion metadata per `BloodUnit` (without leaking sensitive health diagnoses to external portals) and supports special transfusion flags (`Irradiated`, `Leukoreduced`, `CMV-Negative`) during allocation.
5. **Dual-Channel SMS / WhatsApp Emergency Fallback Gateway:** Sends concise emergency blood alerts and appointment reminders via pluggable Indian SMS/DLT or WhatsApp APIs strictly with donor opt-in and per-incident rate limits.
6. **Verified Hospital Stock Heat Map & Regional Corridor Dashboard:** Renders live verified *unreserved* blood group availability across districts on MapLibre without exposing donor home locations or patient data.
7. **Hospital Turnaround & NBTC Monthly Compliance Reporting:** Exports standardized monthly collection, TTI reactivity rate (aggregate anonymized counts), component separation yield, expiry wastage percentage, and emergency response SLA metrics.
8. **REST Integration API & Clinical Barcode Label Printing (`/api/v1/`):** Enables existing hospital LIMS/HIS tools to synchronize unit collections/issues and print standardized thermal bag barcode + QR stickers.

---

## 9. Security, Privacy & Regulatory Considerations

- **De-Identification on Public QR Pages:** Public `BloodUnit` journey pages (`/units/track/<token>/`) MUST strip all donor identifiers, donor certificate numbers, patient names, and clinical indications.
- **Data Minimization in Family Links:** Do not store sensitive national ID photos or raw Aadhaar numbers inside `FamilyLink`. Record hospital verification confirmation metadata (`verified_by_hospital`, `reviewed_by`, `verification_notes`) and audit every state transition.
- **Clinical Authority & Liability:** Automated ABO/Rh component checks and eligibility calculators remain explicitly **advisory**; transfusion issuance and donor deferral decisions must remain locked behind authorized hospital personnel.
- **No Financial / Blood-Gating Coupling:** Zero wallet credits must never gate patient registration, normal requests, emergency requests, or hospital stock allocation.
- **Shared Cache & Secrets Hygiene:** Upgrade `CACHES` from `LocMemCache` to Redis before running multi-worker gunicorn; keep SMTP, SMS, Gemini, and DB secrets strictly in environment variables.
- **CSRF, Permissions & Immutable Audit Logs:** Protect every state-changing endpoint with `@require_POST` + CSRF + role/hospital-staff permission checks; protect `UnitEvent`, `StockAdjustmentLog`, `CreditTransaction`, and `AuditLog` from update/delete in models and admin.

---

## 10. Prioritized Development Roadmap (Phases 11–16)

> *Note: To preserve continuity with Phases 1–10 and Phase 11 Deployment Prep, operational feature phases below can execute as **Phases 11–16** alongside production infrastructure hardening.*

### Phase 11 – Production Infrastructure, Real QR Compliance & Data Hygiene Fixes
- **Objective:** Stabilize existing discrepancies (`NEEDS VALIDATION` items), enable scannable ISO QR codes, and make LifeLink deployable safely under HTTPS & multi-worker WSGI.
- **Features:** Fix unreserved stock calculations in `patients/services.py` & `ai_assistant/services/inventory_service.py`; replace synthetic QR SVG with `qrcode` (`SvgPathImage`); make Gemini model name configurable & health-checked; add `whitenoise`, `gunicorn`/`waitress` + Redis shared cache config; add management commands for scheduled maintenance (`release_expired_reservations`, `send_due_appointment_reminders`, `evaluate_critical_stock`).
- **Models & Apps:** `patients`, `ai_assistant`, `donors`, `inventory`, `config`.
- **Dependencies:** `qrcode>=8.0`, `gunicorn` (Linux) / `waitress` (Windows), `whitenoise`, `redis` / `django-redis` (production).
- **Database Changes:** None (zero migrations required).
- **Testing & Acceptance Criteria:** Scan verification test verifying generated SVG decodes back to exact verify URL; assert Patient Discovery & AI context subtract `units_reserved`; `check --deploy` passes cleanly with production env config; all 101 baseline tests + new regression tests pass on SQLite & MySQL.

### Phase 12 – Hospital Staff RBAC & Hospital Donation Intake / Verification Workflow
- **Objective:** Close the biggest clinical workflow gap: enable multi-staff hospital accounts and let verified hospitals record/verify donations directly inside the hospital portal.
- **Features:** `HospitalStaffMembership` model + staff management UI for primary hospital admins; Hospital Donation Intake & Verification dashboard (`/hospitals/donations/`); one-click conversion from `ATTENDED` camp registrations and `COMPLETED` appointments into `DonationRecord`; mandatory deferral recording & automated certificate issuance + donor notification.
- **Models & Apps:** `hospitals` (`HospitalStaffMembership`), `donors` (`DonationRecord` additions: `verified_by`, `verified_at`, `collection_bag_serial`), `accounts` (staff permissions / audit events).
- **Dependencies:** Phase 11 QR upgrade.
- **Security Considerations:** Only primary hospital owner can add/revoke staff; clinical permissions granular (`CAN_COLLECT`, `CAN_TEST_LAB`, `CAN_ISSUE`, `CAN_MANAGE_CAMPS`). Strictly block cross-hospital staff access.
- **Database Changes:** Add `HospitalStaffMembership` (`hospitals.0003`) + nullable verification metadata fields on `DonationRecord` (`donors.0006`).
- **Testing & Acceptance Criteria:** Full test matrix covering cross-hospital isolation (`403`/`404`), role-restricted lab/issue actions, camp -> `DonationRecord` -> verified certificate generation, and `AuditLog` entries.

### Phase 13 – Module K: Blood Unit Journey Tracker & Component Separation
- **Objective:** Establish bag-level end-to-end traceability from donor collection and component fractionation to recipient transfusion.
- **Features:** `BloodUnit` and immutable `UnitEvent` ledger (`inventory/unit_tracker.py`); component separation workflow (`WHOLE_BLOOD` -> `RED_CELLS`, `PLASMA`, `PLATELETS`, `CRYOPRECIPITATE`); per-unit QR thermal label view; public de-identified QR timeline (`/units/track/<token>/`); patient timeline view (donor identity redacted); automatic hooks in `reserve_inventory_for_request`, `process_stock_transfer`, and transfusion confirmation -> donor thank-you notification.
- **Models & Apps:** `inventory` (`BloodUnit`, `UnitEvent`), `donors`, `hospitals`, `patients`, `notifications`.
- **Dependencies:** Phase 11 (`qrcode`), Phase 12 (hospital donation verification + staff RBAC).
- **Security Considerations:** Public QR page strictly scrubbed of PII; `UnitEvent` enforces append-only immutability; hospital staff can update units only at their current `current_hospital`.
- **Database Changes:** Add `BloodUnit` and `UnitEvent` (`inventory.0004`).
- **Testing & Acceptance Criteria:** Invalid lifecycle transition rejection tests, immutability tests (update/delete raises error), component separation stock-conservation tests, transfer + transfusion donor notification test, and PII-redaction assertion on public QR HTML.

### Phase 14 – Clinical QA Hardening: TTI Panels, Wastage Governance & Reconciliation
- **Objective:** Align hospital lab testing, disposal tracking, and batch-to-unit stock audits with real blood-bank SOPs.
- **Features:** TTI assay panel record (`TTIScreeningPanel`: HIV, HBsAg, HCV, Syphilis, Malaria, assay method, lot number); structured disposal/wastage logging (`WastageRecord` reasons + witness actor); expiry warning alerts (`<= 3 days` & `<= 7 days`); physical unit vs `BloodInventory` reconciliation tool; hospital SLA & compliance reports (`NBTC Monthly Summary CSV`).
- **Models & Apps:** `inventory`, `hospitals`, `notifications`, `config`.
- **Dependencies:** Phase 13 (`BloodUnit` linkage).
- **Security Considerations:** TTI reactive results isolated strictly to authorized hospital lab/medical staff; anonymized only in aggregate compliance summaries.
- **Database Changes:** Add `TTIScreeningPanel` / `WastageRecord` (`inventory.0005`).
- **Testing & Acceptance Criteria:** Auto-quarantine/discard on reactive TTI test, mandatory wastage reason validation, reconciliation mismatch detection tests.

### Phase 15 – Module L: Donor Recognition Credit Ledger & Consented Family Links
- **Objective:** Launch an NBTC/NACO-compliant non-monetary Donor Credit & Family Recognition Ledger strictly decoupled from clinical blood access.
- **Features:** Immutable `CreditTransaction` ledger (earned strictly from verified `DonationRecord`, expiry sweep, audit reversals); `FamilyLink` dual-consent (`donor` + `patient`) + hospital review workflow; Donor Wallet UI & Admin Audit Ledger; automatic transaction notifications; **compliance feature flag** disabling monetary/fee-waiver redemptions until regulatory sign-off.
- **Models & Apps:** `donors` (`CreditTransaction`, `FamilyLink`), `hospitals`, `patients`, `notifications`, `accounts` (`AuditLog`).
- **Dependencies:** Phase 12 (verified donation workflow) & legal/SBTC review for any non-badge redemption rules.
- **Security Considerations:** Zero direct balance editing; `OneToOneField` + DB transaction lock prevents duplicate credits; blood requests and emergency triage strictly ignore wallet balances.
- **Database Changes:** Add `CreditTransaction` and `FamilyLink` (`donors.0007`).
- **Testing & Acceptance Criteria:** Duplicate donation credit rejection, negative redemption rejection, balance invariance from ledger sum, 0-balance emergency blood request success test, dual-consent requirement for `FamilyLink`.

### Phase 16 – Automation, Multi-Channel Communications, Map Intelligence & External APIs
- **Objective:** Automate operational responsiveness across regions and connect hospital LIMS ecosystems.
- **Features:** Celery + Redis background workers (periodic expiry sweeps, appointment SMS/email reminders, critical stock & AI shortage digests); pluggable SMS/WhatsApp emergency fallback (consent & DLT/rate-limit gated); MapLibre verified *unreserved* stock availability heat map; expanded Malayalam/English portal coverage; versioned Hospital REST API (`/api/v1/`) with scoped API keys.
- **Models & Apps:** `notifications`, `ai_assistant`, `hospitals`, `patients`, `donors`, `accounts`.
- **Dependencies:** Redis, Celery, external SMS provider credentials (env vars), optional `djangorestframework`.
- **Security Considerations:** API token scoping per hospital, strict rate limits, opt-in SMS consent checks, cache exclusion on private data.
- **Testing & Acceptance Criteria:** Celery task idempotency tests, SMS opt-out guard tests, REST API cross-hospital isolation & rate-limit tests, Map GeoJSON leakage audit.

---

## 11. Technical Dependencies Summary

| Package / Infra | Purpose | Phase | Notes |
|---|---|---|---|
| `Django>=6.1,<6.2`, `mysqlclient>=2.3,<3`, `python-dotenv>=1.2,<2`, `google-genai>=3.6,<4` | Core framework, MySQL driver, env config, Gemini AI | Existing | Already in `requirements.txt`. |
| `qrcode>=8.0` (with existing `pillow>=13.0`) | Scannable ISO/IEC 18004 SVG & PNG QR codes for Certificates & `BloodUnit` bags | Phase 11 & 13 | Essential fix for placeholder SVG QR. |
| `gunicorn` (Linux) / `waitress` (Windows), `whitenoise` | Production WSGI server & compressed static serving when `DEBUG=False` | Phase 11 | Required deployment blocker resolution. |
| **Redis** + `celery` + `django-redis` | Multi-worker rate-limit cache + scheduled expiry/reminder/alert automation | Phase 11 / 16 | Replaces `LocMemCache` across workers. |
| `djangorestframework` (optional) | Clean serializer/throttled `/api/v1/` LIMS integration | Phase 16 | Add only when building hospital APIs. |
| **SMS Gateway (e.g., Twilio / MSG91)** | Emergency donor & appointment SMS delivery in India | Phase 16 | Requires Indian DLT template registration for commercial SMS routes. |

---

## 12. Testing & Acceptance Strategy

1. **Automated Matrix (Zero Regressions Allowed):** Every phase must keep all 101 baseline tests passing **plus** add targeted unit, permission, concurrency, and end-to-end integration tests verified sequentially on both **SQLite** and **MySQL/MariaDB**.
2. **State Machine & Ledger Invariants:** Unit lifecycle (`UnitEvent`) and credit ledger (`CreditTransaction`) MUST include explicit tests proving invalid transitions fail, records cannot be deleted/updated silently, and concurrent transactions cannot corrupt stock or balances.
3. **Privacy Penetration Tests:** Automated HTML assertions verifying public QR timelines never expose donor/patient PII, consent-off donors hide coordinates/contacts, and cross-hospital endpoints return `403`/`404`.
4. **QR & Backup Verification:** Automated test decoding generated QR codes + periodic `backup_database` -> clean `loaddata` restore validation on test MySQL instances.

---

## 13. Long-Term Architecture Recommendations

1. **Service-Layer Discipline:** Continue isolating clinical & financial rules inside dedicated service modules (`inventory/unit_tracker.py`, `inventory/services.py`, `donors/recognition.py`, `donors/wallet.py`) rather than Django views or fat templates, keeping views thin and reusable across HTML portals and future `/api/v1/` REST endpoints.
2. **Event-Driven Domain Hooks with `transaction.on_commit()`:** Decouple side effects (email, SMS, `AuditLog` exports, AI cache invalidation) cleanly via `on_commit` hooks so rolled-back clinical transactions never send phantom emergency alerts or thank-you notifications.
3. **Database Partitioning / Archival Strategy:** Append-only tables (`AuditLog`, `UnitEvent`, `StockAdjustmentLog`, `CreditTransaction`) grow continuously; add composite indexes on `(created_at, action)` / `(unit, created_at)` and annual cold archival policies once record volume scales.
4. **Separate Clinical Transfusion Records from Public/AI Views:** Maintain strict separation between medical screening logs (TTI results, deferral reasons) and public/AI data providers via dedicated Read-Only QuerySet methods (`BloodInventory.objects.available()`).

---

## 14. Top 5 Highest-Priority Recommended Next Development Tasks

1. **Fix Reserved-Stock Visibility Bugs (`patients/services.py` & `ai_assistant/services/inventory_service.py`) + Upgrade Production Stack (`Phase 11`)**
   - *Why first:* Prevents patients and the AI Assistant from seeing blood units that are already reserved for other recipients, and eliminates multi-worker/static-file deployment blockers before live pilots.
2. **Replace Synthetic QR SVG Generator with ISO/IEC 18004 `qrcode` Library (`Phase 11`)**
   - *Why second:* Currently printed donor verification certificates display non-scannable SVG patterns. Switching to `qrcode` makes existing certificates immediately scannable by real phones and creates the exact QR foundation needed for `BloodUnit`.
3. **Build Hospital Staff Accounts (`HospitalStaffMembership`) & Hospital Donation Intake / Verification UI (`Phase 12`)**
   - *Why third:* Hospitals currently cannot record or verify donations in their own portal (only via raw Django Admin) and must share a single hospital login. This unblocks both real hospital onboarding and Module K & L triggers.
4. **Implement Module K – `BloodUnit` Journey Tracker & Component Separation (`Phase 13`)**
   - *Why fourth:* Provides genuine real-world blood bank bag-level traceability, component splitting (`Whole Blood -> RBC/Plasma/Platelets`), immutable `UnitEvent` auditing, and de-identified QR timelines.
5. **Implement Scheduled Background Maintenance Jobs + TTI / Wastage Governance (`Phase 11 / 14`)**
   - *Why fifth:* Ensures expired batches, expiring reservation locks, critical low-stock alerts, and donor reminders happen reliably every day without manual admin intervention, while protecting cold-chain and disposal compliance.

---

**Audit Complete.** Awaiting your approval before implementing any phase or modifying codebase files.
