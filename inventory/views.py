from django.shortcuts import get_object_or_404, render

from .models import BloodUnit


def public_unit_journey(request, token):
    """Privacy-preserving public QR timeline for a serialized BloodUnit.

    Never exposes donor identity, patient identity, or clinical request reasons.
    """
    unit = get_object_or_404(
        BloodUnit.objects.select_related("current_hospital", "parent_unit").prefetch_related(
            "events__hospital",
            "separated_components",
        ),
        public_tracking_token=token,
    )
    timeline_events = [
        {
            "event_type": ev.get_event_type_display(),
            "from_status": ev.from_status,
            "to_status": ev.to_status,
            "hospital_name": ev.hospital.hospital_name,
            "hospital_location": f"{ev.hospital.city}, {ev.hospital.state}",
            "created_at": ev.created_at,
            "notes": ev.notes,
        }
        for ev in unit.events.all()
    ]
    return render(
        request,
        "inventory/public_unit_journey.html",
        {
            "unit": unit,
            "timeline_events": timeline_events,
            "child_units": unit.separated_components.all(),
        },
    )
