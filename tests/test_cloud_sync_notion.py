import base64
from urllib.parse import parse_qs, urlparse

from cryptography.fernet import Fernet
import pytest
import requests

import app as flask_app
from cloud_sync.crypto import decrypt_token
from cloud_sync.providers import (
    ProviderAuthError,
    ProviderConfigurationError,
    ProviderError,
    get_provider,
    list_providers,
)
from cloud_sync.providers import notion as n
from cloud_sync.store import get_sync_store, reset_sync_store_for_tests


class FakeResponse:
    def __init__(self, status_code=200, payload=None, headers=None):
        self.status_code = status_code
        self._payload = payload
        self.headers = headers or {}
        self.closed = False

    def json(self):
        if self._payload is None:
            raise ValueError("no json")
        return self._payload

    def close(self):
        self.closed = True


@pytest.fixture
def notion_env(monkeypatch):
    monkeypatch.setenv("NOTION_CLIENT_ID", "notion-client-id")
    monkeypatch.setenv("NOTION_CLIENT_SECRET", "notion-client-secret")
    monkeypatch.setenv("NOTION_REDIRECT_URI", "http://localhost:5000/sync/notion/callback")
    monkeypatch.setenv("SYNC_HTTP_TIMEOUT_SECONDS", "5")
    monkeypatch.setenv("SYNC_HTTP_ATTEMPTS", "2")
    monkeypatch.setenv("SYNC_RETRY_BACKOFF_SECONDS", "0")
    monkeypatch.setenv("SYNC_MAX_FILE_BYTES", str(1024 * 1024))
    monkeypatch.setattr(n.time, "sleep", lambda seconds: None)


@pytest.fixture
def notion_app_env(notion_env, monkeypatch):
    reset_sync_store_for_tests()
    monkeypatch.setenv("SYNC_TOKEN_ENCRYPTION_KEY", Fernet.generate_key().decode())
    monkeypatch.setenv("SYNC_ALLOW_OWNER_OVERRIDE", "true")
    monkeypatch.setitem(flask_app.app.config, "API_AUTH_TOKEN", "")
    monkeypatch.setitem(flask_app.app.config, "TESTING", True)
    yield
    reset_sync_store_for_tests()


def _client():
    flask_app.app.config["TESTING"] = True
    return flask_app.app.test_client()


def _expected_basic_auth():
    raw = b"notion-client-id:notion-client-secret"
    return "Basic " + base64.b64encode(raw).decode("ascii")


def _connect_notion(client, owner=None, code="notion-code"):
    headers = {"X-Sync-Owner-Id": owner} if owner else {}
    start = client.post("/sync/notion/connect", headers=headers)
    assert start.status_code == 200, start.get_data(as_text=True)
    auth_url = start.get_json()["authorization_url"]
    query = parse_qs(urlparse(auth_url).query)
    assert auth_url.startswith(n.AUTH_URL)
    assert query["owner"] == ["user"]
    assert query["client_id"] == ["notion-client-id"]
    assert query["response_type"] == ["code"]
    assert query["redirect_uri"] == ["http://localhost:5000/sync/notion/callback"]
    assert "scope" not in query
    assert "notion-client-secret" not in auth_url
    callback = client.get(
        "/sync/notion/callback",
        query_string={"state": query["state"][0], "code": code},
        headers=headers,
    )
    return callback, query


