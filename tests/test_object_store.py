"""Persistent object storage for uploaded PDFs (issue #27)."""
import os
import shutil
import sys
from unittest.mock import MagicMock, patch

import pymupdf
import pytest
from botocore.exceptions import ClientError

if "gradio" not in sys.modules:
    sys.modules["gradio"] = MagicMock()

from storage import object_store, pdf_store
from storage.object_store import (
    LocalObjectStore,
    ObjectStoreError,
    S3ObjectStore,
    get_remote_store,
    get_storage_backend,
)


def _client_error(code, status, op):
    return ClientError(
        {"Error": {"Code": code, "Message": code}, "ResponseMetadata": {"HTTPStatusCode": status}},
        op,
    )


class FakeS3Client:
    """In-memory stand-in for a boto3 S3 client."""

    def __init__(self):
        self.objects = {}
        self.fail_uploads = False

    def upload_file(self, filename, bucket, key, ExtraArgs=None):
        if self.fail_uploads:
            raise _client_error("AccessDenied", 403, "PutObject")
        with open(filename, "rb") as f:
            self.objects[(bucket, key)] = f.read()

    def download_file(self, bucket, key, filename):
        if (bucket, key) not in self.objects:
            raise _client_error("404", 404, "HeadObject")
        with open(filename, "wb") as f:
            f.write(self.objects[(bucket, key)])

    def head_object(self, Bucket, Key):
        if (Bucket, Key) not in self.objects:
            raise _client_error("404", 404, "HeadObject")
        return {}

    def delete_object(self, Bucket, Key):
        self.objects.pop((Bucket, Key), None)
        return {}


def _make_pdf(path, pages=("Hello page one", "Hello page two")):
    doc = pymupdf.open()
    for text in pages:
        page = doc.new_page()
        page.insert_text((72, 72), text)
    doc.save(str(path))
    doc.close()


@pytest.fixture
def s3_env(tmp_path, monkeypatch):
    """Route pdf_store through a fake S3 bucket with a temp local cache dir."""
    fake = FakeS3Client()
    store = S3ObjectStore(bucket="pdf-bucket", prefix="pdfs", client=fake)
    monkeypatch.setattr(pdf_store, "PDF_STORAGE_DIR", str(tmp_path / "cache"))
    monkeypatch.setattr(pdf_store, "get_remote_store", lambda: store)
    return fake


def test_backend_selection(monkeypatch):
    monkeypatch.delenv("STORAGE_BACKEND", raising=False)
    assert get_storage_backend() == "local"
    assert get_remote_store() is None

    monkeypatch.setenv("STORAGE_BACKEND", "r2")
    assert get_storage_backend() == "s3"

    monkeypatch.setenv("STORAGE_BACKEND", "ftp")
    with pytest.raises(ValueError):
        get_remote_store()


def test_s3_backend_requires_bucket(monkeypatch):
    object_store._cached_s3_store.cache_clear()
    monkeypatch.setenv("STORAGE_BACKEND", "s3")
    monkeypatch.delenv("S3_BUCKET", raising=False)
    with pytest.raises(ValueError, match="S3_BUCKET"):
        get_remote_store()


def test_s3_backend_builds_boto3_client(monkeypatch):
    object_store._cached_s3_store.cache_clear()
    monkeypatch.setenv("STORAGE_BACKEND", "s3")
    monkeypatch.setenv("S3_BUCKET", "my-bucket")
    monkeypatch.setenv("S3_ENDPOINT_URL", "https://example.storage.supabase.co/storage/v1/s3")
    monkeypatch.setenv("S3_REGION", "us-east-1")
    monkeypatch.setenv("S3_ACCESS_KEY_ID", "key")
    monkeypatch.setenv("S3_SECRET_ACCESS_KEY", "secret")
    try:
        store = get_remote_store()
        assert isinstance(store, S3ObjectStore)
        assert store.bucket == "my-bucket"
        assert store.prefix == "pdfs/"
        assert store._client.meta.endpoint_url == "https://example.storage.supabase.co/storage/v1/s3"
    finally:
        object_store._cached_s3_store.cache_clear()


def test_local_object_store_roundtrip_and_traversal(tmp_path):
    store = LocalObjectStore(str(tmp_path / "root"))
    src = tmp_path / "a.pdf"
    src.write_bytes(b"%PDF-1.4 a")

    store.upload_file(str(src), "../../escape.pdf")
    assert (tmp_path / "root" / "escape.pdf").exists()
    assert not (tmp_path / "escape.pdf").exists()

    assert store.exists("escape.pdf")
    out = tmp_path / "out.pdf"
    assert store.download_file("escape.pdf", str(out)) is True
    assert out.read_bytes() == b"%PDF-1.4 a"
    assert store.delete("escape.pdf") is True
    assert store.delete("escape.pdf") is False
    assert store.download_file("escape.pdf", str(out)) is False


def test_s3_store_maps_errors(tmp_path):
    fake = FakeS3Client()
    store = S3ObjectStore(bucket="b", prefix="/pdfs/", client=fake)
    assert store.exists("missing.pdf") is False
    assert store.download_file("missing.pdf", str(tmp_path / "x.pdf")) is False
    assert not (tmp_path / "x.pdf.part").exists()

    fake.fail_uploads = True
    src = tmp_path / "a.pdf"
    src.write_bytes(b"%PDF-1.4")
    with pytest.raises(ObjectStoreError):
        store.upload_file(str(src), "a.pdf")

    fake.head_object = MagicMock(side_effect=_client_error("AccessDenied", 403, "HeadObject"))
    with pytest.raises(ObjectStoreError):
        store.exists("a.pdf")


