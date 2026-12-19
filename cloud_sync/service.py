from datetime import datetime, timedelta, timezone
import hashlib
import logging
import secrets

from cloud_sync import config
from cloud_sync.crypto import (
    SyncConfigurationError,
    decrypt_token,
    encrypt_token,
)
from cloud_sync.providers import (
    ProviderAuthError,
    ProviderError,
    ProviderNotFoundError,
    get_provider,
)
from cloud_sync.store import get_sync_store, utcnow

logger = logging.getLogger(__name__)


class OAuthStateError(RuntimeError):
    pass


def _expires_at(value):
    if value is None:
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    return datetime.fromisoformat(str(value).replace("Z", "+00:00"))


def start_connection(provider_name, owner_id, redirect_uri):
    provider = get_provider(provider_name)
    state = secrets.token_urlsafe(32)
    state_hash = hashlib.sha256(state.encode("utf-8")).hexdigest()
    expires_at = utcnow() + timedelta(seconds=config.oauth_state_ttl_seconds())
    url = provider.authorization_url(state, redirect_uri)
    get_sync_store().save_oauth_state(
        state_hash, owner_id, provider_name, redirect_uri, expires_at
    )
    return {"authorization_url": url, "expires_at": expires_at.isoformat()}


def complete_connection(provider_name, owner_id, state, code, error=None):
    if not isinstance(state, str) or not state or len(state) > 512:
        raise OAuthStateError("Invalid or expired authorization state.")
    state_hash = hashlib.sha256(state.encode("utf-8")).hexdigest()
    store = get_sync_store()
    record = store.consume_oauth_state(state_hash)
    if not record:
        raise OAuthStateError("Invalid or expired authorization state.")
    if record["owner_id"] != owner_id or record["provider"] != provider_name:
        raise OAuthStateError("Invalid or expired authorization state.")
    if error:
        raise ProviderAuthError("Cloud storage authorization was cancelled or denied.")
    if not code:
        raise ProviderAuthError("Cloud storage authorization did not return a code.")

    provider = get_provider(provider_name)
    tokens = provider.exchange_code(code, record["redirect_uri"])
    if tokens.provider_account_id is not None or tokens.account_label is not None:
        account_label = tokens.account_label or tokens.provider_account_id or ""
    else:
        account_label = provider.get_account_email(tokens.access_token)

    existing = store.get_connection_by_provider(owner_id, provider_name)
    same_account = False
    if existing:
        existing_provider_account = existing.get("provider_account_id")
        if tokens.provider_account_id is not None:
            same_account = existing_provider_account == tokens.provider_account_id
        elif existing_provider_account is None:
            same_account = existing.get("account_email") == account_label
    if existing and not same_account:
        try:
            provider.revoke(
                access_token=decrypt_token(existing.get("access_token_encrypted")),
                refresh_token=decrypt_token(existing.get("refresh_token_encrypted")),
            )
        except (SyncConfigurationError, ProviderError, ValueError):
            logger.warning("Could not revoke previous cloud connection before replacing it", exc_info=True)
        store.delete_connection(existing["connection_id"], owner_id)
        existing = None

    access_encrypted = encrypt_token(tokens.access_token)
    refresh_encrypted = encrypt_token(tokens.refresh_token) if tokens.refresh_token else None
    if existing:
        if not refresh_encrypted:
            refresh_encrypted = existing.get("refresh_token_encrypted")
        store.update_connection_tokens(
            existing["connection_id"],
            access_encrypted,
            refresh_encrypted,
            tokens.expires_at,
            scopes=tokens.scopes,
            account_email=account_label,
            provider_account_id=tokens.provider_account_id,
        )
        connection_id = existing["connection_id"]
    else:
        connection_id = store.create_connection(
            owner_id=owner_id,
            provider=provider_name,
            account_email=account_label,
            access_token_encrypted=access_encrypted,
            refresh_token_encrypted=refresh_encrypted,
            token_expires_at=tokens.expires_at,
            scopes=tokens.scopes,
            provider_account_id=tokens.provider_account_id,
        )
    connection = store.get_connection(connection_id, owner_id)
    if connection is not None:
        connection["account_label"] = account_label
    return connection


