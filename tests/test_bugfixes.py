"""Regression tests for PR #26 bug fixes."""

import json
from unittest.mock import patch

import app as flask_app


def _client():
    flask_app.app.config["TESTING"] = True
    return flask_app.app.test_client()


def test_ask_persists_empty_retrieval_turn():
    """Empty retrieval on /ask should still persist the conversation turn when DB is configured."""
    client = _client()
    with patch.object(flask_app, "is_db_configured", return_value=True), \
         patch.object(flask_app, "retrieve", return_value=[]), \
         patch.object(flask_app, "ensure_conversation", return_value="conv-empty-1") as mock_ensure, \
         patch.object(flask_app, "save_message") as mock_save:
        res = client.post(
            "/ask",
            json={"question": "What is missing?", "document_ids": ["doc-1"]},
        )

    assert res.status_code == 200
    data = res.get_json()
    assert data["conversation_id"] == "conv-empty-1"
    mock_ensure.assert_called_once()
    assert mock_save.call_count == 2
    assert mock_save.call_args_list[0].args[1] == "user"
    assert mock_save.call_args_list[1].args[1] == "assistant"


def test_ask_stream_persists_empty_retrieval_turn():
    """Empty retrieval on /ask/stream should emit conversation_id and persist turn."""
    client = _client()
    with patch.object(flask_app, "is_db_configured", return_value=True), \
         patch.object(flask_app, "retrieve", return_value=[]), \
         patch.object(flask_app, "ensure_conversation", return_value="conv-stream-1") as mock_ensure, \
         patch.object(flask_app, "save_message") as mock_save:
        res = client.post(
            "/ask/stream",
            json={"question": "Anything here?", "document_ids": ["doc-1"]},
        )

    assert res.status_code == 200
    body = res.get_data(as_text=True)
    events = [
        json.loads(line.replace("data: ", "", 1))
        for line in body.splitlines()
        if line.startswith("data: ")
    ]
    done_events = [e for e in events if e.get("type") == "done"]
    assert len(done_events) == 1
    assert done_events[0]["conversation_id"] == "conv-stream-1"
    mock_ensure.assert_called_once()
    assert mock_save.call_count == 2


def test_quiz_invalid_num_questions_returns_400():
    """Non-integer num_questions on /documents/<id>/quiz should return 400 instead of 500."""
    client = _client()
    with patch.object(flask_app, "get_document_chunks", return_value=[{"text": "chunk", "page_number": 1}]):
        res = client.post(
            "/documents/doc-1/quiz",
            json={"num_questions": "not-a-number"},
        )
    assert res.status_code == 400
    assert "num_questions" in res.get_json()["error"]


def test_get_documents_does_not_fallback_to_chroma_when_db_configured():
    """When DB is configured and empty, GET /documents must return [] and not call Chroma."""
    client = _client()
    with patch.object(flask_app, "is_db_configured", return_value=True), \
         patch.object(flask_app, "db_list_documents", return_value=[]), \
         patch.object(flask_app, "list_documents") as mock_chroma_list:
        res = client.get("/documents")

    assert res.status_code == 200
    assert res.get_json() == {"documents": []}
    mock_chroma_list.assert_not_called()


def test_patch_document_rename():
    """PATCH /documents/<id> validates filename and persists rename via DB."""
    client = _client()
    with patch.object(flask_app, "is_db_configured", return_value=True):
        res_bad = client.patch("/documents/doc-1", json={"filename": "   "})
    assert res_bad.status_code == 400

    with patch.object(flask_app, "is_db_configured", return_value=True), \
         patch.object(flask_app, "db_rename_document", return_value=True) as mock_ren:
        res_ok = client.patch("/documents/doc-1", json={"filename": "Renamed.pdf"})
    assert res_ok.status_code == 200
    assert res_ok.get_json()["filename"] == "Renamed.pdf"
    mock_ren.assert_called_once_with("doc-1", "Renamed.pdf")

    with patch.object(flask_app, "is_db_configured", return_value=True), \
         patch.object(flask_app, "db_rename_document", return_value=False):
        res_missing = client.patch("/documents/missing", json={"filename": "Renamed.pdf"})
    assert res_missing.status_code == 404