class FakeNotionAPI:
    def __init__(self):
        self.calls = []
        self.workspace_id = "ws-alpha"
        self.workspace_name = "Alpha Workspace"
        self.access_token = "ntn_access_1"
        self.refresh_token = "ntn_refresh_1"
        self.search_pages = [
            {
                "results": [
                    {
                        "object": "page",
                        "id": "page-1",
                        "properties": {
                            "title": {
                                "type": "title",
                                "title": [{"plain_text": "Handbook"}],
                            }
                        },
                    },
                    {
                        "object": "database",
                        "id": "db-ignored",
                    },
                ],
                "has_more": True,
                "next_cursor": "cursor-2",
            },
            {
                "results": [
                    {
                        "object": "page",
                        "id": "page-2",
                        "properties": {
                            "Name": {
                                "type": "title",
                                "title": [{"text": {"content": "Policies"}}],
                            }
                        },
                    },
                    {
                        "object": "page",
                        "id": "page-3",
                        "properties": {
                            "title": {"type": "title", "title": []},
                        },
                    },
                ],
                "has_more": False,
                "next_cursor": None,
            },
        ]
        self.search_index = 0
        self.revoke_status = 200
        self.revoke_exception = None

    def post(self, url, headers=None, json=None, timeout=None, **kwargs):
        self.calls.append({"method": "POST", "url": url, "headers": headers or {}, "json": json})
        if url == n.TOKEN_URL:
            assert (headers or {}).get("Authorization") == _expected_basic_auth()
            assert (headers or {}).get("Notion-Version") == n.NOTION_API_VERSION
            if json.get("grant_type") == "authorization_code":
                return FakeResponse(200, {
                    "access_token": self.access_token,
                    "refresh_token": self.refresh_token,
                    "workspace_id": self.workspace_id,
                    "workspace_name": self.workspace_name,
                })
            if json.get("grant_type") == "refresh_token":
                return FakeResponse(200, {
                    "access_token": "ntn_access_2",
                    "refresh_token": "ntn_refresh_2",
                    "workspace_id": self.workspace_id,
                    "workspace_name": self.workspace_name,
                })
            return FakeResponse(400, {"error": "unsupported_grant_type"})
        if url == n.REVOKE_URL:
            if self.revoke_exception is not None:
                raise self.revoke_exception
            return FakeResponse(self.revoke_status, {})
        if url == n.SEARCH_URL:
            assert (headers or {}).get("Authorization") == f"Bearer {self.access_token}"
            assert (headers or {}).get("Notion-Version") == n.NOTION_API_VERSION
            assert json.get("filter") == {"property": "object", "value": "page"}
            page = self.search_pages[min(self.search_index, len(self.search_pages) - 1)]
            self.search_index += 1
            return FakeResponse(200, page)
        raise AssertionError(f"Unexpected POST {url}")


def test_notion_provider_registered_with_metadata(notion_env):
    provider = get_provider("notion")
    assert provider.name == "notion"
    assert provider.label == "Notion"
    assert provider.is_configured() is True
    assert provider.item_label == "pages"
    assert provider.item_label_singular == "page"
    assert "share" in provider.help_text.lower()

    providers = {item["name"]: item for item in list_providers()}
    assert providers["notion"]["item_label"] == "pages"
    assert providers["notion"]["item_label_singular"] == "page"
    assert providers["google_drive"]["item_label"] == "folders"
    assert providers["dropbox"]["item_label"] == "folders"


def test_notion_authorization_url_params(notion_env):
    provider = get_provider("notion")
    url = provider.authorization_url("state-abc", "http://localhost:5000/sync/notion/callback")
    query = parse_qs(urlparse(url).query)
    assert url.startswith(n.AUTH_URL)
    assert query == {
        "owner": ["user"],
        "client_id": ["notion-client-id"],
        "redirect_uri": ["http://localhost:5000/sync/notion/callback"],
        "response_type": ["code"],
        "state": ["state-abc"],
    }
    assert "scope" not in query
    assert "notion-client-secret" not in url


def test_notion_missing_configuration_raises(monkeypatch):
    monkeypatch.delenv("NOTION_CLIENT_ID", raising=False)
    monkeypatch.delenv("NOTION_CLIENT_SECRET", raising=False)
    provider = get_provider("notion")
    assert provider.is_configured() is False
    with pytest.raises(ProviderConfigurationError):
        provider.authorization_url("state", "http://localhost:5000/sync/notion/callback")


