"""Seed a small, realistic catalogue so the counter can be tried immediately.

    python manage.py seed_demo

Safe to run more than once: items and batches are matched by their natural keys.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from django.core.management.base import BaseCommand
from django.db import transaction

from catalog.models import Manufacturer, Product
from core.models import ShopSettings
from inventory.services import add_stock

PRODUCTS = [
    # name, strength, form, company, pps, spp, mrp, schedule, reorder
    ("Amoxicillin", "500 mg", "capsule", "Cipla", 10, 10, "120.00", "H", 100),
    ("Paracetamol", "500 mg", "tablet", "Micro Labs", 15, 10, "30.00", "", 150),
    ("Azithromycin", "500 mg", "tablet", "Alkem", 3, 10, "105.00", "H", 60),
    ("Cetirizine", "10 mg", "tablet", "Dr. Reddy's", 10, 10, "25.00", "", 100),
    ("Pantoprazole", "40 mg", "tablet", "Sun Pharma", 15, 10, "95.00", "H", 90),
    ("Metformin", "500 mg", "tablet", "USV", 15, 10, "42.00", "H", 100),
    ("Cough Syrup", "100 ml", "syrup", "Mankind", 1, 1, "110.00", "", 12),
    ("ORS Powder", "21.8 g", "powder", "FDC", 1, 1, "22.00", "", 20),
    ("Diclofenac Gel", "30 g", "cream", "Novartis", 1, 1, "145.00", "", 10),
]

BATCHES = [
    # product name, strength, batch no, expiry, packs received, distributor
    ("Amoxicillin", "500 mg", "AMX2401", (2027, 8), 12, "Rafey Distributors"),
    ("Amoxicillin", "500 mg", "AMX2312", (2026, 12), 4, "Rafey Distributors"),
    ("Paracetamol", "500 mg", "PCM2455", (2028, 2), 20, "Sharma Agencies"),
    ("Azithromycin", "500 mg", "AZI2410", (2027, 5), 8, "Rafey Distributors"),
    ("Cetirizine", "10 mg", "CTZ2488", (2028, 1), 15, "Sharma Agencies"),
    ("Pantoprazole", "40 mg", "PAN2402", (2027, 9), 10, "Krishna Pharma"),
    ("Metformin", "500 mg", "MET2477", (2028, 3), 12, "Sharma Agencies"),
    ("Cough Syrup", "100 ml", "CGH2405", (2027, 4), 10, "Krishna Pharma"),
    ("ORS Powder", "21.8 g", "ORS2411", (2028, 6), 24, "FDC Depot"),
    ("Diclofenac Gel", "30 g", "DIC2399", (2026, 11), 6, "Krishna Pharma"),
]


class Command(BaseCommand):
    help = "Create demo items and batches (safe to re-run)."

    @transaction.atomic
    def handle(self, *args, **options):
        shop = ShopSettings.get()
        if not shop.address:
            shop.address = "Main Road, Rafey Market"
            shop.phone = "00000 00000"
            shop.save()
            self.stdout.write("Shop details updated - edit them in Admin > Shop settings.")

        created_products = 0
        for name, strength, form, company, pps, spp, mrp, schedule, reorder in PRODUCTS:
            manufacturer, _ = Manufacturer.objects.get_or_create(name=company)
            _, created = Product.objects.get_or_create(
                name=name,
                strength=strength,
                manufacturer=manufacturer,
                defaults={
                    "form": form,
                    "pieces_per_strip": pps,
                    "strips_per_pack": spp,
                    "mrp": Decimal(mrp),
                    "schedule": schedule,
                    "reorder_level": reorder,
                },
            )
            created_products += int(created)

        created_batches = 0
        for name, strength, batch_no, expiry, packs, distributor in BATCHES:
            product = Product.objects.get(name=name, strength=strength)
            year, month = expiry
            exists = product.batches.filter(
                batch_no=batch_no, expiry_date=date(year, month, 1)
            ).exists()
            if exists:
                continue
            add_stock(
                product=product,
                batch_no=batch_no,
                expiry_date=date(year, month, 1),
                qty_pieces=product.pieces_per_pack * packs,
                mrp=product.mrp,
                purchase_rate=(product.mrp * Decimal("0.78")).quantize(Decimal("0.01")),
                distributor=distributor,
                note="Demo data",
            )
            created_batches += 1

        self.stdout.write(
            self.style.SUCCESS(
                f"Demo data ready: {created_products} new items, "
                f"{created_batches} new batches."
            )
        )
        self.stdout.write(
            "Create a login with:  python manage.py createsuperuser"
        )
