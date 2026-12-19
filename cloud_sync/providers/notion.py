import base64
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import logging
import time
from urllib.parse import urlencode

import requests

from cloud_sync import config
from cloud_sync.providers.base import (
    CloudProvider,
    ProviderAuthError,
    ProviderConfigurationError,
    ProviderError,
    ProviderNotFoundError,
    ProviderPermissionError,
    ProviderTokens,
    RemoteFolder,
)

logger = logging.getLogger(__name__)

NOTION_API_VERSION = "2026-12-01"
AUTH_URL = "https://api.notion.com/v1/oauth/authorize"
TOKEN_URL = "https://api.notion.com/v1/oauth/token"
REVOKE_URL = "https://api.notion.com/v1/oauth/revoke"
SEARCH_URL = "https://api.notion.com/v1/search"
MAX_SEARCH_PAGES = 100
MAX_BACKOFF_SECONDS = 30
MAX_RETRY_AFTER_SECONDS = 60


def _error_code(response):
    try:
        payload = response.json()
    except ValueError:
        return ""
    if not isinstance(payload, dict):
        return ""
    code = payload.get("code")
    if isinstance(code, str):
        return code
    error = payload.get("error")
    return error if isinstance(error, str) else ""


def _raise_for_status(response, context, auth_message="Notion authorization is no longer valid."):
    status = response.status_code
    if 200 <= status < 300:
        return
    code = _error_code(response).lower()
    if status == 401:
        raise ProviderAuthError(auth_message)
    if status == 403:
        raise ProviderPermissionError(
            "Notion denied access. Check that the selected pages are shared with the integration."
        )
    if status == 404:
        raise ProviderNotFoundError("The requested Notion page was not found.")
    if status == 429:
        raise ProviderError(f"{context} failed because Notion rate limited the request.", retryable=True)
    if status >= 500:
        raise ProviderError(f"{context} failed because Notion is temporarily unavailable.", retryable=True)
    if status == 400 and ("invalid_grant" in code or "invalid_token" in code):
        raise ProviderAuthError(auth_message)
    raise ProviderError(f"{context} failed (HTTP {status}).")


def _retry_after_seconds(response):
    if response is None or response.status_code != 429:
        return None
    value = (response.headers or {}).get("Retry-After")
    if value is None:
        return None
    try:
        return max(0.0, float(value))
    except (TypeError, ValueError):
        try:
            parsed = parsedate_to_datetime(str(value))
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)
            return max(0.0, (parsed - datetime.now(timezone.utc)).total_seconds())
        except (TypeError, ValueError, OverflowError):
            return None


def _retry_delay(attempt, response=None):
    delay = min(MAX_BACKOFF_SECONDS, config.retry_backoff_seconds() * (2 ** attempt))
    retry_after = _retry_after_seconds(response)
    if retry_after is not None:
        delay = max(delay, min(retry_after, MAX_RETRY_AFTER_SECONDS))
    return delay


def _sleep_before_retry(attempt, response=None):
    delay = _retry_delay(attempt, response)
    if delay > 0:
        time.sleep(delay)


def _basic_auth_header():
    credentials = f"{config.notion_client_id()}:{config.notion_client_secret()}".encode("utf-8")
    return "Basic " + base64.b64encode(credentials).decode("ascii")


def _rich_text_plain(parts):
    texts = []
    for part in parts:
        if not isinstance(part, dict):
            continue
        plain = part.get("plain_text")
        if not isinstance(plain, str):
            text = part.get("text")
            plain = text.get("content") if isinstance(text, dict) else None
        if isinstance(plain, str):
            texts.append(plain)
    return "".join(texts)


def _page_title(page):
    properties = page.get("properties")
    if isinstance(properties, dict):
        candidates = []
        direct = properties.get("title")
        if isinstance(direct, dict):
            candidates.append(direct)
        for prop in properties.values():
            if isinstance(prop, dict) and prop.get("type") == "title" and prop not in candidates:
                candidates.append(prop)
        for prop in candidates:
            title = prop.get("title")
            if isinstance(title, list):
                value = _rich_text_plain(title).strip()
                if value:
                    return value
    fallback = page.get("title")
    if isinstance(fallback, list):
        value = _rich_text_plain(fallback).strip()
        if value:
            return value
    if isinstance(fallback, str) and fallback.strip():
        return fallback.strip()
    return "Untitled page"