def test_pdf_survives_container_restart(tmp_path, s3_env):
    sample = tmp_path / "sample.pdf"
    _make_pdf(sample)

    pdf_store.save_pdf(str(sample), "doc-1")
    assert ("pdf-bucket", "pdfs/doc-1.pdf") in s3_env.objects

    # Simulate a fresh container: the ephemeral local disk is wiped.
    shutil.rmtree(pdf_store.PDF_STORAGE_DIR)

    path = pdf_store.get_pdf_path("doc-1")
    assert path is not None and os.path.exists(path)
    assert pdf_store.render_pdf_page_png("doc-1", 2).startswith(b"\x89PNG")


def test_save_pdf_reuploads_missing_object_and_skips_existing(tmp_path, s3_env):
    sample = tmp_path / "sample.pdf"
    _make_pdf(sample)
    pdf_store.save_pdf(str(sample), "doc-2")

    s3_env.objects.clear()
    pdf_store.save_pdf(str(sample), "doc-2")  # local copy exists, remote missing -> heal
    assert ("pdf-bucket", "pdfs/doc-2.pdf") in s3_env.objects

    s3_env.upload_file = MagicMock()
    pdf_store.save_pdf(str(sample), "doc-2")
    s3_env.upload_file.assert_not_called()


def test_delete_pdf_removes_remote_object_and_cache(tmp_path, s3_env):
    sample = tmp_path / "sample.pdf"
    _make_pdf(sample)
    pdf_store.save_pdf(str(sample), "doc-3")
    pdf_store.render_pdf_page_png("doc-3", 1, dpi=100)

    assert pdf_store.delete_pdf("doc-3") is True
    assert ("pdf-bucket", "pdfs/doc-3.pdf") not in s3_env.objects
    assert not os.path.exists(pdf_store._cached_page_path("doc-3", 1, 100))
    assert pdf_store.get_pdf_path("doc-3") is None


def test_delete_pdf_remote_only_after_restart(tmp_path, s3_env):
    sample = tmp_path / "sample.pdf"
    _make_pdf(sample)
    pdf_store.save_pdf(str(sample), "doc-4")
    shutil.rmtree(pdf_store.PDF_STORAGE_DIR)

    assert pdf_store.delete_pdf("doc-4") is True
    assert s3_env.objects == {}


def test_delete_document_route_removes_vectors_and_object(tmp_path, s3_env):
    from app import app

    sample = tmp_path / "sample.pdf"
    _make_pdf(sample)
    pdf_store.save_pdf(str(sample), "doc-5")

    collection = MagicMock()
    collection.get.return_value = {"ids": ["doc-5_page_1_chunk_1"]}
    with patch("vectorstore.chroma_store.get_collection", return_value=collection), patch(
        "vectorstore.chroma_store.delete_pdf", pdf_store.delete_pdf
    ):
        resp = app.test_client().delete("/documents/doc-5")

    assert resp.status_code == 200
    collection.delete.assert_called_once_with(where={"document_id": "doc-5"})
    assert s3_env.objects == {}


def test_upload_fails_cleanly_when_storage_unavailable(tmp_path, monkeypatch):
    from pipeline import ingest

    pdf = tmp_path / "a.pdf"
    pdf.write_bytes(b"%PDF-1.4 data")
    add_chunks = MagicMock()
    monkeypatch.setattr(ingest, "find_document_by_hash", lambda h: None)
    monkeypatch.setattr(ingest, "extract_text_from_pdf", lambda p: [{"page_number": 1, "text": "hi"}])
    monkeypatch.setattr(ingest, "chunk_text", lambda pages: [{"text": "hi", "page_number": 1, "chunk_number": 1}])
    monkeypatch.setattr(ingest, "embed_chunks", lambda chunks: [[0.1]])
    monkeypatch.setattr(ingest, "add_chunks", add_chunks)
    monkeypatch.setattr(ingest, "save_pdf", MagicMock(side_effect=ObjectStoreError("bucket down")))

    with pytest.raises(RuntimeError):
        ingest.ingest_pdf(str(pdf), filename="a.pdf")
    add_chunks.assert_not_called()


def test_vector_write_failure_cleans_up_stored_pdf(tmp_path, monkeypatch):
    from pipeline import ingest

    pdf = tmp_path / "a.pdf"
    pdf.write_bytes(b"%PDF-1.4 data")
    delete_pdf = MagicMock()
    monkeypatch.setattr(ingest, "find_document_by_hash", lambda h: None)
    monkeypatch.setattr(ingest, "extract_text_from_pdf", lambda p: [{"page_number": 1, "text": "hi"}])
    monkeypatch.setattr(ingest, "chunk_text", lambda pages: [{"text": "hi", "page_number": 1, "chunk_number": 1}])
    monkeypatch.setattr(ingest, "embed_chunks", lambda chunks: [[0.1]])
    monkeypatch.setattr(ingest, "save_pdf", MagicMock())
    monkeypatch.setattr(ingest, "add_chunks", MagicMock(side_effect=RuntimeError("chroma down")))
    monkeypatch.setattr(ingest, "delete_pdf", delete_pdf)

    with pytest.raises(RuntimeError):
        ingest.ingest_pdf(str(pdf), filename="a.pdf")
    delete_pdf.assert_called_once()
