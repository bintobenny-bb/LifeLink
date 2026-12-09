from collections import defaultdict
from datetime import timedelta
import math

from django.db.models import F, Sum
from django.utils import timezone

from accounts.models import User
from hospitals.models import HospitalProfile
from inventory.models import BloodInventory
from notifications.models import Notification
from notifications.services import create_notification
from requests_app.models import BloodRequest

LOW_STOCK_HOSPITAL_THRESHOLD = 5

FORECAST_DISCLAIMER = (
    "Forecasts are statistical estimates computed strictly from recorded "
    "LifeLink blood requests and inventory batches. They are advisory planning "
    "indicators and not guaranteed clinical demand outcomes."
)


def _season_for_month(month):
    if month in (12, 1, 2):
        return ("WINTER", "Winter (Dec-Feb)")
    if month in (3, 4, 5):
        return ("SUMMER", "Summer (Mar-May)")
    if month in (6, 7, 8, 9):
        return ("MONSOON", "Monsoon (Jun-Sep)")
    return ("POST_MONSOON", "Post-Monsoon (Oct-Nov)")


def _month_sequence(start_ym, end_ym):
    """Return inclusive list of (year, month) tuples from start_ym to end_ym."""
    y, m = start_ym
    end_y, end_m = end_ym
    seq = []
    while (y, m) <= (end_y, end_m):
        seq.append((y, m))
        m += 1
        if m > 12:
            m = 1
            y += 1
    return seq


def _predict_next_from_history(series):
    """Weighted moving average + dampened recent trend baseline (never negative)."""
    if not series:
        return 0.0
    if len(series) == 1:
        return round(float(series[0]), 1)

    # Recency weights emphasize newer months while smoothing single-month spikes
    weights = [idx + 1 for idx in range(len(series))]
    weighted_avg = sum(v * w for v, w in zip(series, weights)) / sum(weights)

    recent_delta = series[-1] - series[-2]
    dampened = max(0.0, weighted_avg + 0.25 * recent_delta)
    return round(dampened, 1)


def _evaluate_rolling_backtest(series_by_group):
    """Evaluate baseline forecasts via rolling out-of-sample holdouts on real history."""
    errors = []
    squared_errors = []
    actuals = []

    for series in series_by_group.values():
        if len(series) < 3:
            continue
        for idx in range(2, len(series)):
            pred = _predict_next_from_history(series[:idx])
            actual = float(series[idx])
            err = abs(pred - actual)
            errors.append(err)
            squared_errors.append((pred - actual) ** 2)
            actuals.append(actual)

    holdout_points = len(errors)
    if holdout_points == 0:
        return {
            "holdout_points": 0,
            "mae": None,
            "rmse": None,
            "mean_actual": None,
            "reliability_status": "INSUFFICIENT_HISTORY",
            "reliability_label": "Insufficient History (Exploratory Only)",
            "summary": (
                "Fewer than 3 monthly buckets are recorded per blood group; "
                "baseline accuracy cannot yet be backtested."
            ),
        }

    mae = round(sum(errors) / holdout_points, 2)
    rmse = round(math.sqrt(sum(squared_errors) / holdout_points), 2)
    mean_actual = round(sum(actuals) / holdout_points, 2)
    error_ratio = mae / mean_actual if mean_actual > 0 else mae

    if holdout_points >= 4 and error_ratio <= 0.45:
        status = "RELIABLE"
        label = "Validated Baseline"
        summary = (
            f"Evaluated across {holdout_points} historical holdout periods "
            f"(MAE {mae} units, RMSE {rmse} units)."
        )
    else:
        status = "LIMITED"
        label = "Limited Historical Sample"
        summary = (
            f"Evaluated across {holdout_points} holdout period(s) "
            f"(MAE {mae} units, RMSE {rmse} units); gather more history for higher precision."
        )

    return {
        "holdout_points": holdout_points,
        "mae": mae,
        "rmse": rmse,
        "mean_actual": mean_actual,
        "reliability_status": status,
        "reliability_label": label,
        "summary": summary,
    }


