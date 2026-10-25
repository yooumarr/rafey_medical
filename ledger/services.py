"""Ledger rules: post bills, reverse voids, record payments, read balances."""

from __future__ import annotations

from datetime import date
from decimal import ROUND_HALF_UP, Decimal

from django.db import transaction
from django.db.models import Sum
from django.db.models.functions import Coalesce
from django.utils import timezone

from core.aggregates import ZERO_MONEY
from core.models import fiscal_year, next_number

from .models import LedgerEntry

MONEY = Decimal("0.01")


class LedgerError(Exception):
    """A message safe to show to the user."""

    def __init__(self, message: str, field: str = ""):
        super().__init__(message)
        self.message = message
        self.field = field


def as_money(value) -> Decimal:
    return Decimal(value or 0).quantize(MONEY, rounding=ROUND_HALF_UP)


def balance_for(customer) -> Decimal:
    totals = customer.ledger_entries.aggregate(
        debit=Coalesce(Sum("debit"), ZERO_MONEY),
        credit=Coalesce(Sum("credit"), ZERO_MONEY),
    )
    return as_money(totals["debit"] - totals["credit"])


def statement_rows(customer) -> list[dict]:
    """Entries in date order with a running balance after each line."""
    rows: list[dict] = []
    running = Decimal("0.00")
    for entry in customer.ledger_entries.order_by("entry_date", "id"):
        running += entry.signed_amount
        rows.append({"entry": entry, "balance": as_money(running)})
    return rows


# ---------------------------------------------------------------------------
# Written by the billing module
# ---------------------------------------------------------------------------
@transaction.atomic
def post_bill(invoice, *, user=None) -> LedgerEntry | None:
    """Put the unpaid part of a finalised bill on the customer's account."""
    if invoice.customer_id is None:
        return None
    amount = as_money(invoice.balance_due)
    if amount <= 0:
        return None
    when = invoice.issued_at.date() if invoice.issued_at else timezone.localdate()
    entry, _ = LedgerEntry.objects.get_or_create(
        invoice=invoice,
        kind=LedgerEntry.Kind.BILL,
        defaults={
            "customer_id": invoice.customer_id,
            "entry_date": when,
            "description": f"Bill {invoice.number}",
            "debit": amount,
            "created_by": user,
        },
    )
    return entry


@transaction.atomic
def reverse_bill(invoice, *, user=None) -> LedgerEntry | None:
    """Cancel whatever a voided bill still owes, without touching receipts."""
    if invoice.customer_id is None:
        return None
    totals = invoice.ledger_entries.aggregate(
        debit=Coalesce(Sum("debit"), ZERO_MONEY),
        credit=Coalesce(Sum("credit"), ZERO_MONEY),
    )
    outstanding = as_money(totals["debit"] - totals["credit"])
    if outstanding <= 0:
        return None
    entry, _ = LedgerEntry.objects.get_or_create(
        invoice=invoice,
        kind=LedgerEntry.Kind.VOID,
        defaults={
            "customer_id": invoice.customer_id,
            "entry_date": timezone.localdate(),
            "description": f"Bill {invoice.number} voided",
            "credit": outstanding,
            "created_by": user,
        },
    )
    return entry


# ---------------------------------------------------------------------------
# Payments and corrections
# ---------------------------------------------------------------------------
@transaction.atomic
def record_payment(
    customer,
    amount,
    *,
    user=None,
    paid_on: date | None = None,
    note: str = "",
) -> LedgerEntry:
    amount = as_money(amount)
    if amount <= 0:
        raise LedgerError("Enter an amount greater than zero.", field="amount")
    when = paid_on or timezone.localdate()
    fy = fiscal_year(when)
    reference = next_number(key=f"RCPT-{fy}", prefix=f"RCPT-{fy}-", width=4)
    return LedgerEntry.objects.create(
        customer=customer,
        entry_date=when,
        kind=LedgerEntry.Kind.PAYMENT,
        description=(note.strip() or "Payment received")[:200],
        credit=amount,
        reference=reference,
        created_by=user,
    )


@transaction.atomic
def record_adjustment(
    customer,
    amount,
    *,
    user=None,
    direction: str,
    note: str,
    entry_date: date | None = None,
) -> LedgerEntry:
    """Add an opening balance (debit) or a write-off / correction (credit)."""
    amount = as_money(amount)
    if amount <= 0:
        raise LedgerError("Enter an amount greater than zero.", field="amount")
    if direction not in {"debit", "credit"}:
        raise LedgerError("Choose what the entry does.", field="direction")
    note = note.strip()
    if not note:
        raise LedgerError("Write what this entry is for.", field="note")
    return LedgerEntry.objects.create(
        customer=customer,
        entry_date=entry_date or timezone.localdate(),
        kind=LedgerEntry.Kind.ADJUSTMENT,
        description=note[:200],
        debit=amount if direction == "debit" else Decimal("0.00"),
        credit=amount if direction == "credit" else Decimal("0.00"),
        created_by=user,
    )
