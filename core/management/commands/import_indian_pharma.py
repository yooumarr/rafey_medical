"""Import the Indian pharmaceutical products dataset into the item master.

Dataset: https://www.kaggle.com/datasets/rishgeeky/indian-pharmaceutical-products
(one CSV row per marketed Indian product, sourced from 1mg listings).

Pass ``--file`` with the CSV path, or omit it to download through kagglehub
(``pip install kagglehub``). Every product is stored with its catalogue ID and
listed pack size as a real, active item — nothing is marked as test data.
"""

from __future__ import annotations

import csv
import re
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from catalog.models import Manufacturer, Product

TWO_PLACES = Decimal("0.01")
DATA_SOURCE = "Kaggle · Indian Pharmaceutical Products"
KAGGLE_DATASET = "rishgeeky/indian-pharmaceutical-products"
CODE_RE = re.compile(r"[^A-Za-z0-9]")
MAX_PIECES = 1000

REQUIRED_COLUMNS = {
    "product_id",
    "brand_name",
    "manufacturer",
    "price_inr",
    "is_discontinued",
    "dosage_form",
    "pack_size",
    "pack_unit",
    "primary_strength",
    "packaging_raw",
}

FORM_MAP = {
    "tablet": Product.Form.TABLET,
    "capsule": Product.Form.CAPSULE,
    "syrup": Product.Form.SYRUP,
    "suspension": Product.Form.SUSPENSION,
    "injection": Product.Form.INJECTION,
    "ointment": Product.Form.OINTMENT,
    "cream": Product.Form.CREAM,
    "drops": Product.Form.DROPS,
    "powder": Product.Form.POWDER,
    "inhaler": Product.Form.INHALER,
}


def _resolve_csv(file_arg: str) -> Path:
    """Find the dataset CSV: an explicit path, or via kagglehub."""
    if file_arg:
        path = Path(file_arg)
        if not path.is_file():
            raise CommandError(f"CSV not found: {path}")
        return path

    try:
        import kagglehub
    except ImportError as exc:
        raise CommandError(
            "Pass --file with the dataset CSV, or install kagglehub "
            "(pip install kagglehub) to download it."
        ) from exc
    directory = Path(kagglehub.dataset_download(KAGGLE_DATASET))
    csv_files = sorted(directory.glob("*.csv"))
    if not csv_files:
        raise CommandError(f"No CSV file found in the kagglehub download: {directory}")
    return csv_files[0]


def _text(value: object, limit: int) -> str:
    return " ".join(str(value or "").split())[:limit]


def _price(value: object) -> Decimal | None:
    try:
        amount = Decimal(str(value)).quantize(TWO_PLACES, rounding=ROUND_HALF_UP)
    except (InvalidOperation, ValueError):
        return None
    return amount if amount > 0 else None


def _pieces_per_strip(pack_size: str, pack_unit: str) -> int:
    """Strips carry their piece count; everything else is one whole unit."""
    if pack_unit.strip().casefold() != "strip":
        return 1
    try:
        pieces = int(float(pack_size))
    except (TypeError, ValueError):
        return 1
    return pieces if 2 <= pieces <= MAX_PIECES else 1


