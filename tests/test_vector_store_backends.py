"""Tests for configurable vector store backends (local Chroma, remote Chroma HTTP, pgvector)."""

from contextlib import contextmanager
from unittest.mock import MagicMock, patch

import pytest

import app as flask_app
from vectorstore import chroma_store, pgvector_store


def _clear_vector_caches():
    chroma_store._cached_chroma_client.cache_clear()
    chroma_store._cached_chroma_collection.cache_clear()
    chroma_store._cached_pgvector_collection.cache_clear()


def test_backend_selection_and_normalization(monkeypatch):
    monkeypatch.delenv("VECTOR_STORE_BACKEND", raising=False)
    assert chroma_store.get_vector_store_backend() == "chroma"

    for alias in ("http", "remote", "remote_chroma", "chroma_http"):
        monkeypatch.setenv("VECTOR_STORE_BACKEND", alias)
        assert chroma_store.get_vector_store_backend() == "chroma_http"

    monkeypatch.setenv("VECTOR_STORE_BACKEND", "pgvector")
    assert chroma_store.get_vector_store_backend() == "pgvector"


def test_chroma_http_client_configurable_via_env(monkeypatch):
    _clear_vector_caches()
    monkeypatch.setenv("VECTOR_STORE_BACKEND", "chroma_http")
    monkeypatch.setenv("CHROMA_HOST", "chroma.internal")
    monkeypatch.setenv("CHROMA_PORT", "8443")
    monkeypatch.setenv("CHROMA_SSL", "true")
    monkeypatch.setenv("CHROMA_AUTH_TOKEN", "secret-tok")

    with patch.object(chroma_store.chromadb, "HttpClient") as mock_http:
        chroma_store.get_chroma_client()

    mock_http.assert_called_once_with(
        host="chroma.internal",
        port=8443,
        ssl=True,
        headers={"Authorization": "Bearer secret-tok"},
    )
    _clear_vector_caches()


def test_unsupported_backend_raises_value_error(monkeypatch):
    _clear_vector_caches()
    monkeypatch.setenv("VECTOR_STORE_BACKEND", "unknown_db")
    with pytest.raises(ValueError, match="Unsupported VECTOR_STORE_BACKEND"):
        chroma_store.get_collection()
    _clear_vector_caches()


def test_pgvector_requires_database_url(monkeypatch):
    _clear_vector_caches()
    monkeypatch.setenv("VECTOR_STORE_BACKEND", "pgvector")
    with patch.object(pgvector_store, "is_db_configured", return_value=False):
        with pytest.raises(RuntimeError, match="DATABASE_URL"):
            chroma_store.get_collection()
    _clear_vector_caches()


def test_pgvector_rejects_invalid_table_name():
    with patch.object(pgvector_store, "is_db_configured", return_value=True):
        with pytest.raises(ValueError, match="Invalid pgvector table name"):
            pgvector_store.PgVectorCollection(table_name="bad; DROP TABLE users;--")


