import io
import os
import time
from unittest.mock import patch
from app import app


def _wait_for_job(client, job_id, timeout=5.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        response = client.get(f"/jobs/{job_id}")
        assert response.status_code == 200
        job = response.get_json()
        if job["status"] in ("completed", "failed"):
            return job
        time.sleep(0.02)
    raise AssertionError(f"Ingestion job {job_id} did not finish in time")


def test_upload_rejects_non_pdf():
    client = app.test_client()

    response = client.post(
        "/upload",
        data={
            "file": (
                io.BytesIO(b"This is not a PDF"),
                "test.txt"
            )
        },
        content_type="multipart/form-data"
    )

    assert response.status_code == 400

    data = response.get_json()

    assert data["error"] == "Only PDF files are allowed"

def test_upload_rejects_missing_file():
    client = app.test_client()

    response = client.post(
        "/upload",
        data={},
        content_type="multipart/form-data"
    )

    assert response.status_code == 400

    data = response.get_json()

    assert data["error"] == "No file uploaded"

def test_upload_rejects_file_too_large():
    client = app.test_client()

    response = client.post(
        "/upload",
        data=b"0" * (10 * 1024 * 1024 + 1),
        content_type="application/pdf",
        content_length=10 * 1024 * 1024 + 1
    )

    assert response.status_code == 413

    data = response.get_json()

    assert data["error"] == (
        "PDF file is too large. Maximum allowed size is 10 MB."
    )

def test_upload_success():
    client = app.test_client()

    with patch(
        "app.ingest_pdf",
        return_value="test-document-id"
    ):
        response = client.post(
            "/upload",
            data={
                "file": (
                    io.BytesIO(b"%PDF-1.4 fake pdf content"),
                    "test.pdf"
                )
            },
            content_type="multipart/form-data"
        )

    assert response.status_code == 202

    data = response.get_json()

    assert data["job_id"]
    assert data["status"] == "queued"
    assert data["status_url"] == f"/jobs/{data['job_id']}"
    assert data["filename"] == "test.pdf"

    job = _wait_for_job(client, data["job_id"])
    assert job["status"] == "completed"
    assert job["progress"] == 100
    assert job["document_id"] == "test-document-id"
    assert job["result"] == {
        "document_id": "test-document-id",
        "filename": "test.pdf",
    }

def test_upload_ingestion_failure_deletes_file():
    client = app.test_client()

    upload_folder = os.path.join(app.root_path, "data", "uploads")
    os.makedirs(upload_folder, exist_ok=True)

    files_before = set(os.listdir(upload_folder))

    with patch(
        "app.ingest_pdf",
        side_effect=RuntimeError(
            "The AI embedding service is currently unavailable."
        )
    ):
        response = client.post(
            "/upload",
            data={
                "file": (
                    io.BytesIO(b"%PDF-1.4 fake pdf content"),
                    "test.pdf"
                )
            },
            content_type="multipart/form-data"
        )

    assert response.status_code == 202

    data = response.get_json()
    job = _wait_for_job(client, data["job_id"])

    assert job["status"] == "failed"
    assert job["error"] == (
        "The AI embedding service is currently unavailable."
    )

    files_after = set(os.listdir(upload_folder))

    assert files_after == files_before


def test_get_unknown_job_returns_404():
    client = app.test_client()
    response = client.get("/jobs/does-not-exist")
    assert response.status_code == 404
    assert response.get_json()["error"] == "Job not found"