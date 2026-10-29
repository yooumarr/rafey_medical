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

from .models import LedgerEntry, LedgerEntryChange, PaymentReceipt

MONEY = Decimal("0.01")
EDITABLE_KINDS = {LedgerEntry.Kind.PAYMENT, LedgerEntry.Kind.ADJUSTMENT}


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


def totals_by_type(customer) -> dict[str, Decimal]:
    """Net balance grouped by the entry's Medicine/General type."""
    return {
        row["entry_type"]: as_money(row["debit"] - row["credit"])
        for row in customer.ledger_entries.values("entry_type").annotate(
            debit=Coalesce(Sum("debit"), ZERO_MONEY),
            credit=Coalesce(Sum("credit"), ZERO_MONEY),
        )
    }


def statement_rows(customer, *, to_date: date | None = None) -> list[dict]:
    """Entries in date order with the amount for each line."""
    rows: list[dict] = []
    qs = customer.ledger_entries.order_by("entry_date", "id")
    if to_date:
        qs = qs.filter(entry_date__lte=to_date)
    for entry in qs:
        rows.append({"entry": entry, "amount": as_money(entry.signed_amount)})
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
# Legacy payments and opening balances
# The ledger screen no longer records these (only unpaid bills add debt), but
# rows created before that change still need to be readable and editable.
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
    type_totals = totals_by_type(customer)
    total_before = max(
        as_money(sum(type_totals.values(), Decimal("0.00"))),
        Decimal("0.00"),
    )
    when = paid_on or timezone.localdate()
    fy = fiscal_year(when)
    reference = next_number(key=f"RCPT-{fy}", prefix=f"RCPT-{fy}-", width=4)
    entry = LedgerEntry.objects.create(
        customer=customer,
        entry_date=when,
        kind=LedgerEntry.Kind.PAYMENT,
        description=(note.strip() or "Payment received")[:200],
        credit=amount,
        reference=reference,
        created_by=user,
    )
    PaymentReceipt.objects.create(
        customer=customer,
        entry=entry,
        reference=reference,
        amount=amount,
        total_before=total_before,
        medicine_total=type_totals.get(
            LedgerEntry.Type.MEDICINE, Decimal("0.00")
        ),
        general_total=type_totals.get(
            LedgerEntry.Type.GENERAL, Decimal("0.00")
        ),
        received_on=when,
        date_from=customer.ledger_opened_on,
        date_to=when,
        created_by=user,
    )
    return entry


@transaction.atomic
def record_adjustment(
    customer,
    amount,
    *,
    user=None,
    direction: str,
    note: str,
    entry_type: str = LedgerEntry.Type.MEDICINE,
    entry_date: date | None = None,
) -> LedgerEntry:
    """Add an opening balance (debit) or a write-off / correction (credit)."""
    amount = as_money(amount)
    if amount <= 0:
        raise LedgerError("Enter an amount greater than zero.", field="amount")
    if direction not in {"debit", "credit"}:
        raise LedgerError("Choose what the entry does.", field="direction")
    if entry_type not in LedgerEntry.Type.values:
        raise LedgerError("Choose medicine or general.", field="entry_type")
    note = note.strip()
    if not note:
        raise LedgerError("Write what this entry is for.", field="note")
    return LedgerEntry.objects.create(
        customer=customer,
        entry_date=entry_date or timezone.localdate(),
        kind=LedgerEntry.Kind.ADJUSTMENT,
        entry_type=entry_type,
        description=note[:200],
        debit=amount if direction == "debit" else Decimal("0.00"),
        credit=amount if direction == "credit" else Decimal("0.00"),
        created_by=user,
    )


# ---------------------------------------------------------------------------
# Correcting manual entries
# ---------------------------------------------------------------------------
def _snapshot(entry: LedgerEntry) -> dict:
    return {
        "entry_date": entry.entry_date.isoformat(),
        "kind": entry.kind,
        "entry_type": entry.entry_type,
        "description": entry.description,
        "debit": str(entry.debit or 0),
        "credit": str(entry.credit or 0),
        "reference": entry.reference,
        "invoice_id": entry.invoice_id,
    }


def _require_manual(entry: LedgerEntry) -> None:
    if entry.kind not in EDITABLE_KINDS:
        raise LedgerError(
            "This line comes from a bill. Void the bill instead of editing it here."
        )


