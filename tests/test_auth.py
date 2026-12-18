"""Per-user authentication and document/conversation ownership isolation (issue #29)."""
import io
import sys
import uuid
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

import pytest

if "gradio" not in sys.modules:
    sys.modules["gradio"] = MagicMock()

from app import app
from db.database import ensure_conversation
from retrieval.retriever import _build_where_filter
from vectorstore.pgvector_store import _build_sql_where


class FakeUserStore:
    """In-memory stand-in for the users table."""

    def __init__(self):
        self.by_name = {}

    def create_user(self, username, password_hash, email=None):
        if username in self.by_name or (email and self.get_user_by_email(email)):
            return None
        user = {
            "id": str(uuid.uuid4()),
            "username": username,
            "password_hash": password_hash,
            "email": email,
            "email_verified": False,
            "verification_code_hash": None,
            "verification_code_expires_at": None,
            "verification_code_sent_at": None,
            "verification_code_attempts": 0,
        }
        self.by_name[username] = user
        return {"id": user["id"], "username": username, "email": email}

    def get_user_by_username(self, username):
        return self.by_name.get(username)

    def get_user_by_email(self, email):
        for user in self.by_name.values():
            if user["email"] and user["email"].lower() == (email or "").lower():
                return user
        return None

    def _by_id(self, user_id):
        return next((u for u in self.by_name.values() if u["id"] == user_id), None)

    def set_verification_code(self, user_id, code_hash, ttl_seconds):
        user = self._by_id(user_id)
        now = datetime.now(timezone.utc)
        user.update(
            verification_code_hash=code_hash,
            verification_code_expires_at=now + timedelta(seconds=ttl_seconds),
            verification_code_sent_at=now,
            verification_code_attempts=0,
        )

    def consume_verification_attempt(self, user_id):
        user = self._by_id(user_id)
        if not user or not user["verification_code_hash"]:
            return None
        user["verification_code_attempts"] += 1
        return {
            "code_hash": user["verification_code_hash"],
            "expired": user["verification_code_expires_at"] <= datetime.now(timezone.utc),
            "attempts": user["verification_code_attempts"],
        }

    def mark_email_verified(self, user_id):
        user = self._by_id(user_id)
        if not user:
            return False
        user.update(email_verified=True, verification_code_hash=None, verification_code_expires_at=None)
        return True

    def get_user_by_id(self, user_id):
        for user in self.by_name.values():
            if user["id"] == user_id:
                return {"id": user["id"], "username": user["username"]}
        return None


@pytest.fixture
def auth_app(monkeypatch):
    store = FakeUserStore()
    monkeypatch.setattr("auth.create_user", store.create_user)
    monkeypatch.setattr("auth.get_user_by_username", store.get_user_by_username)
    monkeypatch.setattr("auth.get_user_by_id", store.get_user_by_id)
    monkeypatch.setattr("auth.get_user_by_email", store.get_user_by_email)
    monkeypatch.setattr("auth.mark_email_verified", store.mark_email_verified)
    monkeypatch.setattr("auth.set_verification_code", store.set_verification_code)
    monkeypatch.setattr("auth.consume_verification_attempt", store.consume_verification_attempt)
    monkeypatch.setattr("app.is_db_configured", lambda: True)
    app.config["AUTH_ENABLED"] = True
    app.config["TESTING"] = True
    try:
        yield store
    finally:
        app.config["AUTH_ENABLED"] = False


def _register(client, username="alice", password="correct-horse"):
    return client.post("/auth/register", json={"username": username, "password": password})


def test_protected_routes_return_401_without_login(auth_app):
    client = app.test_client()
    assert client.get("/documents").status_code == 401
    assert client.get("/conversations").status_code == 401
    assert client.get("/conversations/c1").status_code == 401
    assert client.delete("/documents/d1").status_code == 401
    assert client.post("/ask", json={"question": "q", "document_id": "d1"}).status_code == 401
    assert client.post("/ask/stream", json={"question": "q", "document_id": "d1"}).status_code == 401
    assert client.post("/upload", data={}).status_code == 401
    # Public endpoints stay public
    assert client.get("/health").status_code == 200


def test_home_redirects_to_login_when_signed_out(auth_app):
    client = app.test_client()
    resp = client.get("/")
    assert resp.status_code == 302
    assert resp.headers["Location"].endswith("/login")
    assert client.get("/login").status_code == 200


