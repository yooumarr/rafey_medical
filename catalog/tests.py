from datetime import date
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase

from inventory.models import StockMovement
from inventory.services import add_stock, adjust_stock

from .forms import FormKeywordSettingsForm
from .models import FormKeywordRule, Manufacturer, Product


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
        self.assertContains(response, '<th class="num">MRP</th>')
        self.assertContains(response, '<th class="num">In stock</th>')

    def test_items_table_shows_company_under_the_name_and_a_size_column(self):
        self.product.pieces_per_strip = 15
        self.product.form = Product.Form.TABLET
        self.product.save(update_fields=["pieces_per_strip", "form"])

        response = self.client.get("/items/")

        self.assertNotContains(response, "<th>Company</th>")
        self.assertNotContains(response, "<th>Strip</th>")
        self.assertContains(response, "<th>Form</th>")
        self.assertContains(response, "<th>Size</th>")
        self.assertContains(response, '<div class="small muted">Cipla</div>')
        self.assertContains(response, "15 tablets")

    def test_form_keyword_editor_opens_from_items_page(self):
        response = self.client.get("/items/?modal=form_keywords")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["active_modal"], "form_keywords")
        self.assertContains(response, "Edit form keywords")
        self.assertContains(response, 'name="keywords_tablet"')
        self.assertContains(response, 'name="keywords_syrup"')
        self.assertContains(response, "tab")

    def test_saving_form_keywords_changes_new_item_form_detection(self):
        initial = FormKeywordSettingsForm()
        data = {
            field_name: field.initial or ""
            for field_name, field in initial.fields.items()
        }
        data["action"] = "save_form_keywords"
        data["keywords_tablet"] = "TBLT\nTablet\nTab"
        data["keywords_syrup"] = "SYP\nSyrup\nSyr"

        response = self.client.post("/items/", data, follow=True)

        self.assertRedirects(response, "/items/")
        self.assertEqual(Product.detect_form("TRAY TVR 10 MG TBLT"), Product.Form.TABLET)
        self.assertEqual(Product.detect_form("NEW MED SYP 100ML"), Product.Form.SYRUP)
        self.assertEqual(Product.detect_form("NEW MED CAPSULE"), Product.Form.CAPSULE)
        self.assertEqual(
            FormKeywordRule.objects.get(form=Product.Form.TABLET).keywords,
            "TBLT\nTablet\nTab",
        )

    def test_form_keyword_editor_rejects_a_keyword_assigned_to_two_forms(self):
        initial = FormKeywordSettingsForm()
        data = {
            field_name: field.initial or ""
            for field_name, field in initial.fields.items()
        }
        data.update(
            {
                "action": "save_form_keywords",
                "keywords_tablet": "TAB",
                "keywords_capsule": "TAB",
            }
        )

        response = self.client.post("/items/", data)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["active_modal"], "form_keywords")
        self.assertContains(response, "listed under both Tablet and Capsule")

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
                "mrp": "25.00",
                "reorder_level": "0",
                "schedule": "",
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["active_modal"], "edit")
        self.assertIn("name", response.context["edit_form"].errors)