def get_valid_access_token(connection, force_refresh=False, failed_access_token=None):
    store = get_sync_store()
    provider = get_provider(connection["provider"])
    if connection.get("status") == "needs_reauth":
        raise ProviderAuthError("Cloud storage access expired. Reconnect this account.")

    expires_at = _expires_at(connection.get("token_expires_at"))
    now = utcnow()
    access_token = decrypt_token(connection.get("access_token_encrypted"))
    if access_token and (expires_at is None or expires_at > now + timedelta(seconds=60)) and not force_refresh:
        return access_token

    expected_access = failed_access_token if failed_access_token is not None else access_token
    auth_error = None
    result_token = None
    with store.lock_connection(connection["connection_id"]) as locked:
        current = locked.connection
        if not current:
            auth_error = ProviderAuthError("Cloud storage access expired. Reconnect this account.")
        elif current.get("status") == "needs_reauth":
            auth_error = ProviderAuthError("Cloud storage access expired. Reconnect this account.")
        else:
            current_access = decrypt_token(current.get("access_token_encrypted"))
            if current_access and current_access != expected_access:
                result_token = current_access
            else:
                refresh_token = decrypt_token(current.get("refresh_token_encrypted"))
                if not refresh_token:
                    locked.update_status(
                        "needs_reauth", "Reconnect to restore cloud storage access."
                    )
                    auth_error = ProviderAuthError("Cloud storage access expired. Reconnect this account.")
                else:
                    try:
                        refreshed = provider.refresh_access_token(refresh_token)
                    except ProviderAuthError as exc:
                        locked.update_status("needs_reauth", str(exc))
                        auth_error = exc
                    except ProviderError:
                        raise
                    else:
                        new_access = encrypt_token(refreshed.access_token)
                        new_refresh = (
                            encrypt_token(refreshed.refresh_token)
                            if refreshed.refresh_token
                            else current.get("refresh_token_encrypted")
                        )
                        locked.update_tokens(
                            new_access,
                            new_refresh,
                            refreshed.expires_at,
                            scopes=refreshed.scopes or current.get("scopes"),
                        )
                        result_token = refreshed.access_token

    if auth_error is not None:
        raise auth_error
    return result_token


def _call_with_refresh(provider_call, connection):
    access_token = get_valid_access_token(connection)
    try:
        return provider_call(access_token)
    except ProviderAuthError:
        refreshed_token = get_valid_access_token(
            connection, force_refresh=True, failed_access_token=access_token
        )
        try:
            return provider_call(refreshed_token)
        except ProviderAuthError as exc:
            get_sync_store().update_connection_status(
                connection["connection_id"], "needs_reauth", str(exc)
            )
            raise


def list_folders(connection_id, owner_id):
    store = get_sync_store()
    connection = store.get_connection(connection_id, owner_id)
    if not connection:
        return None
    provider = get_provider(connection["provider"])
    folders = _call_with_refresh(provider.list_folders, connection)
    return [{"id": folder.id, "name": folder.name} for folder in folders]


def add_source(owner_id, connection_id, folder_id):
    store = get_sync_store()
    connection = store.get_connection(connection_id, owner_id)
    if not connection:
        return None
    provider = get_provider(connection["provider"])
    folders = _call_with_refresh(provider.list_folders, connection)
    matched = next((folder for folder in folders if folder.id == folder_id), None)
    if matched is None:
        raise ProviderNotFoundError("Folder was not found or is not accessible.")
    return store.create_source(
        owner_id=owner_id,
        connection_id=connection_id,
        provider=connection["provider"],
        external_id=matched.id,
        name=matched.name,
    )


def delete_connection(connection_id, owner_id):
    store = get_sync_store()
    connection = store.get_connection(connection_id, owner_id)
    if not connection:
        return False
    provider = get_provider(connection["provider"])
    try:
        access_token = decrypt_token(connection.get("access_token_encrypted"))
        refresh_token = decrypt_token(connection.get("refresh_token_encrypted"))
        provider.revoke(access_token=access_token, refresh_token=refresh_token)
    except Exception:
        logger.warning("Cloud storage token revocation failed; deleting local connection anyway", exc_info=True)
    return store.delete_connection(connection_id, owner_id)
