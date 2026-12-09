import json
import logging

from django.conf import settings
from django.http import JsonResponse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_POST

from accounts.rate_limit import check_rate_limit_with_retry
from inventory.clinical_quality import ClinicalQualityError, record_tti_screening
from inventory.models import BloodInventory, BloodUnit
from requests_app.models import BloodRequest

from .models import HospitalAPIKey, HospitalProfile

security_logger = logging.getLogger("lifelink.security")


def _extract_raw_api_key(request):
    header_key = request.headers.get("X-API-Key", "").strip()
    if header_key:
        return header_key
    auth_header = request.headers.get("Authorization", "").strip()
    if auth_header.lower().startswith("bearer "):
        return auth_header[7:].strip()
    return ""


def _authenticate_api_key(request, required_scope=None):
    raw_key = _extract_raw_api_key(request)
    if not raw_key:
        return None, JsonResponse(
            {"error": "Missing API key. Provide X-API-Key or Bearer token."},
            status=401,
        )

    key_hash = HospitalAPIKey.hash_key(raw_key)
    api_key = (
        HospitalAPIKey.objects.select_related("hospital", "hospital__user")
        .filter(key_hash=key_hash, is_active=True)
        .first()
    )
    if api_key is None:
        return None, JsonResponse({"error": "Invalid or revoked API key."}, status=401)

    if (
        api_key.hospital.verification_status
        != HospitalProfile.VerificationStatus.VERIFIED
    ):
        return None, JsonResponse(
            {"error": "Hospital must be verified to use /api/v1/ integrations."},
            status=403,
        )

    if required_scope and not getattr(api_key, required_scope, False):
        return None, JsonResponse(
            {"error": f"API key lacks required scope: {required_scope}."},
            status=403,
        )

    is_write = required_scope == "can_write_lims"
    limit = (
        getattr(settings, "LIFELINK_API_WRITE_RATE_LIMIT", 30)
        if is_write
        else getattr(settings, "LIFELINK_API_READ_RATE_LIMIT", 120)
    )
    window = getattr(settings, "LIFELINK_API_RATE_WINDOW_SECONDS", 60)
    bucket = "api_v1_write" if is_write else "api_v1_read"
    allowed, _, retry_after = check_rate_limit_with_retry(
        scope=bucket,
        identifier=f"key:{api_key.id}",
        limit=limit,
        window_seconds=window,
        increment=True,
    )
    if not allowed:
        security_logger.warning(
            "API rate limit exceeded: hospital_id=%s key_id=%s prefix=%s scope=%s",
            api_key.hospital_id,
            api_key.id,
            api_key.key_prefix,
            bucket,
        )
        resp = JsonResponse(
            {"error": "API rate limit exceeded. Please retry later."},
            status=429,
        )
        resp["Retry-After"] = str(max(1, int(retry_after)))
        return None, resp

    api_key.last_used_at = timezone.now()
    api_key.save(update_fields=["last_used_at"])
    return api_key, None


@require_GET
def api_v1_inventory(request):
    api_key, err = _authenticate_api_key(request, required_scope="can_read_inventory")
    if err:
        return err

    batches = (
        BloodInventory.objects.available()
        .filter(hospital=api_key.hospital)
        .order_by("expiry_date", "id")
    )
    data = [
        {
            "id": b.id,
            "batch_number": b.batch_number,
            "blood_group": b.blood_group,
            "component": b.component,
            "units_available": b.units_available,
            "units_reserved": b.units_reserved,
            "unreserved_units": max(0, b.units_available - b.units_reserved),
            "expiry_date": b.expiry_date.isoformat(),
            "testing_status": b.testing_status,
            "inventory_status": b.inventory_status,
        }
        for b in batches
    ]
    return JsonResponse(
        {
            "api_version": "v1",
            "hospital_id": api_key.hospital_id,
            "hospital_name": api_key.hospital.hospital_name,
            "count": len(data),
            "inventory": data,
        }
    )


@require_GET
def api_v1_units(request):
    api_key, err = _authenticate_api_key(request, required_scope="can_read_inventory")
    if err:
        return err

    units = BloodUnit.objects.filter(current_hospital=api_key.hospital).order_by("-id")[:100]
    data = [
        {
            "unit_code": u.unit_code,
            "blood_group": u.blood_group,
            "component": u.component,
            "unit_status": u.unit_status,
            "testing_status": u.testing_status,
            "collected_date": u.collected_date.isoformat(),
            "expiry_date": u.expiry_date.isoformat(),
            "inventory_batch_id": u.inventory_batch_id,
        }
        for u in units
    ]
    return JsonResponse(
        {
            "api_version": "v1",
            "hospital_id": api_key.hospital_id,
            "count": len(data),
            "units": data,
        }
    )


@csrf_exempt
@require_POST
def api_v1_unit_tti(request, unit_code):
    api_key, err = _authenticate_api_key(request, required_scope="can_write_lims")
    if err:
        return err

    unit = BloodUnit.objects.filter(
        unit_code=unit_code, current_hospital=api_key.hospital
    ).first()
    if unit is None:
        return JsonResponse(
            {"error": "Blood unit not found for this hospital."},
            status=404,
        )

    try:
        payload = json.loads(request.body.decode("utf-8") or "{}")
    except (ValueError, UnicodeDecodeError):
        return JsonResponse({"error": "Invalid JSON body."}, status=400)

    try:
        panel = record_tti_screening(
            hospital=api_key.hospital,
            unit_id=unit.id,
            actor=api_key.created_by or api_key.hospital.user,
            hiv_result=payload.get("hiv_result", ""),
            hbsag_result=payload.get("hbsag_result", ""),
            hcv_result=payload.get("hcv_result", ""),
            syphilis_result=payload.get("syphilis_result", ""),
            malaria_result=payload.get("malaria_result", ""),
            assay_method=payload.get("assay_method", ""),
            reagent_lot_number=(
                payload.get("reagent_lot_number")
                or payload.get("reagent_lot", "")
            ),
            notes=payload.get("notes", "Submitted via /api/v1/ LIMS integration."),
        )
    except ClinicalQualityError as exc:
        return JsonResponse({"error": str(exc)}, status=400)

    unit.refresh_from_db()
    return JsonResponse(
        {
            "api_version": "v1",
            "unit_code": unit.unit_code,
            "panel_id": panel.id,
            "overall_status": panel.overall_status,
            "unit_testing_status": unit.testing_status,
            "unit_status": unit.unit_status,
        },
        status=201,
    )


@require_GET
def api_v1_requests(request):
    api_key, err = _authenticate_api_key(request, required_scope="can_read_his")
    if err:
        return err

    reqs = BloodRequest.objects.filter(
        requesting_hospital=api_key.hospital
    ).order_by("-created_at", "-id")[:100]
    data = [
        {
            "request_number": r.request_number,
            "blood_group": r.blood_group,
            "component": r.component,
            "units_required": r.units_required,
            "priority": r.priority,
            "status": r.status,
            "required_by": r.required_by.isoformat() if r.required_by else None,
        }
        for r in reqs
    ]
    return JsonResponse(
        {
            "api_version": "v1",
            "hospital_id": api_key.hospital_id,
            "count": len(data),
            "requests": data,
        }
    )
