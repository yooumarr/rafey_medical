"""Tests for the billing rules that must never break."""

from __future__ import annotations

import json
from datetime import date
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase

from catalog.models import Manufacturer, Product
from inventory.models import StockMovement
from inventory.services import add_stock

from .models import Invoice
from .services import (
    BillingError,
    create_invoice,
    record_print,
    search_products,
    void_invoice,
)


class BillingTestCase(TestCase):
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

    def receive(self, batch_no="B1", expiry=date(2027, 8, 1), packs=10):
        return add_stock(
            product=self.product,
            batch_no=batch_no,
            expiry_date=expiry,
            qty_pieces=self.product.pieces_per_pack * packs,
            mrp=self.product.mrp,
        )

    def sell(self, units=2, unit="strip", **kwargs):
        kwargs.setdefault("customer_name", "Test Patient")
        return create_invoice(
            items=[
                {
                    "product_id": self.product.pk,
                    "sold_unit": unit,
                    "units_sold": units,
                    "discount": kwargs.pop("discount", 0),
                }
            ],
            user=self.user,
            **kwargs,
        )

    def test_billing_page_combines_history_and_counter_tabs(self):
        self.client.force_login(self.user)

        history_response = self.client.get("/billing/")
        self.assertEqual(history_response.status_code, 200)
        self.assertEqual(history_response.context["active_tab"], "history")
        self.assertContains(history_response, "New bill")
        self.assertContains(history_response, 'class="btn btn--primary btn--sm billing-history-new"')
        self.assertContains(history_response, 'class="billing-tab__icon"')
        self.assertContains(history_response, 'role="dialog" aria-modal="true" aria-labelledby="billing-counter-title"')
        self.assertContains(history_response, '@click="billModalOpen = true"')
        self.assertNotContains(history_response, "Today")
        self.assertNotContains(history_response, "Shown below")
        self.assertNotContains(history_response, "Bills</span>")
        self.assertContains(history_response, 'aria-label="Search bills"')
        self.assertContains(history_response, "All statuses")
        self.assertNotContains(history_response, ">Clear</a>")

        filtered_response = self.client.get("/billing/?tab=history&q=INV&status=final")
        self.assertContains(filtered_response, ">Clear</a>")

        counter_response = self.client.get("/billing/?tab=new")
        self.assertEqual(counter_response.status_code, 200)
        self.assertEqual(counter_response.context["active_tab"], "new")

        self.assertEqual(self.client.get("/billing/history/").status_code, 404)

    def test_patient_name_is_required(self):
        self.receive()
        with self.assertRaises(BillingError) as caught:
            self.sell(units=1, customer_name="   ")
        self.assertEqual(caught.exception.field, "patient_name")
        self.assertEqual(Invoice.objects.count(), 0)
        self.assertFalse(
            StockMovement.objects.filter(reason=StockMovement.Reason.SALE).exists()
        )

    def test_counter_rejects_a_bill_without_a_patient_name(self):
        self.receive()
        self.client.force_login(self.user)
        response = self.client.post(
            "/billing/create/",
            data=json.dumps(
                {
                    "customer_name": "",
                    "items": [
                        {
                            "product_id": self.product.pk,
                            "sold_unit": "strip",
                            "units_sold": 1,
                        }
                    ],
                }
            ),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["field"], "patient_name")
        self.assertEqual(Invoice.objects.count(), 0)

    def test_sale_deducts_stock_and_totals(self):
        batch = self.receive(packs=10)  # 1000 pieces
        invoice = self.sell(units=2, unit="strip")

        line = invoice.lines.get()
        self.assertEqual(line.qty_pieces, 20)
        self.assertEqual(line.unit_price, Decimal("100.00"))
        self.assertEqual(invoice.total, Decimal("200.00"))
        self.assertEqual(batch.on_hand, 980)
        self.assertEqual(invoice.status, Invoice.Status.FINAL)
        self.assertEqual(invoice.number, f"INV-{invoice.fy}-0001")

        movement = StockMovement.objects.get(reason=StockMovement.Reason.SALE)
        self.assertEqual(movement.qty_delta, -20)
        self.assertEqual(movement.reference, invoice.number)

    def test_piece_price_is_derived_from_strip_mrp(self):
        self.receive()
        invoice = self.sell(units=3, unit="piece")
        line = invoice.lines.get()
        self.assertEqual(line.unit_price, Decimal("10.00"))
        self.assertEqual(invoice.total, Decimal("30.00"))

    def test_unit_rates_come_from_the_strip_mrp(self):
        """The counter's example: ₹25 printed on a strip of 10, 10 strips a box."""
        product = Product.objects.create(
            name="Cetirizine",
            strength="10 mg",
            manufacturer=self.manufacturer,
            form=Product.Form.TABLET,
            pieces_per_strip=10,
            strips_per_pack=10,
            mrp=Decimal("25.00"),
        )
        self.assertEqual(product.price_for_unit("strip"), Decimal("25.00"))
        self.assertEqual(product.price_for_unit("pack"), Decimal("250.00"))
        self.assertEqual(product.price_for_unit("piece"), Decimal("2.50"))

        add_stock(
            product=product,
            batch_no="CTZ1",
            expiry_date=date(2027, 1, 1),
            qty_pieces=1000,
            mrp=product.mrp,
        )
        invoice = create_invoice(
            items=[
                {
                    "product_id": product.pk,
                    "sold_unit": "piece",
                    "units_sold": 4,
                }
            ],
            user=self.user,
            customer_name="Test Patient",
        )
        self.assertEqual(invoice.total, Decimal("10.00"))

    def test_search_payload_starts_with_the_strip(self):
        self.receive()
        product = search_products("Amoxicillin")[0]
        self.assertEqual(product["units"][0]["value"], "strip")
        self.assertEqual(product["units"][0]["label"], "Strip (10)")
        self.assertEqual(product["units"][0]["price"], "100.00")

    def test_scanned_barcode_adds_the_exact_batch_at_its_mrp(self):
        earlier = add_stock(
            product=self.product,
            batch_no="EARLY",
            expiry_date=date(2027, 1, 1),
            qty_pieces=100,
            mrp=Decimal("40.00"),
        )
        scanned = add_stock(
            product=self.product,
            batch_no="SCANNED",
            expiry_date=date(2028, 1, 1),
            qty_pieces=100,
            mrp=Decimal("75.00"),
        )
        self.client.force_login(self.user)

        response = self.client.get(
            "/billing/search/",
            {"q": scanned.internal_code},
        )

        self.assertEqual(response.status_code, 200)
        result = response.json()["results"][0]
        self.assertEqual(result["batch_id"], scanned.pk)
        self.assertEqual(result["mrp"], "75.00")
        self.assertEqual(result["units"][0]["price"], "75.00")

        invoice = create_invoice(
            items=[
                {
                    "product_id": self.product.pk,
                    "batch_id": result["batch_id"],
                    "sold_unit": "strip",
                    "units_sold": 1,
                    "unit_price": result["units"][0]["price"],
                }
            ],
            user=self.user,
            customer_name="Test Patient",
        )

        line = invoice.lines.get()
        self.assertEqual(line.batch, scanned)
        self.assertEqual(line.unit_price, Decimal("75.00"))
        self.assertEqual(scanned.on_hand, 90)
        self.assertEqual(earlier.on_hand, 100)

    def test_stock_is_shown_in_strips(self):
        self.assertEqual(self.product.stock_label(103), "10 strips + 3 pcs")
        self.assertEqual(self.product.stock_label(10), "1 strip")
        self.assertEqual(self.product.stock_label(0), "0 strips")

    def test_insufficient_stock_rolls_everything_back(self):
        self.receive(packs=1)  # 100 pieces
        with self.assertRaises(BillingError):
            self.sell(units=11, unit="strip")  # 110 pieces
        self.assertEqual(Invoice.objects.count(), 0)
        self.assertFalse(
            StockMovement.objects.filter(reason=StockMovement.Reason.SALE).exists()
        )

    def test_fefo_splits_across_batches(self):
        early = add_stock(
            product=self.product,
            batch_no="EARLY",
            expiry_date=date(2026, 11, 1),
            qty_pieces=50,
            mrp=self.product.mrp,
        )
        late = self.receive(batch_no="LATE", expiry=date(2027, 6, 1), packs=10)

        invoice = self.sell(units=8, unit="strip")  # 80 pieces

        self.assertEqual(invoice.lines.count(), 2)
        self.assertEqual(early.on_hand, 0)
        self.assertEqual(late.on_hand, 970)
        self.assertEqual(
            [line.batch.batch_no for line in invoice.lines.order_by("id")],
            ["EARLY", "LATE"],
        )
        # The two lines must add up to exactly 8 strips at 100.00 each.
        self.assertEqual(invoice.total, Decimal("800.00"))

    def test_history_counts_unique_items_not_quantity(self):
        self.receive()
        other = Product.objects.create(
            name="ORS",
            manufacturer=self.manufacturer,
            form=Product.Form.POWDER,
            pieces_per_strip=1,
            strips_per_pack=1,
            mrp=Decimal("22.00"),
        )
        add_stock(
            product=other,
            batch_no="ORS1",
            expiry_date=date(2028, 6, 1),
            qty_pieces=24,
            mrp=other.mrp,
        )
        invoice = create_invoice(
            items=[
                {"product_id": self.product.pk, "sold_unit": "strip", "units_sold": 3},
                {"product_id": other.pk, "sold_unit": "pack", "units_sold": 2},
            ],
            user=self.user,
            customer_name="Test Patient",
        )

        self.client.force_login(self.user)
        listed = self.client.get("/billing/?tab=history").context["invoices"][0]
        self.assertEqual(listed.pk, invoice.pk)
        self.assertEqual(listed.item_count, 2)

    def test_history_counts_a_batch_split_as_one_item(self):
        add_stock(
            product=self.product,
            batch_no="EARLY",
            expiry_date=date(2026, 11, 1),
            qty_pieces=50,
            mrp=self.product.mrp,
        )
        self.receive(batch_no="LATE", expiry=date(2027, 6, 1), packs=10)
        invoice = self.sell(units=8, unit="strip")  # spans both batches
        self.assertEqual(invoice.lines.count(), 2)

        self.client.force_login(self.user)
        listed = self.client.get("/billing/?tab=history").context["invoices"][0]
        self.assertEqual(listed.item_count, 1)

    def test_discount_reduces_total(self):
        self.receive()
        invoice = self.sell(units=2, discount="5.00")
        self.assertEqual(invoice.discount_total, Decimal("5.00"))
        self.assertEqual(invoice.total, Decimal("195.00"))

    def test_amount_paid_defaults_to_total(self):
        self.receive()
        invoice = self.sell(units=1)
        self.assertEqual(invoice.amount_paid, invoice.total)
        self.assertEqual(invoice.balance_due, Decimal("0.00"))

    def test_partial_payment_records_balance(self):
        self.receive()
        invoice = self.sell(units=2, amount_paid="150.00")
        self.assertEqual(invoice.balance_due, Decimal("50.00"))

    def test_reprint_does_not_deduct_stock_again(self):
        batch = self.receive()
        invoice = self.sell(units=1, printed=True)
        self.assertEqual(invoice.print_count, 1)
        stock_after_sale = batch.on_hand

        record_print(invoice)
        invoice.refresh_from_db()
        self.assertEqual(invoice.print_count, 2)
        self.assertEqual(batch.on_hand, stock_after_sale)

    def test_void_restores_stock(self):
        batch = self.receive()
        invoice = self.sell(units=2)
        self.assertEqual(batch.on_hand, 980)

        void_invoice(invoice, user=self.user, reason="Customer returned")
        invoice.refresh_from_db()
        self.assertEqual(invoice.status, Invoice.Status.VOID)
        self.assertEqual(batch.on_hand, 1000)

    def test_numbers_are_sequential(self):
        self.receive()
        first = self.sell(units=1)
        second = self.sell(units=1)
        self.assertTrue(first.number.endswith("0001"))
        self.assertTrue(second.number.endswith("0002"))
        self.assertNotEqual(first.number, second.number)

    def test_expired_batch_cannot_be_sold(self):
        add_stock(
            product=self.product,
            batch_no="OLD",
            expiry_date=date(2020, 1, 1),
            qty_pieces=100,
            mrp=self.product.mrp,
        )
        with self.assertRaises(BillingError):
            self.sell(units=1, unit="strip")

    def test_stock_movement_is_immutable(self):
        self.receive()
        movement = StockMovement.objects.first()
        movement.qty_delta = 5
        with self.assertRaises(RuntimeError):
            movement.save()

    def test_bill_footer_shows_shop_disclaimer(self):
        self.receive()
        invoice = self.sell(units=1)
        self.client.force_login(self.user)
        response = self.client.get(f"/billing/{invoice.pk}/")
        self.assertContains(response, "including all taxes paid at actual")
        self.assertContains(response, "consult your doctor before using medicine")
        self.assertNotContains(response, "Goods once sold")

    def test_bill_shows_patient_address_and_prescriber(self):
        self.receive()
        invoice = self.sell(
            units=1,
            customer_name="Ayesha Khan",
            customer_address="Bhiwandi, Thane",
            prescriber_name="Dr. S. Patel",
        )
        self.assertEqual(invoice.customer_address, "Bhiwandi, Thane")
        self.assertEqual(invoice.prescriber_name, "Dr. S. Patel")

        self.client.force_login(self.user)
        response = self.client.get(f"/billing/{invoice.pk}/")
        self.assertContains(response, "Patient / Customer name")
        self.assertContains(response, "Ayesha Khan")
        self.assertContains(response, "Bhiwandi, Thane")
        self.assertContains(response, "Prescribed by Doctor")
        self.assertContains(response, "Dr. S. Patel")
        self.assertNotContains(response, "Billed to")

    def test_prescriber_can_be_empty(self):
        self.receive()
        invoice = self.sell(units=1)
        self.assertEqual(invoice.prescriber_name, "")
