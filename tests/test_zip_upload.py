"""Tests for batch .zip PDF upload (#37)."""

import io
import zipfile
from unittest.mock import patch

from app import app


def _make_zip_bytes(entries: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
    return buf.getvalue()


def test_zip_upload_ingests_multiple_pdfs_and_skips_macosx_and_non_pdfs():
    client = app.test_client()
    zip_bytes = _make_zip_bytes({
        "docs/a.pdf": b"%PDF-1.4\n%fake a",
        "docs/b.pdf": b"%PDF-1.4\n%fake b",
        "__MACOSX/._a.pdf": b"appledouble",
        "notes.txt": b"ignore me",
    })

    with patch("app.ingest_pdf", side_effect=["doc-id-a", "doc-id-b"]) as mock_ingest:
        res = client.post(
            "/upload",
            data={"file": (io.BytesIO(zip_bytes), "bundle.zip")},
            content_type="multipart/form-data",
        )

    assert res.status_code == 200
    data = res.get_json()
    assert data["document_id"] == "doc-id-a"
    assert len(data["documents"]) == 2
    assert [d["filename"] for d in data["documents"]] == ["a.pdf", "b.pdf"]
    assert data["errors"] == []
    assert mock_ingest.call_count == 2


def test_zip_upload_handles_partial_invalid_pdf_and_zip_slip_safely():
    client = app.test_client()
    zip_bytes = _make_zip_bytes({
        "../../evil/valid.pdf": b"%PDF-1.4\n%good",
        "win\\sub\\win_doc.pdf": b"%PDF-1.4\n%win",
        "bad.pdf": b"not actually a pdf",
    })

    with patch("app.ingest_pdf", side_effect=["doc-safe-1", "doc-win-2"]) as mock_ingest:
        res = client.post(
            "/upload",
            data={"file": (io.BytesIO(zip_bytes), "mixed.zip")},
            content_type="multipart/form-data",
        )

    assert res.status_code == 200
    data = res.get_json()
    assert [d["filename"] for d in data["documents"]] == ["valid.pdf", "win_doc.pdf"]
    assert mock_ingest.call_args_list[0].kwargs["filename"] == "valid.pdf"
    assert mock_ingest.call_args_list[1].kwargs["filename"] == "win_doc.pdf"
    assert len(data["errors"]) == 1
    assert data["errors"][0]["filename"] == "bad.pdf"


def test_zip_upload_enforces_cumulative_uncompressed_limit():
    import app as flask_app

    client = app.test_client()
    zip_bytes = _make_zip_bytes({
        "a.pdf": b"%PDF-1.4\n" + b"A" * 200,
        "b.pdf": b"%PDF-1.4\n" + b"B" * 200,
    })

    with patch.object(flask_app, "MAX_ZIP_UNCOMPRESSED_BYTES", 250), \
         patch("app.ingest_pdf", return_value="doc-a") as mock_ingest:
        res = client.post(
            "/upload",
            data={"file": (io.BytesIO(zip_bytes), "limit.zip")},
            content_type="multipart/form-data",
        )

    assert res.status_code == 200
    data = res.get_json()
    assert len(data["documents"]) == 1
    assert len(data["errors"]) == 1
    assert "exceeds 50 MB limit" in data["errors"][0]["error"]
    mock_ingest.assert_called_once()


def test_zip_upload_rejects_invalid_or_empty_zip():
    client = app.test_client()

    res_bad = client.post(
        "/upload",
        data={"file": (io.BytesIO(b"not a zip"), "corrupt.zip")},
        content_type="multipart/form-data",
    )
    assert res_bad.status_code == 400
    assert "Invalid ZIP" in res_bad.get_json()["error"]

    empty_zip = _make_zip_bytes({"readme.txt": b"no pdfs here"})
    res_empty = client.post(
        "/upload",
        data={"file": (io.BytesIO(empty_zip), "empty.zip")},
        content_type="multipart/form-data",
    )
    assert res_empty.status_code == 400
    assert "No PDF files" in res_empty.get_json()["error"]


def test_zip_upload_rejects_too_many_pdfs():
    client = app.test_client()
    entries = {f"doc_{i}.pdf": b"%PDF-1.4\n%ok" for i in range(26)}
    big_zip = _make_zip_bytes(entries)

    res = client.post(
        "/upload",
        data={"file": (io.BytesIO(big_zip), "many.zip")},
        content_type="multipart/form-data",
    )
    assert res.status_code == 400
    assert "too many PDFs" in res.get_json()["error"]
