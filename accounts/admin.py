from django.contrib import admin
from django.contrib.auth.admin import UserAdmin
from .models import AuditLog, User


@admin.register(User)
class CustomUserAdmin(UserAdmin):

    list_display = (
        'username',
        'email',
        'role',
        'phone_number',
        'is_active',
        'is_staff'
    )

    list_filter = (
        'role',
        'is_active',
        'is_staff'
    )

    search_fields = (
        'username',
        'email',
        'phone_number'
    )

    fieldsets = UserAdmin.fieldsets + (
        ('LifeLink Information', {
            'fields': (
                'role',
                'phone_number',
            )
        }),
    )

    add_fieldsets = UserAdmin.add_fieldsets + (
        ('LifeLink Information', {
            'fields': (
                'email',
                'role',
                'phone_number',
            )
        }),
    )


@admin.register(AuditLog)
class AuditLogAdmin(admin.ModelAdmin):
    list_display = (
        'created_at',
        'action',
        'actor',
        'target_model',
        'target_id',
        'ip_address',
    )
    list_filter = ('action',)
    search_fields = ('actor__username', 'target_model', 'target_id', 'details')
    readonly_fields = (
        'actor',
        'action',
        'target_model',
        'target_id',
        'ip_address',
        'details',
        'created_at',
    )
