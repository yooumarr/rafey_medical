
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase

from catalog.models import Manufacturer, Product


class StockEntryModalTests(TestCase):
    def setUp(self):
        user = get_user_model().objects.create_user("stock-staff", password="test")
        self.client.force_login(user)
        self.product = Product.objects.create(
            name="Paracetamol",
            manufacturer=Manufacturer.objects.create(name="Cipla"),
            mrp=Decimal("25.00"),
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
