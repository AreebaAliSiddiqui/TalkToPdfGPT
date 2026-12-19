import logging
import re
from urllib.parse import urlencode

from flask import Blueprint, jsonify, redirect, request, url_for

from cloud_sync import config
from cloud_sync.crypto import SyncConfigurationError
from cloud_sync.identity import OwnerResolutionError, current_owner_id
from cloud_sync.providers import (
    ProviderAuthError,
    ProviderConfigurationError,
    ProviderError,
    ProviderNotFoundError,
    ProviderPermissionError,
    get_provider,
    list_providers,
)
from cloud_sync.service import (
    OAuthStateError,
    add_source,
    complete_connection,
    delete_connection,
    list_folders,
    start_connection,
)
from cloud_sync.store import get_sync_store
from cloud_sync.sync_engine import run_source_sync

logger = logging.getLogger(__name__)
cloud_sync_bp = Blueprint("cloud_sync", __name__, url_prefix="/sync")

ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,100}$")
PROVIDER_RE = re.compile(r"^[a-z0-9_]{1,40}$")


def _id_or_none(value):
    return value if isinstance(value, str) and ID_RE.fullmatch(value) else None


def _owner_or_error():
    try:
        return current_owner_id(request), None
    except OwnerResolutionError as exc:
        status = 401 if "Authentication" in str(exc) else 400
        return None, (jsonify({"error": str(exc)}), status)


def _error_response(exc):
    if isinstance(exc, ProviderConfigurationError):
        return jsonify({"error": str(exc), "code": "provider_not_configured"}), 503
    if isinstance(exc, ProviderAuthError):
        return jsonify({
            "error": "Cloud storage access expired. Reconnect the account.",
            "code": "reconnect_required",
        }), 409
    if isinstance(exc, ProviderPermissionError):
        return jsonify({"error": str(exc), "code": "permission_denied"}), 403
    if isinstance(exc, ProviderNotFoundError):
        return jsonify({"error": str(exc), "code": "not_found"}), 404
    if isinstance(exc, SyncConfigurationError):
        return jsonify({"error": str(exc), "code": "sync_not_configured"}), 500
    if isinstance(exc, ProviderError):
        return jsonify({
            "error": str(exc),
            "code": "provider_error",
            "retryable": bool(getattr(exc, "retryable", False)),
        }), 502
    raise exc


def _callback_uri(provider_name):
    redirect_uris = {
        "google_drive": config.google_redirect_uri,
        "dropbox": config.dropbox_redirect_uri,
        "notion": config.notion_redirect_uri,
    }
    getter = redirect_uris.get(provider_name)
    configured = getter() if getter else ""
    if configured:
        return configured
    return url_for("cloud_sync.oauth_callback", provider=provider_name, _external=True)


def _frontend_redirect_url(**params):
    base = config.frontend_redirect()
    query = urlencode(params)
    return f"{base}{'&' if '?' in base else '?'}{query}"


def _callback_error_redirect(reason):
    return redirect(_frontend_redirect_url(sync="error", reason=reason))


def _public_file(row):
    return {
        "file_id": row["file_id"],
        "provider_file_id": row["provider_file_id"],
        "name": row["name"],
        "modified_time": row.get("modified_time"),
        "document_id": row.get("document_id"),
        "status": row["status"],
        "last_error": row.get("last_error"),
        "last_synced_at": row.get("last_synced_at"),
    }


@cloud_sync_bp.route("/providers", methods=["GET"])
def get_providers():
    owner, error = _owner_or_error()
    if error:
        return error
    return jsonify({"providers": list_providers()})


@cloud_sync_bp.route("/connections", methods=["GET"])
def get_connections():
    owner, error = _owner_or_error()
    if error:
        return error
    return jsonify({"connections": get_sync_store().list_public_connections(owner)})


@cloud_sync_bp.route("/<provider>/connect", methods=["POST"])
def connect_provider(provider):
    owner, error = _owner_or_error()
    if error:
        return error
    if not PROVIDER_RE.fullmatch(provider):
        return jsonify({"error": "Unsupported cloud provider."}), 404
    try:
        get_provider(provider)
        result = start_connection(provider, owner, _callback_uri(provider))
    except (ProviderConfigurationError, ProviderNotFoundError, ProviderError) as exc:
        return _error_response(exc)
    return jsonify(result), 200


@cloud_sync_bp.route("/<provider>/callback", methods=["GET"])
def oauth_callback(provider):
    if not PROVIDER_RE.fullmatch(provider):
        return _callback_error_redirect("unsupported_provider")
    try:
        owner, error = _owner_or_error()
        if error:
            return _callback_error_redirect("authentication_required")
        complete_connection(
            provider_name=provider,
            owner_id=owner,
            state=request.args.get("state"),
            code=request.args.get("code"),
            error=request.args.get("error"),
        )
    except OAuthStateError:
        return _callback_error_redirect("invalid_state")
    except ProviderAuthError:
        return _callback_error_redirect("authorization_denied")
    except ProviderConfigurationError:
        return _callback_error_redirect("configuration_required")
    except SyncConfigurationError:
        return _callback_error_redirect("configuration_required")
    except ProviderError:
        return _callback_error_redirect("provider_unavailable")
    except Exception:
        logger.exception("Unexpected error completing cloud OAuth callback")
        return _callback_error_redirect("unexpected_error")
    return redirect(_frontend_redirect_url(sync="connected", provider=provider))


