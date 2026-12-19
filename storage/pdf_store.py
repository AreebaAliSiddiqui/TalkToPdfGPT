import logging
import os
import shutil

import pymupdf

from config import PDF_STORAGE_DIR
from storage.object_store import get_remote_store

logger = logging.getLogger(__name__)

# PDF_STORAGE_DIR is the source of truth when STORAGE_BACKEND=local. With a
# remote backend (s3) it acts as a local working cache: the object store holds the
# durable copy and files are re-downloaded on demand after a container restart.


def _object_key(document_id: str) -> str:
    return f"{os.path.basename(document_id)}.pdf"


def _safe_pdf_path(document_id: str) -> str:
    return os.path.join(PDF_STORAGE_DIR, _object_key(document_id))


def save_pdf(source_path: str, document_id: str) -> str:
    """Persist a copy of the uploaded PDF (locally and, if configured, in object storage).

    Raises ObjectStoreError (a RuntimeError) if the remote upload fails.
    """
    os.makedirs(PDF_STORAGE_DIR, exist_ok=True)
    dest_path = _safe_pdf_path(document_id)
    if not os.path.exists(dest_path):
        shutil.copyfile(source_path, dest_path)

    remote = get_remote_store()
    if remote is not None:
        key = _object_key(document_id)
        if not remote.exists(key):
            remote.upload_file(dest_path, key)
    return dest_path


def get_pdf_path(document_id: str) -> str | None:
    """Return a local path to the stored PDF, fetching it from object storage if needed."""
    path = _safe_pdf_path(document_id)
    if os.path.exists(path):
        return path

    remote = get_remote_store()
    if remote is not None and remote.download_file(_object_key(document_id), path):
        return path
    return None


def _cache_dir() -> str:
    return os.path.join(PDF_STORAGE_DIR, "cache")


def _cached_page_path(document_id: str, page_number: int, dpi: int) -> str:
    safe_id = os.path.basename(document_id)
    return os.path.join(_cache_dir(), f"{safe_id}_p{page_number}_{dpi}.png")


def delete_pdf(document_id: str) -> bool:
    """Delete the stored PDF (local copy, remote object and rendered page cache)."""
    path = _safe_pdf_path(document_id)
    removed = False
    if os.path.exists(path):
        os.remove(path)
        removed = True

    remote = get_remote_store()
    if remote is not None:
        try:
            removed = remote.delete(_object_key(document_id)) or removed
        except Exception:
            logger.exception("Failed to delete stored PDF object for %s", document_id)

    safe_id = os.path.basename(document_id)
    cache_dir = _cache_dir()
    if os.path.isdir(cache_dir):
        prefix = f"{safe_id}_p"
        for fname in os.listdir(cache_dir):
            if fname.startswith(prefix):
                try:
                    os.remove(os.path.join(cache_dir, fname))
                except OSError:
                    pass
    return removed


def _find_highlight_rects(page, query: str):
    """Locate bounding boxes for a citation snippet, with a shorter-prefix fallback."""
    clean = query.strip()
    if clean.endswith("..."):
        clean = clean[:-3].strip()
    if not clean:
        return []

    rects = page.search_for(clean)
    if rects:
        return rects

    # Fallback: try the first ~80 characters in case of line-wrap/whitespace differences
    if len(clean) > 80:
        prefix = clean[:80].rsplit(" ", 1)[0].strip()
        if prefix:
            rects = page.search_for(prefix)
    return rects


def render_pdf_page_png(
    document_id: str,
    page_number: int,
    dpi: int = 150,
    highlight: str | None = None,
) -> bytes:
    """Render a 1-based PDF page to PNG bytes, optionally highlighting matching text."""
    dpi = max(48, min(220, int(dpi)))
    highlight_query = highlight.strip() if isinstance(highlight, str) else ""

    if not highlight_query:
        cache_path = _cached_page_path(document_id, page_number, dpi)
        if os.path.exists(cache_path):
            with open(cache_path, "rb") as cached:
                return cached.read()

    path = get_pdf_path(document_id)
    if not path:
        raise FileNotFoundError("Stored PDF not found for this document.")

    if page_number < 1:
        raise IndexError("Page number must be >= 1.")

    with pymupdf.open(path) as doc:
        if page_number > len(doc):
            raise IndexError(f"Page {page_number} out of range (total {len(doc)}).")
        page = doc.load_page(page_number - 1)

        if highlight_query:
            rects = _find_highlight_rects(page, highlight_query)
            if not rects:
                return render_pdf_page_png(document_id, page_number, dpi=dpi)
            for rect in rects:
                page.draw_rect(
                    rect,
                    color=None,
                    fill=(1.0, 0.92, 0.23),
                    fill_opacity=0.35,
                    overlay=True,
                )

        pix = page.get_pixmap(dpi=dpi)
        png_bytes = pix.tobytes("png")

    if not highlight_query:
        cache_path = _cached_page_path(document_id, page_number, dpi)
        os.makedirs(_cache_dir(), exist_ok=True)
        with open(cache_path, "wb") as out:
            out.write(png_bytes)
    return png_bytes
