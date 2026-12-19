"""Tests for embeddable Ask-Our-Docs widget & metered scoped API keys (#35)."""

import json
from unittest.mock import patch

import pytest

from app import app
from db.database import hash_api_key
import widget as widget_module


@pytest.fixture
def widget_env(monkeypatch):
    state = {
        "owner": "u-owner",
        "owned_docs": {"doc-1", "doc-2"},
        "keys": {},  # key_hash -> dict
    }

    def filter_owned(doc_ids, owner_id=None):
        return [d for d in doc_ids if d in state["owned_docs"]]

    def create_key(name, document_ids, owner_id=None):
        raw = "sk-test-secret-key-12345"
        kh = hash_api_key(raw)
        state["keys"][kh] = {
            "id": "key-1",
            "key_prefix": raw[:10],
            "name": name,
            "owner_id": owner_id,
            "document_ids": list(document_ids),
            "requests_count": 0,
            "revoked": False,
        }
        return {
            "id": "key-1",
            "api_key": raw,
            "key_prefix": raw[:10],
            "name": name,
            "document_ids": list(document_ids),
            "requests_count": 0,
        }

    def list_keys(owner_id=None):
        return [
            {k: v for k, v in row.items() if k != "revoked"}
            for row in state["keys"].values()
            if owner_id is None or row["owner_id"] == owner_id
        ]

    def revoke_key(key_id, owner_id=None):
        for row in state["keys"].values():
            if row["id"] == key_id and not row["revoked"] and (owner_id is None or row["owner_id"] == owner_id):
                row["revoked"] = True
                return True
        return False

    def resolve_key(raw_key):
        if not raw_key or not raw_key.startswith("sk-"):
            return None
        row = state["keys"].get(hash_api_key(raw_key))
        if not row or row["revoked"]:
            return None
        row["requests_count"] += 1
        return dict(row)

    monkeypatch.setattr(widget_module, "is_db_configured", lambda: True)
    monkeypatch.setattr(widget_module, "is_auth_enabled", lambda: True)
    monkeypatch.setattr(widget_module, "current_owner_id", lambda: state["owner"])
    monkeypatch.setattr(widget_module, "filter_owned_documents", filter_owned)
    monkeypatch.setattr(widget_module, "create_scoped_api_key", create_key)
    monkeypatch.setattr(widget_module, "list_scoped_api_keys", list_keys)
    monkeypatch.setattr(widget_module, "revoke_scoped_api_key", revoke_key)
    monkeypatch.setattr(widget_module, "resolve_and_meter_api_key", resolve_key)
    monkeypatch.setattr("app.is_db_configured", lambda: True)
    monkeypatch.setattr("app.resolve_current_user", lambda: {"id": state["owner"], "username": "alice"})

    app.config["AUTH_ENABLED"] = True
    app.config["TESTING"] = True
    try:
        yield state
    finally:
        app.config["AUTH_ENABLED"] = False


def test_api_key_lifecycle_scoping_and_metering(widget_env):
    client = app.test_client()

    # Rejects unowned or empty document_ids
    assert client.post("/api-keys", json={"name": "Docs", "document_ids": []}).status_code == 400
    assert client.post("/api-keys", json={"name": "Docs", "document_ids": ["doc-unknown"]}).status_code == 404

    # Create scoped key
    res = client.post("/api-keys", json={"name": "Public Docs", "document_ids": ["doc-1"]})
    assert res.status_code == 201
    created = res.get_json()["api_key"]
    raw_key = created["api_key"]
    assert raw_key.startswith("sk-")
    assert raw_key not in widget_env["keys"]
    assert hash_api_key(raw_key) in widget_env["keys"]

    # List keys returns metadata without plaintext secret
    listed = client.get("/api-keys").get_json()["api_keys"]
    assert len(listed) == 1
    assert "api_key" not in listed[0]
    assert listed[0]["key_prefix"] == raw_key[:10]

    # Out-of-scope document request is rejected (403)
    bad_scope = client.post(
        "/api/widget/ask/stream",
        headers={"X-API-Key": raw_key},
        json={"question": "Hello?", "document_ids": ["doc-2"]},
    )
    assert bad_scope.status_code == 403

    # Valid scoped request streams sources + tokens + done and increments requests_count
    chunks = [{"text": "Install via pip.", "page_number": 2, "chunk_number": 0, "document_id": "doc-1", "filename": "guide.pdf"}]
    with patch.object(widget_module, "retrieve", return_value=chunks) as mock_ret, \
         patch.object(widget_module, "generate_answer_stream", return_value=iter(["Install ", "with pip."])):
        ok = client.post(
            "/api/widget/ask/stream",
            headers={"Authorization": f"Bearer {raw_key}"},
            json={"question": "How do I install?"},
        )
        raw_sse = ok.get_data(as_text=True)

    assert ok.status_code == 200
    assert ok.headers["Access-Control-Allow-Origin"] == "*"
    assert mock_ret.call_args.args[1] == ["doc-1"]
    assert mock_ret.call_args.kwargs["owner_id"] == "u-owner"
    events = [json.loads(line.replace("data: ", "", 1)) for line in raw_sse.splitlines() if line.startswith("data: ")]
    assert events[0]["type"] == "sources"
    assert events[1]["text"] == "Install "
    assert events[-1]["type"] == "done"
    assert widget_env["keys"][hash_api_key(raw_key)]["requests_count"] == 2

    # Revoking key blocks further widget calls (401)
    assert client.delete("/api-keys/key-1").status_code == 200
    revoked_res = client.post(
        "/api/widget/ask/stream",
        headers={"X-API-Key": raw_key},
        json={"question": "Still works?"},
    )
    assert revoked_res.status_code == 401


def test_widget_js_and_cors_preflight():
    client = app.test_client()
    js_res = client.get("/widget.js")
    assert js_res.status_code == 200
    assert "application/javascript" in js_res.content_type
    assert "/api/widget/ask/stream" in js_res.get_data(as_text=True)

    pre = client.open("/api/widget/ask/stream", method="OPTIONS")
    assert pre.status_code == 204
    assert pre.headers["Access-Control-Allow-Origin"] == "*"
    assert "X-API-Key" in pre.headers["Access-Control-Allow-Headers"]


def test_widget_edge_cases_non_string_docs_accent_sanitization_and_rate_limit(widget_env):
    client = app.test_client()

    # Non-string document_ids returns 400
    assert client.post("/api-keys", json={"name": "Bad", "document_ids": [123]}).status_code == 400
    assert client.post("/api-keys", json={"name": 123, "document_ids": ["doc-1"]}).status_code == 400

    # Empty or non-string question returns 400
    raw_key = client.post("/api-keys", json={"name": "Edge", "document_ids": ["doc-1"]}).get_json()["api_key"]["api_key"]
    assert client.post("/api/widget/ask/stream", headers={"X-API-Key": raw_key}, json={"question": 99}).status_code == 400

    # Accent sanitization regex is present in /widget.js
    js_body = client.get("/widget.js").get_data(as_text=True)
    assert "^#[0-9a-fA-F]{3,8}$" in js_body

    # Rate limiter enforces 429 when enabled
    widget_module.widget_limiter.reset()
    app.config["ENABLE_RATE_LIMIT_IN_TESTS"] = True
    try:
        with patch.object(widget_module.widget_limiter, "is_allowed", return_value=False):
            rl = client.post("/api/widget/ask/stream", headers={"X-API-Key": raw_key}, json={"question": "Hi?"})
        assert rl.status_code == 429
    finally:
        app.config.pop("ENABLE_RATE_LIMIT_IN_TESTS", None)
