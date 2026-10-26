"""Give existing payments a permanent receipt record.

Live payment entries get a receipt straight away. Payments that were wiped by
clearing an account are rebuilt from the audit trail. A clear deletes every
entry in one go, so a deleted payment with another deletion within a couple of
seconds is treated as a cleared receipt; a lone deletion is treated as a voided
receipt.
"""

from datetime import date, timedelta
from decimal import Decimal

from django.db import migrations


def backfill_receipts(apps, schema_editor):
    LedgerEntry = apps.get_model("ledger", "LedgerEntry")
    LedgerEntryChange = apps.get_model("ledger", "LedgerEntryChange")
    PaymentReceipt = apps.get_model("ledger", "PaymentReceipt")

    # Payments that are still on an account.
    for entry in LedgerEntry.objects.filter(kind="payment").exclude(reference=""):
        PaymentReceipt.objects.get_or_create(
            reference=entry.reference,
            defaults={
                "customer_id": entry.customer_id,
                "entry_id": entry.pk,
                "amount": entry.credit or Decimal("0.00"),
                "received_on": entry.entry_date,
                "created_by_id": entry.created_by_id,
            },
        )

    # Payments that were removed, either by a correction or by clearing.
    changes = LedgerEntryChange.objects.filter(
        entry_kind="payment",
        action="delete",
    ).order_by("created_at", "pk")
    for change in changes:
        before = change.before or {}
        reference = (before.get("reference") or "").strip()
        if not reference:
            continue
        try:
            received_on = date.fromisoformat(before["entry_date"])
        except (KeyError, TypeError, ValueError):
            received_on = change.created_at.date()
        amount = Decimal(str(before.get("credit") or "0"))
        nearby_delete = (
            LedgerEntryChange.objects.filter(
                customer_id=change.customer_id,
                action="delete",
                created_at__gte=change.created_at - timedelta(seconds=2),
                created_at__lte=change.created_at + timedelta(seconds=2),
            )
            .exclude(pk=change.pk)
            .exists()
        )
        PaymentReceipt.objects.get_or_create(
            reference=reference,
            defaults={
                "customer_id": change.customer_id,
                "amount": amount,
                "received_on": received_on,
                "cleared": nearby_delete,
                "voided_at": None if nearby_delete else change.created_at,
                "created_by_id": change.changed_by_id,
            },
        )


class Migration(migrations.Migration):
    dependencies = [
        ("ledger", "0006_paymentreceipt"),
    ]

    operations = [
        migrations.RunPython(backfill_receipts, migrations.RunPython.noop),
    ]
