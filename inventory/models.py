"""Batch-level stock.

Stock is never stored as a mutable quantity. Every change is a
:class:`StockMovement` row, and the quantity on hand is the sum of those rows.
That is what makes recalls, expiry write-offs and audit trails possible.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from pathlib import Path
from uuid import uuid4

from django.conf import settings
from django.db import models
from django.db.models import Sum
from django.db.models.functions import Coalesce
from django.utils import timezone

from .storage import PrivatePurchaseBillStorage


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


class Distributor(models.Model):
    name = models.CharField(max_length=120, unique=True)
    phone = models.CharField(max_length=30, blank=True)
    address = models.TextField(blank=True)

    class Meta:
        ordering = ["name"]

    def __str__(self) -> str:
        return self.name


class PurchaseOrder(models.Model):
    class Status(models.TextChoices):
        DRAFT = "draft", "Draft"
        ORDERED = "ordered", "Ordered"
        PARTIAL = "partial", "Partially received"
        RECEIVED = "received", "Received"
        CANCELLED = "cancelled", "Cancelled"

    distributor = models.ForeignKey(
        Distributor, on_delete=models.PROTECT, related_name="purchase_orders"
    )
    status = models.CharField(
        max_length=12, choices=Status.choices, default=Status.DRAFT
    )
    expected_delivery_date = models.DateField(null=True, blank=True)
    notes = models.TextField(blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="purchase_orders",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at", "-pk"]

    def __str__(self) -> str:
        return self.order_number

    @property
    def order_number(self) -> str:
        return f"PO-{self.pk:06d}"

    @property
    def total(self):
        return sum(
            (line.total for line in self.lines.all()),
            start=0,
        )


class PurchaseOrderLine(models.Model):
    order = models.ForeignKey(
        PurchaseOrder, on_delete=models.CASCADE, related_name="lines"
    )
    product = models.ForeignKey(
        "catalog.Product", on_delete=models.PROTECT, related_name="purchase_order_lines"
    )
    quantity = models.PositiveIntegerField()
    unit = models.CharField(max_length=8)
    received_quantity = models.PositiveIntegerField(default=0)
    unit_cost = models.DecimalField(max_digits=12, decimal_places=2)

    class Meta:
        ordering = ["product__name", "pk"]
        constraints = [
            models.UniqueConstraint(
                fields=["order", "product"],
                name="unique_product_per_purchase_order",
            )
        ]

    def __str__(self) -> str:
        return f"{self.product} · {self.quantity} {self.unit}"

    @property
    def remaining_quantity(self) -> int:
        return self.quantity - self.received_quantity

    @property
    def total(self):
        return self.unit_cost * self.quantity


def purchase_bill_upload_path(instance, filename):
    suffix = Path(filename).suffix.casefold()
    if suffix not in {".pdf", ".jpg", ".jpeg", ".png", ".csv", ".xls", ".xlsx"}:
        suffix = ".pdf"
    return f"{uuid4().hex}{suffix}"


class PurchaseBill(models.Model):
    class Status(models.TextChoices):
        DRAFT = "draft", "Needs checking"
        POSTED = "posted", "Added to stock"

    distributor = models.ForeignKey(
        Distributor, on_delete=models.PROTECT, related_name="purchase_bills"
    )
    order = models.ForeignKey(
        PurchaseOrder,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="purchase_bills",
    )
    invoice_number = models.CharField(max_length=80)
    invoice_date = models.DateField(null=True, blank=True)
    pdf = models.FileField(
        upload_to=purchase_bill_upload_path,
        storage=PrivatePurchaseBillStorage(),
    )
    extracted_text = models.TextField(blank=True)
    notes = models.TextField(blank=True)
    status = models.CharField(
        max_length=10, choices=Status.choices, default=Status.DRAFT, db_index=True
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="purchase_bills",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    posted_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at", "-pk"]
        constraints = [
            models.UniqueConstraint(
                fields=["distributor", "invoice_number"],
                name="unique_purchase_invoice_per_distributor",
            )
        ]

    def __str__(self):
        return f"{self.distributor.name} · {self.invoice_number}"

    @property
    def bill_number(self):
        return f"PB-{self.pk:06d}"

    @property
    def total(self):
        return sum((line.total for line in self.lines.all()), start=0)


class PurchaseBillLine(models.Model):
    class Unit(models.TextChoices):
        UNIT = "unit", "Unit"
        STRIP = "strip", "Strip"
        PIECE = "piece", "Piece"

    bill = models.ForeignKey(
        PurchaseBill, on_delete=models.CASCADE, related_name="lines"
    )
    product = models.ForeignKey(
        "catalog.Product", on_delete=models.PROTECT, related_name="purchase_bill_lines"
    )
    batch = models.ForeignKey(
        "inventory.Batch",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="purchase_bill_lines",
    )
    batch_no = models.CharField(max_length=60)
    expiry_date = models.DateField(help_text="First day of the expiry month.")
    quantity = models.PositiveIntegerField()
    unit = models.CharField(max_length=8, choices=Unit.choices)
    purchase_rate = models.DecimalField(max_digits=12, decimal_places=2)
    mrp = models.DecimalField(max_digits=12, decimal_places=2)
    notes = models.CharField(max_length=200, blank=True)

    class Meta:
        ordering = ["product__name", "batch_no", "pk"]

    def __str__(self):
        return f"{self.product.display_name} · {self.batch_no}"

    @property
    def quantity_pieces(self):
        return self.product.pieces_for(self.unit, self.quantity)

    @property
    def total(self):
        return self.purchase_rate * self.quantity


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
        "purchase rate (per strip / unit)",
        max_digits=12,
        decimal_places=2,
        null=True,
        blank=True,
    )
    distributor = models.ForeignKey(
        Distributor,
        on_delete=models.PROTECT,
        related_name="batches",
        null=True,
        blank=True,
    )
    distributor_invoice = models.CharField(
        "distributor invoice no.",
        max_length=80,
        blank=True,
        default="",
        help_text=(
            "Invoice number printed on the distributor bill that delivered "
            "this batch. The same batch number can arrive from several "
            "distributors; the invoice keeps them apart."
        ),
    )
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
                fields=["product", "batch_no", "expiry_date", "distributor_invoice"],
                name="unique_batch_per_product_and_invoice",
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
