import pymupdf
import pytest

from app import app
from storage import pdf_store


@pytest.fixture()
def sample_pdf_doc(tmp_path, monkeypatch):
    """Create a temporary PDF stored via pdf_store and return its document_id."""
    monkeypatch.setattr(pdf_store, "PDF_STORAGE_DIR", str(tmp_path))
    pdf_path = tmp_path / "source.pdf"
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((72, 72), "TalkToPdfGPT Citation Highlighting Test Document.")
    page.insert_text((72, 110), "Annual recurring revenue reached $18.4 million in 2025.")
    doc.save(str(pdf_path))
    doc.close()

    doc_id = "test-highlight-doc"
    pdf_store.save_pdf(str(pdf_path), doc_id)
    return doc_id


def test_render_without_highlight_uses_cache(sample_pdf_doc):
    png_bytes = pdf_store.render_pdf_page_png(sample_pdf_doc, 1, dpi=100)
    assert png_bytes.startswith(b"\x89PNG\r\n\x1a\n")
    cache_file = pdf_store._cached_page_path(sample_pdf_doc, 1, 100)
    assert pdf_store.os.path.exists(cache_file)


def test_render_with_matching_highlight_differs_from_plain(sample_pdf_doc):
    plain = pdf_store.render_pdf_page_png(sample_pdf_doc, 1, dpi=100)
    highlighted = pdf_store.render_pdf_page_png(
        sample_pdf_doc,
        1,
        dpi=100,
        highlight="Annual recurring revenue reached $18.4 million in 2025...",
    )
    assert highlighted.startswith(b"\x89PNG\r\n\x1a\n")
    assert highlighted != plain


def test_render_with_no_match_falls_back_to_plain(sample_pdf_doc):
    plain = pdf_store.render_pdf_page_png(sample_pdf_doc, 1, dpi=100)
    fallback = pdf_store.render_pdf_page_png(
        sample_pdf_doc,
        1,
        dpi=100,
        highlight="Text that does not exist anywhere on this page",
    )
    assert fallback == plain


def test_render_regression_errors(sample_pdf_doc):
    with pytest.raises(FileNotFoundError):
        pdf_store.render_pdf_page_png("missing-doc", 1)

    with pytest.raises(IndexError):
        pdf_store.render_pdf_page_png(sample_pdf_doc, 0)

    with pytest.raises(IndexError):
        pdf_store.render_pdf_page_png(sample_pdf_doc, 99)


def test_flask_page_endpoint_with_and_without_highlight(sample_pdf_doc):
    app.config["TESTING"] = True
    with app.test_client() as client:
        resp_plain = client.get(f"/documents/{sample_pdf_doc}/page/1?dpi=100")
        assert resp_plain.status_code == 200
        assert resp_plain.mimetype == "image/png"

        resp_hl = client.get(
            f"/documents/{sample_pdf_doc}/page/1?dpi=100&highlight=Annual+recurring+revenue"
        )
        assert resp_hl.status_code == 200
        assert resp_hl.mimetype == "image/png"
        assert resp_hl.data != resp_plain.data

        resp_miss = client.get(
            f"/documents/{sample_pdf_doc}/page/1?dpi=100&highlight=nonexistent+phrase"
        )
        assert resp_miss.status_code == 200
        assert resp_miss.data == resp_plain.data
