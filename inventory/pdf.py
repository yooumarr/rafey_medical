import pymupdf

MAX_PURCHASE_BILL_PDF_BYTES = 15 * 1024 * 1024
MAX_PURCHASE_BILL_PDF_PAGES = 100
MAX_EXTRACTED_TEXT_LENGTH = 30_000


def extract_purchase_bill_text(uploaded_file) -> str:
    uploaded_file.seek(0)
    content = uploaded_file.read(MAX_PURCHASE_BILL_PDF_BYTES + 1)
    uploaded_file.seek(0)
    if len(content) > MAX_PURCHASE_BILL_PDF_BYTES:
        raise ValueError("The PDF must be 15 MB or smaller.")
    if not content.startswith(b"%PDF-"):
        raise ValueError("Upload a valid PDF purchase bill.")

    try:
        document = pymupdf.open(stream=content, filetype="pdf")
    except (pymupdf.FileDataError, RuntimeError) as exc:
        raise ValueError("This PDF could not be opened. Check the file and try again.") from exc

    with document:
        if document.needs_pass:
            raise ValueError("Password-protected PDFs are not supported.")
        if document.page_count > MAX_PURCHASE_BILL_PDF_PAGES:
            raise ValueError("The PDF must have 100 pages or fewer.")
        text = "\n\n".join(page.get_text() for page in document)
    return text[:MAX_EXTRACTED_TEXT_LENGTH]
