from django.contrib import admin
from accounts.models import User
from .models import (
    BloodInventory,
    BloodStockTransfer,
    InventoryAllocation,
    StockAdjustmentLog,
)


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
        'units_reserved',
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


@admin.register(InventoryAllocation)
class InventoryAllocationAdmin(admin.ModelAdmin):
    list_display = (
        'blood_request',
        'inventory_batch',
        'hospital',
        'units_allocated',
        'units_issued',
        'status',
        'crossmatch_verified',
        'allocated_at',
    )
    list_filter = ('status', 'crossmatch_verified', 'hospital')
    search_fields = (
        'blood_request__request_number',
        'inventory_batch__batch_number',
        'hospital__hospital_name',
    )
    readonly_fields = ('allocated_at', 'issued_at', 'released_at', 'updated_at')


@admin.register(StockAdjustmentLog)
class StockAdjustmentLogAdmin(admin.ModelAdmin):
    list_display = (
        'inventory_batch',
        'action_type',
        'available_delta',
        'reserved_delta',
        'available_after',
        'reserved_after',
        'performed_by',
        'created_at',
    )
    list_filter = ('action_type',)
    search_fields = (
        'inventory_batch__batch_number',
        'blood_request__request_number',
        'notes',
    )
    readonly_fields = ('created_at',)


@admin.register(BloodStockTransfer)
class BloodStockTransferAdmin(admin.ModelAdmin):
    list_display = (
        'source_hospital',
        'destination_hospital',
        'source_batch',
        'units_requested',
        'units_transferred',
        'status',
        'created_at',
    )
    list_filter = ('status',)
    search_fields = (
        'source_hospital__hospital_name',
        'destination_hospital__hospital_name',
        'source_batch__batch_number',
    )
    readonly_fields = ('created_at', 'completed_at', 'updated_at')