def test_auth_requires_database(monkeypatch):
    monkeypatch.setattr("app.is_db_configured", lambda: False)
    app.config["AUTH_ENABLED"] = True
    try:
        client = app.test_client()
        assert client.get("/documents").status_code == 503
        assert client.post("/auth/login", json={"username": "a", "password": "b"}).status_code == 503
    finally:
        app.config["AUTH_ENABLED"] = False


def test_auth_routes_404_when_disabled():
    client = app.test_client()
    assert client.post("/auth/login", json={"username": "a", "password": "b"}).status_code == 404
    assert client.get("/auth/me").get_json() == {"auth_enabled": False, "user": None}


def test_register_login_logout_flow(auth_app):
    client = app.test_client()
    resp = _register(client)
    assert resp.status_code == 201
    body = resp.get_json()
    assert body["user"]["username"] == "alice"
    assert body["token"]
    assert "password_hash" not in body["user"]

    me = client.get("/auth/me")
    assert me.status_code == 200
    assert me.get_json()["user"]["username"] == "alice"

    assert client.post("/auth/logout").status_code == 200
    assert client.get("/auth/me").status_code == 401

    assert client.post("/auth/login", json={"username": "alice", "password": "wrong-pass"}).status_code == 401
    assert client.post("/auth/login", json={"username": "nobody", "password": "whatever1"}).status_code == 401
    ok = client.post("/auth/login", json={"username": "alice", "password": "correct-horse"})
    assert ok.status_code == 200
    assert client.get("/auth/me").status_code == 200


def test_register_validation(auth_app):
    client = app.test_client()
    assert _register(client, password="short").status_code == 400
    assert _register(client, username="a!").status_code == 400
    assert _register(client).status_code == 201
    assert _register(app.test_client()).status_code == 409


def test_bearer_token_authenticates_api_clients(auth_app):
    token = _register(app.test_client()).get_json()["token"]
    api = app.test_client()
    with patch("app.db_list_documents", return_value=[]) as mock_list:
        assert api.get("/documents", headers={"Authorization": f"Bearer {token}"}).status_code == 200
    assert mock_list.call_args.kwargs["owner_id"]
    assert api.get("/documents", headers={"Authorization": f"Bearer {token}x"}).status_code == 401


def test_documents_and_conversations_are_scoped_to_owner(auth_app):
    client = app.test_client()
    user_id = _register(client).get_json()["user"]["id"]

    with patch("app.db_list_documents", return_value=[]) as mock_docs, patch(
        "app.list_conversations", return_value=[]
    ) as mock_convs:
        assert client.get("/documents").status_code == 200
        assert client.get("/conversations").status_code == 200
    mock_docs.assert_called_once_with(owner_id=user_id)
    mock_convs.assert_called_once_with(owner_id=user_id)


def test_cannot_query_or_delete_another_users_document(auth_app):
    client = app.test_client()
    _register(client)

    with patch("app.document_belongs_to", return_value=False), patch("app.retrieve") as mock_retrieve:
        resp = client.post("/ask", json={"question": "secret?", "document_id": "bobs-doc"})
        assert resp.status_code == 404
        resp = client.post("/ask/stream", json={"question": "secret?", "document_ids": ["bobs-doc"]})
        assert resp.status_code == 404
        assert client.post("/documents/bobs-doc/insights").status_code == 404
        assert client.post("/documents/bobs-doc/quiz").status_code == 404
        assert client.get("/documents/bobs-doc/page/1").status_code == 404
        assert client.patch("/documents/bobs-doc", json={"filename": "x.pdf"}).status_code == 404
    mock_retrieve.assert_not_called()

    with patch("app.delete_document", return_value=False) as mock_del, patch(
        "app.db_delete_document", return_value=False
    ) as mock_db_del:
        assert client.delete("/documents/bobs-doc").status_code == 404
    assert mock_del.call_args.kwargs["owner_id"]
    assert mock_db_del.call_args.kwargs["owner_id"]


