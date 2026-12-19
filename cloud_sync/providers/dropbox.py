from datetime import datetime, timedelta, timezone
import json
import logging
import re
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
    RemoteFile,
    RemoteFolder,
)

logger = logging.getLogger(__name__)

AUTH_URL = "https://www.dropbox.com/oauth2/authorize"
TOKEN_URL = "https://api.dropboxapi.com/oauth2/token"
API_URL = "https://api.dropboxapi.com/2"
CONTENT_URL = "https://content.dropboxapi.com/2/files/download"
REVOKE_URL = f"{API_URL}/auth/token/revoke"
LIST_FOLDER_URL = f"{API_URL}/files/list_folder"
LIST_FOLDER_CONTINUE_URL = f"{API_URL}/files/list_folder/continue"
GET_METADATA_URL = f"{API_URL}/files/get_metadata"
CURRENT_ACCOUNT_URL = f"{API_URL}/users/get_current_account"
DROPBOX_SCOPES = "account_info.read files.metadata.read files.content.read"
DROPBOX_ID_RE = re.compile(r"^id:[A-Za-z0-9_-]{1,200}$")
MAX_LIST_PAGES = 100
MAX_RETRY_AFTER_SECONDS = 60


def _dropbox_id(value, label="Dropbox ID"):
    if not isinstance(value, str) or not DROPBOX_ID_RE.fullmatch(value):
        raise ProviderError(f"Invalid {label}.")
    return value


def _expires_at(expires_in):
    try:
        seconds = max(0, int(expires_in))
    except (TypeError, ValueError):
        seconds = 0
    return datetime.now(timezone.utc) + timedelta(seconds=seconds)


def _entry_tag(item):
    tag = item.get(".tag")
    if not isinstance(tag, str):
        tag = item.get("tag")
    return tag if isinstance(tag, str) else None


def _error_summary(response):
    try:
        payload = response.json()
    except ValueError:
        return ""
    if not isinstance(payload, dict):
        return ""
    summary = payload.get("error_summary")
    if isinstance(summary, str) and summary:
        return summary
    error = payload.get("error")
    if isinstance(error, str):
        return error
    if isinstance(error, dict):
        tag = error.get(".tag") or error.get("tag")
        if isinstance(tag, str):
            return tag
    return ""


def _raise_for_status(response, context, auth_message="Dropbox authorization is no longer valid."):
    status = response.status_code
    if 200 <= status < 300:
        return
    summary = _error_summary(response).lower()
    if status == 401:
        raise ProviderAuthError(auth_message)
    if status == 403:
        raise ProviderPermissionError(
            "Dropbox denied access. Check the app permissions and that the selected folder is accessible."
        )
    if status == 404:
        raise ProviderNotFoundError("The requested Dropbox item was not found.")
    if status == 429 or status >= 500:
        raise ProviderError(f"{context} failed because Dropbox is temporarily unavailable.", retryable=True)
    if status == 400 and ("invalid_grant" in summary or "invalid_access_token" in summary):
        raise ProviderAuthError(auth_message)
    if "not_found" in summary or "not_folder" in summary:
        raise ProviderNotFoundError("The requested Dropbox item was not found.")
    if "insufficient_scope" in summary or "access_denied" in summary:
        raise ProviderPermissionError(
            "Dropbox denied access. Check the app permissions and that the selected folder is accessible."
        )
    if "too_many_requests" in summary:
        raise ProviderError(f"{context} failed because Dropbox rate limited the request.", retryable=True)
    raise ProviderError(f"{context} failed (HTTP {status}).")


def _retry_delay(attempt, response=None):
    delay = config.retry_backoff_seconds() * (2 ** attempt)
    if response is not None:
        retry_after = response.headers.get("Retry-After")
        try:
            delay = max(delay, min(float(retry_after), MAX_RETRY_AFTER_SECONDS))
        except (TypeError, ValueError):
            pass
    return delay


def _sleep_before_retry(attempt, response=None):
    delay = _retry_delay(attempt, response)
    if delay > 0:
        time.sleep(delay)


def _parse_size(value):
    try:
        size = int(value)
    except (TypeError, ValueError):
        return None
    return size if size >= 0 else None


