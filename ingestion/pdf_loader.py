import logging

from pypdf import PdfReader

logger = logging.getLogger(__name__)


def _ocr_page(file_path, page_index):
    """
    Attempt OCR on a scanned PDF page if PyMuPDF (fitz) and pytesseract are available.
    Returns extracted text or empty string if OCR dependencies are unavailable or fail.
    """
    try:
        import fitz  # PyMuPDF
        from PIL import Image
        import pytesseract
    except ImportError:
        return ""

    try:
        with fitz.open(file_path) as doc:
            page = doc.load_page(page_index)
            pix = page.get_pixmap(dpi=200)
            image = Image.frombytes("RGB", [pix.width, pix.height], pix.samples)
            return pytesseract.image_to_string(image) or ""
    except Exception:
        logger.warning("OCR fallback failed on page %d", page_index + 1, exc_info=True)
        return ""


def extract_text_from_pdf(file_path):
    try:
        reader = PdfReader(file_path)
    except Exception as e:
        raise ValueError("This PDF is corrupted or cannot be read.") from e

    pages = []

    for page_index, page in enumerate(reader.pages):
        text = page.extract_text() or ""
        if not text.strip():
            text = _ocr_page(file_path, page_index)

        pages.append({
            "page_number": page_index + 1,
            "text": text,
        })

    return pages
