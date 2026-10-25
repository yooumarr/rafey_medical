from django.contrib import admin

from .models import LedgerEntry, LedgerEntryChange


class ReadOnlyAdmin(admin.ModelAdmin):
    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(LedgerEntry)
class LedgerEntryAdmin(ReadOnlyAdmin):
    list_display = (
        "entry_date",
        "customer",
        "kind",
        "debit",
        "credit",
        "reference",
        "invoice",
        "edited_at",
    )
    list_filter = ("kind", "entry_date")
    search_fields = ("customer__name", "customer__phone", "description", "reference")
    date_hierarchy = "entry_date"
    ordering = ("-entry_date", "-id")


@admin.register(LedgerEntryChange)
class LedgerEntryChangeAdmin(ReadOnlyAdmin):
    list_display = ("created_at", "customer", "action", "entry_kind", "changed_by")
    list_filter = ("action", "entry_kind")
    search_fields = ("customer__name", "customer__phone")
    ordering = ("-created_at", "-id")
