"""The item master: medicines and the companies that make them.

A ``Product`` describes *what* a medicine is (slow-changing). Stock, MRP and
expiry live on :class:`inventory.models.Batch` because they differ per delivery.
"""

from __future__ import annotations

import re
from decimal import ROUND_HALF_UP, Decimal

from django.db import models
from django.db.models import Q, Sum
from django.db.models.functions import Coalesce
from django.utils import timezone

from core.models import TimeStampedModel

TWO_PLACES = Decimal("0.01")

DEFAULT_FORM_KEYWORDS = {
    "tablet": "tablet\ntablets\ntab\ntabs\ntbt",
    "capsule": "capsule\ncapsules\ncap\ncaps",
    "syrup": "syrup\nsyp\nsyr",
    "suspension": "suspension\nsusp",
    "injection": "injection\ninj\nvial\nampoule",
    "ointment": "ointment\noint\ngel",
    "cream": "cream",
    "drops": "drops\ndrop",
    "powder": "powder\npowd",
    "inhaler": "inhaler\ntranshaler\ntranshaler120\nhfa",
    "other": "",
}



class Manufacturer(TimeStampedModel):
    name = models.CharField(max_length=120, unique=True)

    class Meta:
        ordering = ["name"]

    def __str__(self) -> str:
        return self.name


class ProductQuerySet(models.QuerySet):
    def with_available(self, on=None):
        """Annotate ``available`` (sellable pieces across non-expired batches)."""
        if on is None:
            on = timezone.localdate().replace(day=1)
        return self.annotate(
            available=Coalesce(
                Sum(
                    "batches__movements__qty_delta",
                    filter=Q(batches__expiry_date__gte=on),
                ),
                0,
            )
        )


