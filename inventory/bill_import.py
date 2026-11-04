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

from catalog.models import Product

from .models import parse_expiry

STRIP_SPEC = re.compile(r"^(\d+)\s*[SC](?![A-Z])")
STRIPPED_BOX_SPEC = re.compile(r"^(\d+)\s*X\s*(\d+)$")
SIZE_SPEC = re.compile(r"^(\d+(?:\.\d+)?)\s*(ML|L|GM|G|MDI|KG)\b")
INVALID_DECIMAL = Decimal("-1")

PASTE_FIELDS = (
    "product",
    "manufacturer",
    "pack",
    "batch",
    "expiry",
    "qty",
    "free",
    "rate",
    "mrp",
    "notes",
)

PASTE_FIELD_LABELS = {
    "product": "Item name",
    "manufacturer": "Company",
    "pack": "Pack / size",
    "batch": "Batch no.",
    "expiry": "Expiry",
    "qty": "Quantity",
    "free": "Free quantity",
    "rate": "Purchase rate",
    "mrp": "MRP",
    "notes": "Remark",
}

PASTE_REQUIRED = ("product", "batch", "expiry", "qty", "rate", "mrp")

@dataclass
class SuggestedLine:
    """One bill line produced from a file row, before staff review."""

    product_name: str
    manufacturer_name: str
    pieces_per_strip: int
    mrp: Decimal
    rate: Decimal
    batch_no: str
    expiry_date: date
    quantity: int
    free_quantity: int
    note: str
    size: str = ""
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
    "product": (
        "productdesc",
        "product",
        "item",
        "itemname",
        "productname",
        "medicine name",
        "medicine",
        "description",
        "product description",
        "item name",
    ),
    "manufacturer": (
        "manufacturer",
        "manufacturername",
        "company",
        "mfgr",
        "mfg",
    ),
    "pack": (
        "ppack",
        "pack",
        "packing",
        "packsize",
        "packspec",
        "pack size",
        "size",
    ),
    "batch": (
        "batchno",
        "batch",
        "batchnumber",
        "batch_no",
        "batch no",
        "batch no.",
        "lot",
        "lot no",
        "lotno",
    ),
    "expiry": (
        "expdate",
        "expiry",
        "expirydate",
        "exp",
        "exp_date",
        "expiry date",
        "use before",
        "usebefore",
        "use before date",
        "use by",
    ),
    "qty": ("qty", "quantity", "pcs", "pieces", "nos"),
    "free": ("free", "freeqty", "freequantity", "free_qty", "free quantity"),
    "rate": ("rate", "ptr", "purchaserate", "rate_p_unit", "purchase rate"),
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


# -- pasted rows (any distributor file the user can copy out of) --------------

MAX_PASTE_ROWS = 500
MAX_PASTE_COLUMNS = 24
PREVIEW_ROWS = 5


def parse_pasted_rows(text: str) -> tuple[list[list[str]], bool]:
    """Split pasted text into rows. Sniffs tab / comma / semicolon columns.

    Returns the rows (trimmed to the first :data:`MAX_PASTE_ROWS`) and whether
    the first row looks like a header row of known column names.
    """
    lines = [
        line
        for line in (text or "").replace("\r", "\n").split("\n")
        if line.strip()
    ][:MAX_PASTE_ROWS]
    if not lines:
        return [], False

    sample = "\n".join(lines[:20])
    counts = {
        "\t": sample.count("\t"),
        ",": sample.count(","),
        ";": sample.count(";"),
    }
    delimiter, best = "", max(counts.items(), key=lambda pair: pair[1])
    if best[1] > 0:
        delimiter = best[0]
    rows: list[list[str]] = []
    if delimiter:
        for line in lines:
            cells = [cell.strip() for cell in line.split(delimiter)]
            if any(cell for cell in cells):
                rows.append(cells[:MAX_PASTE_COLUMNS])
    else:
        # No consistent character column: fall back to 2+ spaces.
        for line in lines:
            cells = [cell.strip() for cell in re.split(r"\s{2,}", line)]
            if any(cell for cell in cells):
                rows.append(cells[:MAX_PASTE_COLUMNS])

    header = rows[0] if rows else []
    known = sum(
        1
        for aliases in HEADER_ALIASES.values()
        if any(" ".join(cell.split()).casefold() in aliases for cell in header)
    )
    return rows, known >= 3


