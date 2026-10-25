"""Put already-existing unpaid bills on the customer's ledger.

Bills completed before the debt book existed did not write a ledger entry. This
adds one debit for each bill that still has an unpaid balance, dated the day the
bill was issued, so the shop's real outstanding money is visible from day one.
"""

from django.db import migrations


def backfill_unpaid_bills(apps, schema_editor):
    Invoice = apps.get_model("billing", "Invoice")
    LedgerEntry = apps.get_model("ledger", "LedgerEntry")

    invoices = Invoice.objects.filter(
        status="final",
        customer__isnull=False,
        total__gt=0,
    ).select_related("customer")

    for invoice in invoices.iterator():
        due = (invoice.total or 0) - (invoice.amount_paid or 0)
        if due <= 0:
            continue
        when = invoice.issued_at or invoice.created_at
        LedgerEntry.objects.create(
            customer_id=invoice.customer_id,
            entry_date=when.date(),
            kind="bill",
            description=f"Bill {invoice.number}",
            debit=due,
            invoice_id=invoice.pk,
        )


class Migration(migrations.Migration):
    dependencies = [
        ("ledger", "0001_initial"),
        ("billing", "0002_invoice_customer_address_invoice_prescriber_name"),
    ]

    operations = [
        migrations.RunPython(backfill_unpaid_bills, migrations.RunPython.noop),
    ]
