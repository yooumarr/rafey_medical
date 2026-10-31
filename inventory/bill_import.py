"""Automatic bill-line suggestions from structured distributor bills.

Distributors send order files as CSV or Excel. Instead of typing every line by
hand, the app reads the file's rows, matches known header names (with aliases
for the common Indian pharmacy software exports, e.g. D-Plus Life "M_Medica"),
and creates draft bill lines plus any item that is not in the item master yet.

Everything stays a draft: no stock changes and nothing is trusted until the
staff checks the lines and confirms the bill.
"""

from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path

from .models import parse_expiry

STRIP_SPEC = re.compile(r"^(\d+)\s*[SC](?![A-Z])")
STRIPPED_BOX_SPEC = re.compile(r"^(\d+)\s*X\s*(\d+)$")
INVALID_DECIMAL = Decimal("-1")
@dataclass
class SuggestedLine:
    """One bill line produced from a file row, before staff review."""

    product_name: str
    manufacturer_name: str
    pieces_per_strip: int
    strips_per_pack: int
    mrp: Decimal
    rate: Decimal
    batch_no: str
    expiry_date: date
    quantity: int
    free_quantity: int
    note: str
    package_description: str = ""
    pack_kind: str = ""
    matched_existing_item: bool = False


@dataclass
class SuggestionResult:
    lines: list[SuggestedLine] = field(default_factory=list)
    items_created: int = 0
    skipped_non_sale: int = 0
    skipped_invalid: int = 0
    skipped_duplicate: int = 0

    @property
    def total(self) -> int:
        return len(self.lines)

    def skips_text(self) -> str:
        parts = []
        for label, count in (
            ("non-sale", self.skipped_non_sale),
            ("incomplete", self.skipped_invalid),
            ("duplicate", self.skipped_duplicate),
        ):
            if count:
                parts.append(f"{count} {label} row(s)")
        return ", ".join(parts)


#: header aliases, keyed casefolded and whitespace-collapsed
HEADER_ALIASES: dict[str, tuple[str, ...]] = {
    "product": ("productdesc", "product", "item", "itemname", "productname"),
    "manufacturer": ("manufacturer", "manufacturername", "company", "mfgr", "mfg"),
    "pack": ("ppack", "pack", "packing", "packsize", "packspec"),
    "batch": ("batchno", "batch", "batchnumber", "batch_no"),
    "expiry": ("expdate", "expiry", "expirydate", "exp", "exp_date"),
    "qty": ("qty", "quantity"),
    "free": ("free", "freeqty", "freequantity", "free_qty"),
    "rate": ("rate", "ptr", "purchaserate", "rate_p_unit"),
    "mrp": ("mrp", "mrpperstrip", "mrp_per_strip"),
    "type": ("mytype", "type", "rowtype", "transtype", "trantype"),
    "notes": ("remark", "remarks", "notes", "note"),
}

INVOICE_ALIASES: dict[str, tuple[str, ...]] = {
    "invoice_number": ("invno", "invoiceno", "invoicenumber", "invoice", "billno"),
    "invoice_date": ("invdate", "invoicedate", "billdate", "invdt"),
}

REQUIRED_HEADERS = ("product", "batch", "expiry", "qty", "rate", "mrp", "pack")
SALE_TYPES = {"", "sale", "sales"}


def read_bill_meta(uploaded_file) -> dict[str, str]:
    """The distributor's invoice number and date from a structured file."""
    meta: dict[str, str] = {}
    rows = read_tabular_rows(uploaded_file)
    if not rows:
        return meta
    header_keys = list(rows[0].keys())
    fields: dict[str, str] = {}
    for name, aliases in INVOICE_ALIASES.items():
        for key in header_keys:
            if _norm_header(key) in aliases:
                fields[name] = key
                break
    if not fields:
        return meta
    if "invoice_number" in fields:
        number = " ".join(rows[0].get(fields["invoice_number"], "").split())
        if number:
            meta["invoice_number"] = number.upper()[:80]
    if "invoice_date" in fields:
        parsed = parse_bill_date(rows[0].get(fields["invoice_date"], ""))
        if parsed is not None:
            meta["invoice_date"] = parsed
    return meta


