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

    class Schedule(models.TextChoices):
        NONE = "", "Not scheduled"
        H = "H", "Schedule H"
        H1 = "H1", "Schedule H1"
        X = "X", "Schedule X"

    code = models.CharField(
        max_length=24,
        unique=True,
        blank=True,
        help_text="Short internal code. Generated automatically if left blank.",
    )
    name = models.CharField(max_length=160)
    manufacturer = models.ForeignKey(
        Manufacturer, on_delete=models.PROTECT, related_name="products"
    )
    form = models.CharField(max_length=20, choices=Form.choices, default=Form.TABLET)
    strength = models.CharField(
        max_length=60, blank=True, help_text="e.g. 500 mg, 250 mg/5 ml"
    )

    # Selling units. Stock is always counted in pieces.
    pieces_per_strip = models.PositiveIntegerField(
        default=1, help_text="Tablets per strip. Use 1 for indivisible items."
    )
    strips_per_pack = models.PositiveIntegerField(
        default=1, help_text="Strips per full pack/box."
    )

    mrp = models.DecimalField(
        "MRP per strip",
        max_digits=12,
        decimal_places=2,
        default=0,
        help_text=(
            "Price printed on one strip. For a bottle, tube or syrup this is "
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
    data_source = models.CharField(max_length=80, blank=True, editable=False)
    source_id = models.CharField(max_length=100, blank=True, editable=False)
    package_description = models.CharField(max_length=120, blank=True, editable=False)

    objects = ProductQuerySet.as_manager()

    class Meta:
        ordering = ["name", "strength"]
        indexes = [models.Index(fields=["name"]), models.Index(fields=["code"])]
        constraints = [
            models.UniqueConstraint(
                fields=["data_source", "source_id"],
                condition=~Q(source_id=""),
                name="unique_product_source_identifier",
            )
        ]

    def __str__(self) -> str:
        return self.display_name

    # -- units -------------------------------------------------------------
    @property
    def pieces_per_pack(self) -> int:
        return max(1, self.pieces_per_strip) * max(1, self.strips_per_pack)

    @property
    def display_name(self) -> str:
        name = self.name
        if self.strength and self.strength.casefold() not in name.casefold():
            name = f"{name} {self.strength}"
        return name

    @property
    def pack_label(self) -> str:
        if self.strips_per_pack <= 1 and self.pieces_per_strip <= 1:
            return "Unit"
        if self.strips_per_pack <= 1:
            return f"Pack ({self.pieces_per_strip})"
        return f"Pack ({self.strips_per_pack}×{self.pieces_per_strip})"

    @property
    def strip_label(self) -> str:
        if self.pieces_per_strip > 1:
            return f"Strip ({self.pieces_per_strip})"
        if self.strips_per_pack > 1:
            return "Strip"
        return "Unit"

    def price_for_unit(self, unit: str) -> Decimal:
        """Selling price for one ``unit``, derived from the strip MRP.

        The strip is the reference price: a full pack costs one strip price per
        strip, and a loose piece costs ``1 / pieces_per_strip`` of a strip.
        """
        if unit == "strip":
            value = self.mrp
        elif unit == "pack":
            value = self.mrp * Decimal(max(1, self.strips_per_pack))
        elif unit == "piece":
            value = self.mrp / Decimal(max(1, self.pieces_per_strip))
        else:
            raise ValueError(f"Unknown unit {unit!r}")
        return Decimal(value).quantize(TWO_PLACES, rounding=ROUND_HALF_UP)

    def unit_options(self) -> list[dict]:
        """Sellable units for this product, with per-unit price and piece count.

        Strips come first because that is how the shop quotes medicines; the
        pack and the loose piece are derived from the strip price.
        """
        if self.pieces_per_strip <= 1 and self.strips_per_pack <= 1:
            # Bottles, tubes, syrups: one unit, sold whole.
            return [
                {
                    "value": "pack",
                    "label": "Unit",
                    "pieces": 1,
                    "price": str(self.price_for_unit("pack")),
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
        if self.strips_per_pack > 1:
            options.append(
                {
                    "value": "pack",
                    "label": self.pack_label,
                    "pieces": self.pieces_per_pack,
                    "price": str(self.price_for_unit("pack")),
                }
            )
        if self.pieces_per_strip > 1:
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
        if self.pieces_per_strip <= 1 and self.strips_per_pack <= 1:
            # Bottles, syrups, tubes: counted in whole units.
            return f"{total:,} unit" + ("" if total == 1 else "s")
        if self.pieces_per_strip <= 1:
            return f"{total:,} pcs"
        strips, loose = divmod(abs(total), self.pieces_per_strip)
        parts = []
        if strips:
            parts.append(f"{strips:,} strip" + ("" if strips == 1 else "s"))
        if loose:
            parts.append(f"{loose} pc" + ("" if loose == 1 else "s"))
        text = " + ".join(parts) if parts else "0 strips"
        return f"-{text}" if total < 0 else text

    def pieces_for(self, unit: str, units: int) -> int:
        for option in self.unit_options():
            if option["value"] == unit:
                return option["pieces"] * units
        raise ValueError(f"{unit!r} is not a sellable unit for {self.display_name}")

    # -- codes -------------------------------------------------------------
    def save(self, *args, **kwargs):
        if not self.code:
            self.code = self._generate_code()
        if not self.mrp:
            self.mrp = Decimal("0.00")
        super().save(*args, **kwargs)

    def _generate_code(self) -> str:
        raw = re.sub(r"[^A-Za-z0-9]", "", f"{self.name}{self.strength}").upper()
        base = raw[:12] or "ITEM"
        candidate = base
        suffix = 1
        while (
            Product.objects.filter(code=candidate)
            .exclude(pk=self.pk)
            .exists()
        ):
            suffix += 1
            candidate = f"{base}{suffix}"
        return candidate