def test_pgvector_collection_crud_and_query():
    mock_cur = MagicMock()
    mock_conn = MagicMock()
    mock_conn.cursor.return_value.__enter__.return_value = mock_cur

    @contextmanager
    def fake_conn():
        yield mock_conn

    with patch.object(pgvector_store, "is_db_configured", return_value=True), \
         patch.object(pgvector_store, "get_connection", fake_conn), \
         patch.object(pgvector_store, "execute_values") as mock_exec_values:
        col = pgvector_store.PgVectorCollection(table_name="test_chunks")

        # add uses batched execute_values
        col.add(
            ids=["doc1_page_1_chunk_0"],
            embeddings=[[0.1, 0.2, 0.3]],
            documents=["Hello pgvector"],
            metadatas=[{
                "document_id": "doc1",
                "document_hash": "hash1",
                "page_number": 1,
                "chunk_number": 0,
                "filename": "test.pdf",
                "uploaded_at": "2026-12-17T00:00:00Z",
            }],
        )
        executed_sql = "\n".join(call.args[0] for call in mock_cur.execute.call_args_list)
        assert "CREATE EXTENSION IF NOT EXISTS vector;" in executed_sql
        assert "CREATE TABLE IF NOT EXISTS test_chunks" in executed_sql
        mock_exec_values.assert_called_once()
        assert "INSERT INTO test_chunks" in mock_exec_values.call_args.args[1]

        # count
        mock_cur.fetchone.return_value = (42,)
        assert col.count() == 42

        # get with include=None defaults to documents + metadatas
        mock_cur.fetchall.return_value = [
            ("doc1_page_1_chunk_0", "Hello pgvector", {"document_id": "doc1", "page_number": 1})
        ]
        got_default = col.get(where={"document_id": "doc1"})
        assert got_default["documents"] == ["Hello pgvector"]
        assert got_default["metadatas"] == [{"document_id": "doc1", "page_number": 1}]

        # get with $in filter
        got = col.get(where={"document_id": {"$in": ["doc1", "doc2"]}}, include=["documents", "metadatas"])
        assert got["ids"] == ["doc1_page_1_chunk_0"]
        assert got["documents"] == ["Hello pgvector"]
        assert got["metadatas"] == [{"document_id": "doc1", "page_number": 1}]

        # query
        mock_cur.fetchall.return_value = [
            ("doc1_page_1_chunk_0", "Hello pgvector", {"document_id": "doc1", "page_number": 1}, 0.12)
        ]
        q_res = col.query(query_embeddings=[[0.1, 0.2, 0.3]], n_results=3, where={"document_id": "doc1"})
        assert q_res["ids"] == [["doc1_page_1_chunk_0"]]
        assert q_res["documents"] == [["Hello pgvector"]]
        assert q_res["distances"] == [[0.12]]

        # delete
        col.delete(where={"document_id": "doc1"})
        assert any("DELETE FROM test_chunks" in call.args[0] for call in mock_cur.execute.call_args_list)


def test_pgvector_rejects_empty_or_non_finite_vectors():
    with pytest.raises(ValueError, match="empty"):
        pgvector_store._format_vector([])
    with pytest.raises(ValueError, match="non-finite"):
        pgvector_store._format_vector([0.1, float("nan")])


def test_pgvector_collection_cache_respects_table_name(monkeypatch):
    _clear_vector_caches()
    monkeypatch.setenv("VECTOR_STORE_BACKEND", "pgvector")
    monkeypatch.setenv("DATABASE_URL", "postgresql://user:pass@localhost:5432/db")
    monkeypatch.setenv("PGVECTOR_TABLE_NAME", "chunks_a")
    col_a = chroma_store.get_collection()
    monkeypatch.setenv("PGVECTOR_TABLE_NAME", "chunks_b")
    col_b = chroma_store.get_collection()
    assert col_a.table_name == "chunks_a"
    assert col_b.table_name == "chunks_b"
    assert col_a is not col_b
    _clear_vector_caches()


def test_ready_reports_vector_store_backend(monkeypatch):
    flask_app.app.config["TESTING"] = True
    client = flask_app.app.test_client()
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    monkeypatch.setenv("VECTOR_STORE_BACKEND", "pgvector")

    mock_col = MagicMock()
    mock_col.count.return_value = 7

    with patch.object(flask_app, "get_collection", return_value=mock_col), \
         patch.object(flask_app, "is_db_configured", return_value=True), \
         patch.object(flask_app, "check_db_health"):
        res_ok = client.get("/ready")

    assert res_ok.status_code == 200
    assert res_ok.get_json() == {
        "status": "ready",
        "indexed_chunks": 7,
        "database": "connected",
        "vector_store": "pgvector",
    }

    mock_col.count.side_effect = RuntimeError("pgvector down")
    with patch.object(flask_app, "get_collection", return_value=mock_col):
        res_down = client.get("/ready")

    assert res_down.status_code == 503
    assert res_down.get_json() == {
        "status": "not_ready",
        "reason": "vector_store_unavailable",
        "vector_store": "pgvector",
    }
