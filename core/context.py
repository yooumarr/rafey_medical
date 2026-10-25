"""Template context shared by every page."""

from __future__ import annotations

from pathlib import Path

from django.conf import settings

from .models import ShopSettings


def _asset_version() -> str:
    """Newest static-file timestamp, used to bust browser caches.

    Without this a phone keeps the old CSS/JS after a change and the screen
    looks like nothing was updated.
    """
    newest = 0.0
    for root in {Path(path) for path in settings.STATICFILES_DIRS}:
        if not root.is_dir():
            continue
        for file in root.rglob("*"):
            if not file.is_file():
                continue
            try:
                newest = max(newest, file.stat().st_mtime)
            except OSError:
                continue
    return str(int(newest))


def shop(request):
    return {
        "shop": ShopSettings.get(),
        "currency": settings.CURRENCY_SYMBOL,
        "app_name": "Rafey Medical",
        "asset_version": _asset_version(),
    }