def test_own_document_query_passes_owner_to_retrieval(auth_app):
    client = app.test_client()
    user_id = _register(client).get_json()["user"]["id"]

    with patch("app.document_belongs_to", return_value=True), patch(
        "app.retrieve", return_value=[]
    ) as mock_retrieve, patch("app.get_document_chunks", return_value=[]), patch(
        "app._lookup_qa_cache", return_value=(None, None)
    ), patch("app._persist_turn", return_value=None):
        resp = client.post("/ask", json={"question": "hello", "document_id": "my-doc"})
    assert resp.status_code == 200
    assert mock_retrieve.call_args.kwargs["owner_id"] == user_id


def test_cannot_read_another_users_conversation(auth_app):
    client = app.test_client()
    _register(client)
    with patch("app.conversation_belongs_to", return_value=False), patch(
        "app.get_conversation_messages"
    ) as mock_msgs:
        assert client.get("/conversations/bobs-chat").status_code == 404
    mock_msgs.assert_not_called()

    with patch("app.db_delete_conversation", return_value=False) as mock_del:
        assert client.delete("/conversations/bobs-chat").status_code == 404
    assert mock_del.call_args.kwargs["owner_id"]


def test_upload_tags_document_with_owner(auth_app):
    client = app.test_client()
    user_id = _register(client).get_json()["user"]["id"]
    with patch("app.ingest_pdf", return_value="doc-1") as mock_ingest:
        resp = client.post(
            "/upload",
            data={"file": (io.BytesIO(b"%PDF-1.4 test"), "mine.pdf")},
            content_type="multipart/form-data",
        )
    assert resp.status_code == 200
    assert mock_ingest.call_args.kwargs["owner_id"] == user_id


def test_where_filters_include_owner():
    assert _build_where_filter("d1") == {"document_id": "d1"}
    assert _build_where_filter("d1", owner_id="u1") == {
        "$and": [{"document_id": "d1"}, {"owner_id": "u1"}]
    }
    sql, params = _build_sql_where({"$and": [{"document_id": "d1"}, {"owner_id": "u1"}]})
    assert sql == "WHERE (document_id = %s) AND (metadata ->> %s = %s)"
    assert params == ["d1", "owner_id", "u1"]


def test_ingest_dedup_is_per_owner(monkeypatch, tmp_path):
    from pipeline import ingest

    pdf = tmp_path / "a.pdf"
    pdf.write_bytes(b"%PDF-1.4 data")
    seen = {}

    def fake_find(document_hash, owner_id=None):
        seen["owner_id"] = owner_id
        return None

    captured = {}
    monkeypatch.setattr(ingest, "find_document_by_hash", fake_find)
    monkeypatch.setattr(ingest, "extract_text_from_pdf", lambda p: [{"page_number": 1, "text": "hello"}])
    monkeypatch.setattr(ingest, "chunk_text", lambda pages: [{"text": "hello", "page_number": 1, "chunk_number": 1}])
    monkeypatch.setattr(ingest, "embed_chunks", lambda chunks: [[0.1, 0.2]])
    monkeypatch.setattr(ingest, "add_chunks", lambda c, v, m: captured.setdefault("meta", m))
    monkeypatch.setattr(ingest, "save_pdf", lambda *a: None)
    monkeypatch.setattr(ingest, "upsert_document", lambda *a, **k: captured.setdefault("upsert", k))

    ingest.ingest_pdf(str(pdf), filename="a.pdf", owner_id="u1")
    assert seen["owner_id"] == "u1"
    assert captured["meta"][0]["owner_id"] == "u1"
    assert captured["upsert"]["owner_id"] == "u1"


def test_ensure_conversation_never_reuses_another_users_id(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgresql://user:pass@localhost:5432/db")
    mock_cursor = MagicMock()
    mock_cursor.fetchone.return_value = None  # ON CONFLICT ... WHERE owner matches -> no row
    mock_conn = MagicMock()
    mock_conn.cursor.return_value.__enter__.return_value = mock_cursor

    with patch("db.database._SCHEMA_INITIALIZED", True), patch("db.database.get_connection") as mock_get_conn:
        mock_get_conn.return_value.__enter__.return_value = mock_conn
        conv_id = ensure_conversation("bobs-chat", title="hi", owner_id="alice-id")

    assert conv_id != "bobs-chat"
    last_insert = mock_cursor.execute.call_args_list[-1].args
    assert last_insert[1] == (conv_id, "hi", "alice-id")
