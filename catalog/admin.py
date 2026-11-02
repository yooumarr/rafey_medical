from django.contrib import admin

from .models import FormKeywordRule, Manufacturer, Product


@admin.register(Manufacturer)
class ManufacturerAdmin(admin.ModelAdmin):
    list_display = ("name", "created_at")
    search_fields = ("name",)


@admin.register(FormKeywordRule)
class FormKeywordRuleAdmin(admin.ModelAdmin):
    list_display = ("form",)
    search_fields = ("keywords",)


@admin.register(Product)
class ProductAdmin(admin.ModelAdmin):
    list_display = (
        "display_name",
        "manufacturer",
        "form",
        "size",
        "pieces_per_strip",
        "mrp",
        "is_active",
    )
    list_filter = ("form", "is_active", "schedule", "manufacturer")
    search_fields = ("name", "strength", "manufacturer__name")
    readonly_fields = (
        "created_at",
        "updated_at",
    )
    autocomplete_fields = ("manufacturer",)
