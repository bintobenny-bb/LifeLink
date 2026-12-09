from django.contrib import admin, messages
from django.utils import timezone

from accounts.models import User
from .forms import BloodRequestAdminForm
from .models import (
    BloodRequest,
    EmergencyActivityLog,
    EmergencyBroadcast,
    EmergencyHospitalTarget,
    OPEN_REQUEST_STATUSES,
)


class RequestScopeFilter(admin.SimpleListFilter):
    title = "request scope"
    parameter_name = "request_scope"

    def lookups(self, request, model_admin):
        if not model_admin.has_view_permission(request):
            return ()
        return (("open", "Open requests"),)

    def queryset(self, request, queryset):
        if self.value() == "open" and request.user.is_staff:
            return queryset.filter(status__in=OPEN_REQUEST_STATUSES)
        return queryset


@admin.register(BloodRequest)
class BloodRequestAdmin(admin.ModelAdmin):
    form = BloodRequestAdminForm

    def has_view_permission(self, request, obj=None):
        return (
            request.user.is_staff
            and request.user.role == User.Role.ADMIN
        ) or super().has_view_permission(request, obj)

    list_display = (
        'request_number',
        'patient',
        'blood_group',
        'component',
        'units_required',
        'priority',
        'requesting_hospital',
        'requested_by',
        'required_by',
        'created_at',
        'status',
    )

    list_filter = (
        'blood_group',
        'component',
        'priority',
        'status',
        RequestScopeFilter,
        'created_at',
    )

    search_fields = (
        'request_number',
        'requested_by__username',
        'requested_by__email',
        'patient__user__username',
        'patient__user__first_name',
        'patient__user__last_name',
        'requesting_hospital__hospital_name',
        'reason',
    )

    readonly_fields = (
        'request_number',
        'created_at',
        'updated_at',
    )

    fieldsets = (
        ('Request Information', {
            'fields': (
                'request_number',
                'requested_by',
                'priority',
                'required_by',
                'status',
            )
        }),
        ('Patient & Hospital', {
            'fields': (
                'patient',
                'requesting_hospital',
            )
        }),
        ('Blood Requirement', {
            'fields': (
                'blood_group',
                'component',
                'units_required',
                'reason',
            )
        }),
        ('Administrative Review', {
            'fields': (
                'admin_notes',
            )
        }),
        ('Timestamps', {
            'fields': (
                'created_at',
                'updated_at',
            )
        }),
    )

    list_select_related = (
        'requested_by',
        'patient',
        'patient__user',
        'requesting_hospital',
    )

    list_per_page = 25
    ordering = ('-created_at',)

    actions = [
        'mark_under_review',
        'approve_requests',
        'mark_fulfilled',
        'reject_requests',
    ]

    def _bulk_update_status(self, request, queryset, new_status, label, level):
        updated = queryset.update(
            status=new_status,
            updated_at=timezone.now(),
        )
        self.message_user(
            request,
            f"{updated} blood request(s) marked as {label}.",
            level,
        )

    @admin.action(description="Mark selected requests as Under Review")
    def mark_under_review(self, request, queryset):
        self._bulk_update_status(
            request,
            queryset,
            BloodRequest.RequestStatus.UNDER_REVIEW,
            "Under Review",
            messages.INFO,
        )

    @admin.action(description="Approve selected blood requests")
    def approve_requests(self, request, queryset):
        self._bulk_update_status(
            request,
            queryset,
            BloodRequest.RequestStatus.APPROVED,
            "Approved",
            messages.SUCCESS,
        )

    @admin.action(description="Mark selected requests as Fulfilled")
    def mark_fulfilled(self, request, queryset):
        self._bulk_update_status(
            request,
            queryset,
            BloodRequest.RequestStatus.FULFILLED,
            "Fulfilled",
            messages.SUCCESS,
        )

    @admin.action(description="Reject selected blood requests")
    def reject_requests(self, request, queryset):
        self._bulk_update_status(
            request,
            queryset,
            BloodRequest.RequestStatus.REJECTED,
            "Rejected",
            messages.WARNING,
        )


@admin.register(EmergencyBroadcast)
class EmergencyBroadcastAdmin(admin.ModelAdmin):
    list_display = (
        'blood_request',
        'escalation_level',
        'status',
        'search_radius_km',
        'escalated_count',
        'created_at',
    )
    list_filter = ('escalation_level', 'status')
    search_fields = ('blood_request__request_number', 'notes')
    readonly_fields = ('created_at', 'updated_at', 'last_escalated_at', 'last_donor_wave_at')


@admin.register(EmergencyHospitalTarget)
class EmergencyHospitalTargetAdmin(admin.ModelAdmin):
    list_display = (
        'broadcast',
        'hospital',
        'distance_km',
        'matching_available_units',
        'response_status',
        'responded_at',
    )
    list_filter = ('response_status',)
    search_fields = (
        'broadcast__blood_request__request_number',
        'hospital__hospital_name',
    )
    readonly_fields = ('created_at', 'responded_at')


@admin.register(EmergencyActivityLog)
class EmergencyActivityLogAdmin(admin.ModelAdmin):
    list_display = ('broadcast', 'event_type', 'actor', 'summary', 'created_at')
    list_filter = ('event_type',)
    search_fields = ('broadcast__blood_request__request_number', 'summary', 'details')
    readonly_fields = ('created_at',)
