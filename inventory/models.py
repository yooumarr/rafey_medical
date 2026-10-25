"""Batch-level stock.

Stock is never stored as a mutable quantity. Every change is a
:class:`StockMovement` row, and the quantity on hand is the sum of those rows.
That is what makes recalls, expiry write-offs and audit trails possible.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta

from django.conf import settings
from django.db import models
from django.db.models import Sum
from django.db.models.functions import Coalesce
from django.utils import timezone


def month_start(on: date | None = None) -> date:
    if on is None:
        on = timezone.localdate()
    return on.replace(day=1)


def parse_expiry(text: str) -> date:
    """Parse ``MM/YYYY`` or ``YYYY-MM`` into the first day of that month.

    Medicines are usable through the *end* of the printed month, so the stored
    date is the first of the month and comparisons treat the month as current.
    """
    text = (text or "").strip()
    for fmt in ("%m/%Y", "%m-%Y", "%Y-%m", "%Y/%m", "%m/%y"):
        try:
            parsed = datetime.strptime(text, fmt)
            return parsed.date().replace(day=1)
        except ValueError:
            continue
    raise ValueError("Expiry must be in MM/YYYY format, e.g. 08/2027")


class BatchQuerySet(models.QuerySet):
    def with_stock(self):
        return self.annotate(stock=Coalesce(Sum("movements__qty_delta"), 0))

    def sellable(self, on: date | None = None):
        """Batches that may still be sold (expiry month is current or later)."""
        return self.filter(expiry_date__gte=month_start(on))


class Batch(models.Model):
    product = models.ForeignKey(
        "catalog.Product", on_delete=models.PROTECT, related_name="batches"
    )
    batch_no = models.CharField(max_length=60)
    expiry_date = models.DateField(help_text="First day of the expiry month.")
    mrp = models.DecimalField(
        "MRP per strip",
        max_digits=12,
        decimal_places=2,
        default=0,
        help_text="Price printed on one strip of this batch.",
    )
    purchase_rate = models.DecimalField(
        "purchase rate (per pack)",
        max_digits=12,
        decimal_places=2,
        null=True,
        blank=True,
    )
    distributor = models.CharField(max_length=120, blank=True)
    internal_code = models.CharField(
        max_length=24,
        unique=True,
        null=True,
        blank=True,
        help_text="Barcode printed on the shop's own sticker.",
    )
    received_at = models.DateField(default=timezone.localdate)
    notes = models.CharField(max_length=200, blank=True)

    objects = BatchQuerySet.as_manager()

    class Meta:
        ordering = ["expiry_date", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["product", "batch_no", "expiry_date"],
                name="unique_batch_per_product",
            )
        ]
        indexes = [
            models.Index(fields=["expiry_date"]),
            models.Index(fields=["internal_code"]),
        ]

    def __str__(self) -> str:
        return f"{self.product.display_name} · {self.batch_no} · {self.expiry_label}"

    def save(self, *args, **kwargs):
        if self.expiry_date:
            self.expiry_date = self.expiry_date.replace(day=1)
        super().save(*args, **kwargs)
        if not self.internal_code:
            # Assigned after the first insert so it can use the primary key.
            self.internal_code = f"RFY{self.pk:07d}"
            super().save(update_fields=["internal_code"])

    # -- derived -----------------------------------------------------------
    @property
    def on_hand(self) -> int:
        return self.movements.aggregate(total=Coalesce(Sum("qty_delta"), 0))["total"]

    @property
    def expiry_label(self) -> str:
        return self.expiry_date.strftime("%m/%Y") if self.expiry_date else ""

    @property
    def is_expired(self) -> bool:
        return self.expiry_date < month_start()

    @property
    def days_to_expiry(self) -> int:
        if not self.expiry_date:
            return 0
        # Expiry is valid through the last day of the printed month.
        year = self.expiry_date.year + self.expiry_date.month // 12
        month = self.expiry_date.month % 12 + 1
        end_of_month = date(year, month, 1) - timedelta(days=1)
        return (end_of_month - timezone.localdate()).days

    @property
    def expires_soon(self) -> bool:
        return 0 <= self.days_to_expiry <= settings.EXPIRY_WARNING_DAYS


class StockMovement(models.Model):
    """Immutable ledger row. Positive adds stock, negative removes it."""

    class Reason(models.TextChoices):
        OPENING = "opening", "Opening balance"
        GRN = "grn", "Purchase received"
        SALE = "sale", "Sale"
        SALE_RETURN = "sale_return", "Sales return"
        PURCHASE_RETURN = "purchase_return", "Return to distributor"
        ADJUSTMENT = "adjustment", "Adjustment"
        DAMAGE = "damage", "Damaged / breakage"
        EXPIRED = "expired", "Expired write-off"
        LOOSE = "loose", "Strip broken for loose sale"
        VOID = "void", "Voided bill"

    batch = models.ForeignKey(
        Batch, on_delete=models.PROTECT, related_name="movements"
    )
    qty_delta = models.IntegerField(help_text="Pieces. Negative removes stock.")
    reason = models.CharField(max_length=20, choices=Reason.choices)
    reference = models.CharField(max_length=60, blank=True)
    note = models.CharField(max_length=200, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="stock_movements",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        indexes = [
            models.Index(fields=["batch", "created_at"]),
            models.Index(fields=["reason"]),
        ]

    def __str__(self) -> str:
        return f"{self.batch_id} {self.qty_delta:+d} ({self.reason})"

    def save(self, *args, **kwargs):
        if self.pk is not None:
            raise RuntimeError("Stock movements are append-only and cannot be edited.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):  # pragma: no cover - defensive
        raise RuntimeError("Stock movements cannot be deleted; post a reversal instead.")
