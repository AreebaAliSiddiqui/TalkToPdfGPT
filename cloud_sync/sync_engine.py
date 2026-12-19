from datetime import datetime, timedelta, timezone
import logging
import os
import re
import tempfile
import time
import uuid

from cloud_sync import config
from cloud_sync.crypto import SyncConfigurationError
from cloud_sync.identity import LOCAL_OWNER
from cloud_sync.providers import (
    ProviderAuthError,
    ProviderConfigurationError,
    ProviderError,
    ProviderPermissionError,
    get_provider,
)
from cloud_sync.service import get_valid_access_token
from cloud_sync.store import get_sync_store, utcnow

logger = logging.getLogger(__name__)


_BEARER_TOKEN_RE = re.compile(r"(Bearer\s+)\S+", re.IGNORECASE)
_NOTION_TOKEN_RE = re.compile(r"\b(?:ntn|secret)_[A-Za-z0-9_-]{8,}\b")
_SIGNED_URL_RE = re.compile(r"(https?://[^\s?]+)\?[^\s\"'>]+", re.IGNORECASE)


def _safe_error(message, fallback="Cloud sync failed."):
    text = " ".join(str(message or "").split())
    text = _BEARER_TOKEN_RE.sub(r"\1[redacted]", text)
    text = _NOTION_TOKEN_RE.sub("[redacted]", text)
    text = _SIGNED_URL_RE.sub(r"\1?[redacted]", text)
    return text[:500] if text else fallback


def _failure_status(exc):
    if isinstance(exc, ProviderAuthError):
        return "needs_reauth"
    return "error"


def _record_provider_failure(store, connection, source, error, status):
    if status == "needs_reauth":
        store.update_connection_status(connection["connection_id"], "needs_reauth", error)
    store.update_source(source["source_id"], status="error", last_error=error)


def _download_with_refresh(provider, connection, file_id, destination):
    token = get_valid_access_token(connection)
    try:
        return provider.download_file(token, file_id, destination)
    except ProviderAuthError:
        refreshed = get_valid_access_token(
            connection, force_refresh=True, failed_access_token=token
        )
        return provider.download_file(refreshed, file_id, destination)


def _list_with_refresh(provider, connection, folder_id):
    token = get_valid_access_token(connection)
    try:
        return provider.list_pdf_files(token, folder_id)
    except ProviderAuthError:
        refreshed = get_valid_access_token(
            connection, force_refresh=True, failed_access_token=token
        )
        return provider.list_pdf_files(refreshed, folder_id)


def _ingest(ingest_fn, file_path, filename, owner_id):
    ingest_owner = None if owner_id == LOCAL_OWNER else owner_id
    return ingest_fn(file_path, filename=filename, owner_id=ingest_owner)