def test_notion_exchange_and_refresh_basic_auth_and_rotation(notion_env, monkeypatch):
    api = FakeNotionAPI()
    monkeypatch.setattr(n.requests, "post", api.post)
    provider = get_provider("notion")

    tokens = provider.exchange_code("code-1", "http://localhost:5000/sync/notion/callback")
    assert tokens.access_token == "ntn_access_1"
    assert tokens.refresh_token == "ntn_refresh_1"
    assert tokens.expires_at is None
    assert tokens.provider_account_id == "ws-alpha"
    assert tokens.account_label == "Alpha Workspace"

    refreshed = provider.refresh_access_token("ntn_refresh_1")
    assert refreshed.access_token == "ntn_access_2"
    assert refreshed.refresh_token == "ntn_refresh_2"
    assert refreshed.expires_at is None

    token_calls = [c for c in api.calls if c["url"] == n.TOKEN_URL]
    assert len(token_calls) == 2
    assert token_calls[0]["json"] == {
        "grant_type": "authorization_code",
        "code": "code-1",
        "redirect_uri": "http://localhost:5000/sync/notion/callback",
    }
    assert token_calls[1]["json"] == {
        "grant_type": "refresh_token",
        "refresh_token": "ntn_refresh_1",
    }


def test_notion_search_pagination_and_title_extraction(notion_env, monkeypatch):
    api = FakeNotionAPI()
    monkeypatch.setattr(n.requests, "post", api.post)
    provider = get_provider("notion")

    folders = provider.list_folders("ntn_access_1")
    assert [(f.id, f.name) for f in folders] == [
        ("page-1", "Handbook"),
        ("page-2", "Policies"),
        ("page-3", "Untitled page"),
    ]
    search_calls = [c for c in api.calls if c["url"] == n.SEARCH_URL]
    assert len(search_calls) == 2
    assert "start_cursor" not in search_calls[0]["json"]
    assert search_calls[1]["json"]["start_cursor"] == "cursor-2"


def test_notion_429_respects_retry_after(notion_env, monkeypatch):
    sleeps = []
    monkeypatch.setattr(n.time, "sleep", sleeps.append)
    calls = {"count": 0}

    def fake_post(url, headers=None, json=None, timeout=None):
        calls["count"] += 1
        if calls["count"] == 1:
            return FakeResponse(429, {"code": "rate_limited"}, headers={"Retry-After": "3"})
        return FakeResponse(200, {"results": [], "has_more": False})

    monkeypatch.setattr(n.requests, "post", fake_post)
    provider = get_provider("notion")
    assert provider.list_folders("ntn_access_1") == []
    assert calls["count"] == 2
    assert sleeps == [3.0]


def test_notion_revoke_tries_both_tokens_and_swallows_errors(notion_env, monkeypatch):
    api = FakeNotionAPI()
    api.revoke_status = 500
    monkeypatch.setattr(n.requests, "post", api.post)
    provider = get_provider("notion")

    provider.revoke(access_token="ntn_access_1", refresh_token="ntn_refresh_1")
    revoke_calls = [c for c in api.calls if c["url"] == n.REVOKE_URL]
    assert len(revoke_calls) == 2
    assert revoke_calls[0]["json"] == {"token": "ntn_access_1"}
    assert revoke_calls[1]["json"] == {"token": "ntn_refresh_1"}
    assert all(c["headers"].get("Authorization") == _expected_basic_auth() for c in revoke_calls)


def test_notion_wrong_state_rejected(notion_app_env, monkeypatch):
    api = FakeNotionAPI()
    monkeypatch.setattr(n.requests, "post", api.post)
    client = _client()
    response = client.get(
        "/sync/notion/callback",
        query_string={"state": "wrong-state", "code": "abc"},
        headers={"X-Sync-Owner-Id": "user-a"},
    )
    assert response.status_code == 302
    assert "reason=invalid_state" in response.headers["Location"]
    assert not any(c["url"] == n.TOKEN_URL for c in api.calls)