class NotionProvider(CloudProvider):
    name = "notion"
    label = "Notion"
    item_label = "pages"
    item_label_singular = "page"
    help_text = (
        "Import PDFs from Notion pages you share with the integration. "
        "Sync only reads pages you select; it never edits or deletes Notion content. "
        "Notion search can take a moment to show newly shared pages."
    )

    @classmethod
    def missing_configuration(cls):
        missing = []
        if not config.notion_client_id():
            missing.append("NOTION_CLIENT_ID")
        if not config.notion_client_secret():
            missing.append("NOTION_CLIENT_SECRET")
        return missing

    @classmethod
    def is_configured(cls):
        return not cls.missing_configuration()

    def _require_configured(self):
        missing = self.missing_configuration()
        if missing:
            raise ProviderConfigurationError(
                "Notion OAuth is not configured. Set " + ", ".join(missing) + "."
            )

    def authorization_url(self, state, redirect_uri):
        self._require_configured()
        if not redirect_uri:
            raise ProviderConfigurationError("A Notion OAuth redirect URI is required.")
        params = {
            "owner": "user",
            "client_id": config.notion_client_id(),
            "redirect_uri": redirect_uri,
            "response_type": "code",
            "state": state,
        }
        return f"{AUTH_URL}?{urlencode(params)}"

    def exchange_code(self, code, redirect_uri):
        self._require_configured()
        if not code:
            raise ProviderAuthError("Notion authorization code is missing.")
        payload = self._token_request({
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": redirect_uri,
        })
        return self._tokens_from_response(payload, require_workspace=True)

    def refresh_access_token(self, refresh_token):
        self._require_configured()
        if not refresh_token:
            raise ProviderAuthError("Notion needs to be reconnected.")
        payload = self._token_request({
            "grant_type": "refresh_token",
            "refresh_token": refresh_token,
        })
        return self._tokens_from_response(payload)

    def _token_headers(self):
        return {
            "Authorization": _basic_auth_header(),
            "Accept": "application/json",
            "Content-Type": "application/json",
            "Notion-Version": NOTION_API_VERSION,
        }

    def _request(self, url, headers, payload, context):
        attempts = config.http_attempts()
        last_error = None
        for attempt in range(attempts):
            response = None
            try:
                response = requests.post(
                    url,
                    headers=headers,
                    json=payload,
                    timeout=config.http_timeout_seconds(),
                )
                _raise_for_status(response, context)
                return response
            except requests.RequestException as exc:
                last_error = ProviderError(
                    f"{context} failed while reaching Notion.", retryable=True
                )
                if attempt + 1 < attempts:
                    _sleep_before_retry(attempt)
                    continue
                raise last_error from exc
            except ProviderError as exc:
                if exc.retryable and attempt + 1 < attempts:
                    _sleep_before_retry(attempt, response)
                    continue
                raise
        raise last_error or ProviderError(f"{context} failed while reaching Notion.", retryable=True)

    def _json_payload(self, response, context):
        try:
            payload = response.json()
        except ValueError as exc:
            raise ProviderError(f"{context} returned an invalid response.") from exc
        if not isinstance(payload, dict):
            raise ProviderError(f"{context} returned an invalid response.")
        return payload

    def _token_request(self, payload):
        response = self._request(
            TOKEN_URL,
            self._token_headers(),
            payload,
            "Notion authorization",
        )
        return self._json_payload(response, "Notion authorization")

    def _tokens_from_response(self, payload, require_workspace=False):
        access_token = payload.get("access_token")
        if not isinstance(access_token, str) or not access_token:
            raise ProviderError("Notion did not return an access token.")
        refresh_token = payload.get("refresh_token")
        if refresh_token is not None and not isinstance(refresh_token, str):
            refresh_token = None
        workspace_id = payload.get("workspace_id")
        if not isinstance(workspace_id, str) or not workspace_id.strip():
            workspace_id = None
        else:
            workspace_id = workspace_id.strip()
        if require_workspace and workspace_id is None:
            raise ProviderError("Notion did not return a workspace ID.")
        workspace_name = payload.get("workspace_name")
        if not isinstance(workspace_name, str) or not workspace_name.strip():
            workspace_name = None
        else:
            workspace_name = workspace_name.strip()
        account_label = workspace_name or workspace_id
        return ProviderTokens(
            access_token=access_token,
            refresh_token=refresh_token or None,
            expires_at=None,
            scopes=None,
            account_label=account_label,
            provider_account_id=workspace_id,
        )

    def revoke(self, access_token=None, refresh_token=None):
        self._require_configured()
        tokens = []
        for token in (access_token, refresh_token):
            if isinstance(token, str) and token and token not in tokens:
                tokens.append(token)
        headers = self._token_headers()
        for token in tokens:
            try:
                response = requests.post(
                    REVOKE_URL,
                    headers=headers,
                    json={"token": token},
                    timeout=config.http_timeout_seconds(),
                )
                if response.status_code >= 400:
                    logger.warning(
                        "Notion token revocation returned HTTP %s", response.status_code
                    )
            except requests.RequestException:
                logger.warning("Notion token revocation request failed", exc_info=True)
        return None

    def list_folders(self, access_token):
        if not isinstance(access_token, str) or not access_token:
            raise ProviderAuthError("Notion needs to be reconnected.")
        folders = []
        seen = set()
        cursor = None
        pages = 0
        headers = {
            "Authorization": f"Bearer {access_token}",
            "Accept": "application/json",
            "Content-Type": "application/json",
            "Notion-Version": NOTION_API_VERSION,
        }
        while True:
            payload = {
                "filter": {"property": "object", "value": "page"},
                "page_size": 100,
            }
            if cursor:
                payload["start_cursor"] = cursor
            response = self._request(SEARCH_URL, headers, payload, "Listing Notion pages")
            data = self._json_payload(response, "Listing Notion pages")
            results = data.get("results")
            if not isinstance(results, list):
                raise ProviderError("Notion returned an invalid page list.")
            for page in results:
                if not isinstance(page, dict) or page.get("object") != "page":
                    continue
                page_id = page.get("id")
                if not isinstance(page_id, str) or not page_id.strip() or page_id in seen:
                    continue
                seen.add(page_id)
                folders.append(RemoteFolder(id=page_id, name=_page_title(page)))
            if not data.get("has_more"):
                break
            pages += 1
            if pages >= MAX_SEARCH_PAGES:
                raise ProviderError("Notion workspace has too many pages to list. Share fewer pages with the integration.")
            next_cursor = data.get("next_cursor")
            if not isinstance(next_cursor, str) or not next_cursor:
                raise ProviderError("Notion returned an invalid search cursor.")
            cursor = next_cursor
        folders.sort(key=lambda folder: (folder.name.casefold(), folder.id))
        return folders
