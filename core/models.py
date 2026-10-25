"""Shared building blocks: timestamps, shop settings, number series."""

from __future__ import annotations

from datetime import date

from django.db import models, transaction
from django.utils import timezone


class TimeStampedModel(models.Model):
    """Base model with creation/update timestamps."""

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        abstract = True


class ShopSettings(models.Model):
    """Single row of shop-level information used on printed bills."""

    shop_name = models.CharField(max_length=120, default="Rafey Medical")
    address = models.TextField(
        default="Shop No: 4, Salamatpura, Naigaon Road, Bhiwandi, Thane.",
        blank=True,
    )
    phone = models.CharField(max_length=40, blank=True)
    gstin = models.CharField("GSTIN", max_length=20, blank=True)
    drug_licence = models.CharField("Drug licence no.", max_length=60, blank=True)
    footer_note = models.TextField(
        default=(
            "Our prices are including all taxes paid at actual\n"
            "Please do consult your doctor before using medicine."
        ),
        blank=True,
        help_text="Printed at the bottom of every bill. One line per row.",
    )
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "shop settings"
        verbose_name_plural = "shop settings"

    def __str__(self) -> str:
        return self.shop_name

    def save(self, *args, **kwargs):
        self.pk = 1  # enforce singleton
        super().save(*args, **kwargs)

    @classmethod
    def get(cls) -> ShopSettings:
        obj, _ = cls.objects.get_or_create(pk=1)
        return obj


class NumberSeries(models.Model):
    """Gapless per-series counters (invoice numbers, batch codes, ...).

    Rows are locked with ``SELECT ... FOR UPDATE`` while a number is handed
    out, so two counters can never receive the same invoice number.
    """

    key = models.CharField(max_length=40, unique=True)
    prefix = models.CharField(max_length=20, blank=True)
    next_value = models.PositiveIntegerField(default=1)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name_plural = "number series"

    def __str__(self) -> str:
        return f"{self.key} → {self.prefix}{self.next_value}"


def fiscal_year(on: date | None = None) -> str:
    """Indian financial year label for a date, e.g. ``2026-27`` (Apr–Mar)."""
    if on is None:
        on = timezone.localdate()
    start = on.year if on.month >= 4 else on.year - 1
    return f"{start}-{(start + 1) % 100:02d}"


def next_number(key: str, prefix: str = "", width: int = 4) -> str:
    """Atomically claim the next number in ``key`` and format it.

    Must be called inside a transaction when the caller needs the number and
    the surrounding writes to commit together.
    """
    with transaction.atomic():
        series, _ = NumberSeries.objects.get_or_create(
            key=key, defaults={"prefix": prefix}
        )
        series = NumberSeries.objects.select_for_update().get(pk=series.pk)
        value = series.next_value
        series.next_value = value + 1
        series.prefix = prefix or series.prefix
        series.save(update_fields=["next_value", "prefix", "updated_at"])
    return f"{series.prefix}{value:0{width}d}"