@cloud_sync_bp.route("/connections/<connection_id>", methods=["DELETE"])
def remove_connection(connection_id):
    owner, error = _owner_or_error()
    if error:
        return error
    if not _id_or_none(connection_id):
        return jsonify({"error": "Cloud connection not found."}), 404
    try:
        deleted = delete_connection(connection_id, owner)
    except (ProviderError, SyncConfigurationError):
        deleted = get_sync_store().delete_connection(connection_id, owner)
    if not deleted:
        return jsonify({"error": "Cloud connection not found."}), 404
    return jsonify({"message": "Cloud connection removed."})


@cloud_sync_bp.route("/connections/<connection_id>/folders", methods=["GET"])
def get_connection_folders(connection_id):
    owner, error = _owner_or_error()
    if error:
        return error
    if not _id_or_none(connection_id):
        return jsonify({"error": "Cloud connection not found."}), 404
    try:
        folders = list_folders(connection_id, owner)
    except (ProviderConfigurationError, ProviderAuthError, ProviderPermissionError,
            ProviderNotFoundError, ProviderError, SyncConfigurationError) as exc:
        return _error_response(exc)
    if folders is None:
        return jsonify({"error": "Cloud connection not found."}), 404
    return jsonify({"folders": folders})


@cloud_sync_bp.route("/connections/<connection_id>/sources", methods=["POST"])
def create_connection_source(connection_id):
    owner, error = _owner_or_error()
    if error:
        return error
    if not _id_or_none(connection_id):
        return jsonify({"error": "Cloud connection not found."}), 404
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"error": "JSON body is required."}), 400
    folder_id = data.get("folder_id")
    if not isinstance(folder_id, str) or not folder_id.strip() or len(folder_id.strip()) > 200:
        return jsonify({"error": "folder_id is required."}), 400
    try:
        source = add_source(owner, connection_id, folder_id.strip())
    except (ProviderConfigurationError, ProviderAuthError, ProviderPermissionError,
            ProviderNotFoundError, ProviderError, SyncConfigurationError) as exc:
        return _error_response(exc)
    if source is None:
        return jsonify({"error": "Cloud connection not found."}), 404
    public = {key: value for key, value in source.items() if not key.startswith("access_") and not key.startswith("refresh_")}
    return jsonify({"source": public}), 201


@cloud_sync_bp.route("/sources", methods=["GET"])
def get_sources():
    owner, error = _owner_or_error()
    if error:
        return error
    connection_id = request.args.get("connection_id")
    if connection_id is not None and not _id_or_none(connection_id):
        return jsonify({"error": "Invalid connection_id."}), 400
    return jsonify({"sources": get_sync_store().list_sources(owner, connection_id=connection_id)})


@cloud_sync_bp.route("/sources/<source_id>", methods=["GET"])
def get_source_detail(source_id):
    owner, error = _owner_or_error()
    if error:
        return error
    if not _id_or_none(source_id):
        return jsonify({"error": "Sync source not found."}), 404
    store = get_sync_store()
    source = store.get_source(source_id, owner)
    if not source:
        return jsonify({"error": "Sync source not found."}), 404
    files = [_public_file(row) for row in store.list_external_files(source_id, owner)]
    runs = store.list_runs(source_id, owner, limit=10)
    return jsonify({"source": source, "files": files, "runs": runs})


@cloud_sync_bp.route("/sources/<source_id>", methods=["DELETE"])
def remove_source(source_id):
    owner, error = _owner_or_error()
    if error:
        return error
    if not _id_or_none(source_id):
        return jsonify({"error": "Sync source not found."}), 404
    deleted = get_sync_store().delete_source(source_id, owner)
    if not deleted:
        return jsonify({"error": "Sync source not found."}), 404
    return jsonify({"message": "Sync source removed. Imported documents were kept."})


@cloud_sync_bp.route("/sources/<source_id>/run", methods=["POST"])
def run_source_now(source_id):
    owner, error = _owner_or_error()
    if error:
        return error
    if not _id_or_none(source_id):
        return jsonify({"error": "Sync source not found."}), 404
    try:
        result = run_source_sync(source_id, owner_id=owner)
    except SyncConfigurationError as exc:
        return _error_response(exc)
    except ProviderError as exc:
        return _error_response(exc)
    except Exception:
        logger.exception("Unexpected error syncing cloud source %s", source_id)
        message = "Unexpected error while syncing cloud source."
        try:
            store = get_sync_store()
            if store.get_source(source_id, owner):
                store.update_source(source_id, status="error", last_error=message)
        except Exception:
            logger.warning("Could not record sync error on source %s", source_id, exc_info=True)
        return jsonify({"error": message, "code": "sync_error"}), 502
    if result is None:
        return jsonify({"error": "Sync source not found."}), 404
    return jsonify({"run": result})


@cloud_sync_bp.route("/sources/<source_id>/runs", methods=["GET"])
def get_source_runs(source_id):
    owner, error = _owner_or_error()
    if error:
        return error
    if not _id_or_none(source_id):
        return jsonify({"error": "Sync source not found."}), 404
    store = get_sync_store()
    if not store.get_source(source_id, owner):
        return jsonify({"error": "Sync source not found."}), 404
    return jsonify({"runs": store.list_runs(source_id, owner, limit=20)})
