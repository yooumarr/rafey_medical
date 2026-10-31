
import json
from datetime import date
from decimal import Decimal
from io import BytesIO, StringIO
from unittest.mock import patch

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


class JanAushadhiImportTests(TestCase):
    records = [
        {
            "productId": 901,
            "genericName": "Paracetamol Tablets IP 500 mg",
            "groupName": "Analgesic/Antipyretic/Anti-Inflammatory",
            "unitSize": "10's",
            "mrp": 25.5,
            "status": 1,
        },
        {
            "productId": 902,
            "genericName": "Cough Syrup 100 ml",
            "groupName": "Respiratory",
            "unitSize": "100 ml bottle",
            "mrp": 52.75,
            "status": 1,
        },
        {
            "productId": 903,
            "genericName": "Cotton Ear Buds",
            "groupName": "Surgical & Medical Consumables",
            "unitSize": "100 Ear Buds",
            "mrp": 12,
            "status": 1,
        },
        {
            "productId": 904,
            "genericName": "Inactive product",
            "groupName": "Antibiotics",
            "unitSize": "10's",
            "mrp": 10,
            "status": 0,
        },
        {
            "productId": 905,
            "genericName": "No listed MRP",
            "groupName": "Antibiotics",
            "unitSize": "10's",
            "mrp": 0,
            "status": 1,
        },
    ]

    def api_response(self):
        return BytesIO(
            json.dumps(
                {
                    "responseCode": 200,
                    "message": "record found successfully",
                    "responseBody": {
                        "newProductResponsesList": self.records,
                        "pageIndex": 0,
                        "pageSize": 20,
                        "totalElement": 2445,
                        "totalPages": 123,
                        "isLastPage": True,
                    },
                }
            ).encode()
        )

    def token_response(self):
        return BytesIO(
            json.dumps(
                {"responseCode": 200, "responseBody": "public-guest-token"}
            ).encode()
        )

    @patch("core.management.commands.import_janaushadhi_sample.urlopen")
    def test_imports_indian_priced_products_and_skips_non_medicine_rows(self, urlopen):
        urlopen.side_effect = [self.token_response(), self.api_response()]
        output = StringIO()

        call_command("import_janaushadhi_sample", limit=4, stdout=output)

        products = Product.objects.filter(data_source="PMBJP Jan Aushadhi catalogue")
        self.assertEqual(products.count(), 2)
        tablet = products.get(source_id="901")
        self.assertTrue(tablet.is_test_data)
        self.assertTrue(tablet.display_name.startswith("[TEST DATA]"))
        self.assertFalse(tablet.is_active)
        self.assertEqual(tablet.form, Product.Form.TABLET)
        self.assertEqual(tablet.mrp, Decimal("25.50"))
        self.assertEqual(tablet.pieces_per_strip, 10)
        self.assertEqual(tablet.package_description, "10's")
        self.assertEqual(
            tablet.manufacturer.name,
            "PMBJP catalogue (manufacturer not listed)",
        )
        self.assertFalse(tablet.batches.exists())
        self.assertIn("Government of India PMBJP", output.getvalue())
        self.assertIn("3 unpriced or non-medicine record(s) skipped", output.getvalue())

        self.client.force_login(
            get_user_model().objects.create_user("catalog-test-user", password="test-pass")
        )
        response = self.client.get("/items/")
        self.assertContains(response, "[TEST DATA] Paracetamol Tablets IP 500 mg")
        self.assertContains(response, "PMBJP Jan Aushadhi catalogue")
        self.assertContains(response, "25.50")
        self.assertNotContains(response, "+ Stock")
        details_response = self.client.get("/items/", {"details": tablet.pk})
        self.assertContains(details_response, "Catalogue ID 901")
        self.assertContains(details_response, "Catalogue pack size")
        self.assertContains(details_response, "Manufacturer is not listed by the source.")

        syrup = products.get(source_id="902")
        self.assertEqual(syrup.form, Product.Form.SYRUP)
        self.assertEqual(syrup.mrp, Decimal("52.75"))
        self.assertEqual(syrup.pieces_per_strip, 1)

    @patch("core.management.commands.import_janaushadhi_sample.urlopen")
    def test_import_is_idempotent_and_activation_is_explicit(self, urlopen):
        urlopen.side_effect = [
            self.token_response(),
            self.api_response(),
            self.token_response(),
            self.api_response(),
        ]

        call_command("import_janaushadhi_sample", limit=1)
        call_command("import_janaushadhi_sample", limit=1, activate=True)

        self.assertEqual(Product.objects.count(), 1)
        self.assertTrue(Product.objects.get(source_id="901").is_active)

    @patch("core.management.commands.import_janaushadhi_sample.urlopen")
    def test_dry_run_does_not_write_products(self, urlopen):
        urlopen.side_effect = [self.token_response(), self.api_response()]

        call_command("import_janaushadhi_sample", limit=2, dry_run=True)

        self.assertEqual(Product.objects.count(), 0)