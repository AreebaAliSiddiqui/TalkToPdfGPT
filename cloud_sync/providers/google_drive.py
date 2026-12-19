from datetime import datetime, timedelta, timezone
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

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
REVOKE_URL = "https://oauth2.googleapis.com/revoke"
DRIVE_API_URL = "https://www.googleapis.com/drive/v3"
DRIVE_READONLY_SCOPE = "https://www.googleapis.com/auth/drive.readonly"
DRIVE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,200}$")
MAX_LIST_PAGES = 100
RETRYABLE_STATUSES = {429, 500, 502, 503, 504}


def _drive_id(value, label="Drive ID"):
    if not isinstance(value, str) or not DRIVE_ID_RE.fullmatch(value):
        raise ProviderError(f"Invalid {label}.")
    return value


def _expires_at(expires_in):
    try:
        seconds = max(0, int(expires_in))
    except (TypeError, ValueError):
        seconds = 0
    return datetime.now(timezone.utc) + timedelta(seconds=seconds)


def _error_code(response):
    try:
        payload = response.json()
    except ValueError:
        return None
    if not isinstance(payload, dict):
        return None
    error = payload.get("error")
    if isinstance(error, dict):
        errors = error.get("errors")
        if isinstance(errors, list) and errors and isinstance(errors[0], dict):
            reason = errors[0].get("reason")
            if isinstance(reason, str) and reason:
                return reason
        return error.get("status") or error.get("message")
    if isinstance(error, str):
        return error
    return payload.get("error_description")


def _raise_for_status(response, context, auth_message="Google Drive authorization is no longer valid."):
    status = response.status_code
    if 200 <= status < 300:
        return
    if status == 401:
        raise ProviderAuthError(auth_message)
    if status == 403:
        code = str(_error_code(response) or "")
        if "rateLimitExceeded" in code or "userRateLimitExceeded" in code:
            raise ProviderError("Google Drive rate limit reached. Try again later.", retryable=True)
        raise ProviderPermissionError(
            "Google Drive denied access. Check that the selected folder is shared with the connected account."
        )
    if status == 404:
        raise ProviderNotFoundError("The requested Google Drive item was not found.")
    if status == 429 or status >= 500:
        raise ProviderError(f"{context} failed because Google Drive is temporarily unavailable.", retryable=True)
    if status == 400:
        code = str(_error_code(response) or "")
        if "invalid_grant" in code:
            raise ProviderAuthError(auth_message)
    raise ProviderError(f"{context} failed (HTTP {status}).")


