"""Import a bounded, test-only sample from the PMBJP product catalogue."""

from __future__ import annotations

import json
import re
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from catalog.models import Manufacturer, Product

API_BASE = "https://janaushadhi.gov.in:8443/"
PRODUCT_LIST_ENDPOINT = "api/v1/website/getAllProductForWeb"
DATA_SOURCE = "PMBJP Jan Aushadhi catalogue"
MANUFACTURER_PLACEHOLDER = "PMBJP catalogue (manufacturer not listed)"
MAX_LIMIT = 1000
PAGE_SIZE = 200


def _request_json(request: Request) -> dict:
    try:
        with urlopen(request, timeout=30) as response:
            payload = json.loads(response.read())
    except HTTPError as exc:
        raise CommandError(
            f"PMBJP catalogue returned HTTP {exc.code}: {exc.reason}"
        ) from exc
    except (URLError, TimeoutError, OSError) as exc:
        raise CommandError(f"Could not retrieve PMBJP catalogue data: {exc}") from exc
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise CommandError(f"PMBJP catalogue returned invalid JSON: {exc}") from exc
    if not isinstance(payload, dict):
        raise CommandError("PMBJP catalogue returned an unexpected response.")
    return payload


def _guest_token() -> str:
    payload = _request_json(
        Request(
            f"{API_BASE}auth/generateGuestToken",
            headers={"Accept": "application/json"},
        )
    )
    token = payload.get("responseBody")
    if payload.get("responseCode") != 200 or not isinstance(token, str) or not token:
        raise CommandError("PMBJP catalogue did not provide an access token.")
    return token


def _fetch_page(token: str, page_index: int, page_size: int) -> dict:
    body = json.dumps(
        {
            "pageIndex": page_index,
            "pageSize": page_size,
            "searchText": "",
            "orderBy": "asc",
            "columnName": "productName",
        }
    ).encode()
    request = Request(
        f"{API_BASE}{PRODUCT_LIST_ENDPOINT}",
        data=body,
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/json",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    payload = _request_json(request)
    if payload.get("responseCode") != 200:
        raise CommandError(
            f"PMBJP catalogue request failed: {payload.get('message', 'unknown error')}"
        )
    response_body = payload.get("responseBody")
    if not isinstance(response_body, dict):
        raise CommandError("PMBJP catalogue response is missing product data.")
    products = response_body.get("newProductResponsesList")
    if not isinstance(products, list):
        raise CommandError("PMBJP catalogue response has no product list.")
    return response_body


def _form(name: str) -> str:
    text = name.casefold()
    for terms, form in (
        (("tablet",), Product.Form.TABLET),
        (("capsule",), Product.Form.CAPSULE),
        (("syrup",), Product.Form.SYRUP),
        (("suspension",), Product.Form.SUSPENSION),
        (("injection",), Product.Form.INJECTION),
        (("ointment",), Product.Form.OINTMENT),
        (("cream",), Product.Form.CREAM),
        (("eye drop", "eye-drop", "drops"), Product.Form.DROPS),
        (("powder",), Product.Form.POWDER),
        (("inhaler",), Product.Form.INHALER),
    ):
        if any(term in text for term in terms):
            return form
    return Product.Form.OTHER


def _pieces_per_strip(unit_size: str) -> int:
    match = re.match(r"^\s*(\d+)\s*['’]s(?:\s+.*)?$", unit_size, re.IGNORECASE)
    if not match:
        match = re.match(
            r"^\s*(\d+)\s+(?:tablets?|capsules?)(?:\s+.*)?$",
            unit_size,
            re.IGNORECASE,
        )
    if not match:
        return 1
    count = int(match.group(1))
    return count if 1 <= count <= 1000 else 1


def _record_values(record: object) -> dict | None:
    if not isinstance(record, dict) or record.get("status") != 1:
        return None
    if record.get("groupName") == "Surgical & Medical Consumables":
        return None

    product_id = record.get("productId")
    name = record.get("genericName")
    package_description = record.get("unitSize")
    try:
        mrp = Decimal(str(record.get("mrp"))).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP
        )
    except (InvalidOperation, ValueError):
        return None

    if (
        product_id is None
        or not isinstance(name, str)
        or not isinstance(package_description, str)
        or not name.strip()
        or not package_description.strip()
        or len(str(product_id)) > 100
        or len(name.strip()) > 160
        or len(package_description.strip()) > 120
        or not mrp.is_finite()
        or mrp <= 0
    ):
        return None
    return {
        "source_id": str(product_id),
        "name": " ".join(name.split()),
        "package_description": " ".join(package_description.split()),
        "form": _form(name),
        "pieces_per_strip": _pieces_per_strip(package_description),
        "mrp": mrp,
    }


