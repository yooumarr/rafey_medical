"""Mark customers that belong to the ledger as ledger accounts.

Before this field existed the ledger page showed every ``Customer`` row. Two
kinds of customer clearly belong to the debt book:

* anyone with a payment or adjustment (those are only recorded from the ledger), and
* anyone who has never been billed — billing always creates a customer together
  with an invoice, so an unbilled customer can only have come from the ledger's
  own "Add customer" button.

Customers that only exist because a bill was made stay out of the curated list.
"""

from django.db import migrations
from django.db.models import Q


def mark_existing_ledger_customers(apps, schema_editor):
    Customer = apps.get_model("billing", "Customer")
    LedgerEntry = apps.get_model("ledger", "LedgerEntry")

    with_manual_entries = LedgerEntry.objects.filter(
        kind__in=["payment", "adjustment"]
    ).values_list("customer_id", flat=True)
    never_billed = Customer.objects.filter(invoices__isnull=True).values_list(
        "pk", flat=True
    )

    Customer.objects.filter(
        Q(pk__in=list(with_manual_entries)) | Q(pk__in=list(never_billed))
    ).update(ledger_account=True)


class Migration(migrations.Migration):
    dependencies = [
        ("ledger", "0003_ledgerentry_edited_at_ledgerentry_edited_by_and_more"),
        ("billing", "0003_customer_ledger_account"),
    ]

    operations = [
        migrations.RunPython(mark_existing_ledger_customers, migrations.RunPython.noop),
    ]
