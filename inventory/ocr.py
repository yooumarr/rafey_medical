"""OCR access for paper bills photographed with a phone or camera.

Tesseract is a system install (``winget install tesseract-ocr.tesseract`` on
this laptop). It is not on PATH in every session, so the known install
locations are probed explicitly.

A single OCR pass (``image_to_data``) yields both plain text and per-word
boxes; the result is memoised on the uploaded file so the reference panel and
the line extractor never run Tesseract twice for the same upload.
"""

from __future__ import annotations

import io
import re
import shutil
from pathlib import Path

from PIL import Image, ImageOps

TESSERACT_CANDIDATES = (
    shutil.which("tesseract"),
    str(Path(r"C:\Program Files\Tesseract-OCR\tesseract.exe")),
    str(Path(r"C:\Program Files (x86)\Tesseract-OCR\tesseract.exe")),
)

MAX_OCR_IMAGE_BYTES = 15 * 1024 * 1024

_EDGE_JUNK = "|\u00a0()[]{}<>;:'\"`"


class OcrNotAvailable(Exception):
    """Raised when Tesseract is not installed on this computer."""


def tesseract_available() -> bool:
    try:
        import pytesseract

        _configure()
        pytesseract.get_tesseract_version()
        return True
    except Exception:
        return False


def _configure() -> None:
    import pytesseract

    for candidate in TESSERACT_CANDIDATES:
        if candidate and Path(candidate).is_file():
            pytesseract.pytesseract.tesseract_cmd = candidate
            return
    raise OcrNotAvailable(
        "OCR is not installed on this computer. Install Tesseract "
        "(winget install tesseract-ocr.tesseract) to read photographed bills."
    )


def _scrub_word(text: str) -> str:
    """Drop stray box characters OCR attaches to a word (``|R26046102`` → …)."""
    text = text.strip(_EDGE_JUNK).strip()
    # Dot-matrix prints turn decimal points into dashes ("165-00").
    if re.fullmatch(r"\d+-\d{2}", text):
        text = text.replace("-", ".", 1)
    return text


def _load_image(uploaded_file) -> Image.Image:
    uploaded_file.seek(0)
    content = uploaded_file.read(MAX_OCR_IMAGE_BYTES + 1)
    uploaded_file.seek(0)
    if len(content) > MAX_OCR_IMAGE_BYTES:
        raise OcrNotAvailable("The photo must be 15 MB or smaller.")
    try:
        image = Image.open(io.BytesIO(content))
        ImageOps.exif_transpose(image).load()
    except Exception as exc:
        raise OcrNotAvailable(
            "This photo could not be opened. Check the file and try again."
        ) from exc
    return image


def _run_ocr(uploaded_file) -> tuple[str, list[tuple[float, float, float, float, str]]]:
    """One Tesseract pass → ``(text, word_boxes)``. Memoised on the file."""
    cached = getattr(uploaded_file, "_ocr_cache", None)
    if cached is not None:
        return cached
    import pytesseract
    from pytesseract import Output

    try:
        _configure()
        image = _load_image(uploaded_file)
        if image.mode != "L":
            image = image.convert("L")
        data = pytesseract.image_to_data(image, output_type=Output.DICT)
    except OcrNotAvailable:
        raise
    except Exception as exc:
        raise OcrNotAvailable(
            "The photo could not be read. Retake it flatter and sharper, "
            "then upload again."
        ) from exc

    boxes: list[tuple[float, float, float, float, str]] = []
    pieces: list[str] = []
    for index in range(len(data["text"])):
        text = _scrub_word(data["text"][index] or "")
        if not text:
            continue
        conf = data["conf"][index]
        try:
            if int(conf) < 0:  # Tesseract marks rejected text with -1
                continue
        except (TypeError, ValueError):
            pass
        left = float(data["left"][index])
        top = float(data["top"][index])
        width = float(data["width"][index])
        height = float(data["height"][index])
        boxes.append((left, top, left + width, top + height, text))
        pieces.append(text)
    result = (" ".join(pieces), boxes)
    try:
        uploaded_file._ocr_cache = result  # noqa: SLF001 - memo on the upload
    except AttributeError:
        pass
    return result


