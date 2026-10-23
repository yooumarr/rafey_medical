from django.contrib import admin

from .models import Customer, Invoice, InvoiceLine


class InvoiceLineInline(admin.TabularInline):
    model = InvoiceLine
    extra = 0
    can_delete = False
    fields = (
        "product_name",
        "batch_no",
        "expiry_label",
        "sold_unit",
        "units_sold",
        "qty_pieces",
        "unit_price",
        "discount",
        "amount",
    )
    readonly_fields = fields

    def has_add_permission(self, request, obj=None):
        return False


@admin.register(Customer)
class CustomerAdmin(admin.ModelAdmin):
    list_display = ("name", "phone", "created_at")
    search_fields = ("name", "phone")


@admin.register(Invoice)
class InvoiceAdmin(admin.ModelAdmin):
    list_display = (
        "number",
        "customer_name",
        "status",
        "total",
        "amount_paid",
        "issued_at",
        "print_count",
    )
    list_filter = ("status", "issued_at")
    search_fields = ("number", "customer_name", "customer_phone")
    date_hierarchy = "issued_at"
    inlines = [InvoiceLineInline]
    readonly_fields = (
        "number",
        "fy",
        "subtotal",
        "discount_total",
        "total",
        "issued_at",
        "printed_at",
        "print_count",
        "voided_at",
        "created_at",
        "updated_at",
    )
