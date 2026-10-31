from django.contrib import admin

from .models import Manufacturer, Product


@admin.register(Manufacturer)
class ManufacturerAdmin(admin.ModelAdmin):
    list_display = ("name", "created_at")
    search_fields = ("name",)


@admin.register(Product)
class ProductAdmin(admin.ModelAdmin):
    list_display = (
        "display_name",
        "code",
        "manufacturer",
        "form",
        "pieces_per_pack",
        "mrp",
        "is_active",
        "data_source",
    )
    list_filter = ("form", "is_active", "schedule", "manufacturer", "data_source")
    search_fields = ("name", "code", "strength", "manufacturer__name")
    readonly_fields = (
        "code",
        "data_source",
        "source_id",
        "package_description",
        "created_at",
        "updated_at",
    )
    autocomplete_fields = ("manufacturer",)