@transaction.atomic
def update_entry(
    entry: LedgerEntry,
    *,
    amount,
    user=None,
    entry_date: date | None = None,
    description: str = "",
    direction: str | None = None,
    entry_type: str | None = None,
) -> LedgerEntry:
    """Correct a payment or adjustment; the old values go to the audit log."""
    entry = LedgerEntry.objects.select_for_update().get(pk=entry.pk)
    _require_manual(entry)

    amount = as_money(amount)
    if amount <= 0:
        raise LedgerError("Enter an amount greater than zero.", field="amount")

    description = (description or "").strip()
    if entry.kind == LedgerEntry.Kind.ADJUSTMENT and not description:
        raise LedgerError("Write what this entry is for.", field="description")

    if entry.kind == LedgerEntry.Kind.PAYMENT:
        debit, credit = Decimal("0.00"), amount
    else:
        direction = direction or ("debit" if entry.debit else "credit")
        if direction not in {"debit", "credit"}:
            raise LedgerError("Choose what the entry does.", field="direction")
        debit, credit = (
            (amount, Decimal("0.00"))
            if direction == "debit"
            else (Decimal("0.00"), amount)
        )

    if entry_type and entry_type not in LedgerEntry.Type.values:
        raise LedgerError("Choose medicine or general.", field="entry_type")

    before = _snapshot(entry)
    entry.entry_date = entry_date or entry.entry_date
    if entry.kind == LedgerEntry.Kind.ADJUSTMENT:
        entry.entry_type = entry_type or entry.entry_type
    entry.description = description[:200]
    entry.debit = debit
    entry.credit = credit
    entry.edited_at = timezone.now()
    entry.edited_by = user
    entry.save(
        update_fields=[
            "entry_date",
            "entry_type",
            "description",
            "debit",
            "credit",
            "edited_at",
            "edited_by",
            "updated_at",
        ]
    )
    if entry.kind == LedgerEntry.Kind.PAYMENT:
        PaymentReceipt.objects.filter(entry=entry).update(
            amount=amount,
            received_on=entry.entry_date,
        )
    LedgerEntryChange.objects.create(
        customer_id=entry.customer_id,
        entry_id=entry.pk,
        entry_kind=entry.kind,
        action=LedgerEntryChange.Action.EDIT,
        before=before,
        after=_snapshot(entry),
        changed_by=user,
    )
    return entry


@transaction.atomic
def delete_entry(entry: LedgerEntry, *, user=None) -> None:
    """Remove a wrong payment/adjustment, keeping a copy in the audit log."""
    entry = LedgerEntry.objects.select_for_update().get(pk=entry.pk)
    _require_manual(entry)
    if entry.kind == LedgerEntry.Kind.PAYMENT:
        PaymentReceipt.objects.filter(entry=entry).update(
            voided_at=timezone.now(),
            cleared=False,
        )
    LedgerEntryChange.objects.create(
        customer_id=entry.customer_id,
        entry_id=entry.pk,
        entry_kind=entry.kind,
        action=LedgerEntryChange.Action.DELETE,
        before=_snapshot(entry),
        changed_by=user,
    )
    LedgerEntry.objects.filter(pk=entry.pk).delete()


# ---------------------------------------------------------------------------
# Clearing a settled account
# ---------------------------------------------------------------------------
@transaction.atomic
def clear_entries(customer, *, user=None) -> int:
    """Close a settled account and start a fresh record today.

    Used after a payment when staff tick "Clear record". The customer's entries
    are deleted, the advance they had with the shop is used up, and the record
    date moves to today. Returning the customer to a zero balance with no
    history is deliberate; the audit rows preserve what was wiped.
    """
    entries = list(customer.ledger_entries.select_for_update())
    payment_ids = [
        entry.pk for entry in entries if entry.kind == LedgerEntry.Kind.PAYMENT
    ]
    if payment_ids:
        PaymentReceipt.objects.filter(entry_id__in=payment_ids).update(
            cleared=True,
            voided_at=None,
        )
    for entry in entries:
        LedgerEntryChange.objects.create(
            customer_id=customer.pk,
            entry_id=entry.pk,
            entry_kind=entry.kind,
            action=LedgerEntryChange.Action.DELETE,
            before=_snapshot(entry),
            changed_by=user,
        )
    LedgerEntry.objects.filter(pk__in=[entry.pk for entry in entries]).delete()
    customer.advance_paid = Decimal("0.00")
    customer.ledger_opened_on = timezone.localdate()
    customer.save(
        update_fields=["advance_paid", "ledger_opened_on", "updated_at"]
    )
    return len(entries)