class GoogleDriveProvider(CloudProvider):
    name = "google_drive"
    label = "Google Drive"

    @classmethod
    def missing_configuration(cls):
        missing = []
        if not config.google_client_id():
            missing.append("GOOGLE_OAUTH_CLIENT_ID")
        if not config.google_client_secret():
            missing.append("GOOGLE_OAUTH_CLIENT_SECRET")
        return missing

    @classmethod
    def is_configured(cls):
        return not cls.missing_configuration()

    def _require_configured(self):
        missing = self.missing_configuration()
        if missing:
            raise ProviderConfigurationError(
                "Google Drive OAuth is not configured. Set " + ", ".join(missing) + "."
            )

    def authorization_url(self, state, redirect_uri):
        self._require_configured()
        if not redirect_uri:
            raise ProviderConfigurationError("A Google OAuth redirect URI is required.")
        params = {
            "client_id": config.google_client_id(),
            "redirect_uri": redirect_uri,
            "response_type": "code",
            "scope": DRIVE_READONLY_SCOPE,
            "access_type": "offline",
            "include_granted_scopes": "true",
            "prompt": "consent",
            "state": state,
        }
        return f"{AUTH_URL}?{urlencode(params)}"

    def exchange_code(self, code, redirect_uri):
        self._require_configured()
        if not code:
            raise ProviderAuthError("Google authorization code is missing.")
        data = {
            "client_id": config.google_client_id(),
            "client_secret": config.google_client_secret(),
            "code": code,
            "redirect_uri": redirect_uri,
            "grant_type": "authorization_code",
        }
        response = self._token_request(data)
        return self._tokens_from_response(response)

    def _token_request(self, data):
        try:
            response = requests.post(
                TOKEN_URL,
                data=data,
                timeout=config.http_timeout_seconds(),
                headers={"Accept": "application/json"},
            )
        except requests.RequestException as exc:
            raise ProviderError("Could not reach Google to complete authorization.", retryable=True) from exc
        if response.status_code >= 400:
            _raise_for_status(response, "Google authorization")
        try:
            payload = response.json()
        except ValueError as exc:
            raise ProviderError("Google returned an invalid authorization response.") from exc
        if not isinstance(payload, dict) or not payload.get("access_token"):
            raise ProviderError("Google did not return an access token.")
        return payload

    def _tokens_from_response(self, payload):
        refresh_token = payload.get("refresh_token")
        if refresh_token is not None and not isinstance(refresh_token, str):
            refresh_token = None
        access_token = payload.get("access_token")
        if not isinstance(access_token, str) or not access_token:
            raise ProviderError("Google did not return an access token.")
        scope = payload.get("scope")
        return ProviderTokens(
            access_token=access_token,
            refresh_token=refresh_token or None,
            expires_at=_expires_at(payload.get("expires_in")),
            scopes=scope if isinstance(scope, str) else DRIVE_READONLY_SCOPE,
        )

    def get_account_email(self, access_token):
        try:
            response = self._get(
                f"{DRIVE_API_URL}/about",
                access_token,
                params={"fields": "user(emailAddress,displayName)"},
            )
            payload = response.json()
            user = payload.get("user") if isinstance(payload, dict) else None
            email = user.get("emailAddress") if isinstance(user, dict) else None
            return email if isinstance(email, str) and email else None
        except (ProviderError, ValueError) as exc:
            logger.warning("Could not read connected Google account email: %s", exc)
            return None

    def refresh_access_token(self, refresh_token):
        self._require_configured()
        if not refresh_token:
            raise ProviderAuthError("Google Drive needs to be reconnected.")
        data = {
            "client_id": config.google_client_id(),
            "client_secret": config.google_client_secret(),
            "refresh_token": refresh_token,
            "grant_type": "refresh_token",
        }
        payload = self._token_request(data)
        return self._tokens_from_response(payload)

    def revoke(self, access_token=None, refresh_token=None):
        token = refresh_token or access_token
        if not token:
            return None
        try:
            response = requests.post(
                REVOKE_URL,
                data={"token": token},
                timeout=config.http_timeout_seconds(),
                headers={"Accept": "application/json"},
            )
            if response.status_code >= 400:
                logger.warning("Google token revocation returned HTTP %s", response.status_code)
        except requests.RequestException:
            logger.warning("Google token revocation request failed", exc_info=True)
        return None

    def _get(self, url, access_token, params=None, context="Google Drive request"):
        attempts = config.http_attempts()
        last_error = None
        for attempt in range(attempts):
            try:
                response = requests.get(
                    url,
                    params=params,
                    headers={"Authorization": f"Bearer {access_token}", "Accept": "application/json"},
                    timeout=config.http_timeout_seconds(),
                )
            except requests.RequestException as exc:
                last_error = ProviderError(f"{context} failed while reaching Google Drive.", retryable=True)
                if attempt + 1 < attempts:
                    time.sleep(config.retry_backoff_seconds() * (2 ** attempt))
                    continue
                raise last_error from exc
            try:
                _raise_for_status(response, context)
                return response
            except ProviderError as exc:
                if exc.retryable and attempt + 1 < attempts:
                    time.sleep(config.retry_backoff_seconds() * (2 ** attempt))
                    continue
                raise
        raise last_error or ProviderError(f"{context} failed.")

    def _list(self, access_token, query, fields, context):
        files = []
        page_token = None
        pages = 0
        while True:
            pages += 1
            if pages > MAX_LIST_PAGES:
                raise ProviderError("Google Drive folder is too large to list. Select a smaller folder.")
            params = {
                "q": query,
                "fields": f"nextPageToken, files({fields})",
                "pageSize": 100,
                "supportsAllDrives": "true",
                "includeItemsFromAllDrives": "true",
            }
            if page_token:
                params["pageToken"] = page_token
            response = self._get(f"{DRIVE_API_URL}/files", access_token, params=params, context=context)
            try:
                payload = response.json()
            except ValueError as exc:
                raise ProviderError("Google Drive returned an invalid response.") from exc
            if not isinstance(payload, dict):
                raise ProviderError("Google Drive returned an invalid response.")
            page_files = payload.get("files", [])
            if not isinstance(page_files, list):
                raise ProviderError("Google Drive returned an invalid file list.")
            files.extend(item for item in page_files if isinstance(item, dict))
            page_token = payload.get("nextPageToken")
            if not page_token:
                break
        return files

    def list_folders(self, access_token):
        items = self._list(
            access_token,
            "mimeType='application/vnd.google-apps.folder' and trashed=false",
            "id,name",
            "Listing Google Drive folders",
        )
        folders = []
        seen = set()
        for item in items:
            folder_id = item.get("id")
            name = item.get("name")
            if not isinstance(folder_id, str) or not DRIVE_ID_RE.fullmatch(folder_id) or folder_id in seen:
                continue
            seen.add(folder_id)
            folders.append(RemoteFolder(id=folder_id, name=name if isinstance(name, str) else "Untitled folder"))
        folders.sort(key=lambda folder: folder.name.lower())
        return folders

    def list_pdf_files(self, access_token, folder_id):
        folder_id = _drive_id(folder_id, "folder ID")
        query = f"'{folder_id}' in parents and mimeType='application/pdf' and trashed=false"
        items = self._list(
            access_token,
            query,
            "id,name,mimeType,modifiedTime,size,md5Checksum",
            "Listing PDFs in Google Drive",
        )
        files = []
        seen = set()
        for item in items:
            file_id = item.get("id")
            if not isinstance(file_id, str) or not DRIVE_ID_RE.fullmatch(file_id) or file_id in seen:
                continue
            if item.get("mimeType") != "application/pdf":
                continue
            seen.add(file_id)
            name = item.get("name") if isinstance(item.get("name"), str) else "document.pdf"
            raw_size = item.get("size")
            try:
                size = int(raw_size) if raw_size is not None else None
            except (TypeError, ValueError):
                size = None
            modified = item.get("modifiedTime") if isinstance(item.get("modifiedTime"), str) else None
            md5 = item.get("md5Checksum") if isinstance(item.get("md5Checksum"), str) else None
            files.append(RemoteFile(
                id=file_id,
                name=name,
                mime_type="application/pdf",
                modified_time=modified,
                size=size,
                md5=md5,
            ))
        return files

    def download_file(self, access_token, file_id, destination):
        file_id = _drive_id(file_id, "file ID")
        attempts = config.http_attempts()
        max_bytes = config.max_sync_file_bytes()
        last_error = None
        for attempt in range(attempts):
            response = None
            try:
                try:
                    response = requests.get(
                        f"{DRIVE_API_URL}/files/{file_id}",
                        params={"alt": "media", "supportsAllDrives": "true"},
                        headers={"Authorization": f"Bearer {access_token}"},
                        timeout=config.http_timeout_seconds(),
                        stream=True,
                    )
                except requests.RequestException as exc:
                    last_error = ProviderError("Downloading the PDF from Google Drive failed.", retryable=True)
                    if attempt + 1 < attempts:
                        time.sleep(config.retry_backoff_seconds() * (2 ** attempt))
                        continue
                    raise last_error from exc

                _raise_for_status(response, "Downloading PDF from Google Drive")

                content_length = response.headers.get("Content-Length")
                if content_length:
                    try:
                        if int(content_length) > max_bytes:
                            raise ProviderError("PDF exceeds the cloud sync file size limit.")
                    except ValueError:
                        pass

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
                last_error = ProviderError("Downloading the PDF from Google Drive failed.", retryable=True)
                if attempt + 1 < attempts:
                    time.sleep(config.retry_backoff_seconds() * (2 ** attempt))
                    continue
                raise last_error from exc
            except ProviderError as exc:
                if exc.retryable and attempt + 1 < attempts:
                    time.sleep(config.retry_backoff_seconds() * (2 ** attempt))
                    continue
                raise
            finally:
                if response is not None:
                    response.close()
        raise last_error or ProviderError("Downloading the PDF from Google Drive failed.", retryable=True)
