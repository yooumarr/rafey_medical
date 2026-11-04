"""Validate an uploaded distributor bill file and pull readable rows out of it.

Printed PDFs keep their text layer. Photographs and scanned PDFs are read
with OCR (Tesseract). CSV / Excel bills are flattened to one ``A | B | C``
line per spreadsheet row for the review step.
"""

import csv
import io
from itertools import islice
from pathlib import Path

import pymupdf

MAX_PURCHASE_BILL_FILE_BYTES = 15 * 1024 * 1024
MAX_PURCHASE_BILL_PDF_PAGES = 100
MAX_EXTRACTED_ROWS = 10_000
MAX_EXTRACTED_TEXT_LENGTH = 30_000

#: Below this many real characters a PDF is treated as a scan, not text.
MIN_TEXT_LAYER_CHARS = 40

PDF_MAGIC = b"%PDF-"
JPG_MAGIC = b"\xff\xd8\xff"
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
XLSX_MAGIC = b"PK\x03\x04"
XLS_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"

ACCEPTED_SUFFIXES = {".pdf", ".jpg", ".jpeg", ".png", ".csv", ".xls", ".xlsx"}
ACCEPTED_LABEL = "PDF, photo (JPG/PNG), CSV or Excel file"


def extract_purchase_bill_text(uploaded_file) -> str:
    """Return the text a human can read back while entering bill lines."""
    uploaded_file.seek(0)
    content = uploaded_file.read(MAX_PURCHASE_BILL_FILE_BYTES + 1)
    uploaded_file.seek(0)
    if len(content) > MAX_PURCHASE_BILL_FILE_BYTES:
        raise ValueError("The file must be 15 MB or smaller.")

    suffix = Path(uploaded_file.name or "").suffix.casefold()
    if suffix not in ACCEPTED_SUFFIXES:
        raise ValueError(f"Upload the bill as a {ACCEPTED_LABEL}.")

    magic_by_suffix = {".pdf": PDF_MAGIC, ".xls": XLS_MAGIC, ".xlsx": XLSX_MAGIC}
    if suffix in magic_by_suffix and not content.startswith(magic_by_suffix[suffix]):
        raise ValueError(
            f"The file does not look like a {ACCEPTED_LABEL}. Check the file and try again."
        )
    if suffix in {".jpg", ".jpeg", ".png"} and not (
        content.startswith(JPG_MAGIC) or content.startswith(PNG_MAGIC)
    ):
        raise ValueError(
            f"The file does not look like a {ACCEPTED_LABEL}. Check the file and try again."
        )

    if content.startswith(PDF_MAGIC):
        return _extract_pdf(uploaded_file, content)
    if content.startswith(JPG_MAGIC) or content.startswith(PNG_MAGIC):
        return _extract_photo(uploaded_file)
    if content.startswith(XLSX_MAGIC):
        return _extract_xlsx(content)
    if content.startswith(XLS_MAGIC):
        return _extract_xls(content)
    return _extract_csv(content)


def _extract_pdf(uploaded_file, content: bytes) -> str:
    from .ocr import OcrNotAvailable, ocr_pdf_pages

    try:
        document = pymupdf.open(stream=content, filetype="pdf")
    except (pymupdf.FileDataError, RuntimeError) as exc:
        raise ValueError(
            "This PDF could not be opened. Check the file and try again."
        ) from exc
    with document:
        if document.needs_pass:
            raise ValueError("Password-protected PDFs are not supported.")
        if document.page_count > MAX_PURCHASE_BILL_PDF_PAGES:
            raise ValueError("The PDF must have 100 pages or fewer.")
        text = " ".join(page.get_text() for page in document)

    if len("".join(text.split())) >= MIN_TEXT_LAYER_CHARS:
        return text[:MAX_EXTRACTED_TEXT_LENGTH]

    # A scanned bill: read it with OCR instead.
    try:
        return ocr_pdf_pages(uploaded_file)[:MAX_EXTRACTED_TEXT_LENGTH]
    except OcrNotAvailable as exc:
        raise ValueError(str(exc)) from exc


def _extract_photo(uploaded_file) -> str:
    from .ocr import OcrNotAvailable, ocr_upload_image

    try:
        return ocr_upload_image(uploaded_file)[:MAX_EXTRACTED_TEXT_LENGTH]
    except OcrNotAvailable as exc:
        raise ValueError(str(exc)) from exc


def _rows_to_text(rows) -> str:
    lines: list[str] = []
    used = 0
    for row in islice(rows, MAX_EXTRACTED_ROWS):
        cells = ["" if cell is None else str(cell).strip() for cell in row]
        while cells and not cells[-1]:
            cells.pop()
        if not any(cells):
            continue
        line = " | ".join(cells)
        if used + len(line) >= MAX_EXTRACTED_TEXT_LENGTH:
            break
        lines.append(line)
        used += len(line) + 1
    return "\n".join(lines)


def _extract_csv(content: bytes) -> str:
    try:
        text = _decode_text(content)
    except UnicodeDecodeError as exc:
        raise ValueError(
            "This CSV file could not be read. Re-save it as a plain CSV and try again."
        ) from exc
    try:
        dialect = csv.Sniffer().sniff(text[:8_192], delimiters=",;\t|")
    except csv.Error:
        dialect = csv.get_dialect("excel")
    return _rows_to_text(csv.reader(io.StringIO(text), dialect))


def _decode_text(content: bytes) -> str:
    for encoding in ("utf-8-sig", "cp1252"):
        try:
            return content.decode(encoding)
        except UnicodeDecodeError:
            continue
    raise ValueError(
        "This CSV file could not be read. Re-save it as a plain CSV and try again."
    )


def _extract_xlsx(content: bytes) -> str:
    try:
        from openpyxl import load_workbook

        workbook = load_workbook(io.BytesIO(content), read_only=True, data_only=True)
    except Exception as exc:
        raise ValueError(
            "This Excel file could not be opened. Check the file and try again."
        ) from exc
    try:
        rows = (
            row
            for sheet in workbook.worksheets
            for row in sheet.iter_rows(values_only=True)
        )
        text = _rows_to_text(rows)
    except Exception as exc:
        raise ValueError(
            "This Excel file could not be opened. Check the file and try again."
        ) from exc
    finally:
        workbook.close()
    return text


def _extract_xls(content: bytes) -> str:
    try:
        import xlrd

        workbook = xlrd.open_workbook(file_contents=content)
    except Exception as exc:
        raise ValueError(
            "This Excel file could not be opened. Check the file and try again."
        ) from exc
    rows = (
        sheet.row_values(index)
        for sheet in workbook.sheets()
        for index in range(sheet.nrows)
    )
    return _rows_to_text(rows)