def generate_blood_demand_insights(*, as_of_date=None):
    """Compute demand analytics, backtested forecasts, and shortage risks."""
    today = as_of_date or timezone.localdate()
    soon_cutoff = today + timedelta(days=7)
    recent_30_cutoff = today - timedelta(days=30)
    prior_60_cutoff = today - timedelta(days=60)

    requests_rows = list(
        BloodRequest.objects.exclude(
            status=BloodRequest.RequestStatus.CANCELLED
        ).values_list(
            "blood_group",
            "component",
            "units_required",
            "requesting_hospital_id",
            "priority",
            "status",
            "created_at",
        )
    )

    bg_labels = dict(BloodRequest.BloodGroup.choices)
    comp_labels = dict(BloodRequest.Component.choices)

    total_by_group = defaultdict(int)
    req_count_by_group = defaultdict(int)
    recent_30_by_group = defaultdict(int)
    prior_30_by_group = defaultdict(int)

    comp_units = defaultdict(int)
    comp_requests = defaultdict(int)
    hospital_units = defaultdict(int)
    hospital_requests = defaultdict(int)
    seasonal_units = defaultdict(int)
    seasonal_requests = defaultdict(int)

    month_totals = defaultdict(lambda: {"requests": 0, "units": 0})
    group_month_units = defaultdict(lambda: defaultdict(int))
    observed_yms = []

    for (
        bg,
        comp,
        units,
        hosp_id,
        _priority,
        _status,
        created_at,
    ) in requests_rows:
        local_dt = timezone.localtime(created_at)
        req_date = local_dt.date()
        ym = (req_date.year, req_date.month)
        observed_yms.append(ym)

        total_by_group[bg] += units
        req_count_by_group[bg] += 1
        if req_date >= recent_30_cutoff:
            recent_30_by_group[bg] += units
        elif req_date >= prior_60_cutoff:
            prior_30_by_group[bg] += units

        comp_units[comp] += units
        comp_requests[comp] += 1

        if hosp_id is not None:
            hospital_units[hosp_id] += units
            hospital_requests[hosp_id] += 1

        season_key, _ = _season_for_month(req_date.month)
        seasonal_units[season_key] += units
        seasonal_requests[season_key] += 1

        month_totals[ym]["requests"] += 1
        month_totals[ym]["units"] += units
        group_month_units[bg][ym] += units

    # Build continuous month axis across observed data so zero-demand months are modeled honestly
    all_months = []
    if observed_yms:
        all_months = _month_sequence(min(observed_yms), max(observed_yms))

    monthly_demand = []
    for y, m in all_months[-12:]:
        stats = month_totals[(y, m)]
        monthly_demand.append({
            "month_key": f"{y:04d}-{m:02d}",
            "requests": stats["requests"],
            "units": stats["units"],
        })

    series_by_group = {}
    for bg, _ in BloodRequest.BloodGroup.choices:
        if all_months:
            series_by_group[bg] = [
                group_month_units[bg].get(ym, 0) for ym in all_months
            ]
        else:
            series_by_group[bg] = []

    evaluation = _evaluate_rolling_backtest(series_by_group)

    # Current cleared unreserved stock & expiring stock
    available_qs = BloodInventory.objects.available()
    stock_by_group = {
        row["blood_group"]: row["units"] or 0
        for row in available_qs.values("blood_group").annotate(
            units=Sum(F("units_available") - F("units_reserved"))
        )
    }
    expiring_by_group = {
        row["blood_group"]: row["units"] or 0
        for row in available_qs.filter(expiry_date__lte=soon_cutoff)
        .values("blood_group")
        .annotate(units=Sum(F("units_available") - F("units_reserved")))
    }

    blood_group_forecasts = []
    shortage_alerts = []
    for bg, label in BloodRequest.BloodGroup.choices:
        series = series_by_group[bg]
        predicted = _predict_next_from_history(series)
        current_stock = stock_by_group.get(bg, 0)
        expiring_soon = expiring_by_group.get(bg, 0)
        recent_30 = recent_30_by_group.get(bg, 0)
        prior_30 = prior_30_by_group.get(bg, 0)

        if recent_30 > prior_30:
            trend = "RISING"
            trend_label = "Rising"
        elif recent_30 < prior_30:
            trend = "EASING"
            trend_label = "Easing"
        else:
            trend = "STABLE"
            trend_label = "Stable"

        effective_stock = max(0, current_stock - expiring_soon)
        if predicted > 0 and effective_stock < math.ceil(predicted * 0.5):
            risk = "CRITICAL"
            risk_label = "Critical Risk"
            deficit = max(1, math.ceil(predicted - effective_stock))
            action = (
                f"Replenish +{deficit} unit(s) urgently via donor mobilization "
                f"or hospital stock transfer."
            )
        elif predicted > 0 and effective_stock < predicted:
            risk = "HIGH"
            risk_label = "High Risk"
            deficit = max(1, math.ceil(predicted - effective_stock))
            action = (
                f"Schedule +{deficit} unit(s) replenishment to cover projected demand."
            )
        elif current_stock <= LOW_STOCK_HOSPITAL_THRESHOLD and total_by_group.get(bg, 0) > 0:
            risk = "MODERATE"
            risk_label = "Watch Stock"
            action = "Maintain buffer stock and monitor near-expiry units."
        else:
            risk = "LOW"
            risk_label = "Adequate"
            action = "Current unreserved inventory covers baseline forecast."

        entry = {
            "blood_group": bg,
            "label": label,
            "historical_total_units": total_by_group.get(bg, 0),
            "historical_requests": req_count_by_group.get(bg, 0),
            "recent_30d_units": recent_30,
            "prior_30d_units": prior_30,
            "trend": trend,
            "trend_label": trend_label,
            "predicted_demand": predicted,
            "current_stock": current_stock,
            "expiring_7d_units": expiring_soon,
            "effective_stock": effective_stock,
            "shortage_risk": risk,
            "shortage_risk_label": risk_label,
            "recommendation": action,
        }
        blood_group_forecasts.append(entry)
        if risk in {"CRITICAL", "HIGH"}:
            shortage_alerts.append(entry)

    shortage_alerts.sort(
        key=lambda row: (
            0 if row["shortage_risk"] == "CRITICAL" else 1,
            -row["predicted_demand"],
        )
    )

    total_all_units = sum(comp_units.values())
    component_demand = sorted(
        [
            {
                "component": value,
                "label": comp_labels[value],
                "requests": comp_requests.get(value, 0),
                "units": comp_units.get(value, 0),
                "share_pct": (
                    round(comp_units.get(value, 0) * 100 / total_all_units)
                    if total_all_units
                    else 0
                ),
            }
            for value, _ in BloodRequest.Component.choices
        ],
        key=lambda row: (-row["units"], -row["requests"], row["label"]),
    )

    seasonal_defs = (
        ("WINTER", "Winter (Dec-Feb)"),
        ("SUMMER", "Summer (Mar-May)"),
        ("MONSOON", "Monsoon (Jun-Sep)"),
        ("POST_MONSOON", "Post-Monsoon (Oct-Nov)"),
    )
    seasonal_demand = [
        {
            "season": key,
            "label": label,
            "requests": seasonal_requests.get(key, 0),
            "units": seasonal_units.get(key, 0),
            "share_pct": (
                round(seasonal_units.get(key, 0) * 100 / total_all_units)
                if total_all_units
                else 0
            ),
        }
        for key, label in seasonal_defs
    ]

    hospital_stock_map = {
        row["hospital_id"]: row["units"] or 0
        for row in available_qs.values("hospital_id").annotate(
            units=Sum(F("units_available") - F("units_reserved"))
        )
    }
    verified_hospitals = list(
        HospitalProfile.objects.filter(
            verification_status=HospitalProfile.VerificationStatus.VERIFIED
        ).order_by("hospital_name")
    )

    hospital_trends = []
    low_stock_hospitals = []
    for hosp in verified_hospitals:
        avail = hospital_stock_map.get(hosp.id, 0)
        req_units = hospital_units.get(hosp.id, 0)
        req_count = hospital_requests.get(hosp.id, 0)
        is_low = avail <= LOW_STOCK_HOSPITAL_THRESHOLD
        row = {
            "hospital": hosp,
            "requests_count": req_count,
            "units_requested": req_units,
            "available_units": avail,
            "is_low_stock": is_low,
        }
        hospital_trends.append(row)
        if is_low:
            low_stock_hospitals.append(row)

    hospital_trends.sort(
        key=lambda r: (-r["units_requested"], r["available_units"], r["hospital"].hospital_name)
    )
    low_stock_hospitals.sort(
        key=lambda r: (r["available_units"], -r["units_requested"], r["hospital"].hospital_name)
    )

    return {
        "has_data": bool(requests_rows),
        "total_requests_analyzed": len(requests_rows),
        "total_units_analyzed": total_all_units,
        "months_observed": len(all_months),
        "evaluation": evaluation,
        "blood_group_forecasts": blood_group_forecasts,
        "shortage_alerts": shortage_alerts,
        "monthly_demand": monthly_demand,
        "component_demand": component_demand,
        "seasonal_demand": seasonal_demand,
        "hospital_trends": hospital_trends[:10],
        "low_stock_hospitals": low_stock_hospitals,
        "disclaimer": FORECAST_DISCLAIMER,
    }


