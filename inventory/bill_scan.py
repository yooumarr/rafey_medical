"""Read the item table out of distributor bill PDFs using word positions.

Bills printed by pharmacy software (not scans of paper) carry a text layer.
The table's header row anchors each column's x-position; every item row's
words are bucketed into those columns, and rows are grouped by their printed
y-position (the columns of one row sit within about a point of each other).
The extracted rows reuse the paste-import mapping flow, so staff always
confirms the columns before lines are created.
"""

from __future__ import annotations

import re

import pymupdf

from .bill_import import parse_expiry_day, parse_recovery_expiry

#: Every header word maps through this alias registry; unknown header words
#: ("CODE", garbled OCR) become plain fences.
DEEP_HEADER_ALIASES: dict[str, tuple[str, ...]] = {
    "product": ("product", "description", "desc", "item", "medicine", "name"),
    "pack": ("pack", "packsize", "ppack"),
    "mfg": ("mfg", "mfr", "manufacturer", "company", "brand"),
    "batch": ("batch", "lot"),
    "expiry": ("exp", "expiry", "usebefore"),
    "qty": ("qty", "quantity", "pcs", "nos"),
    "free": ("free", "freeqty"),
    "rate": ("rate", "ptr"),
    "mrp": ("mrp",),
    "hsn": ("hsn", "hsncode", "hsnsac"),
    "loc": ("loc", "loca"),
}


def _deep_header_kind(token: str) -> str | None:
    cleaned = re.sub(r"[^a-z0-9]", "", token.casefold())
    if not cleaned:
        return None
    for kind, aliases in DEEP_HEADER_ALIASES.items():
        if cleaned in aliases:
            return kind
    return None

#: header tokens → canonical column, matched casefolded after trimming dots.
#: ``bound`` entries only serve as column boundaries (their data is ignored);
#: ``data`` entries produce a cell in the extracted rows.
ANCHOR_COLUMNS: list[tuple[str, str, frozenset[str]]] = [
    ("hsn", "bound", frozenset({"hsn", "hsn/sac", "hsnsac"})),
    ("pack", "data", frozenset({"pack", "packsize", "ppack"})),
    # DPL's MFG column is a numeric/short code, not the company name.
    ("mfg", "bound", frozenset({"mfg", "mfr", "manufacturer", "company"})),
    ("expiry", "data", frozenset({"exp", "expiry", "expdate", "usebefore"})),
    ("batch", "data", frozenset({"batch", "batchno", "lot", "batch no", "batchno."})),
    ("qty", "data", frozenset({"qty", "quantity", "pcs"})),
    ("free", "bound", frozenset({"free", "freeqty", "freepcs"})),
    ("disc", "bound", frozenset({"disc", "discount", "disc%", "td", "dis"})),
    ("loc", "data", frozenset({"loc", "loca", "locn"})),
    ("mrp", "data", frozenset({"mrp"})),
    ("rate", "data", frozenset({"rate", "ptr"})),
    ("amount", "bound", frozenset({"amount", "amnt", "value", "amount(incl"})),
    ("taxable", "bound", frozenset({"taxable"})),
    ("gst", "bound", frozenset({"gst", "cgst", "sgst", "igst", "igstper", "cst"})),
    ("total", "bound", frozenset({"total", "total amt"})),
]
ANCHORS: tuple[tuple[str, frozenset[str]], ...] = tuple(
    (kind, aliases) for kind, _use, aliases in ANCHOR_COLUMNS
)
DATA_KINDS = {kind for kind, use, _aliases in ANCHOR_COLUMNS if use == "data"}
DATA_ORDER = [
    kind for kind in (
        "product",
        "pack",
        "mfg",
        "batch",
        "expiry",
        "qty",
        "loc",
        "rate",
        "mrp",
    )
    if kind in DATA_KINDS or kind == "product"
]

#: a bill table must anchor expiry + batch + quantity plus a rate or an MRP
IMPORTANCE_KINDS = {"expiry", "batch"}
MIN_ANCHOR_KINDS = 4
ROW_CLUSTER_TOLERANCE = 3.5  # points; within-row column baselines stay ≤1pt