class Product(TimeStampedModel):
    class Form(models.TextChoices):
        TABLET = "tablet", "Tablet"
        CAPSULE = "capsule", "Capsule"
        SYRUP = "syrup", "Syrup"
        SUSPENSION = "suspension", "Suspension"
        INJECTION = "injection", "Injection"
        OINTMENT = "ointment", "Ointment"
        CREAM = "cream", "Cream"
        DROPS = "drops", "Drops"
        POWDER = "powder", "Powder"
        INHALER = "inhaler", "Inhaler"
        OTHER = "other", "Other"

    @staticmethod
    def detect_form(text: str) -> str:
        """Detect a form from configured keywords in the product description."""
        normalized = " ".join((text or "").split())
        for value, pattern in get_form_keyword_patterns():
            if pattern.search(normalized):
                return value
        return Product.Form.OTHER

    class Schedule(models.TextChoices):
        NONE = "", "Not scheduled"
        H = "H", "Schedule H"
        H1 = "H1", "Schedule H1"
        X = "X", "Schedule X"

    name = models.CharField(max_length=160)
    manufacturer = models.ForeignKey(
        Manufacturer, on_delete=models.PROTECT, related_name="products"
    )
    form = models.CharField(max_length=20, choices=Form.choices, default=Form.TABLET)
    strength = models.CharField(
        max_length=60, blank=True, help_text="e.g. 500 mg, 250 mg/5 ml"
    )

    # Selling units. Stock is always counted in pieces. There are no packs:
    # strip medicines sell per strip or loose piece; bottles, tubes and
    # syrups sell as one whole unit.
    pieces_per_strip = models.PositiveIntegerField(
        default=1, help_text="Tablets per strip. Use 1 for indivisible items."
    )
    size = models.CharField(
        "Size",
        max_length=120,
        blank=True,
        help_text=(
            "Pack size as printed, e.g. 100Ml, 100Gm, 120 Mdi. Left blank for "
            "strips — the size column shows the piece count instead."
        ),
    )

    mrp = models.DecimalField(
        "MRP",
        max_digits=12,
        decimal_places=2,
        default=0,
        help_text=(
            "Price printed on the strip. For a bottle, tube or syrup this is "
            "the price of one unit."
        ),
    )
    reorder_level = models.PositiveIntegerField(
        default=0, help_text="Order more when sellable stock falls to this many pieces."
    )
    schedule = models.CharField(
        max_length=2, choices=Schedule.choices, blank=True, default=""
    )
    is_active = models.BooleanField(default=True)

    objects = ProductQuerySet.as_manager()

    class Meta:
        ordering = ["name", "strength"]
        indexes = [models.Index(fields=["name"])]

    def __str__(self) -> str:
        return self.display_name

    # -- units -------------------------------------------------------------
    @property
    def display_name(self) -> str:
        name = self.name
        if self.strength and self.strength.casefold() not in name.casefold():
            name = f"{name} {self.strength}"
        return name

    @property
    def strip_label(self) -> str:
        if self.pieces_per_strip > 1:
            return f"Strip ({self.pieces_per_strip})"
        return "Unit"

    @property
    def size_label(self) -> str:
        """Packing size the way the shop reads it: 10 tablets, 100Ml, 100Gm."""
        if self.pieces_per_strip > 1:
            word = {
                self.Form.TABLET: "tablets",
                self.Form.CAPSULE: "capsules",
            }.get(self.form, "pieces")
            return f"{self.pieces_per_strip} {word}"
        if self.size:
            return self.size
        return "1 unit"

    def price_for_unit(self, unit: str) -> Decimal:
        """Selling price for one ``unit``, derived from the strip MRP.

        The strip is the reference price for strip medicines; a loose piece
        costs ``1 / pieces_per_strip`` of a strip. Whole-unit items price at
        the listed MRP.
        """
        if unit == "strip":
            value = self.mrp
        elif unit == "unit":
            value = self.mrp
        elif unit == "piece":
            value = self.mrp / Decimal(max(1, self.pieces_per_strip))
        else:
            raise ValueError(f"Unknown unit {unit!r}")
        return Decimal(value).quantize(TWO_PLACES, rounding=ROUND_HALF_UP)

    def unit_options(self) -> list[dict]:
        """Sellable units for this product, with per-unit price and piece count.

        Strips come first because that is how the shop quotes medicines; the
        loose piece is derived from the strip price.
        """
        if self.pieces_per_strip <= 1:
            # Bottles, tubes, syrups: one unit, sold whole.
            return [
                {
                    "value": "unit",
                    "label": "Unit",
                    "pieces": 1,
                    "price": str(self.price_for_unit("unit")),
                }
            ]

        options = [
            {
                "value": "strip",
                "label": self.strip_label,
                "pieces": max(1, self.pieces_per_strip),
                "price": str(self.price_for_unit("strip")),
            }
        ]
        options.append(
            {
                "value": "piece",
                "label": "Piece",
                "pieces": 1,
                "price": str(self.price_for_unit("piece")),
            }
        )
        return options

    def stock_label(self, pieces) -> str:
        """Stock shown the way the shop counts it: strips plus loose pieces."""
        try:
            total = int(pieces or 0)
        except (TypeError, ValueError):
            total = 0
        if self.pieces_per_strip <= 1:
            # Bottles, syrups, tubes: counted in whole units.
            return f"{total:,} unit" + ("" if total == 1 else "s")
        strips, loose = divmod(abs(total), self.pieces_per_strip)
        parts = []
        if strips:
            parts.append(f"{strips:,} strip" + ("" if strips == 1 else "s"))
        if loose:
            parts.append(f"{loose} pc" + ("" if loose == 1 else "s"))
        text = " + ".join(parts) if parts else "0 strips"
        return f"-{text}" if total < 0 else text

    def pieces_for(self, unit: str, units: int) -> int:
        # Historic rows may still say "pack"; whole-unit items sold one unit.
        if unit == "pack" and self.pieces_per_strip <= 1:
            unit = "unit"
        for option in self.unit_options():
            if option["value"] == unit:
                return option["pieces"] * units
        raise ValueError(f"{unit!r} is not a sellable unit for {self.display_name}")

    # -- unit handling ------------------------------------------------------
    def save(self, *args, **kwargs):
        if not self.mrp:
            self.mrp = Decimal("0.00")
        super().save(*args, **kwargs)


class FormKeywordRule(models.Model):
    """Configurable product-name words that identify a dosage form."""

    form = models.CharField(max_length=20, choices=Product.Form.choices, unique=True)
    keywords = models.TextField(blank=True)

    class Meta:
        ordering = ["form"]

    def __str__(self) -> str:
        return self.get_form_display()

    def save(self, *args, **kwargs):
        self.keywords = normalize_form_keywords(self.keywords)
        super().save(*args, **kwargs)


def normalize_form_keywords(value: str) -> str:
    """One keyword/phrase per line; commas and semicolons are also accepted."""
    seen = set()
    result = []
    for raw in re.split(r"[\n,;]+", value or ""):
        keyword = " ".join(raw.split()).strip()
        key = keyword.casefold()
        if keyword and key not in seen:
            seen.add(key)
            result.append(keyword)
    return "\n".join(result)


def get_form_keyword_patterns() -> list[tuple[str, re.Pattern[str]]]:
    """Get configured patterns in form display order, with database defaults."""
    configured = dict(FormKeywordRule.objects.values_list("form", "keywords"))
    patterns = []
    for form_value, _label in Product.Form.choices:
        keywords = configured.get(form_value, DEFAULT_FORM_KEYWORDS.get(form_value, ""))
        tokens = normalize_form_keywords(keywords).splitlines()
        if not tokens:
            continue
        alternatives = "|".join(
            sorted((re.escape(token) for token in tokens), key=len, reverse=True)
        )
        patterns.append(
            (
                form_value,
                re.compile(rf"(?<!\w)(?:{alternatives})(?!\w)", re.IGNORECASE),
            )
        )
    return patterns
