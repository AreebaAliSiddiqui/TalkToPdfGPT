"""Tests for Neon PostgreSQL Q&A response caching."""

from contextlib import contextmanager
import json
from unittest.mock import MagicMock, patch

import app as flask_app
from db import database


def test_build_qa_cache_key_normalizes_docs_and_whitespace():
    k1 = database.build_qa_cache_key(["doc-b", "doc-a"], "  What   is   RAG? ")
    k2 = database.build_qa_cache_key(["doc-a", "doc-b"], "what is rag?")
    assert k1 == k2

    k_persona = database.build_qa_cache_key(["doc-a", "doc-b"], "what is rag?", persona="legal")
    assert k_persona != k1

    k_compare = database.build_qa_cache_key(["doc-a", "doc-b"], "what is rag?", compare_mode=True)
    assert k_compare != k1

    k_schema_a = database.build_qa_cache_key(["doc-a"], "extract", json_schema={"type": "object", "a": 1})
    k_schema_b = database.build_qa_cache_key(["doc-a"], "extract", json_schema={"type": "object", "a": 2})
    assert k_schema_a != k_schema_b


def test_db_qa_cache_crud_and_delete_invalidation():
    mock_cur = MagicMock()
    mock_conn = MagicMock()
    mock_conn.cursor.return_value.__enter__.return_value = mock_cur

    @contextmanager
    def fake_conn():
        yield mock_conn

    with patch.object(database, "is_db_configured", return_value=True), \
         patch.object(database, "_ensure_schema"), \
         patch.object(database, "get_connection", fake_conn):
        database.save_cached_qa(
            "key-1",
            ["doc-1"],
            "What is RAG?",
            "general",
            "RAG is Retrieval-Augmented Generation.",
            sources=[{"index": 1, "page_number": 2, "snippet": "RAG..."}],
            groundedness={"level": "High", "score": 95},
        )
        assert any("INSERT INTO qa_cache" in call.args[0] for call in mock_cur.execute.call_args_list)

        mock_cur.fetchone.return_value = {
            "answer": "RAG is Retrieval-Augmented Generation.",
            "sources_json": [{"index": 1, "page_number": 2, "snippet": "RAG..."}],
            "groundedness_json": {"level": "High", "score": 95},
        }
        hit = database.get_cached_qa("key-1")
        assert hit["answer"] == "RAG is Retrieval-Augmented Generation."
        assert hit["groundedness"]["score"] == 95

        mock_cur.rowcount = 1
        assert database.db_delete_document("doc-1") is True
        assert any("DELETE FROM qa_cache" in call.args[0] for call in mock_cur.execute.call_args_list)


def test_ask_uses_qa_cache_hit_without_calling_gemini():
    flask_app.app.config["TESTING"] = True
    client = flask_app.app.test_client()

    cached_entry = {
        "answer": "Cached answer [1, Page 3].",
        "sources": [{"index": 1, "page_number": 3, "snippet": "cached snippet"}],
        "groundedness": {"level": "High", "score": 92},
    }

    with patch.object(flask_app, "is_db_configured", return_value=True), \
         patch.object(flask_app, "get_cached_qa", return_value=cached_entry), \
         patch.object(flask_app, "ensure_conversation", return_value="conv-cache-1"), \
         patch.object(flask_app, "save_message") as mock_save_msg, \
         patch.object(flask_app, "retrieve") as mock_retrieve, \
         patch.object(flask_app, "generate_answer") as mock_generate:
        res = client.post("/ask", json={"question": "Summarize?", "document_ids": ["doc-1"]})

    assert res.status_code == 200
    data = res.get_json()
    assert data["cached"] is True
    assert data["answer"] == "Cached answer [1, Page 3]."
    assert data["conversation_id"] == "conv-cache-1"
    mock_retrieve.assert_not_called()
    mock_generate.assert_not_called()
    assert mock_save_msg.call_count == 2