def parse_bill_date(text: str) -> date | None:
    for fmt in ("%d/%m/%Y", "%d/%m/%y", "%Y-%m-%d", "%d.%m.%Y"):
        try:
            return datetime.strptime(text.strip(), fmt).date()
        except ValueError:
            continue
    return None


# -- reading rows from a structured file -------------------------------------


def read_tabular_rows(uploaded_file) -> list[dict[str, str]]:
    """Read a CSV/Excel file into ``{header: value}`` dicts (all strings)."""
    uploaded_file.seek(0)
    content = uploaded_file.read()
    uploaded_file.seek(0)
    suffix = Path(uploaded_file.name or "").suffix.casefold()

    if suffix == ".csv":
        return _csv_rows(content)
    if suffix == ".xlsx":
        return _xlsx_rows(content)
    if suffix == ".xls":
        return _xls_rows(content)
    return []


def _csv_rows(content: bytes) -> list[dict[str, str]]:
    text = None
    for encoding in ("utf-8-sig", "cp1252"):
        try:
            text = content.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    if text is None:
        return []
    try:
        dialect = csv.Sniffer().sniff(text[:8_192], delimiters=",;\t")
    except csv.Error:
        dialect = csv.get_dialect("excel")
    return _rows_from_iterable(csv.reader(io.StringIO(text), dialect))


def _xlsx_rows(content: bytes) -> list[dict[str, str]]:
    try:
        from openpyxl import load_workbook

        workbook = load_workbook(io.BytesIO(content), read_only=True, data_only=True)
    except Exception:
        return []
    try:
        sheet = workbook.worksheets[0] if workbook.worksheets else None
        if sheet is None:
            return []
        return _rows_from_iterable(sheet.iter_rows(values_only=True))
    finally:
        workbook.close()


def _xls_rows(content: bytes) -> list[dict[str, str]]:
    try:
        import xlrd

        workbook = xlrd.open_workbook(file_contents=content)
    except Exception:
        return []
    sheet = workbook.sheet_by_index(0) if workbook.nsheets else None
    if sheet is None:
        return []
    rows = [sheet.row_values(index) for index in range(sheet.nrows)]
    return _rows_from_iterable(iter(rows))


def _rows_from_iterable(rows) -> list[dict[str, str]]:
    """Turn (header row, data rows...) into normalized string dictionaries."""
    for header in rows:
        cells = [_norm_header(cell) for cell in header]
        known = sum(cell in HEADER_ALIASES for cell in cells)
        if known >= max(1, len(REQUIRED_HEADERS) - 2):
            data = []
            for row in rows:
                values = ["" if cell is None else str(cell).strip() for cell in row]
                if not any(values):
                    continue
                row_dict = dict(zip(cells, values, strict=False))
                data.append(row_dict)
            return data
    return []


def _norm_header(cell) -> str:
    return " ".join(str(cell or "").split()).casefold()


# -- field helpers -------------------------------------------------------------


def parse_pack_spec(spec: str) -> tuple[int, int, str]:
    """``15S`` → (15, 1, "S"); ``1X10`` → (10, 1, ""); ``15Ml`` → (1, 1, "")."""
    spec = " ".join(spec.split())
    upper = spec.upper()
    box = STRIPPED_BOX_SPEC.match(upper)
    if box:
        strips, pieces = int(box.group(1)), int(box.group(2))
        if 1 <= pieces <= 1000:
            return pieces, strips, ""
        return 1, max(1, strips), ""
    letter = ""
    strip = STRIP_SPEC.match(upper)
    if strip:
        pieces = int(strip.group(1))
        if 1 <= pieces <= 1000:
            letter = upper[spec.rfind(str(pieces)) + len(str(pieces)):][:1] or ""
            return pieces, 1, letter
    return 1, 1, ""


