"""The debt book must stay append-only and always add up."""

from __future__ import annotations

import re
from datetime import date
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.utils import timezone
from django.utils.formats import date_format

from billing.models import Customer
from billing.services import BillingError, create_invoice, void_invoice
from catalog.models import Manufacturer, Product
from core.models import fiscal_year
from inventory.services import add_stock

from .models import LedgerEntry, LedgerEntryChange, PaymentReceipt
from .services import (
    LedgerError,
    balance_for,
    delete_entry,
    record_adjustment,
    record_payment,
    statement_rows,
    update_entry,
)


class LedgerTestCase(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user("owner", password="x")
        self.manufacturer = Manufacturer.objects.create(name="Cipla")
        self.product = Product.objects.create(
            name="Amoxicillin",
            strength="500 mg",
            manufacturer=self.manufacturer,
            form=Product.Form.CAPSULE,
            pieces_per_strip=10,
            strips_per_pack=10,
            mrp=Decimal("100.00"),
        )
        add_stock(
            product=self.product,
            batch_no="B1",
            expiry_date=date(2027, 8, 1),
            qty_pieces=1000,
            mrp=self.product.mrp,
        )

    def sell(self, units=2, paid=Decimal("0.00"), name="Rashid Ahmed"):
        return create_invoice(
            items=[
                {"product_id": self.product.pk, "sold_unit": "strip", "units_sold": units}
            ],
            user=self.user,
            customer_name=name,
            amount_paid=paid,
        )

    # -- posted by billing ------------------------------------------------
    def test_unpaid_bill_goes_on_the_customer_ledger(self):
        invoice = self.sell(units=2, paid=Decimal("50.00"))

        entry = LedgerEntry.objects.get()
        self.assertEqual(entry.kind, LedgerEntry.Kind.BILL)
        self.assertEqual(entry.invoice, invoice)
        self.assertEqual(entry.customer, invoice.customer)
        self.assertEqual(entry.debit, Decimal("150.00"))
        self.assertEqual(entry.credit, Decimal("0.00"))
        self.assertEqual(balance_for(invoice.customer), Decimal("150.00"))

    def test_fully_paid_bill_writes_nothing(self):
        self.sell(units=2, paid=Decimal("200.00"))
        self.assertEqual(LedgerEntry.objects.count(), 0)

    def test_voiding_a_bill_reverses_the_debit(self):
        invoice = self.sell(units=2)
        self.assertEqual(balance_for(invoice.customer), Decimal("200.00"))

        void_invoice(invoice, user=self.user, reason="Customer returned medicines")

        self.assertEqual(LedgerEntry.objects.count(), 2)
        self.assertEqual(balance_for(invoice.customer), Decimal("0.00"))
        self.assertTrue(
            LedgerEntry.objects.filter(
                invoice=invoice, kind=LedgerEntry.Kind.VOID, credit=Decimal("200.00")
            ).exists()
        )

    def test_voiding_is_not_double_counted(self):
        invoice = self.sell(units=2)
        void_invoice(invoice, user=self.user, reason="Wrong item")
        with self.assertRaises(BillingError):
            void_invoice(invoice, user=self.user, reason="Again")

        self.assertEqual(balance_for(invoice.customer), Decimal("0.00"))

    # -- payments ---------------------------------------------------------
    def test_payments_reduce_the_balance_and_number_receipts(self):
        invoice = self.sell(units=2)  # owes 200
        customer = invoice.customer

        first = record_payment(customer, Decimal("120.00"), user=self.user, note="Cash")
        fy = fiscal_year()
        self.assertEqual(first.reference, f"RCPT-{fy}-0001")
        self.assertEqual(balance_for(customer), Decimal("80.00"))

        second = record_payment(customer, Decimal("80.00"), user=self.user)
        self.assertEqual(second.reference, f"RCPT-{fy}-0002")
        self.assertEqual(balance_for(customer), Decimal("0.00"))

    def test_payment_must_be_greater_than_zero(self):
        invoice = self.sell(units=1)
        with self.assertRaises(LedgerError) as caught:
            record_payment(invoice.customer, Decimal("0.00"))
        self.assertEqual(caught.exception.field, "amount")

    def test_overpayment_leaves_an_advance(self):
        invoice = self.sell(units=2)
        record_payment(invoice.customer, Decimal("250.00"))
        self.assertEqual(balance_for(invoice.customer), Decimal("-50.00"))

    # -- adjustments ------------------------------------------------------
    def test_opening_balance_and_write_off(self):
        customer = Customer.objects.create(name="Old Customer")

        record_adjustment(
            customer,
            Decimal("400.00"),
            user=self.user,
            direction="debit",
            note="Opening balance from notebook",
        )
        self.assertEqual(balance_for(customer), Decimal("400.00"))

        record_adjustment(
            customer,
            Decimal("400.00"),
            user=self.user,
            direction="credit",
            note="Written off",
        )
        self.assertEqual(balance_for(customer), Decimal("0.00"))

    def test_adjustment_needs_a_reason(self):
        customer = Customer.objects.create(name="Old Customer")
        with self.assertRaises(LedgerError) as caught:
            record_adjustment(
                customer, Decimal("10.00"), user=self.user, direction="debit", note="  "
            )
        self.assertEqual(caught.exception.field, "note")

    # -- the book itself --------------------------------------------------
    def test_statement_rows_provide_amounts(self):
        invoice = self.sell(units=2)  # 200
        record_payment(invoice.customer, Decimal("50.00"), user=self.user)
        record_payment(invoice.customer, Decimal("25.00"), user=self.user)

        rows = statement_rows(invoice.customer)
        self.assertEqual(
            [row["amount"] for row in rows],
            [Decimal("200.00"), Decimal("-50.00"), Decimal("-25.00")],
        )

    def test_model_does_not_allow_silent_edits(self):
        self.sell(units=1)
        entry = LedgerEntry.objects.get()
        entry.description = "changed"
        with self.assertRaises(RuntimeError):
            entry.save()
        with self.assertRaises(RuntimeError):
            entry.delete()

    # -- correcting manual entries ---------------------------------------
    def test_payment_can_be_edited_with_an_audit_trail(self):
        invoice = self.sell(units=2)
        payment = record_payment(invoice.customer, Decimal("50.00"), user=self.user)

        update_entry(
            payment,
            amount=Decimal("120.00"),
            user=self.user,
            entry_date=date(2026, 10, 1),
            description="Corrected cash entry",
        )

        payment.refresh_from_db()
        self.assertEqual(payment.credit, Decimal("120.00"))
        self.assertEqual(payment.debit, Decimal("0.00"))
        self.assertEqual(payment.entry_date, date(2026, 10, 1))
        self.assertEqual(payment.description, "Corrected cash entry")
        self.assertEqual(payment.edited_by, self.user)
        self.assertIsNotNone(payment.edited_at)
        self.assertEqual(balance_for(invoice.customer), Decimal("80.00"))

        change = LedgerEntryChange.objects.get(action=LedgerEntryChange.Action.EDIT)
        self.assertEqual(change.before["credit"], "50.00")
        self.assertEqual(change.after["credit"], "120.00")
        self.assertEqual(change.changed_by, self.user)

    def test_edited_entry_amount_has_clickable_history(self):
        customer = Customer.objects.create(name="Ledger Person", ledger_account=True)
        entry = record_adjustment(
            customer,
            Decimal("800.00"),
            user=self.user,
            direction="debit",
            note="Opening balance",
        )
        update_entry(
            entry,
            amount=Decimal("55.00"),
            user=self.user,
            description="Corrected opening balance",
        )
        update_entry(
            entry,
            amount=Decimal("66.00"),
            user=self.user,
            description="Corrected opening balance again",
        )
        self.client.force_login(self.user)

        response = self.client.get(f"/ledger/{customer.pk}/")
        html = response.content.decode()

        self.assertContains(response, "(edited)")
        self.assertContains(response, "Edited amount history")
        self.assertRegex(
            html,
            r"<s>₹800\.00</s>\s*&rarr;\s*<s>₹55\.00</s>\s*&rarr;\s*₹66\.00",
        )

    def test_adjustment_can_switch_side(self):
        customer = Customer.objects.create(name="Old Customer")
        entry = record_adjustment(
            customer,
            Decimal("100.00"),
            user=self.user,
            direction="debit",
            note="Opening balance",
        )

        update_entry(
            entry,
            amount=Decimal("100.00"),
            user=self.user,
            direction="credit",
            description="It was a payment, not a debt",
        )

        entry.refresh_from_db()
        self.assertEqual(entry.debit, Decimal("0.00"))
        self.assertEqual(entry.credit, Decimal("100.00"))
        self.assertEqual(balance_for(customer), Decimal("-100.00"))

    def test_bill_lines_cannot_be_edited_or_deleted(self):
        self.sell(units=1)
        entry = LedgerEntry.objects.get(kind=LedgerEntry.Kind.BILL)

        with self.assertRaises(LedgerError):
            update_entry(entry, amount=Decimal("1.00"), user=self.user)
        with self.assertRaises(LedgerError):
            delete_entry(entry, user=self.user)

        entry.refresh_from_db()
        self.assertEqual(entry.debit, Decimal("100.00"))

    def test_payment_can_be_deleted_and_is_kept_in_the_audit_log(self):
        invoice = self.sell(units=2)
        payment = record_payment(invoice.customer, Decimal("50.00"), user=self.user)

        delete_entry(payment, user=self.user)

        self.assertFalse(LedgerEntry.objects.filter(pk=payment.pk).exists())
        self.assertEqual(balance_for(invoice.customer), Decimal("200.00"))
        change = LedgerEntryChange.objects.get(action=LedgerEntryChange.Action.DELETE)
        self.assertEqual(change.before["credit"], "50.00")
        self.assertIsNone(change.after)

    # -- screens ----------------------------------------------------------
    def test_ledger_pages_need_a_login(self):
        self.assertEqual(self.client.get("/ledger/").status_code, 302)

    def test_customers_table_only_lists_ledger_accounts(self):
        owing = self.sell(units=2)  # billing customer, not added to the ledger
        Customer.objects.create(
            name="Ledger Person", phone="9000000000", ledger_account=True
        )
        self.client.force_login(self.user)

        response = self.client.get("/ledger/")
        customer_names = [row.name for row in response.context["customers"]]
        history_names = [row.name for row in response.context["history"]]

        # Only people added from the ledger page make the customer list.
        self.assertEqual(customer_names, ["Ledger Person"])
        # History still shows the real money owed by anyone.
        self.assertIn(owing.customer.name, history_names)
        self.assertNotIn("Ledger Person", history_names)

        self.assertEqual(response.context["customer_count"], 1)
        self.assertEqual(response.context["outstanding"], Decimal("200.00"))
        self.assertContains(response, 'aria-label="Search customers and history"')
        self.assertContains(response, 'aria-label="Search"')
        self.assertNotContains(response, "Search filters both tables")
        self.assertNotContains(response, "Money still to collect")
        self.assertNotContains(response, "added in the ledger")
        self.assertNotContains(response, "Customers owing</div>")
        page = response.content.decode()
        customers_position = page.index('<span class="card__title">Customers</span>')
        total_pending_position = page.index("Total Pending", customers_position)
        total_amount_position = page.index("Total: ₹200.00", total_pending_position)
        table_end = page.index("</table>", total_pending_position)
        add_customer_position = page.index("Add customer", table_end)
        self.assertIn("1 customer owing", page)
        self.assertLess(customers_position, total_pending_position)
        self.assertLess(total_pending_position, total_amount_position)
        self.assertLess(table_end, add_customer_position)

    def test_ledger_history_shows_latest_entry_amount(self):
        invoice = self.sell(units=2)  # 200
        customer = invoice.customer
        record_adjustment(
            customer,
            Decimal("35.00"),
            user=self.user,
            direction="debit",
            note="Latest adjustment",
        )
        self.client.force_login(self.user)

        response = self.client.get("/ledger/")

        history_row = response.context["history"][0]
        self.assertEqual(history_row.latest_amount, Decimal("35.00"))
        self.assertEqual(history_row.balance, Decimal("235.00"))
        self.assertContains(response, "35.00")
        self.assertEqual(history_row.latest_entry_kind, LedgerEntry.Kind.ADJUSTMENT)
        edit_url = f"/ledger/{customer.pk}/entries/{history_row.latest_entry_id}/edit/"
        self.assertContains(response, f'href="{edit_url}">Edit</a>')

        edit_response = self.client.get(edit_url)
        self.assertEqual(
            edit_response.context["edit_entry"].pk, history_row.latest_entry_id
        )
        self.assertContains(edit_response, 'id="entry-edit-title">Edit entry</h2>')

    def test_search_finds_a_customer_with_no_debt(self):
        customer = Customer.objects.create(
            name="New Customer", phone="9999999999", ledger_account=True
        )
        self.client.force_login(self.user)

        response = self.client.get("/ledger/", {"q": "9999"})

        self.assertEqual(
            [row.pk for row in response.context["customers"]], [customer.pk]
        )
        self.assertEqual(
            [row.pk for row in response.context["history"]], [customer.pk]
        )

    def test_advance_can_be_set_and_edited(self):
        invoice = self.sell(units=2)
        customer = invoice.customer
        self.client.force_login(self.user)

        response = self.client.post(
            f"/ledger/{customer.pk}/advance/", {"amount": "500.00"}
        )

        self.assertEqual(response.status_code, 302)
        customer.refresh_from_db()
        self.assertEqual(customer.advance_paid, Decimal("500.00"))
        # The advance is separate from what the unpaid bills say they owe.
        self.assertEqual(balance_for(customer), Decimal("200.00"))

        page = self.client.get(f"/ledger/{customer.pk}/")
        self.assertContains(page, "Advance received")
        self.assertContains(page, "500.00")

    def test_advance_edit_opens_modal_on_account_page(self):
        customer = Customer.objects.create(name="Advance Person", ledger_account=True)
        self.client.force_login(self.user)

        response = self.client.get(f"/ledger/{customer.pk}/advance/?modal=1")

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "ledger/detail.html")
        self.assertTrue(response.context["show_advance_modal"])
        self.assertContains(response, 'id="advance-edit-title">Edit advance received</h2>')
        self.assertContains(response, 'name="modal" value="1"')

        invalid_response = self.client.post(
            f"/ledger/{customer.pk}/advance/?modal=1",
            {"amount": "-5.00", "modal": "1"},
        )
        self.assertEqual(invalid_response.status_code, 200)
        self.assertTrue(invalid_response.context["show_advance_modal"])
        self.assertIn("amount", invalid_response.context["advance_form"].errors)

    def test_advance_cannot_be_negative(self):
        customer = Customer.objects.create(name="Advance Person", ledger_account=True)
        self.client.force_login(self.user)

        response = self.client.post(
            f"/ledger/{customer.pk}/advance/", {"amount": "-5.00"}
        )

        self.assertEqual(response.status_code, 200)
        self.assertIn("amount", response.context["form"].errors)
        customer.refresh_from_db()
        self.assertEqual(customer.advance_paid, Decimal("0.00"))

    def test_account_page_has_no_payment_forms_or_credit_column(self):
        invoice = self.sell(units=1)
        self.client.force_login(self.user)

        response = self.client.get(f"/ledger/{invoice.customer.pk}/")

        self.assertNotContains(response, "Record a payment")
        self.assertNotContains(response, "Old balance")
        self.assertNotContains(response, "Credit")

    def test_edit_customer_updates_their_details(self):
        customer = Customer.objects.create(
            name="Old Name",
            phone="9000000000",
            address="Old address",
            ledger_account=True,
        )
        self.client.force_login(self.user)

        response = self.client.post(
            f"/ledger/{customer.pk}/customer/edit/",
            {"name": "New Name", "phone": "9111111111", "address": "Bhiwandi"},
        )

        self.assertEqual(response.status_code, 302)
        customer.refresh_from_db()
        self.assertEqual(customer.name, "New Name")
        self.assertEqual(customer.phone, "9111111111")
        self.assertEqual(customer.address, "Bhiwandi")

    def test_edit_customer_rejects_another_customers_name(self):
        Customer.objects.create(name="Taken Name", ledger_account=True)
        customer = Customer.objects.create(name="My Name", ledger_account=True)
        self.client.force_login(self.user)

        response = self.client.post(
            f"/ledger/{customer.pk}/customer/edit/",
            {"name": "taken name", "phone": "", "address": ""},
        )

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "ledger/detail.html")
        self.assertIn("name", response.context["customer_form"].errors)
        customer.refresh_from_db()
        self.assertEqual(customer.name, "My Name")

    def test_edit_customer_opens_modal_on_account_page(self):
        customer = Customer.objects.create(name="Ledger Person", ledger_account=True)
        self.client.force_login(self.user)

        response = self.client.get(f"/ledger/{customer.pk}/customer/edit/")

        self.assertTemplateUsed(response, "ledger/detail.html")
        self.assertContains(response, 'id="customer-edit-title"')
        self.assertContains(response, "<h2 class=\"modal__title\" id=\"customer-edit-title\">Edit customer</h2>")
        self.assertContains(response, "Save changes")
        self.assertContains(response, "Name")
        self.assertContains(response, "Mobile")
        self.assertContains(response, "Address")
        self.assertTrue(response.context["show_customer_form"])

    def test_account_page_has_customer_edit_and_add_entry_buttons(self):
        invoice = self.sell(units=1)
        customer = invoice.customer
        self.client.force_login(self.user)

        response = self.client.get(f"/ledger/{customer.pk}/")

        html = response.content.decode()
        self.assertLess(
            html.index(f'href="/ledger/"'),
            html.index(f'href="/ledger/{customer.pk}/customer/edit/"'),
        )
        self.assertContains(response, f"/ledger/{customer.pk}/customer/edit/")
        self.assertContains(response, f"/ledger/{customer.pk}/entries/new/")
        self.assertContains(response, "Add entry")

    def test_add_entry_posts_a_manual_debit(self):
        customer = Customer.objects.create(name="Ledger Person", ledger_account=True)
        self.client.force_login(self.user)

        response = self.client.post(
            f"/ledger/{customer.pk}/entries/new/",
            {
                "entry_date": "2026-10-01",
                "amount": "250.00",
                "note": "Medicines on credit",
            },
        )

        self.assertEqual(response.status_code, 302)
        entry = LedgerEntry.objects.get(customer=customer)
        self.assertEqual(entry.kind, LedgerEntry.Kind.ADJUSTMENT)
        self.assertEqual(entry.entry_type, LedgerEntry.Type.MEDICINE)
        self.assertEqual(entry.debit, Decimal("250.00"))
        self.assertEqual(entry.credit, Decimal("0.00"))
        self.assertEqual(entry.description, "Medicines on credit")
        self.assertEqual(entry.entry_date, date(2026, 10, 1))
        self.assertTrue(entry.is_manual)
        self.assertEqual(balance_for(customer), Decimal("250.00"))

    def test_add_entry_can_be_general(self):
        customer = Customer.objects.create(name="Ledger Person", ledger_account=True)
        self.client.force_login(self.user)

        response = self.client.post(
            f"/ledger/{customer.pk}/entries/new/",
            {
                "entry_date": "2026-10-01",
                "amount": "250.00",
                "note": "Carry bag stock",
                "entry_type": "general",
            },
        )

        self.assertEqual(response.status_code, 302)
        entry = LedgerEntry.objects.get(customer=customer)
        self.assertEqual(entry.entry_type, LedgerEntry.Type.GENERAL)

        page = self.client.get(f"/ledger/{customer.pk}/")
        self.assertContains(page, '<td class="small nowrap">General</td>')

    def test_edit_screen_can_change_an_adjustments_type(self):
        customer = Customer.objects.create(name="Ledger Person", ledger_account=True)
        entry = record_adjustment(
            customer,
            Decimal("100.00"),
            user=self.user,
            direction="debit",
            note="Opening balance",
        )
        self.client.force_login(self.user)

        response = self.client.post(
            f"/ledger/{customer.pk}/entries/{entry.pk}/edit/",
            {
                "entry_date": entry.entry_date.isoformat(),
                "direction": "debit",
                "entry_type": "general",
                "amount": "100.00",
                "description": "Opening balance",
            },
        )

        self.assertRedirects(response, f"/ledger/{customer.pk}/")
        entry.refresh_from_db()
        self.assertEqual(entry.entry_type, LedgerEntry.Type.GENERAL)

    def test_edit_link_opens_the_entry_modal_on_the_account_page(self):
        customer = Customer.objects.create(name="Ledger Person", ledger_account=True)
        entry = record_adjustment(
            customer,
            Decimal("100.00"),
            user=self.user,
            direction="debit",
            note="Opening balance",
        )
        self.client.force_login(self.user)

        response = self.client.get(
            f"/ledger/{customer.pk}/entries/{entry.pk}/edit/"
        )

        self.assertTemplateUsed(response, "ledger/detail.html")
        self.assertContains(response, 'id="entry-edit-title">Edit entry</h2>')
        self.assertContains(response, "Save changes")
        self.assertContains(response, "Delete entry")
        self.assertContains(response, "Date")
        self.assertContains(response, "Type")
        self.assertContains(response, "Amount")
        self.assertContains(response, "Notes")
        self.assertNotContains(response, "They owe more")
        self.assertNotContains(response, "They paid / write-off")

    def test_add_entry_needs_a_positive_amount(self):
        customer = Customer.objects.create(name="Ledger Person", ledger_account=True)
        self.client.force_login(self.user)

        response = self.client.post(
            f"/ledger/{customer.pk}/entries/new/",
            {"entry_date": "", "amount": "0.00", "note": ""},
        )

        self.assertEqual(response.status_code, 200)
        self.assertIn("amount", response.context["entry_form"].errors)
        self.assertTrue(response.context["show_entry_form"])
        self.assertFalse(LedgerEntry.objects.exists())

    def test_a_blank_entry_note_shows_a_dash(self):
        customer = Customer.objects.create(name="Ledger Person", ledger_account=True)
        LedgerEntry.objects.create(
            customer=customer,
            entry_date=date(2026, 10, 1),
            kind=LedgerEntry.Kind.ADJUSTMENT,
            debit=Decimal("25.00"),
            description="",
        )
        self.client.force_login(self.user)

        response = self.client.get(f"/ledger/{customer.pk}/")

        self.assertRegex(
            response.content.decode(),
            r'<td>\s*--\s*</td>',
        )

    def test_add_entry_without_a_note_uses_a_default(self):
        customer = Customer.objects.create(name="Ledger Person", ledger_account=True)
        self.client.force_login(self.user)

        response = self.client.post(
            f"/ledger/{customer.pk}/entries/new/",
            {"entry_date": "2026-10-01", "amount": "80.00", "note": ""},
        )

        self.assertEqual(response.status_code, 302)
        entry = LedgerEntry.objects.get(customer=customer)
        self.assertEqual(entry.description, "--")
        self.assertEqual(entry.debit, Decimal("80.00"))

    def test_add_entry_is_an_inline_row_on_the_account_page(self):
        customer = Customer.objects.create(name="Ledger Person", ledger_account=True)
        self.client.force_login(self.user)

        response = self.client.get(f"/ledger/{customer.pk}/")

        self.assertContains(response, 'id="entry-create-form"')
        self.assertContains(response, 'class="table table--centered"')
        self.assertContains(response, "<th>Type</th>")
        self.assertNotContains(response, "<th>Debit</th>")
        self.assertContains(response, "<th>Notes</th>")
        self.assertContains(response, "<th>Amount</th>")
        self.assertContains(response, 'placeholder="Add Notes"')
        self.assertContains(
            response,
            '<option value="medicine" selected>Medicine</option>',
        )
        self.assertContains(response, '<option value="general">General</option>')
        self.assertContains(response, "+ Add entry")
        self.assertIn("entry_form", response.context)
        self.assertFalse(response.context["show_entry_form"])

    def test_entry_create_url_does_not_open_a_page(self):
        customer = Customer.objects.create(name="Ledger Person", ledger_account=True)
        self.client.force_login(self.user)

        response = self.client.get(f"/ledger/{customer.pk}/entries/new/")

        self.assertRedirects(response, f"/ledger/{customer.pk}/")

    def test_account_page_has_receive_payment_instead_of_print_statement(self):
        invoice = self.sell(units=1)
        self.client.force_login(self.user)

        response = self.client.get(f"/ledger/{invoice.customer.pk}/")

        self.assertContains(response, "Receive payment")
        self.assertNotContains(response, "Print statement")

    def test_account_history_lists_bills_without_entry_or_status_columns(self):
        paid = self.sell(units=1, paid=Decimal("100.00"))
        customer = paid.customer
        self.sell(units=1, paid=Decimal("50.00"))  # part paid
        self.sell(units=1)  # on credit
        voided = self.sell(units=1, paid=Decimal("100.00"))
        void_invoice(voided, user=self.user, reason="Returned")
        self.client.force_login(self.user)

        response = self.client.get(f"/ledger/{customer.pk}/")

        self.assertContains(response, '<span class="card__title">Entries</span>')
        self.assertNotContains(
            response, '<span class="card__title">Account history</span>'
        )
        self.assertContains(response, '<span class="card__title">Account History</span>')
        self.assertContains(response, "<th>Date</th>")
        self.assertContains(response, "<th>Entry</th>")
        self.assertContains(response, '<th class="num">Amount</th>')
        self.assertContains(response, "<th>Receipts</th>")
        self.assertNotContains(response, "<th>Status</th>")

        for invoice in customer.invoices.all():
            self.assertContains(response, invoice.number)
            self.assertContains(response, f"/billing/{invoice.pk}/")

    def test_account_history_survives_clearing_the_ledger(self):
        invoice = self.sell(units=2)  # on credit
        customer = invoice.customer
        customer.advance_paid = Decimal("500.00")
        customer.save(update_fields=["advance_paid"])
        self.client.force_login(self.user)

        self.client.post(
            f"/ledger/{customer.pk}/receive/",
            {"print": "0", "clear_record": "on", "password": "x"},
        )

        self.assertFalse(LedgerEntry.objects.filter(customer=customer).exists())
        response = self.client.get(f"/ledger/{customer.pk}/")
        self.assertContains(response, invoice.number)

    def test_each_added_entry_adds_to_the_total_amount(self):
        customer = Customer.objects.create(name="Ledger Person", ledger_account=True)
        self.client.force_login(self.user)

        response = None
        for amount in ("100.00", "50.00", "25.00"):
            response = self.client.post(
                f"/ledger/{customer.pk}/entries/new/",
                {
                    "entry_date": "2026-10-26",
                    "entry_type": LedgerEntry.Type.MEDICINE,
                    "amount": amount,
                },
                follow=True,
            )
            self.assertEqual(response.status_code, 200)

        self.assertEqual(balance_for(customer), Decimal("175.00"))
        self.assertEqual(response.context["total_amount"], Decimal("175.00"))
        self.assertContains(response, "₹175.00")
        self.assertContains(response, "Total now ₹175.00.")

    def test_account_page_shows_amount_pending_and_opened_date(self):
        invoice = self.sell(units=2)
        customer = invoice.customer
        record_payment(customer, Decimal("50.00"), user=self.user)
        self.client.force_login(self.user)

        response = self.client.get(f"/ledger/{customer.pk}/")
        html = response.content.decode()

        self.assertNotContains(response, "Outstanding")
        self.assertNotContains(response, "Charged")
        self.assertContains(response, "Total Amount")
        self.assertContains(response, "Amount pending")
        self.assertContains(response, "Advance received")

        # With no advance, the amount pending is the remaining balance.
        self.assertEqual(response.context["pending"], Decimal("-150.00"))
        self.assertEqual(response.context["pending_amount"], Decimal("150.00"))
        self.assertEqual(response.context["total_amount"], Decimal("150.00"))
        start = html.index('<div class="stat__label">Amount pending</div>')
        pending = html[start:start + 400]
        self.assertIn("₹150.00", pending)
        self.assertNotIn("-₹", pending)

        opened = date_format(customer.ledger_opened_on, "j M Y")
        self.assertContains(response, f"since {opened}")

    def test_amount_pending_is_zero_when_advance_exceeds_total_amount(self):
        invoice = self.sell(units=2)  # owes 200
        customer = invoice.customer
        customer.advance_paid = Decimal("500.00")
        customer.save(update_fields=["advance_paid"])
        self.client.force_login(self.user)

        response = self.client.get(f"/ledger/{customer.pk}/")

        self.assertEqual(response.context["pending"], Decimal("300.00"))
        self.assertEqual(response.context["pending_amount"], Decimal("0.00"))
        self.assertEqual(response.context["total_amount"], Decimal("200.00"))
        self.assertEqual(response.context["amount_due"], Decimal("0.00"))
        self.assertContains(response, "Total Amount")
        self.assertContains(response, "₹200.00")
        self.assertContains(response, "Amount pending")
        self.assertContains(response, "₹0.00")
        self.assertNotContains(response, "₹300.00")
        self.assertNotContains(response, "Total debt on this account")
        self.assertNotContains(response, "Customer owes the shop")
        self.assertNotContains(response, "Paid in advance for future purchases")
        self.assertContains(response, "Nothing to collect")
        self.assertContains(response, "Clear record")
        self.assertNotContains(response, "Accept payment")

    def test_stat_actions_sit_below_their_summary_cards(self):
        customer = Customer.objects.create(name="Ledger Person", ledger_account=True)
        self.client.force_login(self.user)

        response = self.client.get(f"/ledger/{customer.pk}/")

        html = response.content.decode()
        self.assertEqual(html.count('<div class="ledger-stat-group">'), 3)
        start = html.index('<div class="ledger-stat-group">')
        total_group = html[start:start + 700]
        self.assertNotIn("Nothing owed", total_group)
        self.assertIn("View details", total_group)
        self.assertIn(
            '<div class="stat__label">Advance received</div>',
            html,
        )
        self.assertContains(
            response,
            (
                f'<a class="btn btn--primary btn--sm ledger-detail-compact-action" '
                f'href="/ledger/{customer.pk}/advance/?modal=1">Edit</a>'
            ),
            html=True,
        )

    def test_total_amount_details_split_medicine_and_general(self):
        invoice = self.sell(units=2)  # 200 medicine debt
        customer = invoice.customer
        record_adjustment(
            customer,
            Decimal("80.00"),
            user=self.user,
            direction="debit",
            note="Carry bags",
            entry_type=LedgerEntry.Type.GENERAL,
        )
        record_adjustment(
            customer,
            Decimal("20.00"),
            user=self.user,
            direction="debit",
            note="Extra medicines",
        )
        record_payment(customer, Decimal("50.00"), user=self.user)
        self.client.force_login(self.user)

        response = self.client.get(f"/ledger/{customer.pk}/")

        self.assertEqual(response.context["medicine_total"], Decimal("170.00"))
        self.assertEqual(response.context["general_total"], Decimal("80.00"))
        self.assertEqual(response.context["total_amount"], Decimal("250.00"))

        html = response.content.decode()
        self.assertContains(response, "View details")
        self.assertContains(response, 'id="total-details-title"')
        self.assertContains(response, "Total amount details")
        start = html.index('id="total-details-title"')
        modal = html[start:start + 1400]
        self.assertIn("Total amount", modal)
        self.assertIn("Medicine", modal)
        self.assertIn("General", modal)
        self.assertIn("250.00", modal)
        self.assertIn("170.00", modal)
        self.assertIn("80.00", modal)

    def test_receive_payment_and_receipt_show_the_type_breakdown(self):
        invoice = self.sell(units=2)  # 200 medicine debt
        customer = invoice.customer
        customer.ledger_opened_on = date(2026, 1, 1)
        customer.save(update_fields=["ledger_opened_on"])
        record_adjustment(
            customer,
            Decimal("80.00"),
            user=self.user,
            direction="debit",
            note="Carry bags",
            entry_type=LedgerEntry.Type.GENERAL,
        )
        record_adjustment(
            customer,
            Decimal("20.00"),
            user=self.user,
            direction="debit",
            note="Extra medicines",
        )
        self.client.force_login(self.user)

        page = self.client.get(f"/ledger/{customer.pk}/")
        html = page.content.decode()
        start = html.index('id="receive-title"')
        modal = html[start:start + 1800]
        self.assertIn("Total amount", modal)
        self.assertIn("Medicine", modal)
        self.assertIn("General", modal)
        self.assertIn("300.00", modal)
        self.assertIn("220.00", modal)
        self.assertIn("80.00", modal)

        response = self.client.post(f"/ledger/{customer.pk}/receive/", {"print": "1"})
        self.assertEqual(response.status_code, 302)

        receipt = self.client.get(response.url)
        self.assertContains(receipt, "Total amount before payment")
        self.assertContains(receipt, "Medicine")
        self.assertContains(receipt, "General")
        self.assertContains(receipt, "300.00")
        self.assertContains(receipt, "220.00")
        self.assertContains(receipt, "80.00")
        self.assertContains(receipt, "1 Jan 2026")
        self.assertContains(receipt, date_format(timezone.localdate(), "j M Y"))

        record = PaymentReceipt.objects.get()
        self.assertEqual(record.total_before, Decimal("300.00"))
        self.assertEqual(record.medicine_total, Decimal("220.00"))
        self.assertEqual(record.general_total, Decimal("80.00"))
        self.assertEqual(record.date_from, date(2026, 1, 1))
        self.assertEqual(record.date_to, record.received_on)

        page = self.client.get(f"/ledger/{customer.pk}/")
        self.assertContains(page, "1 Jan 2026")
        self.assertContains(page, date_format(record.received_on, "j M Y"))
        match = re.search(
            rf'href="(/ledger/{customer.pk}/receipt/\?t=[^"]+)"',
            page.content.decode(),
        )
        self.assertIsNotNone(match)
        opened = self.client.get(match.group(1))
        self.assertContains(opened, "Total amount before payment")
        self.assertContains(opened, "220.00")

    def test_receive_payment_clears_the_balance(self):
        invoice = self.sell(units=2)
        customer = invoice.customer
        self.client.force_login(self.user)

        response = self.client.post(f"/ledger/{customer.pk}/receive/", {"print": "0"})

        self.assertRedirects(response, f"/ledger/{customer.pk}/")
        payment = LedgerEntry.objects.get(kind=LedgerEntry.Kind.PAYMENT)
        self.assertEqual(payment.credit, Decimal("200.00"))
        self.assertTrue(payment.reference.startswith("RCPT-"))
        self.assertEqual(balance_for(customer), Decimal("0.00"))

    def test_receive_payment_and_print_opens_the_receipt(self):
        invoice = self.sell(units=2)
        customer = invoice.customer
        self.client.force_login(self.user)

        response = self.client.post(f"/ledger/{customer.pk}/receive/", {"print": "1"})

        self.assertEqual(response.status_code, 302)
        self.assertIn(f"/ledger/{customer.pk}/receipt/", response.url)
        receipt = self.client.get(response.url)
        self.assertContains(receipt, "Payment receipt")
        self.assertContains(receipt, "200.00")
        self.assertContains(receipt, "Total amount before payment")
        self.assertContains(receipt, "Medicine")
        self.assertContains(receipt, "General")
        record = PaymentReceipt.objects.get()
        self.assertEqual(record.total_before, Decimal("200.00"))
        self.assertEqual(record.medicine_total, Decimal("200.00"))
        self.assertEqual(record.general_total, Decimal("0.00"))

    def test_every_payment_gets_a_permanent_receipt_record(self):
        invoice = self.sell(units=2)
        customer = invoice.customer
        self.client.force_login(self.user)

        self.client.post(f"/ledger/{customer.pk}/receive/", {"print": "0"})

        payment = LedgerEntry.objects.get(kind=LedgerEntry.Kind.PAYMENT)
        receipt = PaymentReceipt.objects.get()
        self.assertEqual(receipt.reference, payment.reference)
        self.assertEqual(receipt.amount, Decimal("200.00"))
        self.assertEqual(receipt.entry, payment)
        self.assertFalse(receipt.cleared)
        self.assertIsNone(receipt.voided_at)

    def test_cleared_receipt_appears_in_account_history(self):
        invoice = self.sell(units=2)
        customer = invoice.customer
        self.client.force_login(self.user)

        self.client.post(
            f"/ledger/{customer.pk}/receive/",
            {"print": "1", "clear_record": "on", "password": "x"},
        )

        receipt = PaymentReceipt.objects.get()
        self.assertTrue(receipt.cleared)
        self.assertIsNone(receipt.entry)
        self.assertIsNone(receipt.voided_at)
        self.assertEqual(receipt.amount, Decimal("200.00"))

        page = self.client.get(f"/ledger/{customer.pk}/")
        self.assertContains(page, receipt.reference)
        self.assertContains(page, "<th>Receipts</th>")
        self.assertContains(page, f"/ledger/{customer.pk}/receipt/?t=")

        match = re.search(
            rf'href="(/ledger/{customer.pk}/receipt/\?t=[^"]+)"',
            page.content.decode(),
        )
        self.assertIsNotNone(match)
        opened = self.client.get(match.group(1))
        self.assertContains(opened, "Payment receipt")
        self.assertContains(opened, receipt.reference)
        self.assertContains(opened, "Account cleared")
        self.assertContains(opened, "Total amount before payment")
        self.assertContains(opened, "200.00")
        self.assertEqual(receipt.total_before, Decimal("200.00"))

    def test_editing_a_payment_updates_its_receipt(self):
        invoice = self.sell(units=2)
        payment = record_payment(invoice.customer, Decimal("50.00"), user=self.user)
        receipt = PaymentReceipt.objects.get(entry=payment)

        update_entry(
            payment,
            amount=Decimal("75.00"),
            user=self.user,
            description="Cash corrected",
        )

        receipt.refresh_from_db()
        self.assertEqual(receipt.amount, Decimal("75.00"))

    def test_deleting_a_payment_marks_its_receipt_void(self):
        invoice = self.sell(units=2)
        customer = invoice.customer
        payment = record_payment(customer, Decimal("50.00"), user=self.user)
        receipt = PaymentReceipt.objects.get(entry=payment)
        self.client.force_login(self.user)

        delete_entry(payment, user=self.user)

        receipt.refresh_from_db()
        self.assertIsNotNone(receipt.voided_at)
        self.assertIsNone(receipt.entry)
        page = self.client.get(f"/ledger/{customer.pk}/")
        self.assertContains(page, receipt.reference)

    def test_receive_payment_collects_only_the_amount_left_after_advance(self):
        invoice = self.sell(units=2)  # owes 200
        customer = invoice.customer
        customer.advance_paid = Decimal("50.00")
        customer.save(update_fields=["advance_paid"])
        self.client.force_login(self.user)

        response = self.client.post(f"/ledger/{customer.pk}/receive/", {"print": "0"})

        self.assertRedirects(response, f"/ledger/{customer.pk}/")
        payment = LedgerEntry.objects.get(kind=LedgerEntry.Kind.PAYMENT)
        self.assertEqual(payment.credit, Decimal("150.00"))
        self.assertEqual(balance_for(customer), Decimal("50.00"))
        customer.refresh_from_db()
        self.assertEqual(customer.advance_paid, Decimal("50.00"))

        page = self.client.get(f"/ledger/{customer.pk}/")
        self.assertEqual(page.context["pending"], Decimal("0.00"))

    def test_clear_record_with_advance_zeroes_both_and_restarts_the_date(self):
        invoice = self.sell(units=2)  # owes 200
        customer = invoice.customer
        customer.advance_paid = Decimal("500.00")
        customer.ledger_opened_on = date(2026, 1, 1)
        customer.save(update_fields=["advance_paid", "ledger_opened_on"])
        self.client.force_login(self.user)

        response = self.client.post(
            f"/ledger/{customer.pk}/receive/",
            {"print": "0", "clear_record": "on", "password": "x"},
        )

        self.assertRedirects(response, f"/ledger/{customer.pk}/")
        customer.refresh_from_db()
        self.assertEqual(customer.advance_paid, Decimal("0.00"))
        self.assertEqual(customer.ledger_opened_on, timezone.localdate())
        self.assertEqual(balance_for(customer), Decimal("0.00"))
        self.assertFalse(LedgerEntry.objects.filter(customer=customer).exists())
        # The advance covered the bill, so no cash payment was recorded.
        self.assertFalse(
            LedgerEntry.objects.filter(kind=LedgerEntry.Kind.PAYMENT).exists()
        )

        page = self.client.get(f"/ledger/{customer.pk}/")
        self.assertEqual(page.context["pending"], Decimal("0.00"))
        self.assertEqual(page.context["pending_amount"], Decimal("0.00"))
        self.assertEqual(page.context["total_amount"], Decimal("0.00"))
        self.assertFalse(page.context["clear_only"])
        self.assertContains(page, f"since {date_format(timezone.localdate(), 'j M Y')}")

    def test_clear_receipt_shows_the_advance_that_was_used(self):
        invoice = self.sell(units=2)  # owes 200
        customer = invoice.customer
        customer.advance_paid = Decimal("50.00")
        customer.save(update_fields=["advance_paid"])
        self.client.force_login(self.user)

        response = self.client.post(
            f"/ledger/{customer.pk}/receive/",
            {"print": "1", "clear_record": "on", "password": "x"},
        )

        self.assertEqual(response.status_code, 302)
        receipt = self.client.get(response.url)
        self.assertContains(receipt, "Advance adjusted")
        self.assertContains(receipt, "₹50.00")
        self.assertContains(receipt, "₹150.00")

    def test_clear_record_needs_the_current_password(self):
        invoice = self.sell(units=2)
        customer = invoice.customer
        self.client.force_login(self.user)

        response = self.client.post(
            f"/ledger/{customer.pk}/receive/",
            {"print": "0", "clear_record": "on", "password": "wrong"},
        )

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context["show_payment_modal"])
        self.assertIn("password", response.context["payment_form"].errors)
        self.assertEqual(balance_for(customer), Decimal("200.00"))
        self.assertFalse(
            LedgerEntry.objects.filter(kind=LedgerEntry.Kind.PAYMENT).exists()
        )

    def test_clear_record_wipes_every_entry_after_payment(self):
        invoice = self.sell(units=2)
        customer = invoice.customer
        self.client.force_login(self.user)

        response = self.client.post(
            f"/ledger/{customer.pk}/receive/",
            {"print": "0", "clear_record": "on", "password": "x"},
        )

        self.assertRedirects(response, f"/ledger/{customer.pk}/")
        self.assertEqual(balance_for(customer), Decimal("0.00"))
        self.assertFalse(LedgerEntry.objects.filter(customer=customer).exists())
        # The bill and the payment it settled are both kept in the audit trail.
        self.assertEqual(
            LedgerEntryChange.objects.filter(
                customer=customer, action=LedgerEntryChange.Action.DELETE
            ).count(),
            2,
        )

    def test_receiving_when_nothing_is_owed_does_nothing(self):
        customer = Customer.objects.create(name="Ledger Person", ledger_account=True)
        self.client.force_login(self.user)

        response = self.client.post(f"/ledger/{customer.pk}/receive/", {"print": "0"})

        self.assertRedirects(response, f"/ledger/{customer.pk}/")
        self.assertFalse(LedgerEntry.objects.exists())

    def test_receipt_rejects_a_bad_token(self):
        customer = Customer.objects.create(name="Ledger Person", ledger_account=True)
        self.client.force_login(self.user)

        response = self.client.get(f"/ledger/{customer.pk}/receipt/?t=nonsense")

        self.assertRedirects(response, f"/ledger/{customer.pk}/")

    def test_add_customer_opens_their_account(self):
        self.client.force_login(self.user)

        response = self.client.post(
            "/ledger/customers/new/",
            {"name": "Sana Khan", "phone": "9876543210", "address": "Bhiwandi"},
        )

        customer = Customer.objects.get(name="Sana Khan")
        self.assertEqual(response.url, f"/ledger/{customer.pk}/")
        self.assertTrue(customer.ledger_account)

    def test_adding_an_existing_billing_customer_promotes_them(self):
        invoice = self.sell(units=1, paid=Decimal("100.00"))
        customer = invoice.customer
        self.assertFalse(customer.ledger_account)
        self.client.force_login(self.user)

        response = self.client.post(
            "/ledger/customers/new/",
            {
                "name": customer.name,
                "phone": "9111111111",
                "address": "Bhiwandi",
            },
        )

        self.assertEqual(response.url, f"/ledger/{customer.pk}/")
        customer.refresh_from_db()
        self.assertTrue(customer.ledger_account)
        self.assertEqual(customer.phone, "9111111111")
        self.assertEqual(customer.address, "Bhiwandi")
        self.assertEqual(Customer.objects.filter(name=customer.name).count(), 1)

    def test_duplicate_customer_name_is_rejected(self):
        Customer.objects.create(name="Rashid Ahmed", ledger_account=True)
        self.client.force_login(self.user)

        response = self.client.post(
            "/ledger/customers/new/",
            {"name": "rashid ahmed", "phone": "", "address": ""},
        )

        self.assertEqual(response.status_code, 200)
        self.assertIn("name", response.context["form"].errors)
        self.assertEqual(Customer.objects.filter(name__iexact="Rashid Ahmed").count(), 1)

    def test_edit_screen_updates_a_payment(self):
        invoice = self.sell(units=2)
        payment = record_payment(invoice.customer, Decimal("50.00"), user=self.user)
        self.client.force_login(self.user)

        response = self.client.post(
            f"/ledger/{invoice.customer.pk}/entries/{payment.pk}/edit/",
            {
                "entry_date": "2026-10-01",
                "amount": "150.00",
                "description": "Cash corrected",
            },
        )

        self.assertRedirects(response, f"/ledger/{invoice.customer.pk}/")
        payment.refresh_from_db()
        self.assertEqual(payment.credit, Decimal("150.00"))
        self.assertEqual(balance_for(invoice.customer), Decimal("50.00"))

    def test_delete_screen_removes_a_payment(self):
        invoice = self.sell(units=2)
        payment = record_payment(invoice.customer, Decimal("50.00"), user=self.user)
        self.client.force_login(self.user)

        response = self.client.post(
            f"/ledger/{invoice.customer.pk}/entries/{payment.pk}/delete/"
        )

        self.assertRedirects(response, f"/ledger/{invoice.customer.pk}/")
        self.assertFalse(LedgerEntry.objects.filter(pk=payment.pk).exists())
        self.assertEqual(balance_for(invoice.customer), Decimal("200.00"))

    def test_edit_screen_will_not_open_a_bill_line(self):
        invoice = self.sell(units=1)
        entry = LedgerEntry.objects.get(kind=LedgerEntry.Kind.BILL)
        self.client.force_login(self.user)

        response = self.client.get(
            f"/ledger/{invoice.customer.pk}/entries/{entry.pk}/edit/"
        )

        self.assertRedirects(response, f"/ledger/{invoice.customer.pk}/")

    def test_statement_shows_every_entry_and_the_closing_balance(self):
        invoice = self.sell(units=2)
        record_payment(invoice.customer, Decimal("60.00"), user=self.user)
        self.client.force_login(self.user)

        response = self.client.get(f"/ledger/{invoice.customer.pk}/statement/")

        self.assertContains(response, invoice.number)
        self.assertContains(response, "140.00")
        self.assertContains(response, "Statement of account")
