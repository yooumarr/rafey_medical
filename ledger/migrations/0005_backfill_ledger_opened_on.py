"""Start every existing ledger record on a sensible date.

The new ``ledger_opened_on`` field defaults to today, which would make old
accounts look new. For an account with entries, the first current entry is the
best record of when this record started -- especially for accounts that staff
have already cleared and restarted by hand. Accounts with no entries fall back
to the day the customer row was created.
"""

from django.db import migrations


def backfill_opened_on(apps, schema_editor):
    Customer = apps.get_model("billing", "Customer")
    LedgerEntry = apps.get_model("ledger", "LedgerEntry")

    for customer in Customer.objects.all().iterator():
        first_entry = (
            LedgerEntry.objects.filter(customer_id=customer.pk)
            .order_by("entry_date", "id")
            .first()
        )
        opened = first_entry.entry_date if first_entry else customer.created_at.date()
        Customer.objects.filter(pk=customer.pk).update(ledger_opened_on=opened)


class Migration(migrations.Migration):
    dependencies = [
        ("billing", "0005_customer_ledger_opened_on"),
        ("ledger", "0004_mark_ledger_customers"),
    ]

    operations = [
        migrations.RunPython(backfill_opened_on, migrations.RunPython.noop),
    ]
