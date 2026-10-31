import os
import tempfile
from datetime import date
from decimal import Decimal
from io import StringIO

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import TestCase

from inventory.models import StockMovement
from inventory.services import add_stock, adjust_stock

from .models import Manufacturer, Product


class ProductModalTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user("catalog-staff", password="test")
        self.client.force_login(self.user)
        self.product = Product.objects.create(
            name="Paracetamol",
            manufacturer=Manufacturer.objects.create(name="Cipla"),
            strength="500 mg",
            mrp=Decimal("25.00"),
        )

    def test_product_count_and_search_are_separate_from_table_header(self):
        response = self.client.get("/items/")

        self.assertContains(response, 'class="catalog-list-toolbar"')
        self.assertContains(response, 'class="catalog-list-search"')
        self.assertContains(response, 'aria-label="Search"')
        self.assertContains(response, 'class="catalog-list-count">1 item</span>')

    def test_items_table_uses_highlighted_headers_and_aligned_numeric_columns(self):
        response = self.client.get("/items/")

        self.assertContains(response, 'class="table catalog-items-table"')
        self.assertNotContains(response, "<th>Code</th>")
        self.assertContains(response, '<th class="num">MRP / strip</th>')
        self.assertContains(response, '<th class="num">In stock</th>')

    def test_clicking_item_shows_details_and_available_stock_batches(self):
        add_stock(
            product=self.product,
            batch_no="BATCH-A",
            expiry_date=date(2027, 5, 1),
            qty_pieces=100,
            mrp=Decimal("25.00"),
            purchase_rate=Decimal("180.00"),
            distributor="Dist A",
        )
        add_stock(
            product=self.product,
            batch_no="BATCH-B",
            expiry_date=date(2027, 8, 1),
            qty_pieces=50,
            mrp=Decimal("30.00"),
            purchase_rate=Decimal("210.00"),
            distributor="Dist B",
        )
        empty_batch = add_stock(
            product=self.product,
            batch_no="BATCH-EMPTY",
            expiry_date=date(2027, 9, 1),
            qty_pieces=10,
            mrp=Decimal("35.00"),
        )
        adjust_stock(
            batch=empty_batch,
            qty_delta=-10,
            reason=StockMovement.Reason.ADJUSTMENT,
            note="Test depletion",
        )

        response = self.client.get("/items/", {"details": self.product.pk})

        self.assertEqual(response.context["details_product"], self.product)
        self.assertEqual(
            list(response.context["detail_batches"].values_list("batch_no", flat=True)),
            ["BATCH-A", "BATCH-B"],
        )
        self.assertContains(response, 'id="product-details-title">Paracetamol 500 mg</h2>')
        self.assertContains(response, "BATCH-A")
        self.assertContains(response, "BATCH-B")
        self.assertContains(response, "Dist A")
        self.assertContains(response, "₹25.00")
        self.assertContains(response, "₹30.00")
        self.assertContains(response, "₹180.00")
        self.assertContains(response, "₹210.00")
        self.assertNotContains(response, "BATCH-EMPTY")

    def test_different_batch_prices_show_link_to_item_details_popup(self):
        add_stock(
            product=self.product,
            batch_no="BATCH-A",
            expiry_date=date(2027, 5, 1),
            qty_pieces=100,
            mrp=Decimal("25.00"),
        )
        add_stock(
            product=self.product,
            batch_no="BATCH-B",
            expiry_date=date(2027, 8, 1),
            qty_pieces=50,
            mrp=Decimal("30.00"),
        )

        response = self.client.get("/items/")

        self.assertContains(response, "View other prices")
        self.assertContains(
            response,
            f'href="/items/?details={self.product.pk}">View other prices</a>',
        )

        details_response = self.client.get(
            "/items/", {"details": self.product.pk}
        )
        self.assertContains(
            details_response, 'id="product-details-title">Paracetamol 500 mg</h2>'
        )
        self.assertContains(details_response, "BATCH-A")
        self.assertContains(details_response, "BATCH-B")

    def test_single_stock_price_does_not_show_view_more_prices(self):
        add_stock(
            product=self.product,
            batch_no="BATCH-A",
            expiry_date=date(2027, 5, 1),
            qty_pieces=100,
            mrp=Decimal("25.00"),
        )

        response = self.client.get("/items/")

        self.assertNotContains(response, "View other prices")

    def test_same_price_across_multiple_batches_does_not_show_other_prices(self):
        for batch_no, expiry in (("BATCH-A", date(2027, 5, 1)), ("BATCH-B", date(2027, 8, 1))):
            add_stock(
                product=self.product,
                batch_no=batch_no,
                expiry_date=expiry,
                qty_pieces=100,
                mrp=Decimal("25.00"),
            )

        response = self.client.get("/items/")

        self.assertNotContains(response, "View other prices")

    def test_edit_item_opens_in_items_list_modal(self):
        response = self.client.get(
            f"/items/{self.product.pk}/edit/", {"modal": "1", "q": "Para"}
        )

        self.assertTemplateUsed(response, "catalog/product_list.html")
        self.assertEqual(response.context["active_modal"], "edit")
        self.assertContains(response, 'id="product-edit-title">Edit item</h2>')
        self.assertContains(response, "Paracetamol")

    def test_invalid_item_edit_keeps_modal_open(self):
        response = self.client.post(
            f"/items/{self.product.pk}/edit/?modal=1",
            {
                "modal": "1",
                "name": "",
                "company": "Cipla",
                "form": Product.Form.TABLET,
                "strength": "500 mg",
                "pieces_per_strip": "10",
                "strips_per_pack": "10",
                "mrp": "25.00",
                "reorder_level": "0",
                "schedule": "",
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["active_modal"], "edit")
        self.assertIn("name", response.context["edit_form"].errors)


class IndianPharmaImportTests(TestCase):
    """Importing the Kaggle Indian pharmaceutical products dataset."""

    HEADER = (
        "product_id,brand_name,manufacturer,price_inr,is_discontinued,"
        "dosage_form,pack_size,pack_unit,num_active_ingredients,"
        "primary_ingredient,primary_strength,active_ingredients,"
        "therapeutic_class,packaging_raw,manufacturer_raw\n"
    )

    ROWS = (
        "501,Augmentin 625 Duo Tablet,Glaxo SmithKline Pharmaceuticals Ltd,"
        '223.42,False,tablet,10.0,strip,2,Amoxycillin,500mg,'
        '"[{\'name\': \'Amoxycillin\', \'strength\': \'500mg\'}]",antibiotic,'
        "strip of 10 tablets,Glaxo SmithKline Pharmaceuticals Ltd\n"
        "502,Allegra 120mg Tablet,Sanofi India  Ltd,218.81,False,tablet,10.0,strip,"
        "1,Fexofenadine,120mg,antihistamine,strip of 10 tablets,"
        "Sanofi India  Ltd\n"
        "503,Ascoril LS Syrup,Glenmark Pharmaceuticals Ltd,118.0,False,syrup,100.0,"
        "bottle,2,Ambroxol,30mg/5ml,bronchodilator,bottle of 100 ml Syrup,"
        "Glenmark Pharmaceuticals Ltd\n"
        "504,Old Pain Relief Tablet,Cipla Ltd,9.00,True,tablet,10.0,strip,1,"
        "Paracetamol,500mg,analgesic,strip of 10 tablets,Cipla Ltd\n"
        "505,No Price Tablet,Cipla Ltd,0.00,False,tablet,10.0,strip,1,"
        "Paracetamol,500mg,analgesic,strip of 10 tablets,Cipla Ltd\n"
    )

    def _csv_path(self):
        handle = tempfile.NamedTemporaryFile(
            mode="w", suffix=".csv", delete=False, encoding="utf-8", newline=""
        )
        self.addCleanup(os.unlink, handle.name)
        handle.write(self.HEADER)
        handle.write(self.ROWS)
        handle.close()
        return handle.name

    def test_imports_real_priced_products(self):
        output = StringIO()

        call_command(
            "import_indian_pharma", file=self._csv_path(), stdout=output
        )

        products = Product.objects.filter(
            data_source="Kaggle · Indian Pharmaceutical Products"
        )
        self.assertEqual(products.count(), 3)

        tablet = products.get(source_id="501")
        self.assertTrue(tablet.is_active)
        self.assertEqual(tablet.form, Product.Form.TABLET)
        self.assertEqual(tablet.display_name, "Augmentin 625 Duo Tablet 500mg")
        self.assertFalse(tablet.name.startswith("AUGMENTIN"))
        self.assertEqual(tablet.mrp, Decimal("223.42"))
        self.assertEqual(tablet.pieces_per_strip, 10)
        self.assertEqual(tablet.package_description, "strip of 10 tablets")
        self.assertEqual(
            tablet.manufacturer.name, "Glaxo SmithKline Pharmaceuticals Ltd"
        )
        self.assertTrue(tablet.code.startswith("AUGMENTIN"))
        self.assertFalse(tablet.batches.exists())

        # The strength is already part of the brand name: do not repeat it.
        allegra = products.get(source_id="502")
        self.assertEqual(allegra.display_name, "Allegra 120mg Tablet")

        # Bottles and tubes are sold as one whole unit.
        syrup = products.get(source_id="503")
        self.assertEqual(syrup.form, Product.Form.SYRUP)
        self.assertEqual(syrup.pieces_per_strip, 1)
        self.assertEqual(syrup.mrp, Decimal("118.00"))

        summary = output.getvalue()
        self.assertIn("Kaggle dataset", summary)
        self.assertIn("Imported 3 product(s)", summary)
        self.assertIn(
            "skipped: 1 discontinued, 1 unpriced or incomplete", summary
        )
        self.assertNotIn("test data", summary.casefold())

    def test_imported_items_appear_on_the_items_screen(self):
        call_command("import_indian_pharma", file=self._csv_path())
        self.client.force_login(
            get_user_model().objects.create_user("catalog-user", password="x")
        )

        response = self.client.get("/items/")

        self.assertContains(response, "Augmentin 625 Duo Tablet 500mg")
        self.assertContains(response, "Glaxo SmithKline Pharmaceuticals Ltd")
        self.assertContains(response, "+ Stock")
        self.assertNotContains(response, "[TEST DATA]")

        tablet = Product.objects.get(source_id="501")
        details = self.client.get("/items/", {"details": tablet.pk})
        self.assertContains(details, "Catalogue ID 501")
        self.assertContains(details, "Catalogue pack size")
        self.assertNotContains(details, "Test data only.")

    def test_import_is_idempotent(self):
        csv_path = self._csv_path()

        call_command("import_indian_pharma", file=csv_path)
        output = StringIO()
        call_command("import_indian_pharma", file=csv_path, stdout=output)

        self.assertEqual(Product.objects.count(), 3)
        self.assertEqual(Manufacturer.objects.count(), 3)
        self.assertIn("Imported 0 product(s)", output.getvalue())
        self.assertIn("3 already present", output.getvalue())

    def test_dry_run_writes_nothing(self):
        output = StringIO()

        call_command(
            "import_indian_pharma", file=self._csv_path(), dry_run=True, stdout=output
        )

        self.assertEqual(Product.objects.count(), 0)
        self.assertEqual(Manufacturer.objects.count(), 0)
        self.assertIn("Dry run: 3 product(s) would be imported", output.getvalue())
        self.assertIn("nothing written", output.getvalue())

    def test_discontinued_products_can_be_imported_inactive(self):
        call_command(
            "import_indian_pharma", file=self._csv_path(), include_discontinued=True
        )

        products = Product.objects.all()
        self.assertEqual(products.count(), 4)
        old = products.get(source_id="504")
        self.assertFalse(old.is_active)
        self.assertEqual(old.manufacturer.name, "Cipla Ltd")

        inactive = [p for p in products if not p.is_active]
        self.assertEqual([p.source_id for p in inactive], ["504"])