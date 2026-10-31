
import io
from datetime import date
from decimal import Decimal
from pathlib import Path

import openpyxl
import pymupdf
from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase

from catalog.models import Manufacturer, Product
from inventory.models import (
    Batch,
    Distributor,
    PurchaseBill,
    PurchaseBillLine,
    PurchaseOrder,
    PurchaseOrderLine,
    StockMovement,
)
from inventory.services import add_stock


class StockEntryModalTests(TestCase):
    def setUp(self):
        user = get_user_model().objects.create_user("stock-staff", password="test")
        self.client.force_login(user)
        self.product = Product.objects.create(
            name="Paracetamol",
            manufacturer=Manufacturer.objects.create(name="Cipla"),
            mrp=Decimal("25.00"),
        )

    def tearDown(self):
        for bill in PurchaseBill.objects.all():
            bill.pdf.delete(save=False)

    def purchase_pdf(self):
        document = pymupdf.open()
        page = document.new_page()
        page.insert_text((72, 72), "Invoice TEST-2026 Amoxicillin 500 mg")
        content = document.tobytes()
        document.close()
        return SimpleUploadedFile(
            "distributor-bill.pdf",
            content,
            content_type="application/pdf",
        )

    def test_stock_entry_opens_in_items_list_modal(self):
        response = self.client.get(
            "/stock/entry/",
            {"product": self.product.pk, "modal": "1"},
        )

        self.assertTemplateUsed(response, "catalog/product_list.html")
        self.assertEqual(response.context["active_modal"], "stock")
        self.assertContains(response, 'id="stock-entry-title">Add stock</h2>')
        self.assertEqual(
            response.context["stock_form"]["product"].value(), self.product.pk
        )

    def test_stock_list_add_stock_button_opens_stock_modal(self):
        response = self.client.get("/stock/")

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, '@click="activeModal = \'stock\'"')
        self.assertContains(response, 'aria-labelledby="stock-entry-title"')
        self.assertContains(response, 'action="/stock/entry/?modal=1&amp;source=stock"')

    def test_invalid_stock_list_modal_submission_keeps_modal_open(self):
        response = self.client.post(
            "/stock/entry/?modal=1&source=stock",
            {
                "modal": "1",
                "source": "stock",
                "tab": "expiring",
                "sort": "name_desc",
                "product": self.product.pk,
                "batch_no": "B1",
                "expiry": "invalid",
                "quantity": "10",
                "unit": "pack",
                "mrp": "25.00",
                "purchase_rate": "",
                "distributor": "",
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "inventory/stock_list.html")
        self.assertEqual(response.context["active_modal"], "stock")
        self.assertEqual(response.context["tab"], "expiring")
        self.assertEqual(response.context["sort"], "name_desc")
        self.assertIn("expiry", response.context["stock_form"].errors)

    def test_invalid_stock_entry_keeps_modal_open(self):
        response = self.client.post(
            f"/stock/entry/?product={self.product.pk}&modal=1",
            {
                "modal": "1",
                "product": self.product.pk,
                "batch_no": "B1",
                "expiry": "invalid",
                "quantity": "10",
                "unit": "pack",
                "mrp": "25.00",
                "purchase_rate": "",
                "distributor": "",
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["active_modal"], "stock")
        self.assertIn("expiry", response.context["stock_form"].errors)

    def test_stock_list_filters_and_icon_search_are_above_the_table(self):
        response = self.client.get("/stock/")

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'class="page-head stock-page-head"')
        self.assertContains(response, 'class="stock-page-head__title"')
        self.assertNotContains(
            response,
            "Batch-wise stock, counted in strips and loose pieces. Earliest expiry first.",
        )
        self.assertContains(response, 'class="stock-list-toolbar"')
        self.assertContains(response, 'class="card stock-list-card"')
        self.assertContains(response, 'class="table stock-list-table"')
        self.assertContains(response, "In stock")
        self.assertContains(response, "Expiring soon")
        self.assertContains(response, "Expired")
        self.assertContains(response, 'aria-label="Search stock"')
        self.assertContains(response, '@click="activeModal = \'stock\'"')
        self.assertContains(response, "Add stock")
        self.assertLess(
            response.content.index(b"stock-list-sort"),
            response.content.index(b"stock-list-add"),
        )
        self.assertContains(response, "Name A–Z")
        self.assertContains(response, 'aria-label="Sort items Z to A"')
        self.assertNotContains(response, ">Search</button>")
        self.assertLess(
            response.content.index(b'class="stock-list-toolbar"'),
            response.content.index(b'class="table-wrap"'),
        )

    def test_stock_list_sorts_products_by_name_and_keeps_batches_together(self):
        earlier_batch = add_stock(
            product=self.product,
            batch_no="EARLY",
            expiry_date=date(2027, 1, 1),
            qty_pieces=10,
            mrp=Decimal("25.00"),
        )
        later_batch = add_stock(
            product=self.product,
            batch_no="LATER",
            expiry_date=date(2028, 1, 1),
            qty_pieces=10,
            mrp=Decimal("26.00"),
        )
        other_product = Product.objects.create(
            name="Aspirin",
            manufacturer=self.product.manufacturer,
            mrp=Decimal("10.00"),
        )
        other_batch = add_stock(
            product=other_product,
            batch_no="ASPIRIN",
            expiry_date=date(2027, 6, 1),
            qty_pieces=5,
            mrp=Decimal("10.00"),
        )

        response = self.client.get("/stock/")

        self.assertEqual(response.context["sort"], "name_asc")
        self.assertEqual(
            list(response.context["batches"]),
            [other_batch, earlier_batch, later_batch],
        )

        descending_response = self.client.get("/stock/?sort=name_desc")
        self.assertEqual(descending_response.context["sort"], "name_desc")
        self.assertEqual(
            list(descending_response.context["batches"]),
            [earlier_batch, later_batch, other_batch],
        )

    def test_distributors_can_be_created_and_edited(self):
        response = self.client.post(
            "/stock/distributors/new/",
            {
                "name": "North Supply",
                "phone": "555-0101",
                "address": "12 Market Road",
            },
        )

        self.assertRedirects(response, "/stock/distributors/")
        distributor = Distributor.objects.get(name="North Supply")
        self.assertEqual(distributor.phone, "555-0101")
        self.assertEqual(distributor.address, "12 Market Road")

        response = self.client.post(
            f"/stock/distributors/{distributor.pk}/edit/",
            {
                "name": "North Supply Ltd",
                "phone": "555-0102",
                "address": "14 Market Road",
            },
        )

        self.assertRedirects(response, "/stock/distributors/")
        distributor.refresh_from_db()
        self.assertEqual(distributor.name, "North Supply Ltd")
        self.assertEqual(distributor.phone, "555-0102")
        self.assertEqual(distributor.address, "14 Market Road")

    def test_stock_entry_selects_a_managed_distributor(self):
        distributor = Distributor.objects.create(
            name="Central Supply",
            phone="555-0123",
            address="Warehouse Lane",
        )

        response = self.client.get("/stock/entry/")
        self.assertContains(response, f'<option value="{distributor.pk}">Central Supply</option>')

        response = self.client.post(
            "/stock/entry/",
            {
                "product": self.product.pk,
                "batch_no": "DIST-BATCH",
                "expiry": "08/2027",
                "quantity": "10",
                "unit": "pack",
                "mrp": "25.00",
                "purchase_rate": "",
                "distributor": distributor.pk,
            },
        )

        self.assertRedirects(response, "/stock/")
        batch = Batch.objects.get(batch_no="DIST-BATCH")
        self.assertEqual(batch.distributor, distributor)

    def test_distributor_list_shows_batch_usage_and_no_delete_route(self):
        distributor = Distributor.objects.create(name="Linked Supplier")
        add_stock(
            product=self.product,
            batch_no="LINKED-BATCH",
            expiry_date=date(2027, 8, 1),
            qty_pieces=10,
            mrp=Decimal("25.00"),
            distributor=distributor,
        )

        response = self.client.get("/stock/distributors/")

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Linked Supplier")
        self.assertContains(response, ">1</td>")
        self.assertNotContains(response, ">Delete</")

    def test_stock_distributor_name_links_to_distributor_detail(self):
        distributor = Distributor.objects.create(name="Linked Supplier")
        add_stock(
            product=self.product,
            batch_no="LINKED-BATCH",
            expiry_date=date(2027, 8, 1),
            qty_pieces=10,
            mrp=Decimal("25.00"),
            distributor=distributor,
        )

        stock_response = self.client.get("/stock/")
        self.assertContains(
            stock_response,
            f'href="/stock/distributors/{distributor.pk}/">Linked Supplier</a>',
        )

        detail_response = self.client.get(f"/stock/distributors/{distributor.pk}/")
        self.assertEqual(detail_response.status_code, 200)
        self.assertContains(detail_response, "Linked Supplier")
        self.assertContains(detail_response, "LINKED-BATCH")

    def test_purchase_order_lifecycle_records_receipts_without_changing_stock(self):
        distributor = Distributor.objects.create(name="Order Supplier")
        create_response = self.client.post(
            "/stock/orders/new/",
            {
                "distributor": distributor.pk,
                "expected_delivery_date": "2026-11-15",
                "notes": "Deliver next week",
            },
        )

        order = PurchaseOrder.objects.get(distributor=distributor)
        self.assertRedirects(
            create_response,
            f"/stock/orders/{order.pk}/",
        )
        self.assertEqual(order.status, PurchaseOrder.Status.DRAFT)

        add_line_response = self.client.post(
            f"/stock/orders/{order.pk}/",
            {
                "action": "add_line",
                "product": self.product.pk,
                "quantity": "10",
                "unit": "pack",
                "unit_cost": "18.50",
            },
        )
        self.assertRedirects(add_line_response, f"/stock/orders/{order.pk}/")
        line = PurchaseOrderLine.objects.get(order=order)
        self.assertEqual(line.total, Decimal("185.00"))

        self.client.post(
            f"/stock/orders/{order.pk}/", {"action": "place"}
        )
        order.refresh_from_db()
        self.assertEqual(order.status, PurchaseOrder.Status.ORDERED)

        response = self.client.post(
            f"/stock/orders/{order.pk}/",
            {
                "action": "receive",
                "line_id": line.pk,
                "quantity": "4",
            },
        )
        self.assertRedirects(response, f"/stock/orders/{order.pk}/")
        line.refresh_from_db()
        order.refresh_from_db()
        self.assertEqual(line.received_quantity, 4)
        self.assertEqual(order.status, PurchaseOrder.Status.PARTIAL)
        self.assertEqual(Batch.objects.count(), 0)
        self.assertEqual(StockMovement.objects.count(), 0)

        self.client.post(
            f"/stock/orders/{order.pk}/",
            {
                "action": "receive",
                "line_id": line.pk,
                "quantity": "6",
            },
        )
        line.refresh_from_db()
        order.refresh_from_db()
        self.assertEqual(line.received_quantity, 10)
        self.assertEqual(order.status, PurchaseOrder.Status.RECEIVED)
        self.assertEqual(Batch.objects.count(), 0)
        self.assertEqual(StockMovement.objects.count(), 0)

    def test_purchase_order_rejects_receipt_above_remaining_quantity(self):
        distributor = Distributor.objects.create(name="Order Supplier")
        order = PurchaseOrder.objects.create(
            distributor=distributor,
            created_by=get_user_model().objects.get(username="stock-staff"),
        )
        line = PurchaseOrderLine.objects.create(
            order=order,
            product=self.product,
            quantity=2,
            unit="pack",
            unit_cost=Decimal("20.00"),
        )
        order.status = PurchaseOrder.Status.ORDERED
        order.save(update_fields=["status"])

        response = self.client.post(
            f"/stock/orders/{order.pk}/",
            {
                "action": "receive",
                "line_id": line.pk,
                "quantity": "3",
            },
            follow=True,
        )

        line.refresh_from_db()
        order.refresh_from_db()
        self.assertEqual(line.received_quantity, 0)
        self.assertEqual(order.status, PurchaseOrder.Status.ORDERED)
        self.assertContains(response, "Enter a quantity from 1 to 2.")

    def test_purchase_order_line_can_be_removed_while_draft(self):
        order = PurchaseOrder.objects.create(
            distributor=Distributor.objects.create(name="Draft Supplier")
        )
        line = PurchaseOrderLine.objects.create(
            order=order,
            product=self.product,
            quantity=1,
            unit="pack",
            unit_cost=Decimal("10.00"),
        )

        response = self.client.post(
            f"/stock/orders/{order.pk}/",
            {"action": "remove_line", "line_id": line.pk},
        )

        self.assertRedirects(response, f"/stock/orders/{order.pk}/")
        self.assertFalse(PurchaseOrderLine.objects.filter(pk=line.pk).exists())
        self.assertEqual(order.status, PurchaseOrder.Status.DRAFT)

    def test_purchase_order_list_filters_by_status(self):
        distributor = Distributor.objects.create(name="Status Supplier")
        draft = PurchaseOrder.objects.create(distributor=distributor)
        PurchaseOrder.objects.create(
            distributor=distributor,
            status=PurchaseOrder.Status.ORDERED,
        )

        response = self.client.get("/stock/orders/", {"status": "draft"})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(list(response.context["orders"]), [draft])
        self.assertContains(response, draft.order_number)
        self.assertNotContains(response, "PO-000002")

    def test_bill_pdf_stays_draft_until_checked_and_confirmed(self):
        distributor = Distributor.objects.create(name="Bill Supplier")
        order = PurchaseOrder.objects.create(distributor=distributor)
        response = self.client.post(
            "/stock/bills/new/",
            {
                "distributor": distributor.pk,
                "order": order.pk,
                "invoice_number": " inv-2026-01 ",
                "invoice_date": "2026-10-29",
                "pdf": self.purchase_pdf(),
                "notes": "Check the MRP",
            },
        )

        bill = PurchaseBill.objects.get(distributor=distributor)
        self.assertRedirects(response, f"/stock/bills/{bill.pk}/")
        self.assertEqual(bill.invoice_number, "INV-2026-01")
        self.assertEqual(bill.order, order)
        self.assertEqual(bill.status, PurchaseBill.Status.DRAFT)
        self.assertIn("TEST-2026", bill.extracted_text)
        self.assertTrue(bill.pdf.storage.exists(bill.pdf.name))
        self.assertNotEqual(
            Path(bill.pdf.path).parent,
            Path(__file__).resolve().parent.parent / "media",
        )
        self.assertEqual(Batch.objects.count(), 0)
        self.assertEqual(StockMovement.objects.count(), 0)

        pdf_response = self.client.get(f"/stock/bills/{bill.pk}/pdf/")
        self.assertEqual(pdf_response.status_code, 200)
        self.assertEqual(pdf_response["Content-Type"], "application/pdf")
        pdf_response.close()
        self.client.logout()
        self.assertEqual(self.client.get(f"/stock/bills/{bill.pk}/pdf/").status_code, 302)
        self.client.force_login(get_user_model().objects.get(username="stock-staff"))

        line_response = self.client.post(
            f"/stock/bills/{bill.pk}/",
            {
                "action": "add_line",
                "product": self.product.pk,
                "batch_no": "CHECKED-1",
                "expiry": "08/2027",
                "quantity": "12",
                "unit": "pack",
                "purchase_rate": "18.50",
                "mrp": "25.00",
                "notes": "One pack held for distributor clarification",
            },
        )
        self.assertRedirects(line_response, f"/stock/bills/{bill.pk}/")
        line = PurchaseBillLine.objects.get(bill=bill)
        self.assertEqual(line.total, Decimal("222.00"))
        self.assertEqual(Batch.objects.count(), 0)

        unconfirmed = self.client.post(
            f"/stock/bills/{bill.pk}/",
            {"action": "post"},
            follow=True,
        )
        bill.refresh_from_db()
        self.assertEqual(bill.status, PurchaseBill.Status.DRAFT)
        self.assertEqual(StockMovement.objects.count(), 0)
        self.assertContains(unconfirmed, "Confirm the bill checks")

        posted = self.client.post(
            f"/stock/bills/{bill.pk}/",
            {"action": "post", "confirmed": "yes"},
        )
        self.assertRedirects(posted, f"/stock/bills/{bill.pk}/")
        bill.refresh_from_db()
        line.refresh_from_db()
        self.assertEqual(bill.status, PurchaseBill.Status.POSTED)
        self.assertIsNotNone(bill.posted_at)
        self.assertEqual(line.batch.on_hand, 12)
        self.assertEqual(line.batch.purchase_rate, Decimal("18.50"))
        movement = StockMovement.objects.get(batch=line.batch)
        self.assertEqual(movement.reference, bill.bill_number)
        self.assertEqual(movement.created_by.username, "stock-staff")

        labels_page = self.client.get(f"/stock/bills/{bill.pk}/labels/")
        self.assertEqual(labels_page.status_code, 200)
        labels_page = self.client.post(
            f"/stock/bills/{bill.pk}/labels/",
            {f"copies_{line.pk}": "2"},
        )
        self.assertEqual(labels_page.status_code, 200)
        self.assertEqual(labels_page.content.count(b'class="barcode-label"'), 2)
        self.assertContains(labels_page, line.batch.internal_code)

        order_detail = self.client.get(f"/stock/orders/{order.pk}/")
        self.assertContains(order_detail, "Receive bill and add stock")
        self.assertContains(order_detail, "INV-2026-01")
        orders = self.client.get("/stock/orders/").context["orders"]
        self.assertEqual(orders.get(pk=order.pk).purchase_bill_count, 1)

    def test_bill_invoice_number_is_unique_per_distributor(self):
        distributor = Distributor.objects.create(name="Unique Invoice Supplier")
        first = PurchaseBill.objects.create(
            distributor=distributor,
            invoice_number="INV-88",
            pdf=self.purchase_pdf(),
        )
        duplicate_response = self.client.post(
            "/stock/bills/new/",
            {
                "distributor": distributor.pk,
                "invoice_number": "inv-88",
                "pdf": self.purchase_pdf(),
            },
        )

        self.assertEqual(duplicate_response.status_code, 200)
        self.assertContains(
            duplicate_response,
            "This distributor&#x27;s invoice number has already been recorded.",
        )
        self.assertEqual(PurchaseBill.objects.count(), 1)
        self.assertEqual(first.status, PurchaseBill.Status.DRAFT)

    def test_invalid_purchase_bill_pdf_is_not_saved(self):
        response = self.client.post(
            "/stock/bills/new/",
            {
                "distributor": Distributor.objects.create(name="Bad PDF Supplier").pk,
                "invoice_number": "BAD-PDF",
                "pdf": SimpleUploadedFile(
                    "not-a-pdf.pdf",
                    b"not a PDF",
                    content_type="application/pdf",
                ),
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(
            response,
            "The file does not look like a PDF, photo (JPG/PNG), CSV or Excel file.",
        )
        self.assertEqual(PurchaseBill.objects.count(), 0)

    def test_purchase_bill_photo_is_accepted_without_extracted_text(self):
        response = self.client.post(
            "/stock/bills/new/",
            {
                "distributor": Distributor.objects.create(
                    name="Photo Bill Supplier"
                ).pk,
                "invoice_number": "PHOTO-1",
                "pdf": SimpleUploadedFile(
                    "bill-photo.jpg",
                    b"\xff\xd8\xff\xe0" + b"\x00" * 40,
                    content_type="image/jpeg",
                ),
            },
        )

        bill = PurchaseBill.objects.get(invoice_number="PHOTO-1")
        self.assertRedirects(response, f"/stock/bills/{bill.pk}/")
        self.assertEqual(bill.extracted_text, "")
        self.assertTrue(bill.pdf.storage.exists(bill.pdf.name))
        self.assertEqual(Path(bill.pdf.name).suffix, ".jpg")
        file_response = self.client.get(f"/stock/bills/{bill.pk}/pdf/")
        self.assertEqual(file_response["Content-Type"], "image/jpeg")
        file_response.close()

    def test_purchase_bill_csv_rows_are_extracted_for_review(self):
        csv_bytes = (
            "Item,Batch,Expiry,Qty,Free,Rate,MRP\r\n"
            "Amoxyclav 625,AB-12,05/2027,10,2,132.50,189.00\r\n"
        ).encode("cp1252")
        response = self.client.post(
            "/stock/bills/new/",
            {
                "distributor": Distributor.objects.create(name="CSV Supplier").pk,
                "invoice_number": "CSV-1",
                "pdf": SimpleUploadedFile(
                    "bill.csv", csv_bytes, content_type="text/csv"
                ),
            },
        )

        bill = PurchaseBill.objects.get(invoice_number="CSV-1")
        self.assertRedirects(response, f"/stock/bills/{bill.pk}/")
        self.assertIn("Item | Batch | Expiry | Qty | Free | Rate | MRP", bill.extracted_text)
        self.assertIn("Amoxyclav 625 | AB-12 | 05/2027 | 10 | 2 | 132.50 | 189.00", bill.extracted_text)
        self.assertEqual(Path(bill.pdf.name).suffix, ".csv")
        file_response = self.client.get(f"/stock/bills/{bill.pk}/pdf/")
        self.assertEqual(file_response["Content-Type"], "text/csv")
        file_response.close()

    def test_purchase_bill_xlsx_rows_are_extracted_for_review(self):
        buffer = io.BytesIO()
        workbook = openpyxl.Workbook()
        sheet = workbook.active
        sheet.append(["Item", "Batch", "Qty", "MRP"])
        sheet.append(["Cetzine 10 mg", "ZN-07", 50, "45.50"])
        workbook.save(buffer)
        response = self.client.post(
            "/stock/bills/new/",
            {
                "distributor": Distributor.objects.create(name="XLSX Supplier").pk,
                "invoice_number": "XLSX-1",
                "pdf": SimpleUploadedFile(
                    "bill.xlsx",
                    buffer.getvalue(),
                    content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                ),
            },
        )

        bill = PurchaseBill.objects.get(invoice_number="XLSX-1")
        self.assertRedirects(response, f"/stock/bills/{bill.pk}/")
        self.assertIn("Item | Batch | Qty | MRP", bill.extracted_text)
        self.assertIn("Cetzine 10 mg | ZN-07 | 50 | 45.50", bill.extracted_text)
        self.assertEqual(Path(bill.pdf.name).suffix, ".xlsx")

    def test_purchase_bill_can_be_saved_without_a_file(self):
        response = self.client.post(
            "/stock/bills/new/",
            {
                "distributor": Distributor.objects.create(name="No File Supplier").pk,
                "invoice_number": "NOFILE-1",
            },
        )

        bill = PurchaseBill.objects.get(invoice_number="NOFILE-1")
        self.assertRedirects(response, f"/stock/bills/{bill.pk}/")
        self.assertFalse(bill.pdf)

    def test_draft_bill_accepts_a_later_file_and_posted_bill_does_not(self):
        distributor = Distributor.objects.create(name="Late File Supplier")
        bill = PurchaseBill.objects.create(
            distributor=distributor, invoice_number="LATE-1"
        )
        photo = SimpleUploadedFile(
            "bill-photo.png",
            b"\x89PNG\r\n\x1a\n" + b"\x00" * 40,
            content_type="image/png",
        )

        attached = self.client.post(
            f"/stock/bills/{bill.pk}/",
            {"action": "attach_file", "pdf": photo},
        )
        self.assertRedirects(attached, f"/stock/bills/{bill.pk}/")
        bill.refresh_from_db()
        self.assertTrue(bill.pdf.storage.exists(bill.pdf.name))
        self.assertEqual(bill.extracted_text, "")
        self.assertContains(self.client.get(f"/stock/bills/{bill.pk}/"), "View bill file")

        bill.status = PurchaseBill.Status.POSTED
        bill.save(update_fields=["status"])
        rejected = self.client.post(
            f"/stock/bills/{bill.pk}/",
            {
                "action": "attach_file",
                "pdf": SimpleUploadedFile(
                    "second.jpg", b"\xff\xd8\xff" + b"\x00" * 10
                ),
            },
        )
        self.assertRedirects(rejected, f"/stock/bills/{bill.pk}/")
        bill.refresh_from_db()
        self.assertNotEqual(Path(bill.pdf.name).suffix, ".jpg")

    def test_purchase_bill_can_add_a_new_item_inline(self):
        distributor = Distributor.objects.create(name="New Item Supplier")
        bill = PurchaseBill.objects.create(
            distributor=distributor, invoice_number="NEWITEM-1"
        )

        added = self.client.post(
            f"/stock/bills/{bill.pk}/",
            {
                "action": "add_item",
                "item-name": "Cetzine 10 mg",
                "item-company": "Dr Reddy's",
                "item-form": Product.Form.TABLET,
                "item-strength": "10 mg",
                "item-pieces_per_strip": "10",
                "item-strips_per_pack": "1",
                "item-mrp": "22.40",
                "item-reorder_level": "10",
                "item-schedule": "",
                "item-is_active": "on",
            },
        )

        product = Product.objects.get(name="Cetzine 10 mg")
        self.assertEqual(product.manufacturer.name, "Dr Reddy's")
        self.assertEqual(product.mrp, Decimal("22.40"))
        self.assertTrue(product.is_active)
        self.assertRedirects(
            added, f"/stock/bills/{bill.pk}/?product={product.pk}", fetch_redirect_response=False
        )

        page = self.client.get(
            f"/stock/bills/{bill.pk}/", {"product": product.pk}
        )
        self.assertContains(page, f'<option value="{product.pk}" selected')
        self.assertContains(page, "22.40")

        line = self.client.post(
            f"/stock/bills/{bill.pk}/",
            {
                "action": "add_line",
                "product": product.pk,
                "batch_no": "B1",
                "expiry": "08/2027",
                "quantity": "1",
                "unit": "strip",
                "purchase_rate": "12.00",
                "mrp": "22.40",
            },
            follow=True,
        )
        self.assertRedirects(line, f"/stock/bills/{bill.pk}/")
        line_row = PurchaseBillLine.objects.get(bill=bill)
        self.assertEqual(line_row.product, product)

        bill.status = PurchaseBill.Status.POSTED
        bill.save(update_fields=["status"])
        blocked = self.client.post(
            f"/stock/bills/{bill.pk}/",
            {
                "action": "add_item",
                "item-name": "Blocked Item",
                "item-company": "X",
                "item-form": Product.Form.TABLET,
                "item-strength": "1 mg",
                "item-pieces_per_strip": "10",
                "item-strips_per_pack": "1",
                "item-mrp": "5.00",
                "item-reorder_level": "0",
                "item-schedule": "",
                "item-is_active": "on",
            },
        )
        self.assertRedirects(blocked, f"/stock/bills/{bill.pk}/")
        self.assertFalse(Product.objects.filter(name="Blocked Item").exists())
