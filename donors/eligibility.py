from datetime import timedelta

from django.conf import settings
from django.utils import timezone

from .models import DonationRecord

DEFAULT_ELIGIBILITY_RULES = {
    "MIN_AGE_YEARS": 18,
    "MAX_AGE_YEARS": 65,
    "INTERVAL_DAYS": {
        "WHOLE_BLOOD": {"DEFAULT": 90, "FEMALE": 120},
        "RED_CELLS": {"DEFAULT": 112, "FEMALE": 168},
        "PLASMA": {"DEFAULT": 28, "FEMALE": 28},
        "PLATELETS": {"DEFAULT": 7, "FEMALE": 14},
    },
    "CROSS_DONATION_MIN_DAYS": {
        "WHOLE_BLOOD": 56,
        "RED_CELLS": 112,
        "PLASMA": 14,
        "PLATELETS": 7,
    },
}

ELIGIBILITY_DISCLAIMER = (
    "This eligibility calculation is informational guidance based on configured "
    "medical donation guidelines and is not a substitute for on-site clinical "
    "hemoglobin, vital-sign, and physician screening."
)


def get_eligibility_rules():
    """Merge project settings over defaults so rules remain runtime-configurable."""
    configured = getattr(settings, "LIFELINK_DONOR_ELIGIBILITY_RULES", {}) or {}
    merged_intervals = dict(DEFAULT_ELIGIBILITY_RULES["INTERVAL_DAYS"])
    merged_intervals.update(configured.get("INTERVAL_DAYS", {}))

    merged_cross = dict(DEFAULT_ELIGIBILITY_RULES["CROSS_DONATION_MIN_DAYS"])
    merged_cross.update(configured.get("CROSS_DONATION_MIN_DAYS", {}))

    return {
        "MIN_AGE_YEARS": int(
            configured.get(
                "MIN_AGE_YEARS", DEFAULT_ELIGIBILITY_RULES["MIN_AGE_YEARS"]
            )
        ),
        "MAX_AGE_YEARS": int(
            configured.get(
                "MAX_AGE_YEARS", DEFAULT_ELIGIBILITY_RULES["MAX_AGE_YEARS"]
            )
        ),
        "INTERVAL_DAYS": merged_intervals,
        "CROSS_DONATION_MIN_DAYS": merged_cross,
    }


def get_required_interval_days(donation_type, gender, rules=None):
    """Return configured waiting interval in days for a donation type and donor gender."""
    active_rules = rules or get_eligibility_rules()
    type_rule = active_rules["INTERVAL_DAYS"].get(donation_type, 90)
    if isinstance(type_rule, dict):
        return int(type_rule.get(gender, type_rule.get("DEFAULT", 90)))
    return int(type_rule)


def _calculate_age_years(date_of_birth, as_of_date):
    return (
        as_of_date.year
        - date_of_birth.year
        - (
            (as_of_date.month, as_of_date.day)
            < (date_of_birth.month, date_of_birth.day)
        )
    )