def test_patch_conversation_rename():
    """PATCH /conversations/<id> validates title and persists rename via DB."""
    client = _client()
    with patch.object(flask_app, "is_db_configured", return_value=True):
        res_bad = client.patch("/conversations/conv-1", json={"title": ""})
    assert res_bad.status_code == 400

    with patch.object(flask_app, "is_db_configured", return_value=True), \
         patch.object(flask_app, "db_rename_conversation", return_value=True) as mock_ren:
        res_ok = client.patch("/conversations/conv-1", json={"title": "Quarterly Review"})
    assert res_ok.status_code == 200
    assert res_ok.get_json()["title"] == "Quarterly Review"
    mock_ren.assert_called_once_with("conv-1", "Quarterly Review")

    with patch.object(flask_app, "is_db_configured", return_value=True), \
         patch.object(flask_app, "db_rename_conversation", return_value=False):
        res_missing = client.patch("/conversations/missing", json={"title": "Quarterly Review"})
    assert res_missing.status_code == 404


def test_ingest_pdf_page_count_and_dedup_backfill(tmp_path):
    """ingest_pdf uses len(pages) for page_count and backfills DB/disk on dedup hit."""
    from pipeline import ingest

    sample_pdf = tmp_path / "sample.pdf"
    sample_pdf.write_bytes(b"%PDF-1.4\n%fake\n")

    # 1) Dedup hit backfills save_pdf + upsert_document when DB record is missing
    with patch.object(ingest, "calculate_file_hash", return_value="hash-123"), \
         patch.object(ingest, "find_document_by_hash", return_value="existing-doc"), \
         patch.object(ingest, "save_pdf") as mock_save_pdf, \
         patch.object(ingest, "db_document_exists", return_value=False), \
         patch.object(ingest, "extract_text_from_pdf", return_value=[
             {"page_number": 1, "text": "p1"},
             {"page_number": 2, "text": ""},
             {"page_number": 3, "text": "p3"},
         ]), \
         patch.object(ingest, "chunk_text", return_value=[
             {"chunk_id": "c1", "page_number": 1, "text": "p1"},
             {"chunk_id": "c2", "page_number": 3, "text": "p3"},
         ]), \
         patch.object(ingest, "upsert_document") as mock_upsert:
        doc_id = ingest.ingest_pdf(str(sample_pdf), filename="sample.pdf")

    assert doc_id == "existing-doc"
    mock_save_pdf.assert_called_once_with(str(sample_pdf), "existing-doc")
    mock_upsert.assert_called_once_with("existing-doc", "sample.pdf", "hash-123", 3, 2)

    # 2) Fresh ingest uses len(pages) even if one page has no chunks
    with patch.object(ingest, "calculate_file_hash", return_value="hash-456"), \
         patch.object(ingest, "find_document_by_hash", return_value=None), \
         patch.object(ingest, "extract_text_from_pdf", return_value=[
             {"page_number": 1, "text": "only page 1 has text"},
             {"page_number": 2, "text": ""},
         ]), \
         patch.object(ingest, "chunk_text", return_value=[
             {"chunk_id": "c1", "page_number": 1, "chunk_number": 0, "text": "only page 1 has text"}
         ]), \
         patch.object(ingest, "embed_chunks", return_value=[[0.1, 0.2]]), \
         patch.object(ingest, "add_chunks"), \
         patch.object(ingest, "save_pdf"), \
         patch.object(ingest, "upsert_document") as mock_upsert_fresh:
        ingest.ingest_pdf(str(sample_pdf), filename="sample.pdf")

    assert mock_upsert_fresh.call_args.args[3] == 2
    assert mock_upsert_fresh.call_args.args[4] == 1
