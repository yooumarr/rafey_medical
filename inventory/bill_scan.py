"""Read the item table out of distributor bill PDFs using word positions.

Bills printed by pharmacy software (not scans of paper) carry a text layer.
The table's header row anchors each column's x-position; every item row's
words are bucketed into those columns, and rows are grouped by their printed
y-position (the columns of one row sit within about a point of each other).
The extracted rows reuse the paste-import mapping flow, so staff always
confirms the columns before lines are created.
"""

from __future__ import annotations

import pymupdf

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
    ("disc", "bound", frozenset({"disc", "discount", "disc%", "td"})),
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
IMPORTANCE_KINDS = {"expiry", "batch", "qty"}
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
    cleaned = token.strip(". ").casefold()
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
    words = page.get_text("words")
    if len(words) < 20:
        return None

    # Group words whose baselines sit within tolerance of each other: the
    # printed columns of one table row stay within ~1 vertical point.
    words.sort(key=lambda w: w[1])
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
            else page.rect.width
        )
        column_of.append((kind, left, right))
    use = DATA_KINDS

    # Where the item-name column begins: after the HSN column when present.
    hsn_code_right = None
    for word in clusters[best_index]:
        cleaned = word[4].strip(". ").casefold()
        if cleaned.startswith("hsn") and hsn_code_right is None:
            hsn_code_right = word[2] + 4
            break
        if cleaned in {"product", "description", "item"}:
            hsn_code_right = None if hsn_code_right is not None else word[0] - 4
    hsn_range = column_of[0] if column_of and column_of[0][0] == "hsn" else None
    product_start = None
    for word in clusters[best_index]:
        cleaned = word[4].strip(". ").casefold()
        if cleaned.startswith("hsn") and hsn_range is None:
            hsn_range = ("hsn", max(0, word[0] - 6), word[2] + 8)
            break
        if cleaned in {"product", "description", "item"}:
            product_start = (
                word[0]
                if product_start is None
                else min(product_start, word[0])
            )
            if hsn_range is None:
                product_start -= 24
                break

    hsn_code_right = hsn_code_right if hsn_code_right is not None else hsn_range[2]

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
                        # HSN codes are digit-only and sit right under the
                        # HSN header; the item name continues past that column.
                        if not (word[4].isdigit() and centre <= hsn_code_right):
                            product_words.append(word[4])
                    break
            if placed:
                continue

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


    rows: list[list[str]] = []
    for cluster in clusters[best_index + 1:]:
        buckets: dict[str, list[str]] = {kind: [] for kind, _l, _r in column_of}
        product_words: list[str] = []
        for word in cluster:
            centre = (word[0] + word[2]) / 2
            placed = False
            for kind, left, right in column_of:
                if left <= centre < right:
                    buckets[kind].append(word[4])
                    placed = True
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


def pdf_paste_text(uploaded_file) -> tuple[str, list[str]] | None:
    """Rows of the PDF as tab-joined text plus the synthetic header line.

    Only columns that carry data are included. The synthetic header names are
    alias-known, so ``guess_paste_columns`` can prefill the mapping without
    questions on known layouts.
    """
    rows = extract_pdf_rows(uploaded_file)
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
