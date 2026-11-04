
import csv
import io
from datetime import date
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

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
from inventory.ocr import OcrNotAvailable, tesseract_available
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
                "unit": "unit",
                "mrp": "25.00",
                "purchase_rate": "",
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
                "unit": "unit",
                "mrp": "25.00",
                "purchase_rate": "",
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
            follow=True,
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
            follow=True,
        )

        self.assertRedirects(response, "/stock/distributors/")
        distributor.refresh_from_db()
        self.assertEqual(distributor.name, "North Supply Ltd")
        self.assertEqual(distributor.phone, "555-0102")
        self.assertEqual(distributor.address, "14 Market Road")

    def test_distributor_list_page_without_batch_column(self):
        Distributor.objects.create(name="Linked Supplier")

        response = self.client.get("/stock/distributors/")

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Linked Supplier")
        self.assertContains(response, "/stock/distributors/")
        self.assertNotContains(response, "<th>Batches</th>")
        self.assertNotContains(response, "batch_count")

    def test_add_distributor_opens_modal_on_list_page(self):
        response = self.client.get("/stock/distributors/", {"modal": "add"})

        self.assertTemplateUsed(response, "inventory/distributors.html")
        self.assertEqual(response.context["active_modal"], "add")
        self.assertContains(response, 'id="distributor-add-title">Add distributor</h2>')
        self.assertContains(response, 'name="name"')

    def test_invalid_add_distributor_submission_keeps_modal_open(self):
        response = self.client.post(
            "/stock/distributors/new/",
            {"modal": "add", "name": "", "phone": "", "address": ""},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["active_modal"], "add")
        self.assertIn("name", response.context["modal_form"].errors)

    def test_edit_distributor_opens_modal_on_list_page(self):
        distributor = Distributor.objects.create(name="Modal Supplier")

        response = self.client.get(
            f"/stock/distributors/{distributor.pk}/edit/", {"modal": "1"}
        )

        self.assertTemplateUsed(response, "inventory/distributors.html")
        self.assertEqual(response.context["active_modal"], "edit")
        self.assertEqual(response.context["modal_distributor"], distributor)
        self.assertContains(
            response, 'id="distributor-edit-title">Edit distributor</h2>'
        )

    def test_invalid_edit_distributor_submission_keeps_modal_open(self):
        distributor = Distributor.objects.create(name="Modal Supplier")

        response = self.client.post(
            f"/stock/distributors/{distributor.pk}/edit/",
            {"modal": "1", "name": "", "phone": "", "address": ""},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["active_modal"], "edit")
        self.assertIn("name", response.context["modal_form"].errors)

    def test_bill_pdf_rows_are_extracted_and_mapped(self):
        """A software-printed PDF bill is read into the column-match screen."""
        import pymupdf

        document = pymupdf.open()
        page = document.new_page(width=842, height=400)
        page.insert_text((13, 40), "HSN/SAC", fontsize=7)
        page.insert_text((52, 40), "PRODUCT", fontsize=7)
        page.insert_text((93, 40), "DESCRIPTION", fontsize=7)
        page.insert_text((185, 40), "PACK", fontsize=7)
        page.insert_text((217, 40), "MFG", fontsize=7)
        page.insert_text((244, 40), "EXP", fontsize=7)
        page.insert_text((272, 40), "BATCH NO.", fontsize=7)
        page.insert_text((345, 40), "QTY", fontsize=7)
        page.insert_text((375, 40), "DISC", fontsize=7)
        page.insert_text((412, 40), "LOC", fontsize=7)
        page.insert_text((458, 40), "MRP", fontsize=7)
        page.insert_text((503, 40), "RATE", fontsize=7)
        page.insert_text((545, 40), "AMOUNT", fontsize=7)
        for offset, cells in (
            (0.0, (["ONDEM 4 TABLET", 52], ["10S", 185], ["210", 217], ["06/28", 244], ["26442904", 272], ["4", 345], ["C505", 412], ["55.20", 458], ["42.06", 503], ["168.24", 545])),
            (12.0, (["LIV 52 SYRUP", 52], ["100ML", 185], ["001", 217], ["07/29", 244], ["111261019", 272], ["3", 345], ["106.66", 503], ["140.00", 458], ["319.98", 545])),
        ):
            for text_, x in cells:
                page.insert_text((x, 52 + offset), str(text_), fontsize=7)
        file_name = "SI_DPL_test.pdf"

        distributor = Distributor.objects.create(name="PDF Bill Supplier")
        bill = PurchaseBill.objects.create(
            distributor=distributor, invoice_number="PDFBILL-1"
        )
        bill.pdf.save(
            file_name,
            io.BytesIO(document.tobytes()),
            save=False,
        )
        bill.extracted_text = "TAX INVOICE"
        bill.save()

        matched = self.client.get(f"/stock/bills/{bill.pk}/", {"paste_file": "1"})
        self.assertEqual(matched.status_code, 200)
        state = matched.context["paste_state"]
        self.assertIsNotNone(state)
        self.assertEqual(state["mapping"]["product"], 0)
        self.assertEqual(state["mapping"]["pack"], 1)
        self.assertTrue(state["has_header"])
        self.assertEqual(state["mapping"]["batch"], 2)
        self.assertEqual(state["mapping"]["expiry"], 3)
        self.assertEqual(state["mapping"]["qty"], 4)
        self.assertEqual(state["mapping"]["rate"], 5)
        self.assertEqual(state["mapping"]["mrp"], 6)

        created = self.client.post(
            f"/stock/bills/{bill.pk}/",
            {
                "action": "paste_import",
                "paste": state["paste"],
                "col_product": "0",
                "col_pack": "1",
                "col_batch": "2",
                "col_expiry": "3",
                "col_qty": "4",
                "col_rate": "5",
                "col_mrp": "6",
            },
            follow=True,
        )
        self.assertRedirects(created, f"/stock/bills/{bill.pk}/")
        self.assertContains(created, "2 bill line(s) created from the pasted rows")

        Tablet = Product.objects.get(name="ONDEM 4 TABLET")
        self.assertEqual(Tablet.pieces_per_strip, 10)
        ondem_line = Tablet.purchase_bill_lines.get(bill=bill)
        self.assertEqual(ondem_line.unit, "strip")
        self.assertEqual(ondem_line.quantity, 4)
        self.assertEqual(ondem_line.expiry_date, date(2028, 6, 1))
        syrup = Product.objects.get(name="LIV 52 SYRUP")
        self.assertEqual(syrup.size, "100Ml")
        self.assertIn(
            "Pasted from the distributor bill",
            syrup.purchase_bill_lines.get(bill=bill).notes,
        )

    def test_uploading_software_pdf_adds_bill_lines_automatically(self):
        """A readable PDF should land on the bill with rows already added."""
        document = pymupdf.open()
        page = document.new_page(width=842, height=400)
        page.insert_text((40, 25), "Invoice No : DPL/900123", fontsize=8)
        page.insert_text((520, 25), "Inv Date : 31/10/2026", fontsize=8)
        for x, header in (
            (13, "HSN/SAC"), (52, "PRODUCT"), (93, "DESCRIPTION"),
            (185, "PACK"), (217, "MFG"), (244, "EXP"),
            (272, "BATCH NO."), (345, "QTY"), (375, "DISC"),
            (412, "LOC"), (458, "MRP"), (503, "RATE"), (545, "AMOUNT"),
        ):
            page.insert_text((x, 100), header, fontsize=7)
        for offset, cells in (
            (0, ((13, "30049035"), (52, "ONDEM 4"), (93, "TABLET##"),
                 (185, "10S"), (217, "210"), (244, "06/28"),
                 (272, "26442904"), (345, "4"), (412, "C505"),
                 (458, "55.20"), (503, "42.06"), (545, "168.24"))),
            (12, ((13, "30049011"), (52, "LIV 52"), (93, "SYP (SML)"),
                  (185, "100ML"), (217, "HW"), (244, "07/29"),
                  (272, "111261019"), (345, "3"), (412, "J502"),
                  (458, "140.00"), (503, "106.66"), (545, "319.98"))),
        ):
            for x, value in cells:
                page.insert_text((x, 112 + offset), value, fontsize=7)
        uploaded = SimpleUploadedFile(
            "DPL-900123.pdf",
            document.tobytes(),
            content_type="application/pdf",
        )
        distributor = Distributor.objects.create(name="D Plus Life Llp")

        response = self.client.post(
            "/stock/bills/new/",
            {
                "distributor": distributor.pk,
                "invoice_number": "",
                "invoice_date": "",
                "pdf": uploaded,
            },
        )

        bill = PurchaseBill.objects.get(distributor=distributor)
        self.assertEqual(bill.invoice_number, "DPL/900123")
        self.assertEqual(bill.invoice_date, date(2026, 10, 31))
        self.assertRedirects(response, f"/stock/bills/{bill.pk}/")
        self.assertEqual(bill.status, PurchaseBill.Status.DRAFT)
        self.assertEqual(bill.lines.count(), 2)
        ondem = bill.lines.get(product__name="ONDEM 4 TABLET")
        self.assertEqual(ondem.unit, "strip")
        self.assertEqual(ondem.quantity, 4)
        self.assertEqual(ondem.batch_no, "26442904")
        self.assertEqual(ondem.mrp, Decimal("55.20"))
        syrup = bill.lines.get(product__name="LIV 52 SYP (SML)")
        self.assertEqual(syrup.unit, "unit")
        self.assertEqual(syrup.quantity, 3)
        self.assertEqual(syrup.product.size, "100Ml")

    def test_photo_bill_gets_the_manual_hint(self):
        distributor = Distributor.objects.create(name="Photo Bill Supplier")
        bill = PurchaseBill.objects.create(distributor=distributor, invoice_number="PHOTO-X")
        bill.pdf.save(
            "photo.jpg", io.BytesIO(b"\xff\xd8\xff\xe0" + b"\x00" * 40), save=False
        )
        bill.extracted_text = ""
        bill.save()

        response = self.client.get(f"/stock/bills/{bill.pk}/", {"paste_file": "1"})
        self.assertEqual(response.status_code, 200)
        self.assertIsNone(response.context["paste_state"])

    def test_photo_bill_ocr_finds_the_item_table(self):
        """Real OCR: a photographed bill's rows land on the match-columns screen."""
        if not tesseract_available():
            self.skipTest("Tesseract OCR is not installed on this computer.")

        document = pymupdf.open()
        page = document.new_page(width=842, height=300)
        page.insert_text((13, 40), "HSN/SAC", fontsize=7)
        page.insert_text((52, 40), "PRODUCT", fontsize=7)
        page.insert_text((185, 40), "PACK", fontsize=7)
        page.insert_text((217, 40), "MFG", fontsize=7)
        page.insert_text((244, 40), "EXP", fontsize=7)
        page.insert_text((272, 40), "BATCH NO.", fontsize=7)
        page.insert_text((345, 40), "QTY", fontsize=7)
        page.insert_text((458, 40), "MRP", fontsize=7)
        page.insert_text((503, 40), "RATE", fontsize=7)
        for offset, y_cells in (
            (0.0, (["ONDEM 4 TABLET", 52], ["10S", 185], ["210", 217], ["06/28", 244], ["26442904", 272], ["4", 345], ["55.20", 458], ["42.06", 503], ["168.24", 545])),
            (12.0, (["CETZINE SYRUP", 52], ["100ML", 185], ["HW", 217], ["07/29", 244], ["111261019", 272], ["3", 345], ["140.00", 458], ["106.66", 503], ["319.98", 545])),
        ):
            for text_, x in y_cells:
                page.insert_text((x, 52 + offset), str(text_), fontsize=7)
        photo_bytes = pymupdf.open(stream=document.tobytes(), filetype="pdf")[0]
        pixmap = photo_bytes.get_pixmap(dpi=200)
        photo_png = pixmap.tobytes("png")
        uploaded = SimpleUploadedFile(
            "bill-photo.png", photo_png, content_type="image/png"
        )
        distributor = Distributor.objects.create(name="OCR Photo Supplier")

        created = self.client.post(
            "/stock/bills/new/",
            {
                "distributor": distributor.pk,
                "invoice_number": "OCRPIC-1",
                "pdf": uploaded,
            },
            follow=True,
        )

        bill = PurchaseBill.objects.get(invoice_number="OCRPIC-1")
        # Photos do not auto-create blind; the OCR columns await confirmation.
        self.assertRedirects(
            created, f"/stock/bills/{bill.pk}/?paste_file=1",
            fetch_redirect_response=False,
        )
        self.assertEqual(bill.lines.count(), 0)
        self.assertGreater(len(bill.extracted_text), 40)

        mapped = self.client.get(f"/stock/bills/{bill.pk}/", {"paste_file": "1"})
        state = mapped.context["paste_state"]
        self.assertIsNotNone(state)

        imported = self.client.post(
            f"/stock/bills/{bill.pk}/",
            {
                "action": "paste_import",
                "paste": state["paste"],
                "has_header": "on",
                "col_product": "0",
                "col_pack": "1",
                "col_batch": "3",
                "col_expiry": "4",
                "col_qty": "5",
                "col_rate": "6",
                "col_mrp": "7",
            },
            follow=True,
        )
        self.assertContains(imported, "bill line(s) created from the pasted rows")
        ondem = Product.objects.filter(name__startswith="ONDEM").first()
        self.assertIsNotNone(ondem)
        ondem_line = ondem.purchase_bill_lines.get(bill=bill)
        self.assertEqual(ondem_line.unit, "strip")
        self.assertEqual(ondem_line.batch_no, "26442904")

    def test_photo_bill_without_typed_invoice_number_is_created(self):
        """Real OCR: a photo's invoice number/date fill themselves on save.

        Photographs carry no text layer, so the form falls back to reading
        the bill header through OCR.
        """
        if not tesseract_available():
            self.skipTest("Tesseract OCR is not installed on this computer.")

        document = pymupdf.open()
        page = document.new_page(width=842, height=260)
        page.insert_text((13, 24), "Invoice No AQ/10897", fontsize=10)
        page.insert_text((300, 24), "Inv Date 03/11/2026", fontsize=10)
        page.insert_text((52, 60), "PRODUCT OUTPUTS ONLY AS HEADER NOISE", fontsize=7)
        photo_bytes = pymupdf.open(stream=document.tobytes(), filetype="pdf")[0]
        pixmap = photo_bytes.get_pixmap(dpi=200)
        uploaded = SimpleUploadedFile(
            "bill-photo.png", pixmap.tobytes("png"), content_type="image/png"
        )
        distributor = Distributor.objects.create(name="OCR Header Supplier")

        created = self.client.post(
            "/stock/bills/new/",
            {
                "distributor": distributor.pk,
                "invoice_number": "",
                "invoice_date": "",
                "pdf": uploaded,
            },
            follow=True,
        )

        bill = PurchaseBill.objects.get(
            distributor=distributor,
            invoice_number__iexact="AQ/10897",
        )
        self.assertEqual(bill.invoice_date, date(2026, 11, 3))
        self.assertRedirects(
            created, f"/stock/bills/{bill.pk}/?paste_file=1",
            fetch_redirect_response=False,
        )

    def test_ocr_bill_meta_reads_invoice_number_and_date(self):
        """The OCR meta parser pulls "Invoice No X" / "Inv Date …" lines."""
        from inventory import ocr
        from inventory.ocr import ocr_bill_meta

        class FakeUpload:
            pass

        with patch.object(
            ocr,
            "_run_ocr",
            return_value=(
                "TAX INVOICE 534 NAI ROAD Invoice No AQ/10897 "
                "Inv Date 03/11/2026 Due Date 10/11/2026",
                [],
            ),
        ):
            meta = ocr_bill_meta(FakeUpload())
        self.assertEqual(meta["invoice_number"], "AQ/10897")
        self.assertEqual(meta["invoice_date"], date(2026, 11, 3))

        with patch.object(ocr, "_run_ocr", return_value=("garbage page", [])):
            self.assertEqual(ocr_bill_meta(FakeUpload()), {})

    def test_stock_entry_names_the_bill_invoice_field(self):
        response = self.client.get("/stock/entry/")
        self.assertContains(response, 'name="bill_invoice"')
        self.assertContains(response, "Bill invoice")
    def test_paste_import_matches_pasted_columns_to_human_fields(self):
        distributor = Distributor.objects.create(name="Irregular Supplier")
        bill = PurchaseBill.objects.create(
            distributor=distributor, invoice_number="IRREG-1"
        )
        pasted = (
            "Company;Medicine name;Lot;Use before;Pcs;Rate;MRP;Size;Remark\n"
            "Sun Pharma;Pantocid 40;PC4455;31/12/2028;5;88.40;142.00;;\n"
            "Cipla;Cetzine Syrup;CS9921;30/06/2029;2;46.50;105.00;60 ml;1 free lot\n"
            "Cipla;Cetzine Syrup;CS9921;30/06/2029;2;46.50;105.00;60 ml;repeat\n"
        )
        preview = self.client.post(
            f"/stock/bills/{bill.pk}/",
            {"action": "paste_rows", "paste": pasted},
        )
        self.assertEqual(preview.status_code, 200)
        self.assertContains(preview, "Tell the app what each column means")
        state = preview.context["paste_state"]
        self.assertTrue(state["has_header"])
        self.assertEqual(state["data_rows"], 3)
        self.assertEqual(state["mapping"]["product"], 1)
        self.assertEqual(state["mapping"]["batch"], 2)
        self.assertEqual(state["mapping"]["expiry"], 3)
        self.assertEqual(state["mapping"]["qty"], 4)
        self.assertEqual(state["mapping"]["rate"], 5)
        self.assertEqual(state["mapping"]["mrp"], 6)
        self.assertEqual(state["mapping"]["pack"], 7)

        imported = self.client.post(
            f"/stock/bills/{bill.pk}/",
            {
                "action": "paste_import",
                "paste": pasted,
                "has_header": "on",
                "col_product": "1",
                "col_manufacturer": "0",
                "col_batch": "2",
                "col_expiry": "3",
                "col_qty": "4",
                "col_rate": "5",
                "col_mrp": "6",
                "col_pack": "7",
                "col_notes": "8",
            },
            follow=True,
        )

        self.assertRedirects(imported, f"/stock/bills/{bill.pk}/")
        self.assertContains(imported, "2 bill line(s) created from the pasted rows")
        self.assertContains(imported, "1 duplicate row(s) skipped")
        self.assertContains(imported, "2 new item(s) added to Items")

        tablet = Product.objects.get(name="Pantocid 40")
        self.assertEqual(tablet.form, Product.Form.TABLET)
        tablet_line = tablet.purchase_bill_lines.get(bill=bill)
        self.assertEqual(tablet_line.unit, "strip")
        self.assertEqual(tablet_line.purchase_rate, Decimal("88.40"))
        self.assertEqual(tablet_line.expiry_date, date(2028, 12, 1))

        syrup = Product.objects.get(name="Cetzine Syrup")
        syrup_line = syrup.purchase_bill_lines.get(bill=bill)
        self.assertEqual(syrup_line.unit, "unit")
        self.assertEqual(syrup_line.quantity, 2)
        self.assertEqual(syrup.size, "60Ml")
        self.assertIn("Pasted from the distributor bill", syrup_line.notes)

    def test_paste_import_asks_for_the_missing_columns(self):
        distributor = Distributor.objects.create(name="Sparse Supplier")
        bill = PurchaseBill.objects.create(
            distributor=distributor, invoice_number="SPARSE-1"
        )
        pasted = "a\tb\tc\nd\te\tf\n"

        response = self.client.post(
            f"/stock/bills/{bill.pk}/",
            {
                "action": "paste_import",
                "paste": pasted,
                "col_product": "0",
            },
        )
        self.assertContains(
            response,
            "Tell the app which column holds: Batch no., Expiry, Quantity, "
            "Purchase rate, MRP.",
        )

    def test_paste_card_is_hidden_for_posted_bills(self):
        distributor = Distributor.objects.create(name="Posted Supplier")
        bill = PurchaseBill.objects.create(
            distributor=distributor,
            invoice_number="POSTED-X",
            status=PurchaseBill.Status.POSTED,
        )

        response = self.client.get(f"/stock/bills/{bill.pk}/")
        self.assertNotContains(response, "Paste rows from any distributor file")

    def test_stock_entry_attaches_the_line_to_the_bill_invoice(self):
        distributor = Distributor.objects.create(name="Central Supply")
        bill = PurchaseBill.objects.create(
            distributor=distributor, invoice_number="INV-DPL-1"
        )

        response = self.client.post(
            "/stock/entry/",
            {
                "product": self.product.pk,
                "bill_invoice": "  inv-dpl-1  ",
                "batch_no": "DIST-BATCH",
                "expiry": "08/2027",
                "quantity": "10",
                "unit": "unit",
                "mrp": "25.00",
                "purchase_rate": "12.50",
            },
            follow=True,
        )

        self.assertRedirects(response, "/stock/")
        self.assertContains(
            response,
            "Line added to bill INV-DPL-1 (PB-",
        )
        line = bill.lines.get()
        self.assertEqual(line.product, self.product)
        self.assertEqual(line.quantity, 10)
        self.assertEqual(line.unit, "unit")
        self.assertEqual(line.batch_no, "DIST-BATCH")
        self.assertEqual(line.purchase_rate, Decimal("12.50"))
        self.assertEqual(line.expiry_date, date(2027, 8, 1))
        self.assertEqual(Batch.objects.count(), 0)  # stock waits for the bill post

    def test_stock_entry_requires_a_recorded_invoice(self):
        response = self.client.post(
            "/stock/entry/?modal=1&source=stock",
            {
                "product": self.product.pk,
                "bill_invoice": "UNKNOWN-1",
                "batch_no": "B1",
                "expiry": "08/2027",
                "quantity": "10",
                "unit": "unit",
                "mrp": "25.00",
                "purchase_rate": "",
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["active_modal"], "stock")
        self.assertIn(
            "bill_invoice",
            response.context["stock_form"].errors,
        )
        self.assertIn(
            "No bill with this invoice number is recorded yet",
            response.context["stock_form"].errors["bill_invoice"][0],
        )
        self.assertEqual(PurchaseBill.objects.count(), 0)
        self.assertEqual(Batch.objects.count(), 0)
        self.assertEqual(PurchaseBillLine.objects.count(), 0)

    def test_stock_entry_appends_to_a_posted_bill_and_adds_stock(self):
        distributor = Distributor.objects.create(name="Old Supply")
        posted = PurchaseBill.objects.create(
            distributor=distributor,
            invoice_number="POSTED-1",
            status=PurchaseBill.Status.POSTED,
        )

        response = self.client.post(
            "/stock/entry/?modal=1&source=stock",
            {
                "product": self.product.pk,
                "bill_invoice": "posted-1",
                "batch_no": "B1",
                "expiry": "08/2027",
                "quantity": "10",
                "unit": "unit",
                "mrp": "25.00",
                "purchase_rate": "10",
            },
            follow=True,
        )

        self.assertRedirects(response, "/stock/")
        self.assertContains(
            response,
            "Late delivery on bill POSTED-1 (PB-",
        )

        line = posted.lines.get()
        self.assertEqual(line.product, self.product)
        batch = line.batch
        self.assertIsNotNone(batch)
        self.assertEqual(batch.on_hand, 10)
        self.assertEqual(batch.distributor, distributor)
        self.assertEqual(batch.distributor_invoice, "POSTED-1")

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

    def test_distributor_detail_hides_batch_financial_columns_and_lists_invoices(self):
        distributor = Distributor.objects.create(name="Invoice Supplier")
        PurchaseBill.objects.create(
            distributor=distributor,
            invoice_number="INV-DIST-1",
            status=PurchaseBill.Status.POSTED,
        )
        add_stock(
            product=self.product,
            batch_no="BATCH-DETAIL",
            expiry_date=date(2027, 8, 1),
            qty_pieces=10,
            mrp=Decimal("25.00"),
            distributor=distributor,
        )

        detail_response = self.client.get(f"/stock/distributors/{distributor.pk}/")

        self.assertContains(detail_response, "BATCH-DETAIL")
        self.assertNotContains(detail_response, "MRP / strip")
        self.assertNotContains(detail_response, "Received</th>")
        self.assertNotContains(detail_response, "Expiry</th>")
        self.assertContains(detail_response, "Invoice</th>")
        self.assertContains(detail_response, "INV-DIST-1")
        self.assertContains(detail_response, "Added to stock")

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
                "unit": "unit",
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
            unit="unit",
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
            unit="unit",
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
        self.assertRedirects(
            response,
            f"/stock/bills/{bill.pk}/?paste_file=1",
            fetch_redirect_response=False,
        )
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
                "unit": "unit",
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
        self.assertEqual(line.batch.distributor_invoice, "INV-2026-01")
        self.assertEqual(
            PurchaseBill.objects.get(pk=bill.pk).invoice_number,
            line.batch.distributor_invoice,
        )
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

    def test_purchase_bill_photo_is_ocr_read_for_reference(self):
        with patch(
            "inventory.ocr.ocr_upload_image",
            return_value="OCR READ: DAPANOVA 15S",
        ):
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
        # Photos land on the review screen; their OCR text is the reference.
        self.assertRedirects(
            response, f"/stock/bills/{bill.pk}/?paste_file=1",
            fetch_redirect_response=False,
        )
        self.assertEqual(bill.extracted_text, "OCR READ: DAPANOVA 15S")
        self.assertTrue(bill.pdf.storage.exists(bill.pdf.name))
        self.assertEqual(Path(bill.pdf.name).suffix, ".jpg")
        file_response = self.client.get(f"/stock/bills/{bill.pk}/pdf/")
        self.assertEqual(file_response["Content-Type"], "image/jpeg")
        file_response.close()

    def test_purchase_bill_photo_without_ocr_installed_is_rejected(self):
        with patch(
            "inventory.ocr.ocr_upload_image",
            side_effect=OcrNotAvailable(
                "OCR is not installed on this computer. Install Tesseract "
                "(winget install tesseract-ocr.tesseract) to read photographed bills."
            ),
        ):
            response = self.client.post(
                "/stock/bills/new/",
                {
                    "distributor": Distributor.objects.create(
                        name="No OCR Supplier"
                    ).pk,
                    "invoice_number": "PHOTO-2",
                    "pdf": SimpleUploadedFile(
                        "bill-photo.jpg",
                        b"\xff\xd8\xff\xe0" + b"\x00" * 40,
                        content_type="image/jpeg",
                    ),
                },
            )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "OCR is not installed on this computer")
        self.assertEqual(PurchaseBill.objects.count(), 0)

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

    DPL_HEADERS = [
        "CNick", "Vendor", "CUCode", "Customer", "Area", "City", "PinCode",
        "InvNo", "InvDate", "OrderNo", "OrderDate", "Transport", "Freight",
        "Paid", "LRNo", "LRDate", "CreditDays", "Ad", "Ls", "Tx", "InvAmt",
        "CNote", "MfgrNick", "Manufacturer", "PrCode", "ProductDesc", "PPack",
        "MyType", "MyMode", "BatchNo", "ExpDate", "Qty", "Free", "Rate", "MRP",
        "Remark",
    ]

    def dpl_row(self, **overrides):
        row = {
            "Vendor": "D PLUS LIFE LLP", "InvNo": "DPL/572991",
            "InvDate": "31/10/2026", "MyType": "SALE",
            "Manufacturer": "WYETH (PFIZER)", "ProductDesc": "WYSOLONE 10MG DT TAB",
            "PPack": "15S", "BatchNo": "RG8730", "ExpDate": "31/03/2028",
            "Qty": "19", "Free": "0", "Rate": "15.61", "MRP": "19.02",
            "Remark": "",
        }
        row.update(overrides)
        return [row.get(header, "") for header in self.DPL_HEADERS]

    def dpl_csv_bytes(self, rows):
        buffer = io.StringIO()
        writer = csv.writer(buffer)
        writer.writerow(self.DPL_HEADERS)
        for row in rows:
            writer.writerow(row)
        return buffer.getvalue().encode("cp1252")

    def test_csv_import_fills_invoice_creates_lines_and_items(self):
        csv_bytes = self.dpl_csv_bytes(
            [
                self.dpl_row(Free="1"),
                self.dpl_row(
                    Manufacturer="HIMALAYA WELLNESS(ZEAL DIV)",
                    ProductDesc="LIV 52 SYP (SML)", PPack="100Ml",
                    BatchNo="111261019", ExpDate="31/07/2029", Qty="3", Free="0",
                    Rate="106.66", MRP="140",
                ),
                self.dpl_row(ProductDesc="SCRATCH ROW", Qty="0"),
                self.dpl_row(MyType="SCHEME"),
            ]
        )
        response = self.client.post(
            "/stock/bills/new/",
            {
                "distributor": Distributor.objects.create(name="D PLUS LIFE LLP").pk,
                "invoice_number": "",
                "invoice_date": "",
                "pdf": SimpleUploadedFile(
                    "M_Medica.CSV", csv_bytes, content_type="text/csv"
                ),
            },
            follow=True,
        )

        bill = PurchaseBill.objects.get(invoice_number="DPL/572991")
        self.assertRedirects(response, f"/stock/bills/{bill.pk}/")
        self.assertEqual(bill.invoice_date, date(2026, 10, 31))
        self.assertContains(response, "2 bill line(s) imported from the file")
        self.assertContains(response, "2 new item(s) added to Items")
        self.assertContains(response, "1 non-sale row(s), 1 incomplete row(s) skipped.")

        tablet = Product.objects.get(name="WYSOLONE 10MG DT TAB")
        self.assertEqual(tablet.pieces_per_strip, 15)
        self.assertEqual(tablet.manufacturer.name, "WYETH (PFIZER)")

        strip_line = tablet.purchase_bill_lines.get(bill=bill)
        self.assertEqual(strip_line.unit, "strip")
        self.assertEqual(strip_line.quantity, 20)  # 19 bought + 1 free
        self.assertEqual(strip_line.purchase_rate, Decimal("15.61"))
        self.assertEqual(strip_line.expiry_date, date(2028, 3, 1))
        self.assertIn("Includes 1 free", strip_line.notes)

        syrup = Product.objects.get(name="LIV 52 SYP (SML)")
        syrup_line = syrup.purchase_bill_lines.get(bill=bill)
        self.assertEqual(syrup_line.unit, "unit")
        self.assertEqual(syrup_line.quantity, 3)
        self.assertEqual(syrup.pieces_per_strip, 1)

    def test_import_sets_form_and_pack_size_for_new_items(self):
        csv_bytes = self.dpl_csv_bytes(
            [
                self.dpl_row(
                    ProductDesc="LIPICURE GOLD 40", PPack="10C",
                    Manufacturer="INTAS PHARMA", BatchNo="IN1", ExpDate="30/11/2027",
                    Qty="1", Rate="147.66", MRP="193.80",
                ),
                self.dpl_row(
                    Manufacturer="HIMALAYA WELLNESS(ZEAL DIV)",
                    ProductDesc="GLUCRETA SM", PPack="1X10",
                    BatchNo="EM1", ExpDate="30/04/2028", Qty="2",
                    Rate="188.53", MRP="247.45",
                ),
            ]
        )
        self.client.post(
            "/stock/bills/new/",
            {
                "distributor": Distributor.objects.create(name="Form Supplier").pk,
                "invoice_number": "FORM-1",
                "pdf": SimpleUploadedFile(
                    "form.csv", csv_bytes, content_type="text/csv"
                ),
            },
        )

        lipicure = Product.objects.get(name="LIPICURE GOLD 40")
        self.assertEqual(lipicure.form, Product.Form.CAPSULE)  # from the "10C" pack
        # Strips show a derived size; liquids keep the pack size text.
        self.assertEqual(lipicure.size, "")
        self.assertEqual(lipicure.size_label, "10 capsules")

        glucreta = Product.objects.get(name="GLUCRETA SM")
        self.assertEqual(glucreta.form, Product.Form.TABLET)  # from "1X10"
        self.assertEqual(glucreta.size_label, "10 tablets")

    def test_csv_bill_without_typed_invoice_number_is_rejected(self):
        response = self.client.post(
            "/stock/bills/new/",
            {
                "distributor": Distributor.objects.create(name="Manual Supplier").pk,
                "invoice_number": "",
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(
            response,
            "Enter the invoice number from the bill, or upload its CSV/Excel file.",
        )
        self.assertEqual(PurchaseBill.objects.count(), 0)

    def test_whole_unit_items_are_counted_in_units(self):
        syrup = Product.objects.create(
            name="Ascoril LS Syrup",
            manufacturer=Manufacturer.objects.create(name="Glenmark"),
            pieces_per_strip=1,
                        mrp=Decimal("118.00"),
        )
        self.assertEqual(syrup.unit_options()[0]["label"], "Unit")
        self.assertEqual(syrup.stock_label(6), "6 units")
        tablet = Product.objects.create(
            name="Paracetamol",
            manufacturer=Manufacturer.objects.get_or_create(name="Cipla")[0],
            pieces_per_strip=10,
                        mrp=Decimal("25.00"),
        )
        self.assertEqual(tablet.stock_label(25), "2 strips + 5 pcs")

    def test_item_form_is_detected_from_the_product_name(self):
        cases = {
            "WYSOLONE 10MG DT TAB": Product.Form.TABLET,
            "TOFE TABLETS 5 MG (10 S)": Product.Form.TABLET,
            "ARISTOZYME SYRUP": Product.Form.SYRUP,
            "LIV 52 SYP (SML)": Product.Form.SYRUP,
            "EMOLENE CREAM": Product.Form.CREAM,
            "RECOFAST PLUS DROPS": Product.Form.DROPS,
            "SILODAL 4MG CAP (1 STRIP)": Product.Form.CAPSULE,
            "BUDAMATE 400HFA TRANSHALER": Product.Form.INHALER,
            "METROGYL INJECTION": Product.Form.INJECTION,
            "ORS POWDER": Product.Form.POWDER,
            "ASCORIL LS SUSPENSION": Product.Form.SUSPENSION,
            "GLUCRETA SM (10/100/500)": Product.Form.OTHER,
        }
        for name, expected in cases.items():
            with self.subTest(name=name):
                self.assertEqual(Product.detect_form(name), expected)

    def test_item_size_label_shows_the_packing_size(self):
        tablet = Product(
            pieces_per_strip=15, form=Product.Form.TABLET
        )
        self.assertEqual(tablet.size_label, "15 tablets")
        capsule = Product(
            pieces_per_strip=10, form=Product.Form.CAPSULE
        )
        self.assertEqual(capsule.size_label, "10 capsules")
        strip_of_other = Product(
            pieces_per_strip=10, form=Product.Form.OTHER
        )
        self.assertEqual(strip_of_other.size_label, "10 pieces")
        syrup = Product(
            pieces_per_strip=1, size="100Ml"
        )
        self.assertEqual(syrup.size_label, "100Ml")
        syrup_without_size = Product(pieces_per_strip=1)
        self.assertEqual(syrup_without_size.size_label, "1 unit")
        box = Product(
            pieces_per_strip=10, form=Product.Form.TABLET
        )
        self.assertEqual(box.size_label, "10 tablets")

    def test_same_batch_number_from_two_invoices_stays_two_batches(self):
        distributor = Distributor.objects.create(name="Twin Supplier")
        for invoice, qty in (("INV-A", 10), ("INV-B", 5)):
            add_stock(
                product=self.product,
                batch_no="SAME-LOT",
                expiry_date=date(2028, 3, 1),
                qty_pieces=qty,
                mrp=Decimal("25.00"),
                distributor=distributor,
                distributor_invoice=invoice,
            )

        batches = Batch.objects.filter(batch_no="SAME-LOT").order_by("pk")
        self.assertEqual(batches.count(), 2)
        self.assertEqual(
            [b.distributor_invoice for b in batches], ["INV-A", "INV-B"]
        )
        self.assertEqual(batches[0].on_hand, 10)
        self.assertEqual(batches[1].on_hand, 5)

        # The same invoice again tops its own batch up.
        add_stock(
            product=self.product,
            batch_no="SAME-LOT",
            expiry_date=date(2028, 3, 1),
            qty_pieces=2,
            mrp=Decimal("25.00"),
            distributor=distributor,
            distributor_invoice="INV-A",
        )
        batches = Batch.objects.filter(batch_no="SAME-LOT").order_by("pk")
        self.assertEqual(batches.count(), 2)
        self.assertEqual(batches[0].on_hand, 12)

        # The stock table identifies each batch by its distributor invoice.
        response = self.client.get("/stock/")
        self.assertContains(response, "Distributor invoice")
        self.assertContains(response, "INV-A")
        self.assertContains(response, "INV-B")

    def test_posting_rejects_lines_whose_unit_does_not_match_the_item(self):
        distributor = Distributor.objects.create(name="Mismatch Supplier")
        bill = PurchaseBill.objects.create(
            distributor=distributor, invoice_number="MISMATCH-1"
        )
        mismatched = Product.objects.create(
            name="Strip Medicine",
            manufacturer=Manufacturer.objects.get_or_create(name="Mismatch Pharma")[0],
            pieces_per_strip=10,
                        mrp=Decimal("25.00"),
        )
        PurchaseBillLine.objects.create(
            bill=bill,
            product=mismatched,  # pack is not a sellable unit here
            batch_no="B1",
            expiry_date=date(2028, 3, 1),
            quantity=2,
            unit="unit",
            purchase_rate=Decimal("10.00"),
            mrp=Decimal("25.00"),
        )

        posted = self.client.post(
            f"/stock/bills/{bill.pk}/", {"action": "post", "confirmed": "yes"}, follow=True
        )

        self.assertEqual(Batch.objects.count(), 0)
        self.assertContains(
            posted,
            "Strip Medicine: the unit Unit does not match how this item is packed",
        )
        bill.refresh_from_db()
        self.assertEqual(bill.status, PurchaseBill.Status.DRAFT)

    def test_draft_bill_can_be_cancelled_and_removed(self):
        distributor = Distributor.objects.create(name="Cancel Supplier")
        bill = PurchaseBill.objects.create(
            distributor=distributor,
            invoice_number="CANCEL-1",
            pdf=self.purchase_pdf(),
        )
        pdf_name = bill.pdf.name

        cancelled = self.client.post(
            f"/stock/bills/{bill.pk}/", {"action": "cancel_bill"}
        )

        self.assertRedirects(cancelled, "/stock/bills/")
        self.assertEqual(PurchaseBill.objects.count(), 0)
        self.assertFalse(bill.pdf.storage.exists(pdf_name))

        posted = PurchaseBill.objects.create(
            distributor=distributor,
            invoice_number="CANCEL-2",
            status=PurchaseBill.Status.POSTED,
        )
        stopped = self.client.post(
            f"/stock/bills/{posted.pk}/", {"action": "cancel_bill"}
        )
        self.assertRedirects(stopped, f"/stock/bills/{posted.pk}/")
        self.assertTrue(PurchaseBill.objects.filter(pk=posted.pk).exists())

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

        with patch(
            "inventory.ocr.ocr_upload_image", return_value="OCR TEXT PNG"
        ):
            attached = self.client.post(
                f"/stock/bills/{bill.pk}/",
                {"action": "attach_file", "pdf": photo},
            )
        self.assertRedirects(
            attached, f"/stock/bills/{bill.pk}/?paste_file=1",
            fetch_redirect_response=False,
        )
        bill.refresh_from_db()
        self.assertTrue(bill.pdf.storage.exists(bill.pdf.name))
        self.assertEqual(bill.extracted_text, "OCR TEXT PNG")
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
            added,
            f"/stock/bills/{bill.pk}/?product={product.pk}&add=1",
            fetch_redirect_response=False,
        )

        page = self.client.get(
            f"/stock/bills/{bill.pk}/", {"product": product.pk, "add": "1"}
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
                                "item-mrp": "5.00",
                "item-reorder_level": "0",
                "item-schedule": "",
                "item-is_active": "on",
            },
        )
        self.assertRedirects(blocked, f"/stock/bills/{bill.pk}/")
        self.assertFalse(Product.objects.filter(name="Blocked Item").exists())