class DropboxProvider(CloudProvider):
    name = "dropbox"
    label = "Dropbox"

    @classmethod
    def missing_configuration(cls):
        missing = []
        if not config.dropbox_client_id():
            missing.append("DROPBOX_APP_KEY")
        if not config.dropbox_client_secret():
            missing.append("DROPBOX_APP_SECRET")
        return missing

    @classmethod
    def is_configured(cls):
        return not cls.missing_configuration()

    def _require_configured(self):
        missing = self.missing_configuration()
        if missing:
            raise ProviderConfigurationError(
                "Dropbox OAuth is not configured. Set " + ", ".join(missing) + "."
            )

    def authorization_url(self, state, redirect_uri):
        self._require_configured()
        if not redirect_uri:
            raise ProviderConfigurationError("A Dropbox OAuth redirect URI is required.")
        params = {
            "client_id": config.dropbox_client_id(),
            "redirect_uri": redirect_uri,
            "response_type": "code",
            "token_access_type": "offline",
            "scope": DROPBOX_SCOPES,
            "state": state,
        }
        return f"{AUTH_URL}?{urlencode(params)}"

    def exchange_code(self, code, redirect_uri):
        self._require_configured()
        if not code:
            raise ProviderAuthError("Dropbox authorization code is missing.")
        data = {
            "client_id": config.dropbox_client_id(),
            "client_secret": config.dropbox_client_secret(),
            "code": code,
            "redirect_uri": redirect_uri,
            "grant_type": "authorization_code",
        }
        response = self._token_request(data)
        return self._tokens_from_response(response)

    def _token_request(self, data):
        attempts = config.http_attempts()
        last_error = None
        for attempt in range(attempts):
            response = None
            try:
                response = requests.post(
                    TOKEN_URL,
                    data=data,
                    timeout=config.http_timeout_seconds(),
                    headers={"Accept": "application/json"},
                )
                _raise_for_status(response, "Dropbox authorization")
                return self._token_payload(response)
            except requests.RequestException as exc:
                last_error = ProviderError("Could not reach Dropbox to complete authorization.", retryable=True)
                if attempt + 1 < attempts:
                    _sleep_before_retry(attempt)
                    continue
                raise last_error from exc
            except ProviderError as exc:
                if exc.retryable and attempt + 1 < attempts:
                    _sleep_before_retry(attempt, response)
                    continue
                raise
        raise last_error or ProviderError("Could not reach Dropbox to complete authorization.", retryable=True)

    def _token_payload(self, response):
        try:
            payload = response.json()
        except ValueError as exc:
            raise ProviderError("Dropbox returned an invalid authorization response.") from exc
        if not isinstance(payload, dict) or not payload.get("access_token"):
            raise ProviderError("Dropbox did not return an access token.")
        return payload

    def _tokens_from_response(self, payload):
        refresh_token = payload.get("refresh_token")
        if refresh_token is not None and not isinstance(refresh_token, str):
            refresh_token = None
        access_token = payload.get("access_token")
        if not isinstance(access_token, str) or not access_token:
            raise ProviderError("Dropbox did not return an access token.")
        scope = payload.get("scope")
        return ProviderTokens(
            access_token=access_token,
            refresh_token=refresh_token or None,
            expires_at=_expires_at(payload.get("expires_in")),
            scopes=scope if isinstance(scope, str) else DROPBOX_SCOPES,
        )

    def refresh_access_token(self, refresh_token):
        self._require_configured()
        if not refresh_token:
            raise ProviderAuthError("Dropbox needs to be reconnected.")
        data = {
            "client_id": config.dropbox_client_id(),
            "client_secret": config.dropbox_client_secret(),
            "refresh_token": refresh_token,
            "grant_type": "refresh_token",
        }
        payload = self._token_request(data)
        return self._tokens_from_response(payload)

    def _refresh_for_revocation(self, refresh_token):
        try:
            return self.refresh_access_token(refresh_token).access_token
        except ProviderError as exc:
            logger.warning("Dropbox token refresh during revocation failed: %s", exc)
            return None

    def _revoke_token(self, token):
        return requests.post(
            REVOKE_URL,
            headers={
                "Authorization": f"Bearer {token}",
                "Accept": "application/json",
                "Content-Type": "application/json",
            },
            data="null",
            timeout=config.http_timeout_seconds(),
        )

    def revoke(self, access_token=None, refresh_token=None):
        token = access_token
        if not token and refresh_token:
            token = self._refresh_for_revocation(refresh_token)
        if not token:
            return None
        try:
            response = self._revoke_token(token)
            if response.status_code == 401 and refresh_token:
                token = self._refresh_for_revocation(refresh_token)
                if not token:
                    return None
                response = self._revoke_token(token)
            if response.status_code >= 400:
                logger.warning("Dropbox token revocation returned HTTP %s", response.status_code)
        except requests.RequestException:
            logger.warning("Dropbox token revocation request failed", exc_info=True)
        return None

    def _post_json(self, url, access_token, payload, context):
        attempts = config.http_attempts()
        last_error = None
        headers = {
            "Authorization": f"Bearer {access_token}",
            "Accept": "application/json",
            "Content-Type": "application/json",
        }
        for attempt in range(attempts):
            response = None
            try:
                if payload is None:
                    response = requests.post(
                        url,
                        headers=headers,
                        data="null",
                        timeout=config.http_timeout_seconds(),
                    )
                else:
                    response = requests.post(
                        url,
                        headers=headers,
                        json=payload,
                        timeout=config.http_timeout_seconds(),
                    )
                _raise_for_status(response, context)
                return response
            except requests.RequestException as exc:
                last_error = ProviderError(f"{context} failed while reaching Dropbox.", retryable=True)
                if attempt + 1 < attempts:
                    _sleep_before_retry(attempt)
                    continue
                raise last_error from exc
            except ProviderError as exc:
                if exc.retryable and attempt + 1 < attempts:
                    _sleep_before_retry(attempt, response)
                    continue
                raise
        raise last_error or ProviderError(f"{context} failed while reaching Dropbox.", retryable=True)

    def _json_payload(self, response, context):
        try:
            payload = response.json()
        except ValueError as exc:
            raise ProviderError(f"{context} returned an invalid response.") from exc
        if not isinstance(payload, dict):
            raise ProviderError(f"{context} returned an invalid response.")
        return payload

    def get_account_email(self, access_token):
        try:
            response = self._post_json(
                CURRENT_ACCOUNT_URL,
                access_token,
                None,
                "Reading the connected Dropbox account",
            )
            payload = self._json_payload(response, "Reading the connected Dropbox account")
            email = payload.get("email")
            if isinstance(email, str) and email:
                return email
            name = payload.get("name")
            display_name = name.get("display_name") if isinstance(name, dict) else None
            if isinstance(display_name, str) and display_name:
                return display_name
            account_id = payload.get("account_id")
            return account_id if isinstance(account_id, str) and account_id else None
        except (ProviderError, ValueError) as exc:
            logger.warning("Could not read connected Dropbox account: %s", exc)
            return None

    def _list_entries(self, access_token, path, recursive, context):
        entries = []
        payload = {
            "path": path,
            "recursive": bool(recursive),
            "include_deleted": False,
            "include_non_downloadable_files": False,
            "limit": 500,
        }
        response = self._post_json(LIST_FOLDER_URL, access_token, payload, context)
        pages = 1
        while True:
            data = self._json_payload(response, context)
            page_entries = data.get("entries", [])
            if not isinstance(page_entries, list):
                raise ProviderError("Dropbox returned an invalid file list.")
            entries.extend(item for item in page_entries if isinstance(item, dict))
            if not data.get("has_more"):
                break
            if pages >= MAX_LIST_PAGES:
                raise ProviderError("Dropbox folder is too large to list. Select a smaller folder.")
            cursor = data.get("cursor")
            if not isinstance(cursor, str) or not cursor:
                raise ProviderError("Dropbox returned an invalid list cursor.")
            response = self._post_json(
                LIST_FOLDER_CONTINUE_URL,
                access_token,
                {"cursor": cursor},
                context,
            )
            pages += 1
        return entries

    def list_folders(self, access_token):
        entries = self._list_entries(access_token, "", True, "Listing Dropbox folders")
        folders = []
        seen = set()
        for item in entries:
            if _entry_tag(item) != "folder":
                continue
            folder_id = item.get("id")
            if not isinstance(folder_id, str) or not DROPBOX_ID_RE.fullmatch(folder_id) or folder_id in seen:
                continue
            display_path = item.get("path_display")
            lower_path = item.get("path_lower")
            name = display_path if isinstance(display_path, str) and display_path else lower_path
            if not isinstance(name, str) or not name:
                name = item.get("name") if isinstance(item.get("name"), str) else "Untitled folder"
            seen.add(folder_id)
            folders.append(RemoteFolder(id=folder_id, name=name))
        folders.sort(key=lambda folder: folder.name.casefold())
        return folders

    def _resolve_folder_path(self, access_token, folder_id):
        folder_id = _dropbox_id(folder_id, "folder ID")
        response = self._post_json(
            GET_METADATA_URL,
            access_token,
            {"path": folder_id},
            "Resolving the Dropbox folder",
        )
        metadata = self._json_payload(response, "Resolving the Dropbox folder")
        if _entry_tag(metadata) != "folder":
            raise ProviderNotFoundError("The selected Dropbox item is not a folder.")
        path = metadata.get("path_lower")
        if not isinstance(path, str) or not path.startswith("/"):
            raise ProviderError("Dropbox returned an invalid folder path.")
        return path

    def list_pdf_files(self, access_token, folder_id):
        folder_path = self._resolve_folder_path(access_token, folder_id)
        entries = self._list_entries(access_token, folder_path, False, "Listing PDFs in Dropbox")
        files = []
        seen = set()
        for item in entries:
            if _entry_tag(item) != "file":
                continue
            if item.get("is_downloadable") is False:
                continue
            file_id = item.get("id")
            if not isinstance(file_id, str) or not DROPBOX_ID_RE.fullmatch(file_id) or file_id in seen:
                continue
            name = item.get("name")
            if not isinstance(name, str) or not name:
                file_path = item.get("path_display") or item.get("path_lower")
                name = file_path.rsplit("/", 1)[-1] if isinstance(file_path, str) and file_path else ""
            if not name or not name.lower().endswith(".pdf"):
                continue
            seen.add(file_id)
            modified = item.get("server_modified") or item.get("client_modified")
            modified_time = modified if isinstance(modified, str) else None
            rev = item.get("rev")
            revision = rev if isinstance(rev, str) and rev else None
            content_hash = item.get("content_hash")
            content_hash = content_hash if isinstance(content_hash, str) and content_hash else None
            display_path = item.get("path_display") or item.get("path_lower")
            file_path = display_path if isinstance(display_path, str) else None
            files.append(RemoteFile(
                id=file_id,
                name=name,
                mime_type="application/pdf",
                modified_time=modified_time,
                size=_parse_size(item.get("size")),
                revision=revision,
                content_hash=content_hash,
                path=file_path,
            ))
        return files

    def _enforce_declared_size(self, value, max_bytes):
        size = _parse_size(value)
        if size is not None and size > max_bytes:
            raise ProviderError("PDF exceeds the cloud sync file size limit.")

    def download_file(self, access_token, file_id, destination):
        file_id = _dropbox_id(file_id, "file ID")
        attempts = config.http_attempts()
        max_bytes = config.max_sync_file_bytes()
        last_error = None
        for attempt in range(attempts):
            response = None
            try:
                headers = {
                    "Authorization": f"Bearer {access_token}",
                    "Accept": "application/octet-stream",
                    "Dropbox-API-Arg": json.dumps({"path": file_id}, separators=(",", ":")),
                }
                try:
                    response = requests.post(
                        CONTENT_URL,
                        headers=headers,
                        timeout=config.http_timeout_seconds(),
                        stream=True,
                    )
                except requests.RequestException as exc:
                    last_error = ProviderError("Downloading the PDF from Dropbox failed.", retryable=True)
                    if attempt + 1 < attempts:
                        _sleep_before_retry(attempt)
                        continue
                    raise last_error from exc

                _raise_for_status(response, "Downloading PDF from Dropbox")

                result_header = response.headers.get("Dropbox-API-Result")
                if result_header:
                    try:
                        metadata = json.loads(result_header)
                    except (TypeError, ValueError):
                        metadata = None
                    if isinstance(metadata, dict):
                        self._enforce_declared_size(metadata.get("size"), max_bytes)
                self._enforce_declared_size(response.headers.get("Content-Length"), max_bytes)

                written = 0
                prefix = b""
                with open(destination, "wb") as handle:
                    for chunk in response.iter_content(chunk_size=256 * 1024):
                        if not chunk:
                            continue
                        written += len(chunk)
                        if written > max_bytes:
                            raise ProviderError("PDF exceeds the cloud sync file size limit.")
                        if len(prefix) < 1024:
                            prefix += chunk[:1024 - len(prefix)]
                        handle.write(chunk)
                if not written:
                    raise ProviderError("Downloaded PDF was empty.", retryable=True)
                if b"%PDF-" not in prefix:
                    raise ProviderError("Downloaded file is not a valid PDF.")
                return destination
            except (requests.RequestException, OSError) as exc:
                last_error = ProviderError("Downloading the PDF from Dropbox failed.", retryable=True)
                if attempt + 1 < attempts:
                    _sleep_before_retry(attempt)
                    continue
                raise last_error from exc
            except ProviderError as exc:
                if exc.retryable and attempt + 1 < attempts:
                    _sleep_before_retry(attempt, response)
                    continue
                raise
            finally:
                if response is not None:
                    response.close()
        raise last_error or ProviderError("Downloading the PDF from Dropbox failed.", retryable=True)
