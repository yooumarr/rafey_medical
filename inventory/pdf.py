import pymupdf

MAX_PURCHASE_BILL_FILE_BYTES = 15 * 1024 * 1024
MAX_PURCHASE_BILL_PDF_PAGES = 100
MAX_EXTRACTED_TEXT_LENGTH = 30_000

PDF_MAGIC = b"%PDF-"
JPG_MAGIC = b"\xff\xd8\xff"
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"

ACCEPTED_LABEL = "PDF or photo (JPG/PNG)"


def _sniff_kind(content: bytes) -> str:
    if content.startswith(PDF_MAGIC):
        return "pdf"
    if content.startswith(JPG_MAGIC) or content.startswith(PNG_MAGIC):
        return "photo"
    raise ValueError(f"Upload the bill as a {ACCEPTED_LABEL}.")


def extract_purchase_bill_text(uploaded_file) -> str:
    """Validate an uploaded bill file and return its readable text.

    PDFs are read with PyMuPDF. Photographs of bills carry no machine-readable
    text, so they are accepted but return an empty string — the lines are
    entered by hand in the review step.
    """
    uploaded_file.seek(0)
    content = uploaded_file.read(MAX_PURCHASE_BILL_FILE_BYTES + 1)
    uploaded_file.seek(0)
    if len(content) > MAX_PURCHASE_BILL_FILE_BYTES:
        raise ValueError("The file must be 15 MB or smaller.")
    kind = _sniff_kind(content)
    if kind == "photo":
        return ""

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
        text = "\n\n".join(page.get_text() for page in document)
    return text[:MAX_EXTRACTED_TEXT_LENGTH]