def parse_paste_value(field: str, raw: str, product_name: str = ""):
    """Turn one pasted cell into the value a SuggestedLine needs.

    Returns ``(ok, value)`` — ``value`` may be ``None`` for optional cells.
    """
    raw = (raw or "").strip()
    if field == "product":
        return True, clean_product_name(raw)
    if field == "batch":
        return True, " ".join(raw.split())[:60]
    if field == "expiry":
        return True, parse_expiry_day(raw)
    if field in {"rate", "mrp"}:
        return True, _decimal(raw)
    if field == "qty":
        return _int(raw), (_int(raw) if _int(raw) else None)
    if field == "free":
        return True, _int(raw) or 0
    if field == "manufacturer":
        return True, " ".join(raw.split())[:120]
    if field == "pack":
        pieces, kind = parse_pack_spec(raw)
        if pieces > 1:
            return True, (pieces, kind, "")
        size = _sized_pack_text(raw)
        return True, (1, "", size)
    if field == "notes":
        return True, raw[:200]
    return True, raw


def _sized_pack_text(spec: str) -> str:
    """``100 ml`` / ``15.5 gm`` / ``120 mdi`` → ``100Ml`` / ``15.5Gm`` / ``120Mdi``."""
    match = SIZE_SPEC.match(" ".join(spec.split()).upper())
    if not match:
        return ""
    number = match.group(1)
    unit = match.group(2)
    return f"{number}{unit.capitalize().replace('GM', 'Gm').replace('ML', 'Ml').replace('MDI', 'Mdi')}"


def parse_pack_or_size(spec: str) -> tuple[int, str, str]:
    """Pasted pack cell → (pieces per strip, ``S``/``C`` kind, size text).

    ``15S`` → (15, "S", "") · ``1X10`` → (10, "", "") · ``100 ml`` →
    (1, "", "100Ml") · anything unrecognised keeps its text as the size.
    """
    spec = " ".join((spec or "").split())
    if not spec:
        return 1, "", ""
    pieces, kind = parse_pack_spec(spec)
    if pieces > 1:
        return pieces, kind, ""
    return 1, "", _sized_pack_text(spec) or spec


def _pieces_for_unknown_pack(name: str, default_pieces: int) -> int:
    """Rows without a size cell: liquids (SYRUP/SYP/ML…) sell whole units;
    anything else is assumed to be the shop's usual strip size."""
    detected = Product.detect_form(name)
    if detected in {Product.Form.SYRUP, Product.Form.CREAM, Product.Form.POWDER}:
        return 1
    return default_pieces


def guess_paste_columns(header: list[str]) -> dict[str, int]:
    """Map known header names to column indexes for a pasted table."""
    mapping: dict[str, int] = {}
    for field_name, aliases in HEADER_ALIASES.items():
        for index, cell in enumerate(header):
            if " ".join(cell.split()).casefold() in aliases:
                mapping[field_name] = index
                break
    return mapping