def run_source_sync(source_id, owner_id=None, provider=None, store=None, ingest_fn=None):
    store = store or get_sync_store()
    source = store.get_source(source_id, owner_id)
    if not source:
        return None
    connection = store.get_connection(source["connection_id"], source["owner_id"])
    if not connection:
        error = "Cloud connection no longer exists."
        store.update_source(source_id, status="error", last_error=error)
        return {
            "source_id": source_id,
            "run_id": None,
            "status": "failed",
            "discovered": 0,
            "imported": 0,
            "updated": 0,
            "skipped": 0,
            "failed": 0,
            "error": error,
        }

    provider = provider or get_provider(source["provider"])
    if ingest_fn is None:
        from pipeline.ingest import ingest_pdf

        ingest_fn = ingest_pdf

    run_id = store.create_run(connection["connection_id"], source_id, source["owner_id"])
    store.update_source(source_id, status="syncing", last_error=None)
    discovered = imported = updated = skipped = failed = 0
    last_file_error = None
    fatal_error = None
    fatal_auth = False

    try:
        try:
            remote_files = _list_with_refresh(provider, connection, source["external_id"])
        except (ProviderAuthError, ProviderPermissionError, ProviderConfigurationError, ProviderError) as exc:
            fatal_error = _safe_error(str(exc))
            fatal_auth = isinstance(exc, ProviderAuthError)
            raise

        for remote in remote_files:
            discovered += 1
            record = store.record_discovered_file(
                source_id=source_id,
                owner_id=source["owner_id"],
                provider_file_id=remote.id,
                name=remote.name,
                modified_time=remote.modified_time,
                remote_version=remote.version,
            )
            if record.get("document_id") and record.get("remote_version") == remote.version:
                skipped += 1
                continue

            claim_token = str(uuid.uuid4())
            now = utcnow()
            claim_expires = now + timedelta(seconds=config.claim_ttl_seconds())
            if not store.claim_file(record["file_id"], claim_token, now, claim_expires):
                skipped += 1
                continue

            attempt_errors = []
            succeeded = False
            auth_error = None
            attempts = config.file_attempts()
            for attempt in range(attempts):
                destination_dir = tempfile.mkdtemp(prefix="cloud-sync-")
                destination = os.path.join(destination_dir, "download.pdf")
                try:
                    _download_with_refresh(provider, connection, remote.id, destination)
                    before = store.get_external_file_by_id(record["file_id"], source["owner_id"]) or record
                    document_id = _ingest(ingest_fn, destination, remote.name, source["owner_id"])
                    if not isinstance(document_id, str) or not document_id:
                        raise RuntimeError("Ingestion did not return a document id.")
                    store.mark_file_synced(
                        file_id=record["file_id"],
                        claim_token=claim_token,
                        document_id=document_id,
                        remote_version=remote.version,
                        modified_time=remote.modified_time,
                        name=remote.name,
                        synced_at=utcnow(),
                    )
                    if before.get("document_id") and before["document_id"] != document_id:
                        updated += 1
                    else:
                        imported += 1
                    succeeded = True
                    break
                except (ProviderConfigurationError, SyncConfigurationError) as exc:
                    fatal_error = _safe_error(str(exc))
                    attempt_errors.append(fatal_error)
                    auth_error = None
                    break
                except ProviderAuthError as exc:
                    attempt_errors.append(str(exc))
                    auth_error = exc
                    break
                except (ProviderError, ValueError, RuntimeError) as exc:
                    attempt_errors.append(str(exc))
                    retryable = getattr(exc, "retryable", True) if isinstance(exc, ProviderError) else not isinstance(exc, ValueError)
                    if not retryable or attempt + 1 >= attempts:
                        break
                    time.sleep(config.retry_backoff_seconds() * (2 ** attempt))
                except Exception:
                    logger.warning(
                        "Unexpected error syncing cloud file %s from source %s",
                        record["file_id"],
                        source_id,
                        exc_info=True,
                    )
                    attempt_errors.append("Unexpected error while importing PDF.")
                    if attempt + 1 >= attempts:
                        break
                    time.sleep(config.retry_backoff_seconds() * (2 ** attempt))
                finally:
                    try:
                        for name in os.listdir(destination_dir):
                            os.remove(os.path.join(destination_dir, name))
                        os.rmdir(destination_dir)
                    except OSError:
                        pass

            if succeeded:
                continue

            if fatal_error and not auth_error:
                store.mark_file_failed(record["file_id"], claim_token, fatal_error)
                failed += 1
                break
            error = _safe_error(attempt_errors[-1] if attempt_errors else "Cloud file sync failed.")
            last_file_error = error
            store.mark_file_failed(record["file_id"], claim_token, error)
            failed += 1
            if auth_error is not None:
                fatal_error = error
                fatal_auth = True
                break
    except (SyncConfigurationError, ProviderConfigurationError) as exc:
        fatal_error = _safe_error(fatal_error or str(exc))
    except ProviderAuthError as exc:
        fatal_error = _safe_error(fatal_error or str(exc))
        fatal_auth = True
    except (ProviderPermissionError, ProviderError) as exc:
        fatal_error = _safe_error(fatal_error or str(exc))
    except Exception:
        logger.exception("Unexpected failure while syncing source %s", source_id)
        fatal_error = "Unexpected error while syncing cloud folder."

    finished = utcnow()
    if fatal_auth:
        status = "failed"
        if fatal_error:
            store.update_connection_status(connection["connection_id"], "needs_reauth", fatal_error)
    elif fatal_error:
        status = "failed"
    elif failed:
        status = "partial"
    else:
        status = "success"

    source_error = fatal_error
    if not source_error and failed:
        source_error = f"{failed} PDF(s) could not be synced."
        if last_file_error:
            source_error = f"{source_error} {last_file_error}"

    if fatal_auth or fatal_error:
        store.update_source(
            source_id,
            status="error",
            last_error=source_error,
        )
    else:
        store.update_source(
            source_id,
            status="error" if failed else "ready",
            last_error=source_error,
            last_synced_at=finished,
        )

    store.finish_run(
        run_id,
        status=status,
        discovered=discovered,
        imported=imported,
        updated=updated,
        skipped=skipped,
        failed=failed,
        error=source_error,
    )
    return {
        "source_id": source_id,
        "run_id": run_id,
        "status": status,
        "discovered": discovered,
        "imported": imported,
        "updated": updated,
        "skipped": skipped,
        "failed": failed,
        "error": source_error,
        "finished_at": finished.isoformat(),
    }


def _is_due(source, interval_seconds, now):
    if source.get("connection_status") == "needs_reauth":
        return False
    if source.get("status") == "disabled":
        return False
    last_synced = source.get("last_synced_at")
    if not last_synced:
        return True
    try:
        parsed = last_synced if hasattr(last_synced, "tzinfo") else None
        if parsed is None:
            parsed = datetime.fromisoformat(str(last_synced).replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return True
    return (now - parsed).total_seconds() >= interval_seconds


def run_due_syncs(force=False, interval_seconds=None, limit=100, store=None):
    store = store or get_sync_store()
    interval = config.sync_interval_seconds() if interval_seconds is None else max(0, int(interval_seconds))
    now = utcnow()
    results = []
    for source in store.list_sources_for_worker(limit=limit):
        if not force and not _is_due(source, interval, now):
            continue
        results.append(run_source_sync(source["source_id"], store=store))
    return results