def _fetch_sample(limit: int) -> tuple[list[dict], int, int]:
    token = _guest_token()
    selected = []
    skipped = 0
    page_index = 0
    total_products = 0
    while len(selected) < limit:
        response_body = _fetch_page(token, page_index, min(PAGE_SIZE, limit * 2))
        page = response_body["newProductResponsesList"]
        total_products = response_body.get("totalElement", total_products)
        for record in page:
            values = _record_values(record)
            if values is None:
                skipped += 1
                continue
            selected.append(values)
            if len(selected) == limit:
                break

        if response_body.get("isLastPage") is True or not page:
            break
        page_index += 1
        if page_index > 100:
            raise CommandError("PMBJP catalogue pagination exceeded the safety limit.")

    if not selected:
        raise CommandError("PMBJP catalogue returned no priced medicine products.")
    return selected, skipped, total_products


class Command(BaseCommand):
    help = "Import a bounded, inactive-by-default Indian PMBJP sample for testing."

    def add_arguments(self, parser):
        parser.add_argument(
            "--limit",
            type=int,
            default=200,
            help=f"Maximum products to import (1-{MAX_LIMIT}; default: 200).",
        )
        parser.add_argument(
            "--activate",
            action="store_true",
            help="Make imported sample items available for local testing.",
        )
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Fetch and validate products without writing to the database.",
        )

    @transaction.atomic
    def handle(self, *args, **options):
        limit = options["limit"]
        if not 1 <= limit <= MAX_LIMIT:
            raise CommandError(f"--limit must be between 1 and {MAX_LIMIT}.")

        products, skipped, total_products = _fetch_sample(limit)
        manufacturer = None
        created = 0
        already_present = 0
        if not options["dry_run"]:
            manufacturer, _ = Manufacturer.objects.get_or_create(
                name=MANUFACTURER_PLACEHOLDER
            )

        for details in products:
            if options["dry_run"]:
                created += 1
                continue

            product, was_created = Product.objects.get_or_create(
                data_source=DATA_SOURCE,
                source_id=details["source_id"],
                defaults={
                    "name": details["name"],
                    "manufacturer": manufacturer,
                    "form": details["form"],
                    "strength": "",
                    "pieces_per_strip": details["pieces_per_strip"],
                    "strips_per_pack": 1,
                    "mrp": details["mrp"],
                    "reorder_level": 0,
                    "schedule": "",
                    "is_active": options["activate"],
                    "package_description": details["package_description"],
                },
            )
            if was_created:
                created += 1
            else:
                already_present += 1
                if options["activate"] and not product.is_active:
                    product.is_active = True
                    product.save(update_fields=["is_active", "updated_at"])

        self.stdout.write(
            self.style.SUCCESS(
                "Source: Government of India PMBJP / Jan Aushadhi Product & MRP List."
            )
        )
        self.stdout.write(
            "Imported records are test data, inactive by default, and do not create stock."
        )
        self.stdout.write(
            f"Source catalogue entries: {total_products}. "
            f"{'Dry run: ' if options['dry_run'] else ''}"
            f"{created} new product(s), {already_present} already present, "
            f"{skipped} unpriced or non-medicine record(s) skipped."
        )