def _variants(image: Image.Image) -> list[tuple[str, Image.Image]]:
    """Preprocessing/orientation attempts for a photographed bill.

    Phone photos are frequently rotated 90° (the paper is sideways in the
    shot), so the ladder retries rotated orientations after the upright one.
    """
    base = ImageOps.exif_transpose(image).convert("L")
    auto = ImageOps.autocontrast(base)
    thresholded = auto.point(lambda p: 255 if p > 140 else 0)
    return [
        ("upright", base),
        ("rotated-90", base.transpose(Image.ROTATE_90)),
        ("rotated-270", base.transpose(Image.ROTATE_270)),
        ("upright-contrast", auto),
        ("upright-threshold", thresholded),
    ]


def ocr_upload_image(uploaded_file) -> str:
    """OCR a JPG/PNG bill photo upload → plain text for the reference panel."""
    text, _boxes = _run_ocr(uploaded_file)
    return text


def ocr_bill_variants(
    uploaded_file,
) -> list[tuple[str, str, list[tuple[float, float, float, float, str]]]]:
    """OCR the bill photo once per preprocessing variant.

    Returns ``(variant_name, text, boxes)`` per attempt. Photos of dot-matrix
    bills respond differently to contrast/threshold preprocessing, so the
    caller tries each word-box set against its row extractor.
    """
    image = _load_image(uploaded_file)
    results: list[tuple[str, str, list[tuple[float, float, float, float, str]]]] = []
    import pytesseract
    from pytesseract import Output

    try:
        _configure()
    except OcrNotAvailable:
        raise
    for name, variant in _variants(image):
        if variant.mode != "L":
            variant = variant.convert("L")
        data = pytesseract.image_to_data(variant, output_type=Output.DICT)
        boxes: list[tuple[float, float, float, float, str]] = []
        pieces: list[str] = []
        for index in range(len(data["text"])):
            plain = _scrub_word(data["text"][index] or "")
            if not plain:
                continue
            conf = data["conf"][index]
            try:
                if int(conf) < 0:  # Tesseract marks rejected text with -1
                    continue
            except (TypeError, ValueError):
                pass
            left = float(data["left"][index])
            top = float(data["top"][index])
            width = float(data["width"][index])
            height = float(data["height"][index])
            boxes.append((left, top, left + width, top + height, plain))
            pieces.append(plain)
        results.append((name, " ".join(pieces), boxes))
    return results


def ocr_bill_meta(uploaded_file) -> dict[str, object]:
    """Invoice number/date read back from a photographed bill's OCR text.

    Uses the memoised single-pass OCR result, so calling this plus the row
    extractor never runs Tesseract twice.
    """
    import re
    from datetime import datetime

    text, _boxes = _run_ocr(uploaded_file)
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


def ocr_pdf_pages(uploaded_file) -> str:
    """OCR the pages of a PDF that carries no usable text layer."""
    import pymupdf

    uploaded_file.seek(0)
    content = uploaded_file.read(MAX_OCR_IMAGE_BYTES + 1)
    uploaded_file.seek(0)
    if len(content) > MAX_OCR_IMAGE_BYTES:
        raise OcrNotAvailable("The PDF must be 15 MB or smaller.")
    try:
        document = pymupdf.open(stream=content, filetype="pdf")
    except (pymupdf.FileDataError, RuntimeError) as exc:
        raise OcrNotAvailable(
            "This PDF could not be opened. Check the file and try again."
        ) from exc
    try:
        pages = [page.get_pixmap(dpi=200).tobytes("png") for page in document]
    finally:
        document.close()

    import pytesseract
    from pytesseract import Output

    try:
        _configure()
    except OcrNotAvailable:
        raise
    texts = []
    for png in pages:
        try:
            image = Image.open(io.BytesIO(png))
            if image.mode != "L":
                image = image.convert("L")
            data = pytesseract.image_to_data(image, output_type=Output.DICT)
        except Exception as exc:
            raise OcrNotAvailable(
                "The photo could not be read. Retake it flatter and sharper, "
                "then upload again."
            ) from exc
        pieces = []
        for index in range(len(data["text"])):
            text = _scrub_word(data["text"][index] or "")
            if not text:
                continue
            conf = data["conf"][index]
            try:
                if int(conf) < 0:
                    continue
            except (TypeError, ValueError):
                pass
            pieces.append(text)
        texts.append(" ".join(pieces))
    return "\n\n".join(texts)
