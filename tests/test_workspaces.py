"""Tests for team workspaces, role-based collections, and shareable citation links (#36)."""

from unittest.mock import patch

import pytest

from app import app
from db.database import hash_share_token
import workspaces as ws_module


@pytest.fixture
def ws_env(monkeypatch):
    state = {
        "users": {
            "u-owner": {"id": "u-owner", "username": "alice", "email": "alice@example.com"},
            "u-editor": {"id": "u-editor", "username": "bob", "email": "bob@example.com"},
            "u-viewer": {"id": "u-viewer", "username": "carol", "email": "carol@example.com"},
            "u-outsider": {"id": "u-outsider", "username": "dave", "email": "dave@example.com"},
        },
        "current_user": "u-owner",
        "workspaces": {},
        "members": {},  # (ws_id, user_id) -> role
        "docs": {"doc-1": "u-owner", "doc-2": "u-outsider"},
        "ws_docs": set(),  # (ws_id, doc_id)
        "convs": {"conv-1": "u-owner"},
        "ws_convs": set(),
        "messages": {
            "conv-1": [
                {"role": "user", "content": "What is in p.3?", "sources": []},
                {
                    "role": "assistant",
                    "content": "Key clause on page 3.",
                    "sources": [{"index": 1, "document_id": "doc-1", "page_number": 3, "snippet": "Key clause", "filename": "contract.pdf"}],
                },
            ]
        },
        "shares": {},  # token_hash -> dict
    }

    def current_user():
        return state["users"].get(state["current_user"])

    def create_ws(name, owner_id):
        ws_id = "ws-1"
        state["workspaces"][ws_id] = {"id": ws_id, "name": name, "created_by": owner_id}
        state["members"][(ws_id, owner_id)] = "owner"
        return {**state["workspaces"][ws_id], "role": "owner"}

    def list_ws(uid):
        return [
            {**ws, "role": state["members"][(ws_id, uid)]}
            for ws_id, ws in state["workspaces"].items()
            if (ws_id, uid) in state["members"]
        ]

    def get_role(ws_id, uid):
        return state["members"].get((ws_id, uid))

    def list_members(ws_id):
        return [
            {"user_id": uid, "username": state["users"][uid]["username"], "role": role}
            for (wid, uid), role in state["members"].items()
            if wid == ws_id
        ]

    def upsert_member(ws_id, uid, role):
        state["members"][(ws_id, uid)] = role
        return {"workspace_id": ws_id, "user_id": uid, "role": role}

    def count_owners(ws_id):
        return sum(1 for (wid, _), r in state["members"].items() if wid == ws_id and r == "owner")

    def remove_member(ws_id, uid):
        return state["members"].pop((ws_id, uid), None) is not None

    def del_ws(ws_id):
        return state["workspaces"].pop(ws_id, None) is not None

    def create_share(conv_id, created_by=None, ttl_seconds=None):
        token = "plain-secret-token-123"
        th = hash_share_token(token)
        state["shares"][th] = {"conversation_id": conv_id, "created_by": created_by, "revoked": False, "title": "Contract QA"}
        return {"token": token, "conversation_id": conv_id, "expires_at": None}

    def resolve_share(token):
        row = state["shares"].get(hash_share_token(token))
        if not row or row["revoked"]:
            return None
        return row

    def revoke_shares(conv_id):
        count = 0
        for row in state["shares"].values():
            if row["conversation_id"] == conv_id and not row["revoked"]:
                row["revoked"] = True
                count += 1
        return count

    monkeypatch.setattr(ws_module, "is_db_configured", lambda: True)
    monkeypatch.setattr(ws_module, "is_auth_enabled", lambda: True)
    monkeypatch.setattr(ws_module, "resolve_current_user", current_user)
    monkeypatch.setattr(ws_module, "current_owner_id", lambda: state["current_user"])
    monkeypatch.setattr(ws_module, "create_workspace", create_ws)
    monkeypatch.setattr(ws_module, "list_workspaces_for_user", list_ws)
    monkeypatch.setattr(ws_module, "get_workspace", lambda wid: state["workspaces"].get(wid))
    monkeypatch.setattr(ws_module, "delete_workspace", del_ws)
    monkeypatch.setattr(ws_module, "get_workspace_member_role", get_role)
    monkeypatch.setattr(ws_module, "list_workspace_members", list_members)
    monkeypatch.setattr(ws_module, "upsert_workspace_member", upsert_member)
    monkeypatch.setattr(ws_module, "count_workspace_owners", count_owners)
    monkeypatch.setattr(ws_module, "remove_workspace_member", remove_member)
    monkeypatch.setattr(ws_module, "get_user_by_username", lambda u: next((x for x in state["users"].values() if x["username"] == u), None))
    monkeypatch.setattr(ws_module, "get_user_by_email", lambda e: next((x for x in state["users"].values() if x["email"] == e), None))
    monkeypatch.setattr(ws_module, "document_belongs_to_owner", lambda d, o: state["docs"].get(d) == o)
    monkeypatch.setattr(ws_module, "add_workspace_document", lambda wid, d, by: state["ws_docs"].add((wid, d)))
    monkeypatch.setattr(ws_module, "remove_workspace_document", lambda wid, d: state["ws_docs"].discard((wid, d)) is None)
    monkeypatch.setattr(ws_module, "list_workspace_documents", lambda wid: [{"document_id": d} for (w, d) in state["ws_docs"] if w == wid])
    monkeypatch.setattr(ws_module, "workspace_has_document", lambda wid, d: (wid, d) in state["ws_docs"])
    monkeypatch.setattr(ws_module, "conversation_belongs_to", lambda c, o: state["convs"].get(c) == o)
    monkeypatch.setattr(ws_module, "add_workspace_conversation", lambda wid, c, by: state["ws_convs"].add((wid, c)))
    monkeypatch.setattr(ws_module, "remove_workspace_conversation", lambda wid, c: state["ws_convs"].discard((wid, c)) is None)
    monkeypatch.setattr(ws_module, "list_workspace_conversations", lambda wid: [{"id": c} for (w, c) in state["ws_convs"] if w == wid])
    monkeypatch.setattr(ws_module, "workspace_has_conversation", lambda wid, c: (wid, c) in state["ws_convs"])
    monkeypatch.setattr(ws_module, "get_conversation_messages", lambda c: state["messages"].get(c, []))
    monkeypatch.setattr(ws_module, "create_share_link", create_share)
    monkeypatch.setattr(ws_module, "resolve_share_link", resolve_share)
    monkeypatch.setattr(ws_module, "revoke_share_links", revoke_shares)
    monkeypatch.setattr(ws_module, "render_pdf_page_png", lambda doc_id, page, dpi=150, highlight=None: b"\x89PNG-fake")
    monkeypatch.setattr("app.is_db_configured", lambda: True)
    monkeypatch.setattr("app.resolve_current_user", current_user)

    app.config["AUTH_ENABLED"] = True
    app.config["TESTING"] = True
    try:
        yield state
    finally:
        app.config["AUTH_ENABLED"] = False


