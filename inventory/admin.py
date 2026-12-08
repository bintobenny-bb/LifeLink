from django.contrib import admin
from accounts.models import User
from .models import BloodInventory


class InventoryScopeFilter(admin.SimpleListFilter):
    title = "inventory scope"
    parameter_name = "inventory_scope"

    def lookups(self, request, model_admin):
        if not model_admin.has_view_permission(request):
            return ()
        return (("available", "Available inventory"),)

    def queryset(self, request, queryset):
        if self.value() == "available" and request.user.is_staff:
            return queryset.available()
        return queryset


@admin.register(BloodInventory)
class BloodInventoryAdmin(admin.ModelAdmin):

    def has_view_permission(self, request, obj=None):
        return (
            request.user.is_staff
            and request.user.role == User.Role.ADMIN
        ) or super().has_view_permission(request, obj)

    list_display = (
        'batch_number',
        'hospital',
        'blood_group',
        'component',
        'units_available',
        'collection_date',
        'expiry_date',
        'testing_status',
        'inventory_status',
    )

    list_filter = (
        'blood_group',
        'component',
        'testing_status',
        'inventory_status',
        'hospital',
        InventoryScopeFilter,
    )

    search_fields = (
        'batch_number',
        'hospital__hospital_name',
        'storage_location',
    )

    readonly_fields = (
        'created_at',
        'updated_at',
    )

    date_hierarchy = 'collection_date'
