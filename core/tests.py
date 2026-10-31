"""Page-level smoke tests: the screens must render for a signed-in user."""

from __future__ import annotations

from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase

from core.templatetags.ui import in_words, money


class PageTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = get_user_model().objects.create_user("staff", password="pw")

    def setUp(self):
        self.client.force_login(self.user)

    def test_screens_render(self):
        urls = [
            "/",
            "/billing/",
            "/billing/?tab=history",
            "/items/",
            "/items/new/",
            "/stock/",
            "/stock/entry/",
        ]
        for url in urls:
            with self.subTest(url=url):
                self.assertEqual(self.client.get(url).status_code, 200)

    def test_home_totals_are_decimal_when_empty(self):
        response = self.client.get("/")
        self.assertEqual(response.context["today_total"], Decimal("0.00"))
        self.assertEqual(response.context["month_total"], Decimal("0.00"))

    def test_login_required(self):
        self.client.logout()
        response = self.client.get("/billing/")
        self.assertEqual(response.status_code, 302)
        self.assertIn("/login/", response["Location"])

    def test_header_brand_links_home(self):
        response = self.client.get("/billing/")
        self.assertContains(response, 'class="topbar__brand" href="/"')

    def test_header_hamburger_toggles_the_sidebar(self):
        response = self.client.get("/billing/")
        self.assertContains(response, '@click="toggleSidebar()"')
        self.assertContains(response, "sidebar--hidden")
        self.assertContains(response, "rafey-sidebar")

    def test_counter_has_a_cancel_button(self):
        response = self.client.get("/billing/")
        self.assertContains(response, "Cancel bill")

    def test_counter_asks_for_patient_details_up_front(self):
        response = self.client.get("/billing/")
        self.assertContains(response, "Patient name")
        self.assertContains(response, "Patient phone")
        self.assertContains(response, "Doctor name")
        self.assertNotContains(response, "Customer details (optional)")


class FilterTests(TestCase):
    def test_indian_money_format(self):
        self.assertEqual(money(Decimal("1234567.5")), "₹12,34,567.50")
        self.assertEqual(money(Decimal("999.00")), "₹999.00")

    def test_amount_in_words(self):
        self.assertEqual(in_words(Decimal("24.00")), "Twenty Four Rupees Only")
        self.assertEqual(
            in_words(Decimal("125000.50")),
            "One Lakh Twenty Five Thousand Rupees and Fifty Paise Only",
        )
