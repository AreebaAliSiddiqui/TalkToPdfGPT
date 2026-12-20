import base64
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import logging
import os
import re
import tempfile
import time
from urllib.parse import urlencode, urljoin, urlparse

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
    RemoteFile,
    RemoteFolder,
)

logger = logging.getLogger(__name__)

NOTION_API_VERSION = "2026-12-01"
AUTH_URL = "https://api.notion.com/v1/oauth/authorize"
TOKEN_URL = "https://api.notion.com/v1/oauth/token"
REVOKE_URL = "https://api.notion.com/v1/oauth/revoke"
SEARCH_URL = "https://api.notion.com/v1/search"
BLOCKS_URL = "https://api.notion.com/v1/blocks"
PAGES_URL = "https://api.notion.com/v1/pages"
MAX_SEARCH_PAGES = 100
MAX_BLOCK_DEPTH = 10
MAX_TRAVERSED_PAGES = 100
MAX_TRAVERSED_BLOCKS = 2000
MAX_CHILDREN_PAGES = 50
MAX_DOWNLOAD_REDIRECTS = 5
MAX_FILENAME_LENGTH = 180
MAX_BACKOFF_SECONDS = 30
MAX_RETRY_AFTER_SECONDS = 60
_INVALID_FILENAME_CHARS_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]+')
_WHITESPACE_RE = re.compile(r"\s+")
_REDIRECT_STATUSES = {301, 302, 303, 307, 308}


class NotionRemoteFile(RemoteFile):
    @property
    def version(self):
        return f"modified:{self.modified_time or ''}"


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


def _is_trashed(obj):
    return bool(obj.get("in_trash") or obj.get("archived"))


def _short_block_id(block_id):
    compact = re.sub(r"[^A-Za-z0-9]", "", str(block_id or ""))
    return compact[:8] or "block"


def _sanitize_pdf_filename(raw_name, fallback_title, block_id):
    candidate = _INVALID_FILENAME_CHARS_RE.sub(" ", str(raw_name or ""))
    candidate = _WHITESPACE_RE.sub(" ", candidate).strip(" .")
    if not candidate:
        base = _INVALID_FILENAME_CHARS_RE.sub(" ", str(fallback_title or "Untitled page"))
        base = _WHITESPACE_RE.sub(" ", base).strip(" .") or "Untitled page"
        candidate = f"{base} {_short_block_id(block_id)}"
    if candidate.lower().endswith(".pdf"):
        stem = candidate[:-4].strip(" .")
        if not stem:
            stem = _short_block_id(block_id)
    else:
        stem = candidate
    max_stem = MAX_FILENAME_LENGTH - 4
    if len(stem) > max_stem:
        stem = stem[:max_stem].strip(" .") or _short_block_id(block_id)
    return f"{stem}.pdf"


def _is_https_url(url):
    if not isinstance(url, str) or not url.strip():
        return False
    parsed = urlparse(url.strip())
    return parsed.scheme.lower() == "https" and bool(parsed.netloc)


