from django.contrib import admin
from .models import (
    CampRegistration,
    DonationAppointment,
    DonationCamp,
    DonationRecord,
    DonorAlert,
    DonorProfile,
)


@admin.register(DonorProfile)
class DonorProfileAdmin(admin.ModelAdmin):

    list_display = (
        'user',
        'blood_group',
        'gender',
        'city',
        'district',
        'is_available',
        'contact_consent',
        'location_sharing_consent',
    )

    list_filter = (
        'blood_group',
        'gender',
        'is_available',
        'contact_consent',
        'location_sharing_consent',
        'district',
    )

    search_fields = (
        'user__username',
        'user__email',
        'user__phone_number',
        'city',
        'district',
        'blood_group',
    )

    readonly_fields = (
        'availability_updated_at',
        'created_at',
        'updated_at',
    )


@admin.register(DonationRecord)
class DonationRecordAdmin(admin.ModelAdmin):

    list_display = (
        'donor',
        'hospital',
        'donation_type',
        'donation_date',
        'units_donated',
        'verification_status',
        'certificate_number',
    )

    list_filter = (
        'verification_status',
        'donation_type',
        'donation_date',
    )

    search_fields = (
        'donor__user__username',
        'donor__user__email',
        'hospital__hospital_name',
        'certificate_number',
    )

    readonly_fields = (
        'created_at',
        'updated_at',
    )


@admin.register(DonorAlert)
class DonorAlertAdmin(admin.ModelAdmin):

    list_display = (
        'hospital',
        'donor',
        'blood_request',
        'response_status',
        'responded_at',
        'created_at',
    )

    list_filter = (
        'response_status',
        'hospital',
    )

    search_fields = (
        'donor__user__username',
        'hospital__hospital_name',
        'blood_request__request_number',
    )

    readonly_fields = (
        'responded_at',
        'created_at',
        'updated_at',
    )


@admin.register(DonationCamp)
class DonationCampAdmin(admin.ModelAdmin):
    list_display = (
        'title',
        'hospital',
        'city',
        'district',
        'camp_date',
        'capacity',
        'status',
    )
    list_filter = ('status', 'camp_date', 'district')
    search_fields = ('title', 'venue', 'city', 'hospital__hospital_name')


@admin.register(CampRegistration)
class CampRegistrationAdmin(admin.ModelAdmin):
    list_display = ('camp', 'donor', 'status', 'registered_at')
    list_filter = ('status',)
    search_fields = ('camp__title', 'donor__user__username')


@admin.register(DonationAppointment)
class DonationAppointmentAdmin(admin.ModelAdmin):
    list_display = (
        'donor',
        'hospital',
        'appointment_date',
        'time_slot',
        'donation_type',
        'status',
    )
    list_filter = ('status', 'time_slot', 'appointment_date')
    search_fields = ('donor__user__username', 'hospital__hospital_name')
