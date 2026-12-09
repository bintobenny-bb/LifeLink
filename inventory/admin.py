from django.contrib import admin
from accounts.models import User
from .models import (
    BloodInventory,
    BloodStockTransfer,
    BloodUnit,
    InventoryAllocation,
    StockAdjustmentLog,
    TTIScreeningPanel,
    UnitEvent,
    WastageRecord,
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


@admin.register(BloodUnit)
class BloodUnitAdmin(admin.ModelAdmin):
    list_display = (
        'unit_code',
        'blood_group',
        'component',
        'unit_status',
        'testing_status',
        'current_hospital',
        'expiry_date',
    )
    list_filter = ('unit_status', 'testing_status', 'blood_group', 'component')
    search_fields = ('unit_code', 'current_hospital__hospital_name', 'inventory_batch__batch_number')
    readonly_fields = ('public_tracking_token', 'created_at', 'updated_at')


@admin.register(UnitEvent)
class UnitEventAdmin(admin.ModelAdmin):
    list_display = ('unit', 'event_type', 'from_status', 'to_status', 'hospital', 'actor', 'created_at')
    list_filter = ('event_type',)
    search_fields = ('unit__unit_code', 'hospital__hospital_name', 'notes')
    readonly_fields = ('unit', 'event_type', 'from_status', 'to_status', 'hospital', 'actor', 'related_request', 'related_transfer', 'notes', 'created_at')

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(TTIScreeningPanel)
class TTIScreeningPanelAdmin(admin.ModelAdmin):
    list_display = ('unit', 'hospital', 'assay_method', 'reagent_lot_number', 'overall_status', 'screened_by', 'screened_at')
    list_filter = ('overall_status', 'assay_method')
    search_fields = ('unit__unit_code', 'reagent_lot_number', 'hospital__hospital_name')


@admin.register(WastageRecord)
class WastageRecordAdmin(admin.ModelAdmin):
    list_display = ('hospital', 'blood_unit', 'inventory_batch', 'units_discarded', 'reason', 'disposal_verified', 'recorded_by', 'witnessed_by', 'created_at')
    list_filter = ('reason', 'disposal_verified')
    search_fields = ('blood_unit__unit_code', 'inventory_batch__batch_number', 'hospital__hospital_name')