#: synthetic header names per canonical (data) column; alias-known so the
#: review screen can prefill the mapping without questions on known layouts
COLUMN_HEADERS: list[tuple[str, str]] = [
    ("product", "Item name"),
    ("pack", "Pack size"),
    ("mfg", "Company"),
    ("batch", "Batch no."),
    ("expiry", "Expiry"),
    ("qty", "Quantity"),
    ("rate", "Purchase rate"),
    ("mrp", "MRP"),
    ("loc", "Loc"),
]


def _anchor_kind(token: str) -> str | None:
    cleaned = re.sub(r"[^a-z0-9]", "", token.casefold())
    if not cleaned:
        return None
    for kind, aliases in ANCHORS:
        if cleaned in aliases:
            return kind
    return None


def extract_pdf_rows(uploaded_file) -> list[list[str]] | None:
    """Pull candidate item rows (canonical order) out of a bill PDF.

    Row order follows :data:`COLUMN_HEADERS`. Returns ``None`` when the file
    is not a text-layer PDF or no table with the expected headers is found.
    """
    uploaded_file.seek(0)
    content = uploaded_file.read(15 * 1024 * 1024 + 1)
    uploaded_file.seek(0)
    if not content.startswith(b"%PDF-"):
        return None

    try:
        document = pymupdf.open(stream=content, filetype="pdf")
    except (pymupdf.FileDataError, RuntimeError):
        return None

    with document:
        for page in document:
            rows = _rows_from_page(page)
            if rows:
                return rows
    return None


def pdf_bill_meta(uploaded_file) -> dict[str, object]:
    """Read invoice number/date from a software-printed PDF when present."""
    uploaded_file.seek(0)
    content = uploaded_file.read(15 * 1024 * 1024 + 1)
    uploaded_file.seek(0)
    if not content.startswith(b"%PDF-"):
        return {}
    try:
        document = pymupdf.open(stream=content, filetype="pdf")
    except (pymupdf.FileDataError, RuntimeError):
        return {}
    with document:
        text = "\n".join(page.get_text() for page in document)
    import re
    from datetime import datetime

    meta: dict[str, object] = {}
    number_match = re.search(
        r"(?:invoice\s*(?:no|number)|inv\s*no)\s*[:#.-]?\s*([A-Z0-9][A-Z0-9/-]+)",
        text,
        re.IGNORECASE,
    )
    if number_match:
        meta["invoice_number"] = number_match.group(1).strip().upper()[:80]
    date_match = re.search(
        r"(?:inv\s*date|invoice\s*date|date)\s*[:#.-]?\s*(\d{1,2}[/-]\d{1,2}[/-]\d{2,4})",
        text,
        re.IGNORECASE,
    )
    if date_match:
        raw = date_match.group(1)
        for fmt in ("%d/%m/%Y", "%d-%m-%Y", "%d/%m/%y", "%d-%m-%y"):
            try:
                meta["invoice_date"] = datetime.strptime(raw, fmt).date()
                break
            except ValueError:
                continue
    return meta


def _rows_from_page(page) -> list[list[str]] | None:
    return _rows_from_words(page.get_text("words"), page.rect.width)


def ocr_rows_from_boxes(
    boxes: list[tuple[float, float, float, float, str]],
) -> list[list[str]] | None:
    """Item rows from Tesseract word boxes of a photographed bill."""
    if len(boxes) < 20:
        return None
    rows = _rows_from_ocr_words(boxes)
    if not rows:
        rows = _rows_from_words(boxes, max((b[2] for b in boxes), default=0))
    return rows


def _estimate_slope(words: list) -> float:
    """Least-squares slope of word top-y against x (0.0 for wild values)."""
    if len(words) < 2:
        return 0.0
    xs = [(w[0] + w[2]) / 2 for w in words]
    ys = [w[1] for w in words]
    n = len(xs)
    mean_x = sum(xs) / n
    mean_y = sum(ys) / n
    denominator = sum((x - mean_x) ** 2 for x in xs)
    if denominator == 0:
        return 0.0
    slope = sum((x - mean_x) * (y - mean_y) for x, y in zip(xs, ys, strict=False)) / denominator
    if abs(slope) > 0.5:  # photographs rotated ~90° are handled elsewhere
        return 0.0
    return slope


