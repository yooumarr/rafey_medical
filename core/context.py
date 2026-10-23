"""Template context shared by every page."""

from __future__ import annotations

from django.conf import settings

from .models import ShopSettings


def shop(request):
    return {
        "shop": ShopSettings.get(),
        "currency": settings.CURRENCY_SYMBOL,
        "app_name": "Rafey Medical",
    }