def parse_expiry_day(text: str) -> date | None:
    """``31/03/2028`` (or ``03/2028``) → first day of that month."""
    text = (text or "").strip()
    for fmt in ("%d/%m/%Y", "%d/%m/%y", "%Y-%m-%d", "%d-%b-%Y", "%d.%m.%Y"):
        try:
            return datetime.strptime(text, fmt).date().replace(day=1)
        except ValueError:
            continue
    try:
        return parse_expiry(text)
    except ValueError:
        return None


def _decimal(text: str) -> Decimal | None:
    try:
        amount = Decimal(text.strip())
    except (InvalidOperation, ValueError):
        return None
    return amount if amount >= 0 else None


def _int(text: str) -> int | None:
    try:
        return int(float(text.strip() or "0"))
    except (ValueError, TypeError):
        return None


def clean_product_name(name: str) -> str:
    """Their software suffixes some names with ``##``; that is not the name."""
    return " ".join(name.split()).removesuffix("##").strip()


# -- suggestion --------------------------------------------------------------


def suggest_lines(rows: list[dict[str, str]]) -> SuggestionResult | None:
    """Map file rows to bill lines. ``None`` when headers are not importable."""
    fields = _resolve_fields(rows)
    if fields is None:
        return None

    get = lambda row, key: row.get(fields[key], "")  # noqa: E731
    result = SuggestionResult()
    seen: set[tuple] = set()

    for row in rows:
        row_type = get(row, "type")
        if row_type.casefold() not in SALE_TYPES:
            result.skipped_non_sale += 1
            continue

        name = clean_product_name(get(row, "product"))
        batch_no = " ".join(get(row, "batch").split())[:60]
        expiry_date = parse_expiry_day(get(row, "expiry"))
        rate = _decimal(get(row, "rate"))
        mrp = _decimal(get(row, "mrp"))
        quantity = _int(get(row, "qty"))
        free_quantity = _int(get(row, "free")) or 0
        pack_spec = " ".join(get(row, "pack").split())
        pieces_per_strip, strips_per_pack, pack_kind = parse_pack_spec(pack_spec)

        if (
            not name
            or not batch_no
            or quantity is None
            or quantity <= 0
            or expiry_date is None
            or rate is None
            or mrp is None
        ):
            result.skipped_invalid += 1
            continue

        key = (name.casefold(), batch_no, expiry_date, quantity, free_quantity, rate)
        if key in seen:
            result.skipped_duplicate += 1
            continue
        seen.add(key)

        notes = []
        if free_quantity:
            notes.append(f"Includes {free_quantity} free")
        remark = get(row, "notes")
        if remark:
            notes.append(remark)
        result.lines.append(
            SuggestedLine(
                product_name=" ".join(name.split())[:160],
                manufacturer_name=" ".join(get(row, "manufacturer").split())[:120],
                pieces_per_strip=pieces_per_strip,
                strips_per_pack=strips_per_pack,
                mrp=mrp,
                rate=rate,
                batch_no=batch_no,
                expiry_date=expiry_date,
                quantity=quantity + free_quantity,
                free_quantity=free_quantity,
                note="Imported from file" + (" — " + "; ".join(notes) if notes else ""),
                package_description=pack_spec[:120],
                pack_kind=pack_kind,
            )
        )
    return result


def _resolve_fields(rows: list[dict[str, str]]) -> dict[str, str] | None:
    if not rows:
        return None
    header_keys = list(rows[0].keys())
    fields: dict[str, str] = {}
    for name, aliases in HEADER_ALIASES.items():
        for key in header_keys:
            if _norm_header(key) in aliases:
                fields[name] = key
                break
    if all(required in fields for required in REQUIRED_HEADERS):
        return fields
    return None