def _row_clusters(words: list, tolerance: float):
    clusters = []
    current: list = []
    for word in words:
        if current and word[1] - current[-1][1] <= tolerance:
            current.append(word)
        else:
            if current:
                clusters.append(current)
            current = [word]
    if current:
        clusters.append(current)
    return [sorted(cluster, key=lambda w: w[0]) for cluster in clusters]


def _rows_from_ocr_words(
    boxes: list[tuple[float, float, float, float, str]],
) -> list[list[str]] | None:
    """Row extraction tuned for photographed bills (skewed, uneven ink).

    Uses every word of the header row as a column fence (unlike the PDF
    path's known-anchor spans), merges adjacent header words of the same
    kind ("PRODUCT DESCRIPTION" → one product span), treats unknown header
    words as plain fences, and corrects the small printing/photo skew by
    re-clustering on slope-corrected y. Quantity falls back to a lone
    integer at the end of the item name when a QTY column wasn't read.
    """
    if len(boxes) < 15:
        return None

    heights = sorted(box[3] - box[1] for box in boxes)
    median_height = heights[len(heights) // 2] or 1.0
    tolerance = max(2.5, 0.6 * median_height)

    words = sorted(boxes, key=lambda w: w[1])
    clusters = _row_clusters(words, tolerance)

    # The header line anchors the most known column names; the item header
    # needs batch + expiry plus a price column to be trusted.
    def kinds_of(cluster) -> set[str]:
        return {
            _anchor_kind(word[4]) or _deep_header_kind(word[4])
            for word in cluster
            if _anchor_kind(word[4]) or _deep_header_kind(word[4])
        }

    best_index = None
    best_kinds: set[str] = set()
    for index, cluster in enumerate(clusters):
        kinds = kinds_of(cluster)
        if {"batch", "expiry"}.issubset(kinds) and {"rate", "mrp"} & kinds and (
            len(kinds) > len(best_kinds)
        ):
            best_kinds = kinds
            best_index = index
    if best_index is None:
        return None

    # Hand-held photos are slightly sloped: a straight bill row drifts
    # vertically across the page, splitting it into pieces that never carry
    # all columns. Estimate the slope from the header row; if levelling
    # survives, use the corrected clustering — otherwise keep the original.
    slope = _estimate_slope(clusters[best_index])
    if abs(slope) > 1e-6:
        header_texts = {word[4] for word in clusters[best_index]}
        leveled = sorted(
            (
                (word[0], word[1] - slope * word[0], word[2], word[3] - slope * word[0], word[4])
                for word in words
            ),
            key=lambda w: w[1],
        )
        leveled_clusters = _row_clusters(leveled, tolerance)
        for index, cluster in enumerate(leveled_clusters):
            if len(header_texts & {word[4] for word in cluster}) >= max(
                2, len(header_texts) // 2
            ):
                clusters = leveled_clusters
                best_index = index
                best_kinds = kinds_of(cluster)
                break
    if "rate" not in best_kinds and "mrp" not in best_kinds:
        return None

    # Spans from every header word, x-ordered; same-kind runs merge.
    spans: list[tuple[float, float, str]] = []
    for word in clusters[best_index]:
        x0, x1 = word[0], word[2]
        kind = _anchor_kind(word[4]) or _deep_header_kind(word[4])
        if spans and spans[-1][2] == kind and kind is not None:
            spans[-1] = (spans[-1][0], x1, kind)
            continue
        spans.append((x0, x1, kind))
    # Drop unknown fences whose span contains a known one entirely.
    spans = [(x0, x1, kind) for x0, x1, kind in spans if kind is not None]

    rows: list[list[str]] = []
    for cluster in clusters[best_index + 1:]:
        buckets: dict[str, list[str]] = {kind: [] for _x0, _x1, kind in spans}
        product_words: list[str] = []
        for word in cluster:
            centre = (word[0] + word[2]) / 2
            best_span = None
            best_distance = None
            for x0, x1, kind in spans:
                distance = min(abs(centre - x0), abs(centre - x1))
                if x0 - 2 <= centre <= x1 + 2:
                    distance = 0
                if best_distance is None or distance < best_distance:
                    best_distance = distance
                    best_span = (x0, x1, kind)
            if best_span is None:
                continue
            _x0, _x1, kind = best_span
            if kind is None:
                continue  # unknown fence: not data we can trust
            word_text = word[4]
            if kind == "product":
                product_words.append(word_text)
            elif kind == "hsn":
                # HSN codes are almost all digits and sit under the HSN
                # header; the item name continues past that column.
                if not _mostly_digits(word_text):
                    product_words.append(word_text)
            else:
                buckets[kind].append(word_text)

        batch = " ".join(buckets.get("batch", []))
        expiry = " ".join(buckets.get("expiry", []))
        qty = " ".join(buckets.get("qty", []))
        # Photographed dot-matrix fonts wobble: keep only rows whose expiry
        # actually parses (totals/signature rows never do) and whose batch
        # looks like a batch code, not a decimal amount.
        if not batch or "." in batch or not expiry:
            continue  # header repeats, totals rows, signatures, page numbers
        if parse_expiry_day(expiry) is None and parse_recovery_expiry(expiry) is None:
            continue

        if not any(char.isdigit() for char in qty):
            moved = _move_trailing_int(product_words)  # "ULTRA BRITE OINT 1"
            if moved is not None:
                qty = moved
        # An unreadable quantity is filled by the import service (qty 1 plus
        # a warning note); the review screen catches anything wrong.

        rows.append([
            " ".join(product_words),
            " ".join(buckets.get("pack", [])),
            " ".join(buckets.get("mfg", [])),
            batch,
            expiry,
            qty,
            " ".join(buckets.get("rate", [])),
            " ".join(buckets.get("mrp", [])),
            " ".join(buckets.get("loc", [])),
        ])
    return rows or None


def _move_trailing_int(product_words: list[str]) -> str | None:
    """Qty fallback: the trailing lone integer of "ULTRA BRITE OINT 1"."""
    if len(product_words) < 2:
        return None
    tail = product_words[-1]
    if re.fullmatch(r"\d{1,3}", tail):
        product_words.pop()
        return tail
    return None


def _mostly_digits(text: str) -> bool:
    """True for HSN-code-like words (``3004``, ``©8004``), false for names."""
    cleaned = re.sub(r"[^A-Za-z0-9]", "", text)
    if not cleaned:
        return False
    return sum(char.isdigit() for char in cleaned) / len(cleaned) >= 0.6


def _rows_from_words(words: list, page_width: float) -> list[list[str]] | None:
    if len(words) < 20:
        return None

    # Group words whose baselines sit within tolerance of each other: the
    # printed columns of one table row stay within ~1 vertical point.
    words = sorted(words, key=lambda w: w[1])
    clusters: list[list] = []
    for word in words:
        if clusters and word[1] - clusters[-1][-1][1] <= ROW_CLUSTER_TOLERANCE:
            clusters[-1].append(word)
        else:
            clusters.append([word])

    # The header line anchors the most known column names.
    best_index = None
    best_anchors: dict[str, tuple[float, float]] = {}
    for index, cluster in enumerate(clusters):
        seen: dict[str, tuple[float, float]] = {}
        for word in cluster:
            kind = _anchor_kind(word[4])
            if kind:
                x0, x1 = word[0], word[2]
                if kind in seen:
                    seen[kind] = (min(seen[kind][0], x0), max(seen[kind][1], x1))
                else:
                    seen[kind] = (x0, x1)
        if IMPORTANCE_KINDS.issubset(seen) and (
            best_anchors is None or len(seen) > len(best_anchors)
        ):
            best_anchors = seen
            best_index = index
    if best_index is None:
        return None
    if "rate" not in best_anchors and "mrp" not in best_anchors:
        return None
    if len(best_anchors) < MIN_ANCHOR_KINDS:
        return None

    anchors = sorted(
        [(kind, x0, x1) for kind, (x0, x1) in best_anchors.items()],
        key=lambda a: a[1],
    )
    # Word ranges: each column owns the space from its header to the next one.
    column_of: list[tuple[str, float, float]] = []
    for index, (kind, x0, _x1) in enumerate(anchors):
        left = max(0, x0 - 6)
        right = (
            max(left + 1, anchors[index + 1][1] - 6)
            if index + 1 < len(anchors)
            else page_width
        )
        column_of.append((kind, left, right))
    use = DATA_KINDS

    # Where the item-name column begins. The HSN header word's own span
    # (plus a small margin) is the only region where digit-dominant words are
    # HSN codes; the item names start at the product header's x0.
    hsn_code_right = None
    product_start = None
    for word in clusters[best_index]:
        cleaned = word[4].strip(". ").casefold()
        if cleaned.startswith("hsn") and hsn_code_right is None:
            hsn_code_right = word[2] + 4
            continue
        if cleaned in {"product", "description", "item"}:
            product_start = (
                word[0]
                if product_start is None
                else min(product_start, word[0])
            )
            product_start -= 4
            break
    hsn_code_right = min(hsn_code_right, product_start) if product_start is not None else None

    rows: list[list[str]] = []
    for cluster in clusters[best_index + 1:]:
        buckets: dict[str, list[str]] = {kind: [] for kind in use}
        product_words: list[str] = []
        for word in cluster:
            centre = (word[0] + word[2]) / 2
            placed = False
            for kind, left, right in column_of:
                if left <= centre < right:
                    placed = True
                    if kind in use:
                        buckets[kind].append(word[4])
                    elif kind == "hsn":
                        # Digit-dominant words inside the narrow HSN header
                        # span are HSN codes; the item name continues past
                        # that column.
                        if not (
                            _mostly_digits(word[4]) and word[2] <= hsn_code_right
                        ):
                            product_words.append(word[4])
                    break
            if placed:
                continue
            if product_start is not None and centre >= product_start:
                product_words.append(word[4])
            elif product_start is None and centre < anchors[0][1]:
                product_words.append(word[4])

        batch = " ".join(buckets.get("batch", []))
        qty = " ".join(buckets.get("qty", []))
        if not batch or not any(char.isdigit() for char in qty):
            continue  # header repeats, totals rows, signatures, page numbers

        rows.append([
            " ".join(product_words),
            " ".join(buckets.get("pack", [])),
            " ".join(buckets.get("mfg", [])),
            batch,
            " ".join(buckets.get("expiry", [])),
            qty,
            " ".join(buckets.get("rate", [])),
            " ".join(buckets.get("mrp", [])),
            " ".join(buckets.get("loc", [])),
        ])
    return rows or None


def rows_to_paste_text(rows: list[list[str]] | None) -> tuple[str, list[str]] | None:
    """Rows as tab-joined text plus the synthetic header line.

    Only columns that carry data are included. The synthetic header names are
    alias-known, so ``guess_paste_columns`` can prefill the mapping without
    questions on known layouts.
    """
    if not rows:
        return None
    used = [
        index
        for index in range(len(COLUMN_HEADERS))
        if any(row[index] for row in rows)
    ]
    if not used:
        return None
    header = [COLUMN_HEADERS[index][1] for index in used]
    lines = ["\t".join(header)]
    for row in rows:
        lines.append("\t".join(row[index] for index in used))
    return "\n".join(lines), header


def pdf_paste_text(uploaded_file) -> tuple[str, list[str]] | None:
    """Rows of a software-printed PDF, as tab-joined text plus header."""
    return rows_to_paste_text(extract_pdf_rows(uploaded_file))


def ocr_paste_text(uploaded_file) -> tuple[str, list[str]] | None:
    """Rows of a photographed bill, read with OCR, as text plus header.

    Tries several preprocessing variants (plain, contrast, threshold) and
    returns the first one whose word boxes yield a readable item table.
    Raises ``OcrNotAvailable`` when Tesseract is not installed on this
    computer.
    """
    from .ocr import OcrNotAvailable, ocr_bill_variants

    try:
        variants = ocr_bill_variants(uploaded_file)
    except OcrNotAvailable:
        raise
    for _name, _text, boxes in variants:
        for extractor in (_rows_from_ocr_words,):
            rows = extractor(boxes)
            if rows:
                paste = rows_to_paste_text(rows)
                if paste:
                    return paste
    return None