def test_ask_saves_to_qa_cache_on_miss_and_skips_cache_when_history_present():
    flask_app.app.config["TESTING"] = True
    client = flask_app.app.test_client()

    chunks = [{"text": "Chunk text", "page_number": 1, "chunk_number": 0, "document_id": "doc-1", "filename": "a.pdf"}]

    # 1) Cache miss -> saves to qa_cache
    with patch.object(flask_app, "is_db_configured", return_value=True), \
         patch.object(flask_app, "get_cached_qa", return_value=None), \
         patch.object(flask_app, "detect_query_language", return_value="English"), \
         patch.object(flask_app, "is_cross_lingual_query", return_value=False), \
         patch.object(flask_app, "get_document_chunks", return_value=[]), \
         patch.object(flask_app, "retrieve", return_value=chunks), \
         patch.object(flask_app, "generate_answer", return_value="Fresh answer [1, Page 1]."), \
         patch.object(flask_app, "ensure_conversation", return_value="conv-1"), \
         patch.object(flask_app, "save_message"), \
         patch.object(flask_app, "save_cached_qa") as mock_save_cache:
        res = client.post("/ask", json={"question": "What is this?", "document_ids": ["doc-1"]})

    assert res.status_code == 200
    assert "cached" not in res.get_json()
    mock_save_cache.assert_called_once()

    # 2) Follow-up with history -> bypasses cache lookup & save
    with patch.object(flask_app, "is_db_configured", return_value=True), \
         patch.object(flask_app, "get_cached_qa") as mock_get_cache, \
         patch.object(flask_app, "save_cached_qa") as mock_save_cache_2, \
         patch.object(flask_app, "rewrite_query_with_history", return_value="Rewritten"), \
         patch.object(flask_app, "get_document_chunks", return_value=[]), \
         patch.object(flask_app, "retrieve", return_value=chunks), \
         patch.object(flask_app, "generate_answer", return_value="Follow-up answer."), \
         patch.object(flask_app, "ensure_conversation", return_value="conv-1"), \
         patch.object(flask_app, "save_message"):
        res_hist = client.post(
            "/ask",
            json={
                "question": "Tell me more",
                "document_ids": ["doc-1"],
                "history": [{"role": "user", "content": "What is this?"}],
            },
        )

    assert res_hist.status_code == 200
    mock_get_cache.assert_not_called()
    mock_save_cache_2.assert_not_called()


def test_ask_stream_uses_qa_cache_hit():
    flask_app.app.config["TESTING"] = True
    client = flask_app.app.test_client()

    cached_entry = {
        "answer": "Streamed cached answer.",
        "sources": [{"index": 1, "page_number": 2, "snippet": "src"}],
        "groundedness": {"level": "High", "score": 90},
    }

    with patch.object(flask_app, "is_db_configured", return_value=True), \
         patch.object(flask_app, "get_cached_qa", return_value=cached_entry), \
         patch.object(flask_app, "ensure_conversation", return_value="conv-s-1"), \
         patch.object(flask_app, "save_message") as mock_save_msg, \
         patch.object(flask_app, "retrieve") as mock_retrieve, \
         patch.object(flask_app, "generate_answer_stream") as mock_stream:
        res = client.post("/ask/stream", json={"question": "Summarize?", "document_ids": ["doc-1"]})
        raw_body = res.get_data(as_text=True)

    assert res.status_code == 200
    events = [
        json.loads(line.replace("data: ", "", 1))
        for line in raw_body.splitlines()
        if line.startswith("data: ")
    ]
    assert events[0]["type"] == "sources"
    assert events[1] == {"type": "token", "text": "Streamed cached answer."}
    assert events[2]["type"] == "done"
    assert events[2]["cached"] is True
    assert events[2]["conversation_id"] == "conv-s-1"
    mock_retrieve.assert_not_called()
    mock_stream.assert_not_called()
    assert mock_save_msg.call_count == 2
