"""Tests for usage metering & analytics dashboard (#39 non-billing scope)."""

from contextlib import contextmanager
from datetime import datetime, timezone
from unittest.mock import MagicMock, patch

import analytics as analytics_module
import app as flask_app
from db import database


def test_record_query_usage_normalizes_and_handles_bad_values():
    mock_cur = MagicMock()
    mock_conn = MagicMock()
    mock_conn.cursor.return_value.__enter__.return_value = mock_cur

    @contextmanager
    def fake_conn():
        yield mock_conn

    with patch.object(database, "is_db_configured", return_value=True), \
         patch.object(database, "_ensure_schema"), \
         patch.object(database, "get_connection", fake_conn):
        database.record_query_usage(
            owner_id="u1",
            question="  What   is   RAG? ",
            answered=False,
            groundedness={"level": "Low", "score": "bad"},
            tokens_used=-10,
            cached=False,
        )

    assert mock_cur.execute.called
    params = mock_cur.execute.call_args.args[1]
    assert params[0] == "u1"
    assert params[1] == "What   is   RAG?"
    assert params[2] == "what is rag?"
    assert params[3] is False
    assert params[4] == "Low"
    assert params[5] is None
    assert params[6] == 0


def test_get_usage_analytics_aggregates_results():
    mock_cur = MagicMock()
    mock_conn = MagicMock()
    mock_conn.cursor.return_value.__enter__.return_value = mock_cur

    mock_cur.fetchone.side_effect = [
        {"total_queries": 12, "answered_queries": 10, "unanswered_queries": 2, "total_tokens": 4500, "cached_hits": 3},
        {"total_documents": 4, "total_pages": 80, "total_chunks": 120},
    ]
    mock_cur.fetchall.side_effect = [
        [{"date": "2026-12-19", "queries": 12, "unanswered": 2}],
        [{"question": "Summarize?", "count": 5, "answered_count": 5}],
        [{"question": "Missing topic?", "count": 2, "last_asked_at": datetime(2026, 12, 19, tzinfo=timezone.utc)}],
    ]

    @contextmanager
    def fake_conn():
        yield mock_conn

    with patch.object(database, "is_db_configured", return_value=True), \
         patch.object(database, "_ensure_schema"), \
         patch.object(database, "get_connection", fake_conn):
        out = database.get_usage_analytics(owner_id="u1", days=999)

    assert out["days"] == 90
    assert out["summary"]["total_queries"] == 12
    assert out["summary"]["unanswered_queries"] == 2
    assert out["summary"]["total_pages"] == 80
    assert out["top_questions"][0]["count"] == 5
    assert out["unanswered_gaps"][0]["question"] == "Missing topic?"


def test_analytics_route_guards_and_clamps_days(monkeypatch):
    flask_app.app.config["TESTING"] = True
    client = flask_app.app.test_client()

    with patch.object(analytics_module, "is_db_configured", return_value=False):
        assert client.get("/analytics").status_code == 503

    with patch.object(analytics_module, "is_db_configured", return_value=True), \
         patch.object(analytics_module, "is_auth_enabled", return_value=False), \
         patch.object(analytics_module, "get_usage_analytics", return_value={"days": 7, "summary": {}}) as mock_get:
        res = client.get("/analytics?days=not-an-int")
    assert res.status_code == 200
    mock_get.assert_called_once_with(owner_id=None, days=30)


def test_ask_records_usage_for_unanswered_and_answered_queries():
    flask_app.app.config["TESTING"] = True
    client = flask_app.app.test_client()

    with patch.object(flask_app, "is_db_configured", return_value=True), \
         patch.object(flask_app, "get_cached_qa", return_value=None), \
         patch.object(flask_app, "retrieve", return_value=[]), \
         patch.object(flask_app, "ensure_conversation", return_value="conv-1"), \
         patch.object(flask_app, "save_message"), \
         patch.object(flask_app, "record_query_usage") as mock_rec:
        res = client.post("/ask", json={"question": "Unanswered Q?", "document_ids": ["doc-1"]})

    assert res.status_code == 200
    assert mock_rec.call_args.kwargs["answered"] is False
    assert mock_rec.call_args.kwargs["question"] == "Unanswered Q?"
