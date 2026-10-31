from django.contrib import admin

from .models import Batch, Distributor, PurchaseOrder, PurchaseOrderLine, StockMovement


class StockMovementInline(admin.TabularInline):
    model = StockMovement
    extra = 0
    can_delete = False
    fields = ("created_at", "qty_delta", "reason", "reference", "created_by")
    readonly_fields = fields

    def has_add_permission(self, request, obj=None):
        return False


@admin.register(Batch)
class BatchAdmin(admin.ModelAdmin):
    list_display = (
        "product",
        "batch_no",
        "expiry_date",
        "mrp",
        "internal_code",
        "received_at",
        "distributor",
    )
    list_filter = ("expiry_date", "distributor")
    search_fields = ("product__name", "product__code", "batch_no", "internal_code")
    autocomplete_fields = ("product",)
    readonly_fields = ("internal_code",)
    inlines = [StockMovementInline]
    date_hierarchy = "expiry_date"


@admin.register(StockMovement)
class StockMovementAdmin(admin.ModelAdmin):
    list_display = ("batch", "qty_delta", "reason", "reference", "created_at", "created_by")
    list_filter = ("reason", "created_at")
    search_fields = ("batch__product__name", "batch__batch_no", "reference")
    date_hierarchy = "created_at"

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(Distributor)
class DistributorAdmin(admin.ModelAdmin):
    list_display = ("name", "phone")
    search_fields = ("name", "phone", "address")

    def has_delete_permission(self, request, obj=None):
        return False


class PurchaseOrderLineInline(admin.TabularInline):
    model = PurchaseOrderLine
    extra = 0


@admin.register(PurchaseOrder)
class PurchaseOrderAdmin(admin.ModelAdmin):
    list_display = ("order_number", "distributor", "status", "expected_delivery_date", "created_at")
    list_filter = ("status", "distributor")
    search_fields = ("distributor__name", "notes")
    inlines = [PurchaseOrderLineInline]
