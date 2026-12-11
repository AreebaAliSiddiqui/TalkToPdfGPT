from unittest.mock import MagicMock, patch

from app import app
from db.database import (
    check_db_health,
    db_list_documents,
    ensure_conversation,
    get_cached_insights,
    is_db_configured,
    save_cached_insights,
    upsert_document,
)


def test_db_helpers_noop_when_unconfigured():
    assert is_db_configured() is False
    assert check_db_health() is False
    assert db_list_documents() == []
    assert get_cached_insights("doc-1") is None
    conv_id = ensure_conversation(None, "title")
    assert isinstance(conv_id, str) and len(conv_id) > 0


def test_db_upsert_and_list_with_mocked_connection(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgresql://user:pass@localhost:5432/db")
    mock_cursor = MagicMock()
    mock_cursor.fetchall.return_value = [
        {"document_id": "d1", "filename": "a.pdf", "page_count": 2, "chunk_count": 3, "uploaded_at": "2026-01-01T00:00:00Z"}
    ]
    mock_conn = MagicMock()
    mock_conn.cursor.return_value.__enter__.return_value = mock_cursor

    with patch("db.database._SCHEMA_INITIALIZED", True), patch(
        "db.database.get_connection"
    ) as mock_get_conn:
        mock_get_conn.return_value.__enter__.return_value = mock_conn
        upsert_document("d1", "a.pdf", "hash1", 2, 3)
        docs = db_list_documents()

    assert len(docs) == 1
    assert docs[0]["document_id"] == "d1"


def test_save_cached_insights_handles_fk_error_gracefully(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgresql://user:pass@localhost:5432/db")
    with patch("db.database._SCHEMA_INITIALIZED", True), patch(
        "db.database.get_connection", side_effect=Exception("fk violation")
    ):
        # Should log warning and not raise
        save_cached_insights("missing-doc", {"summary": ["ok"]})


def test_conversations_endpoints():
    client = app.test_client()
    assert client.get("/conversations").get_json() == {"conversations": []}
    assert client.get("/conversations/c1").get_json() == {"conversation_id": "c1", "messages": []}

    with patch("app.is_db_configured", return_value=True), patch(
        "app.list_conversations", return_value=[{"id": "c1", "title": "Hello"}]
    ), patch(
        "app.get_conversation_messages", return_value=[{"role": "user", "content": "Hi"}]
    ), patch("app.db_delete_conversation", side_effect=[True, False]):
        assert client.get("/conversations").get_json()["conversations"][0]["id"] == "c1"
        assert client.get("/conversations/c1").get_json()["messages"][0]["content"] == "Hi"
        assert client.delete("/conversations/c1").status_code == 200
        assert client.delete("/conversations/missing").status_code == 404
