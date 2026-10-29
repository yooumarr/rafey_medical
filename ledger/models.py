"""The debt book: one append-only ledger per customer.

A balance is never stored. ``balance = SUM(debit) - SUM(credit)`` where a
positive balance means the customer owes the shop. Bill lines are written by the
billing module and never edited; payments and adjustments are typed by staff and
can be corrected. Every correction is recorded in ``LedgerEntryChange`` so the
original numbers are never lost.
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
    """One line in a customer's debt book."""

    class Kind(models.TextChoices):
        BILL = "bill", "Bill"
        PAYMENT = "payment", "Payment received"
        VOID = "void", "Bill voided"
        ADJUSTMENT = "adjustment", "Adjustment"

    class Type(models.TextChoices):
        MEDICINE = "medicine", "Medicine"
        GENERAL = "general", "General"

    customer = models.ForeignKey(
        "billing.Customer",
        on_delete=models.PROTECT,
        related_name="ledger_entries",
    )
    entry_date = models.DateField(default=timezone.localdate, db_index=True)

    kind = models.CharField(max_length=12, choices=Kind.choices)
    entry_type = models.CharField(
        max_length=10,
        choices=Type.choices,
        default=Type.MEDICINE,
    )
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

    # Set when staff correct a payment or adjustment.
    edited_at = models.DateTimeField(null=True, blank=True)
    edited_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="ledger_entries_edited",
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
        # A new row is fine; changing one must go through the audited service.
        if self.pk is not None and not kwargs.get("update_fields"):
            raise RuntimeError(
                "Edit ledger entries through ledger.services so the change is audited."
            )
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):  # pragma: no cover - guarded in admin too
        raise RuntimeError("Delete ledger entries through ledger.services.")

    @property
    def is_manual(self) -> bool:
        """Payments and adjustments are typed by staff and can be corrected."""
        return self.kind in {self.Kind.PAYMENT, self.Kind.ADJUSTMENT}

    @property
    def signed_amount(self) -> Decimal:
        """Positive increases what the customer owes."""
        return (self.debit or Decimal("0")) - (self.credit or Decimal("0"))


class LedgerEntryChange(TimeStampedModel):
    """Audit trail for corrections. Survives the deletion of the entry."""

    class Action(models.TextChoices):
        EDIT = "edit", "Edited"
        DELETE = "delete", "Deleted"

    customer = models.ForeignKey(
        "billing.Customer",
        on_delete=models.PROTECT,
        related_name="ledger_changes",
    )
    entry_id = models.PositiveIntegerField(db_index=True)
    entry_kind = models.CharField(max_length=12)
    action = models.CharField(max_length=10, choices=Action.choices)
    before = models.JSONField()
    after = models.JSONField(null=True, blank=True)
    changed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="ledger_changes",
        null=True,
        blank=True,
    )

    class Meta:
        ordering = ["-created_at", "-id"]
        verbose_name = "ledger entry change"
        verbose_name_plural = "ledger entry changes"

    def __str__(self) -> str:
        return f"{self.get_action_display()} · {self.customer} · entry {self.entry_id}"


class PaymentReceipt(TimeStampedModel):
    """A receipt that survives the payment entry and a cleared ledger."""

    customer = models.ForeignKey(
        "billing.Customer",
        on_delete=models.PROTECT,
        related_name="payment_receipts",
    )
    entry = models.OneToOneField(
        LedgerEntry,
        on_delete=models.SET_NULL,
        related_name="receipt",
        null=True,
        blank=True,
    )
    reference = models.CharField(max_length=32, unique=True)
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    # The advance used up when this receipt closed the account.
    advance_applied = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        default=Decimal("0.00"),
    )
    # Snapshot of the account when the payment was taken. The live entries are
    # deleted when an account is cleared, but the printed receipt still needs
    # to show what the customer owed at that moment.
    total_before = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        default=Decimal("0.00"),
    )
    medicine_total = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        default=Decimal("0.00"),
    )
    general_total = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        default=Decimal("0.00"),
    )
    received_on = models.DateField(default=timezone.localdate, db_index=True)
    cleared = models.BooleanField(default=False)
    voided_at = models.DateTimeField(null=True, blank=True)
    # The date range of entries included in this payment.
    date_from = models.DateField(null=True, blank=True)
    date_to = models.DateField(null=True, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="ledger_receipts_created",
        null=True,
        blank=True,
    )

    class Meta:
        ordering = ["-received_on", "-id"]
        indexes = [models.Index(fields=["customer", "received_on"])]

    def __str__(self) -> str:
        return f"{self.reference} · {self.customer} · {self.amount}"
