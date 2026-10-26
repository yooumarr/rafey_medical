"""Customer bills.

An ``Invoice`` row exists for *every* sale, even when the customer does not ask
for a printed copy. Printing is an event recorded on the invoice, not the thing
that creates it.
"""

from __future__ import annotations

from decimal import Decimal

from django.conf import settings
from django.db import models
from django.utils import timezone

from core.models import TimeStampedModel

ZERO = Decimal("0.00")


class Customer(TimeStampedModel):
    name = models.CharField(max_length=120)
    phone = models.CharField(max_length=20, blank=True, db_index=True)
    address = models.TextField(blank=True)
    notes = models.CharField(max_length=200, blank=True)
    # Only customers added from the ledger page appear in its customer list.
    # Billing creates a Customer for every named sale, and those must not clutter it.
    ledger_account = models.BooleanField(
        default=False,
        db_index=True,
        help_text="Added to the debt ledger from the ledger page.",
    )
    # Money the customer has already paid towards future purchases.
    advance_paid = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        default=Decimal("0.00"),
        help_text="Advance held by the shop for this customer.",
    )
    # The date this ledger record started. Clearing a settled account starts a
    # fresh record, so this moves forward even though the customer stays.
    ledger_opened_on = models.DateField(
        default=timezone.localdate,
        help_text="Date the current ledger record started.",
    )

    class Meta:
        ordering = ["name"]
        indexes = [models.Index(fields=["name"])]

    def __str__(self) -> str:
        return f"{self.name} ({self.phone})" if self.phone else self.name


class InvoiceQuerySet(models.QuerySet):
    def finalised(self):
        return self.filter(status=Invoice.Status.FINAL)

    def search(self, query: str):
        if not query:
            return self
        return self.filter(
            models.Q(number__icontains=query)
            | models.Q(customer_name__icontains=query)
            | models.Q(customer_phone__icontains=query)
        )


class Invoice(TimeStampedModel):
    class Status(models.TextChoices):
        DRAFT = "draft", "Draft"
        FINAL = "final", "Finalised"
        VOID = "void", "Voided"

    number = models.CharField(max_length=32, unique=True, null=True, blank=True)
    fy = models.CharField("financial year", max_length=7, blank=True)

    customer = models.ForeignKey(
        Customer, on_delete=models.SET_NULL, null=True, blank=True, related_name="invoices"
    )
    customer_name = models.CharField(max_length=120, default="Walk-in")
    customer_phone = models.CharField(max_length=20, blank=True)
    customer_address = models.TextField(blank=True)
    prescriber_name = models.CharField("prescribed by doctor", max_length=120, blank=True)

    status = models.CharField(
        max_length=10, choices=Status.choices, default=Status.DRAFT, db_index=True
    )
    subtotal = models.DecimalField(max_digits=12, decimal_places=2, default=ZERO)
    discount_total = models.DecimalField(max_digits=12, decimal_places=2, default=ZERO)
    total = models.DecimalField(max_digits=12, decimal_places=2, default=ZERO)
    amount_paid = models.DecimalField(max_digits=12, decimal_places=2, default=ZERO)

    notes = models.CharField(max_length=200, blank=True)

    issued_at = models.DateTimeField(null=True, blank=True, db_index=True)
    printed_at = models.DateTimeField(null=True, blank=True)
    print_count = models.PositiveIntegerField(default=0)

    voided_at = models.DateTimeField(null=True, blank=True)
    void_reason = models.CharField(max_length=200, blank=True)

    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="invoices_created",
    )

    objects = InvoiceQuerySet.as_manager()

    class Meta:
        ordering = ["-issued_at", "-id"]
        indexes = [
            models.Index(fields=["status", "issued_at"]),
            models.Index(fields=["customer_name"]),
        ]

    def __str__(self) -> str:
        return self.number or f"Draft #{self.pk}"

    # -- derived -----------------------------------------------------------
    @property
    def balance_due(self) -> Decimal:
        return (self.total or ZERO) - (self.amount_paid or ZERO)

    @property
    def is_editable(self) -> bool:
        return self.status == self.Status.DRAFT


class InvoiceLine(models.Model):
    class Unit(models.TextChoices):
        PACK = "pack", "Pack"
        STRIP = "strip", "Strip"
        PIECE = "piece", "Piece"

    invoice = models.ForeignKey(Invoice, on_delete=models.CASCADE, related_name="lines")
    batch = models.ForeignKey(
        "inventory.Batch", on_delete=models.PROTECT, related_name="sale_lines"
    )

    # Snapshots: the bill must not change when the catalogue changes later.
    product_name = models.CharField(max_length=200)
    product_code = models.CharField(max_length=24, blank=True)
    batch_no = models.CharField(max_length=60, blank=True)
    expiry_label = models.CharField(max_length=7, blank=True)

    sold_unit = models.CharField(max_length=10, choices=Unit.choices, default=Unit.PACK)
    units_sold = models.PositiveIntegerField(default=0)
    pieces_per_unit = models.PositiveIntegerField(default=1)
    qty_pieces = models.PositiveIntegerField(help_text="Stock actually moved, in pieces.")
    unit_price = models.DecimalField(max_digits=12, decimal_places=2, default=ZERO)
    discount = models.DecimalField(max_digits=12, decimal_places=2, default=ZERO)
    amount = models.DecimalField(max_digits=12, decimal_places=2, default=ZERO)
    position = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["position", "id"]

    def __str__(self) -> str:
        return f"{self.product_name} × {self.qty_pieces}"

    @property
    def shows_units(self) -> bool:
        """True when the line is a whole number of sellable units."""
        return (
            self.units_sold > 0
            and self.pieces_per_unit > 0
            and self.units_sold * self.pieces_per_unit == self.qty_pieces
        )
