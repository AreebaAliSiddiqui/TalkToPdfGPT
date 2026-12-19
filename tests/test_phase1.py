import io
import os
import time
from unittest.mock import MagicMock, patch

import pytest

from app import app
from config import get_gemini_client
from generation.generator import generate_answer
from retrieval.retriever import retrieve


def test_missing_gemini_api_key_raises_runtime_error(monkeypatch):
    get_gemini_client.cache_clear()
    monkeypatch.setenv("GEMINI_API_KEY", "")

    with pytest.raises(RuntimeError, match="GEMINI_API_KEY"):
        get_gemini_client()

    get_gemini_client.cache_clear()


def test_generate_answer_wraps_sdk_error_in_runtime_error():
    mock_client = MagicMock()
    mock_client.models.generate_content.side_effect = Exception("upstream down")

    with patch("generation.generator.get_gemini_client", return_value=mock_client):
        with pytest.raises(RuntimeError, match="AI generation service"):
            generate_answer("What is this?", [{"page_number": 1, "text": "hello"}])


def test_retrieve_wraps_embedding_error_in_runtime_error():
    mock_client = MagicMock()
    mock_client.models.embed_content.side_effect = Exception("embed error")

    with patch("retrieval.retriever.get_gemini_client", return_value=mock_client):
        with pytest.raises(RuntimeError, match="AI embedding service"):
            retrieve("What is this?", "doc-123")


def test_upload_success_cleans_up_temp_file():
    client = app.test_client()
    upload_folder = os.path.join(app.root_path, "data", "uploads")
    os.makedirs(upload_folder, exist_ok=True)
    files_before = set(os.listdir(upload_folder))

    with patch("app.ingest_pdf", return_value="doc-abc"):
        response = client.post(
            "/upload",
            data={
                "file": (io.BytesIO(b"%PDF-1.4 fake content"), "sample.pdf"),
            },
            content_type="multipart/form-data",
        )

    assert response.status_code == 202
    job_id = response.get_json()["job_id"]
    deadline = time.time() + 5
    job = {}
    while time.time() < deadline:
        job = client.get(f"/jobs/{job_id}").get_json()
        if job["status"] in ("completed", "failed"):
            break
        time.sleep(0.02)
    assert job["status"] == "completed"
    assert job["document_id"] == "doc-abc"
    files_after = set(os.listdir(upload_folder))
    assert files_after == files_before


def test_ask_rejects_whitespace_only_question():
    client = app.test_client()
    response = client.post(
        "/ask",
        json={"question": "   ", "document_id": "doc-123"},
    )

    assert response.status_code == 400
    assert response.get_json()["error"] == "No question provided"