def test_workspace_rbac_and_shared_collections(ws_env):
    client = app.test_client()

    # Owner creates workspace and adds editor + viewer
    res = client.post("/workspaces", json={"name": "Legal Team"})
    assert res.status_code == 201
    ws_id = res.get_json()["workspace"]["id"]

    assert client.post(f"/workspaces/{ws_id}/members", json={"username": "bob", "role": "editor"}).status_code == 200
    assert client.post(f"/workspaces/{ws_id}/members", json={"email": "carol@example.com", "role": "viewer"}).status_code == 200

    # Cannot remove or demote last owner
    assert client.delete(f"/workspaces/{ws_id}/members/u-owner").status_code == 400
    assert client.post(f"/workspaces/{ws_id}/members", json={"username": "alice", "role": "viewer"}).status_code == 400

    # Owner shares own document; cannot share outsider's document
    assert client.post(f"/workspaces/{ws_id}/documents", json={"document_id": "doc-1"}).status_code == 201
    assert client.post(f"/workspaces/{ws_id}/documents", json={"document_id": "doc-2"}).status_code == 404

    # Viewer can read workspace & preview shared doc, cannot add docs or members or delete workspace
    ws_env["current_user"] = "u-viewer"
    assert client.get(f"/workspaces/{ws_id}").status_code == 200
    assert client.get(f"/workspaces/{ws_id}/documents/doc-1/page/3").status_code == 200
    assert client.post(f"/workspaces/{ws_id}/documents", json={"document_id": "doc-1"}).status_code == 403
    assert client.post(f"/workspaces/{ws_id}/members", json={"username": "dave", "role": "viewer"}).status_code == 403
    assert client.delete(f"/workspaces/{ws_id}").status_code == 403

    # Editor cannot delete workspace or manage members
    ws_env["current_user"] = "u-editor"
    assert client.delete(f"/workspaces/{ws_id}").status_code == 403
    assert client.post(f"/workspaces/{ws_id}/members", json={"username": "dave", "role": "viewer"}).status_code == 403

    # Outsider gets 404
    ws_env["current_user"] = "u-outsider"
    assert client.get(f"/workspaces/{ws_id}").status_code == 404


def test_shareable_citation_links_are_read_only_and_page_scoped(ws_env):
    client = app.test_client()

    # Owner creates a share link
    res = client.post("/conversations/conv-1/share", json={"ttl_seconds": 3600})
    assert res.status_code == 201
    body = res.get_json()
    token = body["token"]
    assert "/shared/" in body["url"]
    # Plaintext token is never stored as DB key
    assert token not in ws_env["shares"]
    assert hash_share_token(token) in ws_env["shares"]

    # Unauthenticated viewer can open HTML page and JSON API
    ws_env["current_user"] = None
    assert client.get(f"/shared/{token}").status_code == 200
    api_res = client.get(f"/api/shared/{token}")
    assert api_res.status_code == 200
    assert api_res.get_json()["title"] == "Contract QA"

    # Cited page preview works; uncited page or other doc is blocked (404)
    assert client.get(f"/shared/{token}/page/doc-1/3").status_code == 200
    assert client.get(f"/shared/{token}/page/doc-1/99").status_code == 404
    assert client.get(f"/shared/{token}/page/doc-2/3").status_code == 404

    # Revoking kills the link immediately
    ws_env["current_user"] = "u-owner"
    assert client.delete("/conversations/conv-1/share").status_code == 200
    ws_env["current_user"] = None
    assert client.get(f"/api/shared/{token}").status_code == 404
    assert client.get(f"/shared/{token}").status_code == 404
    assert client.get(f"/shared/{token}/page/doc-1/3").status_code == 404


def test_workspace_input_validation_and_dpi_clamping(ws_env):
    client = app.test_client()
    assert client.post("/workspaces", json={"name": 123}).status_code == 400
    assert ws_module._parse_dpi("10000") == 300
    assert ws_module._parse_dpi("10") == 72
    assert ws_module._parse_dpi("bad") == 150
    assert ws_module._is_citation_in_messages(
        [{"sources": [{"document_id": "doc-1", "page_number": "not-an-int"}]}],
        "doc-1",
        3,
    ) is False
