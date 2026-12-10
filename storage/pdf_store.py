import os
import shutil

import pymupdf

from config import PDF_STORAGE_DIR


def _safe_pdf_path(document_id: str) -> str:
    safe_id = os.path.basename(document_id)
    return os.path.join(PDF_STORAGE_DIR, f"{safe_id}.pdf")


def save_pdf(source_path: str, document_id: str) -> str:
    """Persist a copy of the uploaded PDF for visual page previews."""
    os.makedirs(PDF_STORAGE_DIR, exist_ok=True)
    dest_path = _safe_pdf_path(document_id)
    if not os.path.exists(dest_path):
        shutil.copyfile(source_path, dest_path)
    return dest_path


def get_pdf_path(document_id: str) -> str | None:
    path = _safe_pdf_path(document_id)
    return path if os.path.exists(path) else None


def delete_pdf(document_id: str) -> bool:
    path = _safe_pdf_path(document_id)
    if os.path.exists(path):
        os.remove(path)
        return True
    return False


def render_pdf_page_png(document_id: str, page_number: int, dpi: int = 150) -> bytes:
    """Render a 1-based PDF page to PNG bytes."""
    path = get_pdf_path(document_id)
    if not path:
        raise FileNotFoundError("Stored PDF not found for this document.")

    if page_number < 1:
        raise IndexError("Page number must be >= 1.")

    with pymupdf.open(path) as doc:
        if page_number > len(doc):
            raise IndexError(f"Page {page_number} out of range (total {len(doc)}).")
        page = doc.load_page(page_number - 1)
        pix = page.get_pixmap(dpi=dpi)
        return pix.tobytes("png")