def _evaluate_for_type(
    donor,
    *,
    target_donation_type,
    as_of_date,
    age_years,
    verified_records,
    deferred_records,
    rules,
):
    interval_days = get_required_interval_days(
        target_donation_type, donor.gender, rules
    )
    reasons = []
    block_status = None
    earliest_date = as_of_date

    min_age = rules["MIN_AGE_YEARS"]
    max_age = rules["MAX_AGE_YEARS"]
    if age_years < min_age or age_years > max_age:
        block_status = "INELIGIBLE_AGE"
        reasons.append(
            f"Donor age ({age_years} years) falls outside the configured "
            f"{min_age}-{max_age} year donation range."
        )

    for record in deferred_records:
        deferral_until = record.donation_date + timedelta(
            days=record.deferral_days
        )
        if deferral_until > as_of_date:
            if deferral_until > earliest_date:
                earliest_date = deferral_until
            if block_status is None:
                block_status = "DEFERRED_MEDICAL"
            detail = (
                f" ({record.deferral_reason})"
                if record.deferral_reason
                else ""
            )
            reasons.append(
                f"Active deferral{detail} until {deferral_until.strftime('%d %b %Y')}."
            )

    required_wait_for_display = interval_days
    for record in verified_records:
        if record.donation_type == target_donation_type:
            base_wait = get_required_interval_days(
                target_donation_type, donor.gender, rules
            )
        else:
            base_wait = int(
                rules["CROSS_DONATION_MIN_DAYS"].get(record.donation_type, 56)
            )
        total_wait = base_wait + int(record.deferral_days or 0)
        eligible_after = record.donation_date + timedelta(days=total_wait)
        if eligible_after > as_of_date:
            if eligible_after > earliest_date:
                earliest_date = eligible_after
            required_wait_for_display = max(required_wait_for_display, total_wait)
            if block_status not in {"INELIGIBLE_AGE", "DEFERRED_MEDICAL"}:
                block_status = "DEFERRED_INTERVAL"
            reasons.append(
                f"Last {record.get_donation_type_display().lower()} donation on "
                f"{record.donation_date.strftime('%d %b %Y')} requires a "
                f"{total_wait}-day recovery interval before this donation type."
            )

    if block_status is None:
        return {
            "donation_type": target_donation_type,
            "label": dict(DonationRecord.DonationType.choices).get(
                target_donation_type, target_donation_type
            ),
            "interval_days": required_wait_for_display,
            "next_eligible_date": as_of_date,
            "days_remaining": 0,
            "status": "ELIGIBLE",
            "status_label": "Eligible Now",
            "is_eligible": True,
            "reasons": reasons,
        }

    status_labels = {
        "INELIGIBLE_AGE": "Age Out of Range",
        "DEFERRED_MEDICAL": "Medical Deferral Active",
        "DEFERRED_INTERVAL": "In Recovery Interval",
    }
    days_remaining = max(0, (earliest_date - as_of_date).days)
    return {
        "donation_type": target_donation_type,
        "label": dict(DonationRecord.DonationType.choices).get(
            target_donation_type, target_donation_type
        ),
        "interval_days": required_wait_for_display,
        "next_eligible_date": (
            None if block_status == "INELIGIBLE_AGE" else earliest_date
        ),
        "days_remaining": days_remaining,
        "status": block_status,
        "status_label": status_labels[block_status],
        "is_eligible": False,
        "reasons": reasons,
    }


def calculate_donor_eligibility(
    donor,
    *,
    target_donation_type=DonationRecord.DonationType.WHOLE_BLOOD,
    as_of_date=None,
):
    """Evaluate donor donation readiness across configurable medical guidelines."""
    today = as_of_date or timezone.localdate()
    rules = get_eligibility_rules()
    age_years = _calculate_age_years(donor.date_of_birth, today)

    if target_donation_type not in DonationRecord.DonationType.values:
        target_donation_type = DonationRecord.DonationType.WHOLE_BLOOD

    records = list(
        donor.donation_records.filter(
            verification_status__in=[
                DonationRecord.VerificationStatus.VERIFIED,
                DonationRecord.VerificationStatus.DEFERRED,
            ]
        ).order_by("-donation_date", "-id")
    )
    verified_records = [
        r
        for r in records
        if r.verification_status == DonationRecord.VerificationStatus.VERIFIED
    ]
    deferred_records = [
        r
        for r in records
        if r.verification_status == DonationRecord.VerificationStatus.DEFERRED
        and (r.deferral_days or 0) > 0
    ]

    last_verified = verified_records[0] if verified_records else None
    primary = _evaluate_for_type(
        donor,
        target_donation_type=target_donation_type,
        as_of_date=today,
        age_years=age_years,
        verified_records=verified_records,
        deferred_records=deferred_records,
        rules=rules,
    )

    type_breakdown = [
        _evaluate_for_type(
            donor,
            target_donation_type=dtype_value,
            as_of_date=today,
            age_years=age_years,
            verified_records=verified_records,
            deferred_records=deferred_records,
            rules=rules,
        )
        for dtype_value, _ in DonationRecord.DonationType.choices
    ]

    active_deferral_until = None
    active_deferral_reason = ""
    for record in deferred_records:
        until = record.donation_date + timedelta(days=record.deferral_days)
        if until > today and (
            active_deferral_until is None or until > active_deferral_until
        ):
            active_deferral_until = until
            active_deferral_reason = record.deferral_reason

    return {
        "as_of_date": today,
        "age_years": age_years,
        "target_donation_type": target_donation_type,
        "target_donation_type_label": primary["label"],
        "status": primary["status"],
        "status_label": primary["status_label"],
        "is_eligible": primary["is_eligible"],
        "reasons": primary["reasons"],
        "required_interval_days": primary["interval_days"],
        "next_eligible_date": primary["next_eligible_date"],
        "days_remaining": primary["days_remaining"],
        "last_donation": last_verified,
        "last_donation_date": (
            last_verified.donation_date if last_verified else None
        ),
        "last_donation_type_label": (
            last_verified.get_donation_type_display() if last_verified else None
        ),
        "active_deferral_until": active_deferral_until,
        "active_deferral_reason": active_deferral_reason,
        "type_eligibility": type_breakdown,
        "rules": rules,
        "disclaimer": ELIGIBILITY_DISCLAIMER,
    }