def dispatch_shortage_alerts_to_admins(*, insights=None):
    """Send non-duplicate shortage alert notifications to staff administrators."""
    report = insights or generate_blood_demand_insights()
    shortage_alerts = report["shortage_alerts"]
    low_hospitals = report["low_stock_hospitals"]

    if not shortage_alerts and not low_hospitals:
        return 0

    cutoff = timezone.now() - timedelta(hours=24)
    if Notification.objects.filter(
        notification_type=Notification.NotificationType.INVENTORY_ALERT,
        title__startswith="AI Demand Shortage Alert",
        created_at__gte=cutoff,
    ).exists():
        return 0

    groups_text = (
        ", ".join(
            f"{row['blood_group']} ({row['shortage_risk_label']}: pred {row['predicted_demand']}u vs {row['effective_stock']}u eff.)"
            for row in shortage_alerts[:5]
        )
        or "None"
    )
    hospitals_text = (
        ", ".join(
            f"{row['hospital'].hospital_name} ({row['available_units']}u)"
            for row in low_hospitals[:5]
        )
        or "None"
    )

    admins = list(User.objects.filter(role=User.Role.ADMIN, is_staff=True))
    sent = 0
    for admin_user in admins:
        create_notification(
            recipient=admin_user,
            notification_type=Notification.NotificationType.INVENTORY_ALERT,
            title=f"AI Demand Shortage Alert ({timezone.localdate().strftime('%d %b %Y')})",
            message=(
                f"Predicted shortage groups: {groups_text}. "
                f"Low-stock verified hospitals: {hospitals_text}. "
                f"Model status: {report['evaluation']['reliability_label']}."
            ),
        )
        sent += 1
    return sent