def test_notion_reconnect_same_and_different_workspace(notion_app_env, monkeypatch):
    api = FakeNotionAPI()
    monkeypatch.setattr(n.requests, "post", api.post)
    client = _client()
    store = get_sync_store()

    cb1, _ = _connect_notion(client, owner="user-a")
    assert cb1.status_code == 302
    assert "sync=connected" in cb1.headers["Location"]
    conn = store.get_connection_by_provider("user-a", "notion")
    assert conn is not None
    assert conn["provider_account_id"] == "ws-alpha"
    assert conn["account_email"] == "Alpha Workspace"
    assert conn["token_expires_at"] is None
    assert decrypt_token(conn["access_token_encrypted"]) == "ntn_access_1"
    assert decrypt_token(conn["refresh_token_encrypted"]) == "ntn_refresh_1"

    # Add a page source
    add = client.post(
        f"/sync/connections/{conn['connection_id']}/sources",
        json={"folder_id": "page-1"},
        headers={"X-Sync-Owner-Id": "user-a"},
    )
    assert add.status_code == 201
    assert len(store.list_sources("user-a")) == 1

    # Reconnect SAME workspace -> keeps sources
    api.access_token = "ntn_access_same"
    api.refresh_token = "ntn_refresh_same"
    api.search_index = 0
    cb2, _ = _connect_notion(client, owner="user-a")
    assert cb2.status_code == 302
    conn_same = store.get_connection_by_provider("user-a", "notion")
    assert conn_same["connection_id"] == conn["connection_id"]
    assert decrypt_token(conn_same["access_token_encrypted"]) == "ntn_access_same"
    assert decrypt_token(conn_same["refresh_token_encrypted"]) == "ntn_refresh_same"
    assert len(store.list_sources("user-a")) == 1

    # Reconnect DIFFERENT workspace -> revokes old & replaces sources
    api.workspace_id = "ws-beta"
    api.workspace_name = "Beta Workspace"
    api.access_token = "ntn_access_beta"
    api.refresh_token = "ntn_refresh_beta"
    cb3, _ = _connect_notion(client, owner="user-a")
    assert cb3.status_code == 302
    conn_beta = store.get_connection_by_provider("user-a", "notion")
    assert conn_beta["provider_account_id"] == "ws-beta"
    assert conn_beta["account_email"] == "Beta Workspace"
    assert conn_beta["connection_id"] != conn["connection_id"]
    assert store.list_sources("user-a") == []
    assert len([c for c in api.calls if c["url"] == n.REVOKE_URL]) == 2


def test_notion_disconnect_deletes_local_even_if_revoke_fails(notion_app_env, monkeypatch):
    api = FakeNotionAPI()
    monkeypatch.setattr(n.requests, "post", api.post)
    client = _client()
    store = get_sync_store()

    _connect_notion(client, owner="user-a")
    conn = store.get_connection_by_provider("user-a", "notion")
    assert conn is not None

    api.revoke_exception = requests.ConnectionError("network down")
    resp = client.delete(
        f"/sync/connections/{conn['connection_id']}",
        headers={"X-Sync-Owner-Id": "user-a"},
    )
    assert resp.status_code == 200
    assert store.get_connection_by_provider("user-a", "notion") is None


def test_notion_owner_isolation_and_no_tokens_in_responses(notion_app_env, monkeypatch):
    api = FakeNotionAPI()
    monkeypatch.setattr(n.requests, "post", api.post)
    client = _client()
    store = get_sync_store()

    _connect_notion(client, owner="user-a")
    conn = store.get_connection_by_provider("user-a", "notion")
    cid = conn["connection_id"]

    # User A listing connections must not leak tokens
    list_a = client.get("/sync/connections", headers={"X-Sync-Owner-Id": "user-a"})
    assert list_a.status_code == 200
    body_a = list_a.get_data(as_text=True)
    assert "ntn_access_1" not in body_a
    assert "ntn_refresh_1" not in body_a

    # User B cannot access user A's connection
    assert client.get(f"/sync/connections/{cid}/folders", headers={"X-Sync-Owner-Id": "user-b"}).status_code == 404
    assert client.post(
        f"/sync/connections/{cid}/sources",
        json={"folder_id": "page-1"},
        headers={"X-Sync-Owner-Id": "user-b"},
    ).status_code == 404
    assert client.delete(f"/sync/connections/{cid}", headers={"X-Sync-Owner-Id": "user-b"}).status_code == 404
