from django.contrib import admin

from .models import LedgerEntry


@admin.register(LedgerEntry)
class LedgerEntryAdmin(admin.ModelAdmin):
    list_display = (
        "entry_date",
        "customer",
        "kind",
        "debit",
        "credit",
        "reference",
        "invoice",
    )
    list_filter = ("kind", "entry_date")
    search_fields = ("customer__name", "customer__phone", "description", "reference")
    date_hierarchy = "entry_date"
    ordering = ("-entry_date", "-id")

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