def suggest_lines_from_paste(
    rows: list[list[str]],
    mapping: dict,
    has_header: bool,
    default_pieces: int = 10,
    default_qty: int | None = None,
):
    """Build bill-line suggestions from mapped pasted columns.

    Rows without a pack/size value are assumed to be the shop's usual strip
    (``default_pieces`` pieces per strip) so a tablet still sells per strip.
    ``default_qty`` (used by photographed-bill OCR) substitutes quantity 1
    with a visible warning when OCR missed the Quantity column entirely.
    """
    result = SuggestionResult()
    data_rows = rows[1:] if has_header else rows
    seen: set[tuple] = set()

    def cell(row: list[str], field_name: str) -> str:
        index = mapping.get(field_name)
        if index is None or index >= len(row):
            return ""
        return row[index]

    for row in data_rows:
        name = clean_product_name(cell(row, "product"))
        batch_no = " ".join(cell(row, "batch").split())[:60]
        expiry_text = cell(row, "expiry")
        expiry_date = parse_expiry_day(expiry_text)
        if expiry_date is None:
            expiry_date = parse_recovery_expiry(expiry_text)
        rate = _decimal(_leading_token(cell(row, "rate")))
        mrp = _decimal(_leading_token(cell(row, "mrp"))) or rate
        quantity = _int(_leading_token(cell(row, "qty")))
        free_quantity = _int(_leading_token(cell(row, "free"))) or 0
        qty_assumed = False
        # OCR sometimes shows an empty quantity cell (0 = unreadable); a
        # photographed bill import then assumes quantity 1 with a warning.
        if default_qty is not None and not quantity:
            quantity = default_qty
            qty_assumed = True
        pack_cell = " ".join(cell(row, "pack").split())
        pieces_per_strip, pack_kind, size = parse_pack_or_size(pack_cell)
        if not pack_cell:
            size = ""
            pieces_per_strip = _pieces_for_unknown_pack(name, default_pieces)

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

        notes = ["Pasted from the distributor bill"]
        if free_quantity:
            notes.append(f"Includes {free_quantity} free")
        if qty_assumed:
            notes.append(
                "Quantity was not readable on the bill — assumed 1, please "
                "check and correct"
            )
        remark = cell(row, "notes")
        if remark:
            notes.append(remark[:120])
        result.lines.append(
            SuggestedLine(
                product_name=name[:160],
                manufacturer_name=" ".join(cell(row, "manufacturer").split())[:120],
                pieces_per_strip=pieces_per_strip,
                mrp=mrp,
                rate=rate,
                batch_no=batch_no,
                expiry_date=expiry_date,
                quantity=quantity + free_quantity,
                free_quantity=free_quantity,
                note="Imported from file — " + "; ".join(notes),
                size=size[:120],
                pack_kind=pack_kind,
            )
        )
    return result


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


def parse_pack_spec(spec: str) -> tuple[int, str]:
    """``15S`` → (15, "S"); ``1X10`` → (10, ""); ``100Ml`` → (1, "")."""
    spec = " ".join(spec.split())
    upper = spec.upper()
    box = STRIPPED_BOX_SPEC.match(upper)
    if box:
        _strips, pieces = int(box.group(1)), int(box.group(2))
        if 1 <= pieces <= 1000:
            return pieces, ""
        return 1, ""
    letter = ""
    strip = STRIP_SPEC.match(upper)
    if strip:
        pieces = int(strip.group(1))
        if 1 <= pieces <= 1000:
            letter = upper[-1] if upper[-1] in "SC" else ""
            return pieces, letter
    return 1, ""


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


def parse_recovery_expiry(text):
    """``12727`` → 2027-12-01: a mis-OCR'd ``12/27`` missing its slash.

    Only fires on exactly five digits whose first two read as a month and
    whose last two as a plausible year.
    """
    import re

    if not re.fullmatch(r"\d{5}", text or ""):
        return None
    month = int(text[:2])
    year = int(text[-2:])
    if 1 <= month <= 12 and year <= 38:
        return date(2000 + year, month, 1)
    return None


def _decimal(text: str) -> Decimal | None:
    try:
        amount = Decimal(text.strip())
    except (InvalidOperation, ValueError):
        return None
    return amount if amount >= 0 else None


def _leading_token(text: str) -> str:
    """OCR often glues neighbouring cells ("``4 55.20``"); keep the first value."""
    return text.strip().split(" ")[0]


def _int(text: str) -> int | None:
    try:
        return int(float(text.strip() or "0"))
    except (ValueError, TypeError):
        return None


def clean_product_name(name: str) -> str:
    """Their software suffixes some names with ``##``; that is not the name."""
    return " ".join(name.split()).lstrip("#").removesuffix("##").strip()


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
        pieces_per_strip, pack_kind = parse_pack_spec(pack_spec)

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
                mrp=mrp,
                rate=rate,
                batch_no=batch_no,
                expiry_date=expiry_date,
                quantity=quantity + free_quantity,
                free_quantity=free_quantity,
                note="Imported from file" + (" — " + "; ".join(notes) if notes else ""),
                size="" if pieces_per_strip > 1 else pack_spec[:120],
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
