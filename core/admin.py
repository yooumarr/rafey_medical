from django.contrib import admin
from django.utils.html import format_html

from .models import NumberSeries, ShopSettings


@admin.register(ShopSettings)
class ShopSettingsAdmin(admin.ModelAdmin):
    fieldsets = (
        (None, {"fields": ("shop_name", "address", "phone")}),
        ("Statutory", {"fields": ("gstin", "drug_licence")}),
        ("Printing", {"fields": ("footer_note",)}),
    )

    def has_add_permission(self, request):
        return not ShopSettings.objects.exists()

    def has_delete_permission(self, request, obj=None):
        return False

    def changelist_view(self, request, extra_context=None):
        ShopSettings.get()
        return super().changelist_view(request, extra_context)


@admin.register(NumberSeries)
class NumberSeriesAdmin(admin.ModelAdmin):
    list_display = ("key", "prefix", "next_value", "updated_at")
    readonly_fields = ("key", "prefix", "next_value", "updated_at")
    search_fields = ("key",)

    def next_number_display(self, obj):
        return format_html("<code>{}{:04d}</code>", obj.prefix, obj.next_value)

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