def _extract_hosted_pdf(block, page_title=""):
    if not isinstance(block, dict) or _is_trashed(block):
        return None
    block_id = block.get("id")
    if not isinstance(block_id, str) or not block_id.strip():
        return None
    block_type = block.get("type")
    if block_type == "pdf":
        data = block.get("pdf")
        if not isinstance(data, dict) or data.get("type") != "file":
            return None
        file_obj = data.get("file")
        url = file_obj.get("url") if isinstance(file_obj, dict) else None
        if not _is_https_url(url):
            return None
        caption = data.get("caption")
        caption_text = _rich_text_plain(caption).strip() if isinstance(caption, list) else ""
        filename = _sanitize_pdf_filename(caption_text, page_title, block_id)
        return filename, url.strip()
    if block_type == "file":
        data = block.get("file")
        if not isinstance(data, dict) or data.get("type") != "file":
            return None
        raw_name = data.get("name")
        if not isinstance(raw_name, str) or not raw_name.strip().lower().endswith(".pdf"):
            return None
        file_obj = data.get("file")
        url = file_obj.get("url") if isinstance(file_obj, dict) else None
        if not _is_https_url(url):
            return None
        filename = _sanitize_pdf_filename(raw_name.strip(), page_title, block_id)
        return filename, url.strip()
    return None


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

    def _api_headers(self, access_token):
        return {
            "Authorization": f"Bearer {access_token}",
            "Accept": "application/json",
            "Notion-Version": NOTION_API_VERSION,
        }

    def _get_json(self, url, access_token, context, params=None):
        attempts = config.http_attempts()
        last_error = None
        headers = self._api_headers(access_token)
        for attempt in range(attempts):
            response = None
            try:
                response = requests.get(
                    url,
                    headers=headers,
                    params=params,
                    timeout=config.http_timeout_seconds(),
                )
                _raise_for_status(response, context)
                return self._json_payload(response, context)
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

    def _fetch_page_title(self, access_token, page_id):
        try:
            page = self._get_json(
                f"{PAGES_URL}/{page_id}",
                access_token,
                "Reading Notion page",
            )
        except (ProviderNotFoundError, ProviderPermissionError):
            return None, True
        if _is_trashed(page):
            return None, True
        return _page_title(page), False

    def _list_block_children(self, access_token, block_id):
        children = []
        cursor = None
        pages = 0
        while True:
            params = {"page_size": 100}
            if cursor:
                params["start_cursor"] = cursor
            data = self._get_json(
                f"{BLOCKS_URL}/{block_id}/children",
                access_token,
                "Listing Notion blocks",
                params=params,
            )
            results = data.get("results")
            if not isinstance(results, list):
                raise ProviderError("Notion returned an invalid block list.")
            children.extend(item for item in results if isinstance(item, dict))
            if not data.get("has_more"):
                break
            pages += 1
            if pages >= MAX_CHILDREN_PAGES:
                logger.warning("Reached Notion block pagination cap for block %s", _short_block_id(block_id))
                break
            next_cursor = data.get("next_cursor")
            if not isinstance(next_cursor, str) or not next_cursor:
                break
            cursor = next_cursor
        return children

    def list_pdf_files(self, access_token, page_id):
        if not isinstance(access_token, str) or not access_token:
            raise ProviderAuthError("Notion needs to be reconnected.")
        if not isinstance(page_id, str) or not page_id.strip():
            raise ProviderError("Invalid Notion page ID.")

        root_id = page_id.strip()
        root_title, root_skipped = self._fetch_page_title(access_token, root_id)
        if root_skipped:
            return []

        visited = set()
        seen_files = set()
        files = []
        pages_visited = 0
        blocks_visited = 0

        # Stack items: (block_id, page_title, depth, is_page)
        stack = [(root_id, root_title or "Untitled page", 0, True)]
        while stack:
            current_id, current_title, depth, is_page = stack.pop()
            if current_id in visited:
                continue
            if depth > MAX_BLOCK_DEPTH:
                continue
            if is_page:
                if pages_visited >= MAX_TRAVERSED_PAGES:
                    continue
                pages_visited += 1
            visited.add(current_id)

            try:
                children = self._list_block_children(access_token, current_id)
            except (ProviderNotFoundError, ProviderPermissionError):
                continue

            for block in children:
                if blocks_visited >= MAX_TRAVERSED_BLOCKS:
                    return files
                blocks_visited += 1
                if _is_trashed(block):
                    continue
                block_id = block.get("id")
                if not isinstance(block_id, str) or not block_id.strip():
                    continue
                block_id = block_id.strip()
                block_type = block.get("type")

                if block_type == "child_database":
                    continue

                if block_type == "child_page":
                    if block_id in visited or depth + 1 > MAX_BLOCK_DEPTH:
                        continue
                    child_data = block.get("child_page")
                    child_title = (
                        child_data.get("title").strip()
                        if isinstance(child_data, dict)
                        and isinstance(child_data.get("title"), str)
                        and child_data.get("title").strip()
                        else current_title
                    )
                    stack.append((block_id, child_title, depth + 1, True))
                    continue

                extracted = _extract_hosted_pdf(block, current_title)
                if extracted is not None and block_id not in seen_files:
                    filename, _ = extracted
                    seen_files.add(block_id)
                    edited = block.get("last_edited_time")
                    modified_time = edited if isinstance(edited, str) and edited.strip() else None
                    files.append(NotionRemoteFile(
                        id=block_id,
                        name=filename,
                        mime_type="application/pdf",
                        modified_time=modified_time,
                        size=None,
                        md5=None,
                        revision=None,
                        content_hash=None,
                        path=current_title,
                    ))

                if block.get("has_children") and block_id not in visited and depth + 1 <= MAX_BLOCK_DEPTH:
                    stack.append((block_id, current_title, depth + 1, False))

        return files

    def _fetch_pdf_download_url(self, access_token, block_id):
        block = self._get_json(
            f"{BLOCKS_URL}/{block_id}",
            access_token,
            "Reading Notion PDF block",
        )
        if _is_trashed(block):
            raise ProviderNotFoundError("The Notion PDF block is in trash or unavailable.")
        extracted = _extract_hosted_pdf(block)
        if extracted is None:
            raise ProviderNotFoundError("The Notion block is not a Notion-hosted PDF.")
        return extracted[1]

    def _stream_download(self, url, destination, max_bytes):
        current_url = url
        redirects = 0
        response = None
        temp_path = None
        try:
            while True:
                if not _is_https_url(current_url):
                    raise ProviderError("Notion PDF download URL must use HTTPS.")
                response = requests.get(
                    current_url,
                    headers={"Accept": "application/pdf,application/octet-stream"},
                    timeout=config.http_timeout_seconds(),
                    stream=True,
                    allow_redirects=False,
                )
                status = response.status_code
                if status in _REDIRECT_STATUSES:
                    location = (response.headers or {}).get("Location")
                    response.close()
                    response = None
                    if not location:
                        raise ProviderError("Notion PDF download redirect was missing a target.")
                    redirects += 1
                    if redirects > MAX_DOWNLOAD_REDIRECTS:
                        raise ProviderError("Notion PDF download exceeded the redirect limit.")
                    current_url = urljoin(current_url, location)
                    continue
                if status in (403, 404, 410):
                    raise ProviderError("Signed Notion PDF URL expired.", retryable=True)
                if status == 429:
                    exc = ProviderError("Notion PDF download was rate limited.", retryable=True)
                    exc._response = response
                    raise exc
                if status >= 500:
                    exc = ProviderError("Notion file host is temporarily unavailable.", retryable=True)
                    exc._response = response
                    raise exc
                if not (200 <= status < 300):
                    raise ProviderError(f"Downloading PDF from Notion failed (HTTP {status}).")
                break

            content_length = (response.headers or {}).get("Content-Length")
            if content_length is not None:
                try:
                    if int(content_length) > max_bytes:
                        raise ProviderError("PDF exceeds the cloud sync file size limit.")
                except (TypeError, ValueError):
                    pass

            dest_dir = os.path.dirname(os.path.abspath(destination))
            os.makedirs(dest_dir, exist_ok=True)
            fd, temp_path = tempfile.mkstemp(prefix=".notion-pdf-", suffix=".tmp", dir=dest_dir)
            written = 0
            prefix = b""
            with os.fdopen(fd, "wb") as handle:
                for chunk in response.iter_content(chunk_size=256 * 1024):
                    if not chunk:
                        continue
                    written += len(chunk)
                    if written > max_bytes:
                        raise ProviderError("PDF exceeds the cloud sync file size limit.")
                    if len(prefix) < 5:
                        prefix += chunk[:5 - len(prefix)]
                    handle.write(chunk)

            if not written:
                raise ProviderError("Downloaded PDF was empty.")
            if not prefix.startswith(b"%PDF-"):
                raise ProviderError("Downloaded file is not a valid PDF.")

            os.replace(temp_path, destination)
            temp_path = None
            return destination, response
        except Exception:
            if temp_path and os.path.exists(temp_path):
                try:
                    os.remove(temp_path)
                except OSError:
                    pass
            raise
        finally:
            if response is not None:
                response.close()

    def download_file(self, access_token, block_id, destination):
        if not isinstance(access_token, str) or not access_token:
            raise ProviderAuthError("Notion needs to be reconnected.")
        if not isinstance(block_id, str) or not block_id.strip():
            raise ProviderError("Invalid Notion block ID.")

        block_id = block_id.strip()
        attempts = config.http_attempts()
        max_bytes = config.max_sync_file_bytes()
        last_error = None

        for attempt in range(attempts):
            url = self._fetch_pdf_download_url(access_token, block_id)
            try:
                result, _ = self._stream_download(url, destination, max_bytes)
                return result
            except requests.RequestException as exc:
                last_error = ProviderError("Downloading the PDF from Notion failed.", retryable=True)
                if attempt + 1 < attempts:
                    _sleep_before_retry(attempt)
                    continue
                raise last_error from exc
            except ProviderError as exc:
                if exc.retryable and attempt + 1 < attempts:
                    _sleep_before_retry(attempt, getattr(exc, "_response", None))
                    continue
                raise
        raise last_error or ProviderError("Downloading the PDF from Notion failed.", retryable=True)