class Command(BaseCommand):
    help = (
        "Import the Kaggle Indian pharmaceutical products dataset "
        "into the item master as real, active products."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--file",
            type=str,
            default="",
            help="Path to the dataset CSV. Omit to download it with kagglehub.",
        )
        parser.add_argument(
            "--include-discontinued",
            action="store_true",
            help="Also import discontinued products, marked inactive.",
        )
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Count and validate rows without writing to the database.",
        )
        parser.add_argument(
            "--batch-size",
            type=int,
            default=2000,
            help="Rows per insert batch (default: 2000).",
        )

    @transaction.atomic
    def handle(self, *args, **options):
        path = _resolve_csv(options["file"])
        include_discontinued = options["include_discontinued"]
        batch_size = max(1, options["batch_size"])

        imported = 0
        already_present = 0
        created_manufacturers = 0
        skipped = {"discontinued": 0, "unpriced or incomplete": 0}
        buffer: list[Product] = []

        with path.open(encoding="utf-8", newline="") as fh:
            reader = csv.DictReader(fh)
            missing = REQUIRED_COLUMNS - set(reader.fieldnames or [])
            if missing:
                raise CommandError(
                    f"CSV is missing column(s): {', '.join(sorted(missing))}"
                )

            source_ids = set(
                Product.objects.filter(data_source=DATA_SOURCE).values_list(
                    "source_id", flat=True
                )
            )
            codes = set(Product.objects.values_list("code", flat=True))
            manufacturer_pks: dict[str, Manufacturer] = {}
            manufacturer_names: set[str] = set()

            for row in reader:
                discontinued = str(row.get("is_discontinued", "")).strip().casefold() in {
                    "true",
                    "1",
                }
                if discontinued and not include_discontinued:
                    skipped["discontinued"] += 1
                    continue

                source_id = _text(row.get("product_id"), 100)
                name = _text(row.get("brand_name"), 160)
                mrp = _price(row.get("price_inr"))
                manufacturer_name = _text(row.get("manufacturer"), 120)
                if not source_id or not name or mrp is None or not manufacturer_name:
                    skipped["unpriced or incomplete"] += 1
                    continue

                if source_id in source_ids:
                    already_present += 1
                    continue

                strength = _text(row.get("primary_strength"), 60)
                manufacturer_names.add(manufacturer_name)
                form = FORM_MAP.get(
                    _text(row.get("dosage_form"), 20).casefold(), Product.Form.OTHER
                )
                code_base = CODE_RE.sub("", f"{name}{strength}").upper()[:12] or "ITEM"
                code = code_base
                suffix = 1
                while code in codes:
                    suffix += 1
                    code = f"{code_base}{suffix}"
                codes.add(code)

                if not options["dry_run"]:
                    manufacturer = manufacturer_pks.get(manufacturer_name)
                    if manufacturer is None:
                        manufacturer, was_created = Manufacturer.objects.get_or_create(
                            name=manufacturer_name
                        )
                        manufacturer_pks[manufacturer_name] = manufacturer
                        created_manufacturers += int(was_created)
                    now = timezone.now()
                    buffer.append(
                        Product(
                            code=code,
                            name=name,
                            manufacturer_id=manufacturer.pk,
                            form=form,
                            strength=strength,
                            pieces_per_strip=_pieces_per_strip(
                                str(row.get("pack_size", "")),
                                str(row.get("pack_unit", "")),
                            ),
                            strips_per_pack=1,
                            mrp=mrp,
                            is_active=not discontinued,
                            data_source=DATA_SOURCE,
                            source_id=source_id,
                            package_description=_text(row.get("packaging_raw"), 120),
                            created_at=now,
                            updated_at=now,
                        )
                    )
                source_ids.add(source_id)
                imported += 1
                if len(buffer) >= batch_size:
                    Product.objects.bulk_create(buffer)
                    buffer.clear()

            if buffer:
                Product.objects.bulk_create(buffer)
                buffer.clear()

        note = ", ".join(
            f"{count} {reason}" for reason, count in skipped.items() if count
        )
        skipped_text = f"skipped: {note}" if note else "0 skipped"
        self.stdout.write(
            self.style.SUCCESS(
                f"Source: Kaggle dataset {KAGGLE_DATASET} (Indian pharmaceutical "
                f"products, {path.name})."
            )
        )
        if options["dry_run"]:
            self.stdout.write(
                f"Dry run: {imported} product(s) would be imported, "
                f"{already_present} already present, {skipped_text}. "
                f"{len(manufacturer_names)} manufacturer(s) referenced, nothing written."
            )
        else:
            self.stdout.write(
                f"Imported {imported} product(s), {already_present} already present, "
                f"{skipped_text}. {created_manufacturers} new manufacturer(s) created."
            )
