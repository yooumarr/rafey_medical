"""The debt book: one append-only ledger per customer.

A balance is never stored. ``balance = SUM(debit) - SUM(credit)`` where a
positive balance means the customer owes the shop. Entries are never edited or
deleted, so every rupee can be traced back to the bill or receipt that made it.
"""

from __future__ import annotations

from decimal import Decimal

from django.conf import settings
from django.db import models
from django.utils import timezone

from core.models import TimeStampedModel


class LedgerEntryQuerySet(models.QuerySet):
    def for_customer(self, customer):
        return self.filter(customer=customer)

    def posted_for(self, invoice):
        """Entries already written for an invoice (bill + its reversal)."""
        return self.filter(invoice=invoice)


class LedgerEntry(TimeStampedModel):
    """One line in a customer's debt book. Append-only."""

    class Kind(models.TextChoices):
        BILL = "bill", "Bill"
        PAYMENT = "payment", "Payment received"
        VOID = "void", "Bill voided"
        ADJUSTMENT = "adjustment", "Adjustment"

    customer = models.ForeignKey(
        "billing.Customer",
        on_delete=models.PROTECT,
        related_name="ledger_entries",
    )
    entry_date = models.DateField(default=timezone.localdate, db_index=True)

    kind = models.CharField(max_length=12, choices=Kind.choices)
    description = models.CharField(max_length=200, blank=True)
    # debit = the customer owes us more; credit = they paid / we owe them.
    debit = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0.00"))
    credit = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0.00"))

    invoice = models.ForeignKey(
        "billing.Invoice",
        on_delete=models.PROTECT,
        related_name="ledger_entries",
        null=True,
        blank=True,
    )
    # Receipt number for payments, e.g. RCPT-2026-27-0001.
    reference = models.CharField(max_length=32, blank=True, db_index=True)

    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="ledger_entries_created",
        null=True,
        blank=True,
    )

    objects = LedgerEntryQuerySet.as_manager()

    class Meta:
        ordering = ["entry_date", "id"]
        indexes = [
            models.Index(fields=["customer", "entry_date"]),
            models.Index(fields=["kind", "entry_date"]),
        ]
        constraints = [
            # A bill can produce exactly one debit and, if voided, one reversal.
            models.UniqueConstraint(
                fields=["invoice", "kind"],
                condition=models.Q(invoice__isnull=False),
                name="ledger_one_entry_per_invoice_kind",
            ),
        ]

    def __str__(self) -> str:
        amount = self.debit if self.debit else self.credit
        return f"{self.customer} · {self.get_kind_display()} · {amount}"

    def save(self, *args, **kwargs):
        if self.pk is not None:
            raise RuntimeError(
                "Ledger entries are append-only. Add a reversing entry instead."
            )
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):  # pragma: no cover - guarded in admin too
        raise RuntimeError("Ledger entries cannot be deleted. Add a reversal instead.")

    @property
    def signed_amount(self) -> Decimal:
        """Positive increases what the customer owes."""
        return (self.debit or Decimal("0")) - (self.credit or Decimal("0"))
