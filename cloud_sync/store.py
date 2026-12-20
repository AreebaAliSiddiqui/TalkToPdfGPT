from contextlib import contextmanager
from datetime import datetime, timezone
import threading
import uuid

from psycopg2.extras import RealDictCursor

from db.database import get_connection, is_db_configured, _ensure_schema

TIMESTAMP_FIELDS = {
    "token_expires_at",
    "expires_at",
    "used_at",
    "last_synced_at",
    "claim_expires_at",
    "last_error_at",
    "started_at",
    "finished_at",
    "created_at",
    "updated_at",
}
CONNECTION_COLUMNS = (
    "connection_id, owner_id, provider, account_email, provider_account_id, "
    "access_token_encrypted, refresh_token_encrypted, token_expires_at, scopes, status, "
    "last_error, created_at, updated_at"
)
SOURCE_COLUMNS = (
    "s.source_id, s.connection_id, s.owner_id, s.provider, s.external_id, s.name, "
    "s.status, s.last_synced_at, s.last_error, s.created_at, s.updated_at"
)
FILE_COLUMNS = (
    "file_id, source_id, owner_id, provider_file_id, name, modified_time, remote_version, "
    "document_id, status, last_error, claim_token, claim_expires_at, last_synced_at, "
    "created_at, updated_at"
)
RUN_COLUMNS = (
    "run_id, connection_id, source_id, owner_id, status, discovered, imported, updated, "
    "skipped, failed, error, started_at, finished_at"
)


def utcnow():
    return datetime.now(timezone.utc)


def _iso(value):
    if value is None or isinstance(value, str):
        return value
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat()


def _timestamp(value):
    if value is None:
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    return datetime.fromisoformat(str(value).replace("Z", "+00:00"))


def _normalize(row):
    if row is None:
        return None
    normalized = dict(row)
    for key in TIMESTAMP_FIELDS:
        if key in normalized:
            normalized[key] = _iso(normalized[key])
    return normalized


def _public_connection(row):
    return {
        "connection_id": row["connection_id"],
        "provider": row["provider"],
        "account_email": row.get("account_email"),
        "account_label": row.get("account_email"),
        "provider_account_id": row.get("provider_account_id"),
        "status": row["status"],
        "last_error": row.get("last_error"),
        "created_at": row.get("created_at"),
        "updated_at": row.get("updated_at"),
    }


def _sanitize_error(message):
    text = " ".join(str(message or "").split())
    return text[:500] if text else None


class _LockedConnection:
    def __init__(self, connection, update_tokens, update_status):
        self.connection = connection
        self._update_tokens = update_tokens
        self._update_status = update_status

    def update_tokens(
        self, access_token_encrypted, refresh_token_encrypted,
        token_expires_at, scopes=None,
    ):
        return self._update_tokens(
            access_token_encrypted, refresh_token_encrypted,
            token_expires_at, scopes,
        )

    def update_status(self, status, last_error=None):
        return self._update_status(status, last_error)


class MemorySyncStore:
    def __init__(self):
        self._lock = threading.RLock()
        self._connections = {}
        self._sources = {}
        self._files = {}
        self._runs = {}
        self._oauth_states = {}

    def reset(self):
        with self._lock:
            self._connections.clear()
            self._sources.clear()
            self._files.clear()
            self._runs.clear()
            self._oauth_states.clear()

    def list_connections(self, owner_id):
        with self._lock:
            rows = [dict(row) for row in self._connections.values() if row["owner_id"] == owner_id]
        return sorted(rows, key=lambda item: item.get("created_at") or "", reverse=True)

    def list_public_connections(self, owner_id):
        return [_public_connection(row) for row in self.list_connections(owner_id)]

    def get_connection(self, connection_id, owner_id=None):
        with self._lock:
            row = self._connections.get(connection_id)
            if not row or (owner_id is not None and row["owner_id"] != owner_id):
                return None
            return dict(row)

    def get_connection_by_provider(self, owner_id, provider):
        with self._lock:
            for row in self._connections.values():
                if row["owner_id"] == owner_id and row["provider"] == provider:
                    return dict(row)
        return None

    @contextmanager
    def lock_connection(self, connection_id):
        with self._lock:
            row = self._connections.get(connection_id)
            current = dict(row) if row else None

            def update_tokens(access_token_encrypted, refresh_token_encrypted, token_expires_at, scopes):
                return self.update_connection_tokens(
                    connection_id, access_token_encrypted, refresh_token_encrypted,
                    token_expires_at, scopes=scopes,
                )

            def update_status(status, last_error=None):
                return self.update_connection_status(connection_id, status, last_error)

            yield _LockedConnection(current, update_tokens, update_status)

    def create_connection(
        self, owner_id, provider, account_email, access_token_encrypted,
        refresh_token_encrypted, token_expires_at, scopes, status="connected",
        provider_account_id=None,
    ):
        now = utcnow().isoformat()
        with self._lock:
            for connection_id, row in self._connections.items():
                if row["owner_id"] == owner_id and row["provider"] == provider:
                    row.update({
                        "account_email": account_email,
                        "provider_account_id": provider_account_id,
                        "access_token_encrypted": access_token_encrypted,
                        "refresh_token_encrypted": refresh_token_encrypted,
                        "token_expires_at": _iso(token_expires_at),
                        "scopes": scopes,
                        "status": status,
                        "last_error": None,
                        "updated_at": now,
                    })
                    return connection_id
            connection_id = str(uuid.uuid4())
            self._connections[connection_id] = {
                "connection_id": connection_id,
                "owner_id": owner_id,
                "provider": provider,
                "account_email": account_email,
                "provider_account_id": provider_account_id,
                "access_token_encrypted": access_token_encrypted,
                "refresh_token_encrypted": refresh_token_encrypted,
                "token_expires_at": _iso(token_expires_at),
                "scopes": scopes,
                "status": status,
                "last_error": None,
                "created_at": now,
                "updated_at": now,
            }
            return connection_id

    def update_connection_tokens(
        self, connection_id, access_token_encrypted, refresh_token_encrypted,
        token_expires_at, scopes=None, account_email=None, provider_account_id=None,
    ):
        with self._lock:
            row = self._connections.get(connection_id)
            if not row:
                return False
            row["access_token_encrypted"] = access_token_encrypted
            if refresh_token_encrypted is not None:
                row["refresh_token_encrypted"] = refresh_token_encrypted
            row["token_expires_at"] = _iso(token_expires_at)
            if scopes is not None:
                row["scopes"] = scopes
            if account_email is not None:
                row["account_email"] = account_email
            if provider_account_id is not None:
                row["provider_account_id"] = provider_account_id
            row["status"] = "connected"
            row["last_error"] = None
            row["updated_at"] = utcnow().isoformat()
            return True

    def update_connection_status(self, connection_id, status, last_error=None):
        with self._lock:
            row = self._connections.get(connection_id)
            if not row:
                return False
            row["status"] = status
            row["last_error"] = _sanitize_error(last_error)
            row["updated_at"] = utcnow().isoformat()
            return True

    def delete_connection(self, connection_id, owner_id=None):
        with self._lock:
            row = self._connections.get(connection_id)
            if not row or (owner_id is not None and row["owner_id"] != owner_id):
                return False
            source_ids = [
                source_id for source_id, source in self._sources.items()
                if source["connection_id"] == connection_id
            ]
            for source_id in source_ids:
                self._sources.pop(source_id, None)
                for file_id in [
                    fid for fid, item in self._files.items() if item["source_id"] == source_id
                ]:
                    self._files.pop(file_id, None)
                for run_id in [
                    rid for rid, item in self._runs.items() if item["source_id"] == source_id
                ]:
                    self._runs.pop(run_id, None)
            self._connections.pop(connection_id, None)
            return True

    def save_oauth_state(self, state_hash, owner_id, provider, redirect_uri, expires_at):
        with self._lock:
            now = utcnow()
            self._oauth_states[state_hash] = {
                "state_hash": state_hash,
                "owner_id": owner_id,
                "provider": provider,
                "redirect_uri": redirect_uri,
                "expires_at": _iso(expires_at),
                "used_at": None,
                "created_at": now.isoformat(),
            }

    def consume_oauth_state(self, state_hash, now=None):
        now = _timestamp(now) if now is not None else utcnow()
        with self._lock:
            row = self._oauth_states.get(state_hash)
            if not row or row.get("used_at"):
                return None
            if _timestamp(row["expires_at"]) <= now:
                return None
            row["used_at"] = now.isoformat()
            return dict(row)

    def create_source(self, owner_id, connection_id, provider, external_id, name):
        now = utcnow().isoformat()
        with self._lock:
            for source_id, row in self._sources.items():
                if row["connection_id"] == connection_id and row["external_id"] == external_id:
                    row.update({"name": name, "status": "ready", "last_error": None, "updated_at": now})
                    return dict(row)
            source_id = str(uuid.uuid4())
            self._sources[source_id] = {
                "source_id": source_id,
                "connection_id": connection_id,
                "owner_id": owner_id,
                "provider": provider,
                "external_id": external_id,
                "name": name,
                "status": "ready",
                "last_synced_at": None,
                "last_error": None,
                "created_at": now,
                "updated_at": now,
            }
            return dict(self._sources[source_id])

    def _source_with_stats(self, row):
        item = dict(row)
        connection = self._connections.get(row["connection_id"]) or {}
        files = [f for f in self._files.values() if f["source_id"] == row["source_id"]]
        item["account_email"] = connection.get("account_email")
        item["connection_status"] = connection.get("status")
        item["tracked_files"] = len(files)
        item["synced_files"] = sum(1 for f in files if f["status"] == "synced")
        item["failed_files"] = sum(1 for f in files if f["status"] == "failed")
        return item

    def list_sources(self, owner_id, connection_id=None):
        with self._lock:
            rows = [
                self._source_with_stats(row)
                for row in self._sources.values()
                if row["owner_id"] == owner_id
                and (connection_id is None or row["connection_id"] == connection_id)
            ]
        return sorted(rows, key=lambda item: item.get("created_at") or "", reverse=True)

    def list_sources_for_worker(self, limit=1000):
        with self._lock:
            rows = [self._source_with_stats(row) for row in self._sources.values()]
        return sorted(rows, key=lambda item: item.get("last_synced_at") or "")[:limit]

    def get_source(self, source_id, owner_id=None):
        with self._lock:
            row = self._sources.get(source_id)
            if not row or (owner_id is not None and row["owner_id"] != owner_id):
                return None
            return self._source_with_stats(row)

    def update_source(self, source_id, **fields):
        allowed = {"status", "last_synced_at", "last_error", "name"}
        changes = {key: value for key, value in fields.items() if key in allowed}
        if not changes:
            return False
        with self._lock:
            row = self._sources.get(source_id)
            if not row:
                return False
            if "last_error" in changes:
                changes["last_error"] = _sanitize_error(changes["last_error"])
            for key, value in changes.items():
                row[key] = _iso(value) if key == "last_synced_at" else value
            row["updated_at"] = utcnow().isoformat()
            return True

    def delete_source(self, source_id, owner_id=None):
        with self._lock:
            row = self._sources.get(source_id)
            if not row or (owner_id is not None and row["owner_id"] != owner_id):
                return False
            self._sources.pop(source_id, None)
            for file_id in [fid for fid, f in self._files.items() if f["source_id"] == source_id]:
                self._files.pop(file_id, None)
            for run_id in [rid for rid, r in self._runs.items() if r["source_id"] == source_id]:
                self._runs.pop(run_id, None)
            return True

    def record_discovered_file(self, source_id, owner_id, provider_file_id, name, modified_time, remote_version):
        now = utcnow().isoformat()
        with self._lock:
            for file_id, row in self._files.items():
                if row["source_id"] == source_id and row["provider_file_id"] == provider_file_id:
                    row["name"] = name
                    row["modified_time"] = modified_time
                    row["updated_at"] = now
                    return dict(row)
            file_id = str(uuid.uuid4())
            self._files[file_id] = {
                "file_id": file_id,
                "source_id": source_id,
                "owner_id": owner_id,
                "provider_file_id": provider_file_id,
                "name": name,
                "modified_time": modified_time,
                "remote_version": remote_version,
                "document_id": None,
                "status": "discovered",
                "last_error": None,
                "claim_token": None,
                "claim_expires_at": None,
                "last_synced_at": None,
                "created_at": now,
                "updated_at": now,
            }
            return dict(self._files[file_id])

    def get_external_file(self, source_id, provider_file_id):
        with self._lock:
            for row in self._files.values():
                if row["source_id"] == source_id and row["provider_file_id"] == provider_file_id:
                    return dict(row)
        return None

    def get_external_file_by_id(self, file_id, owner_id=None):
        with self._lock:
            row = self._files.get(file_id)
            if not row or (owner_id is not None and row["owner_id"] != owner_id):
                return None
            return dict(row)

    def list_external_files(self, source_id, owner_id=None):
        with self._lock:
            rows = [
                dict(row) for row in self._files.values()
                if row["source_id"] == source_id
                and (owner_id is None or row["owner_id"] == owner_id)
            ]
        return sorted(rows, key=lambda item: (item.get("name") or "").lower())

    def claim_file(self, file_id, claim_token, now, expires_at):
        now = _timestamp(now)
        with self._lock:
            row = self._files.get(file_id)
            if not row:
                return False
            if row["status"] == "syncing" and row.get("claim_expires_at"):
                if _timestamp(row["claim_expires_at"]) >= now:
                    return False
            row["status"] = "syncing"
            row["claim_token"] = claim_token
            row["claim_expires_at"] = _iso(expires_at)
            row["last_error"] = None
            row["updated_at"] = utcnow().isoformat()
            return True

    def mark_file_synced(self, file_id, claim_token, document_id, remote_version, modified_time, name, synced_at):
        with self._lock:
            row = self._files.get(file_id)
            if not row or row.get("claim_token") != claim_token:
                return False
            row.update({
                "document_id": document_id,
                "remote_version": remote_version,
                "modified_time": modified_time,
                "name": name,
                "status": "synced",
                "last_error": None,
                "claim_token": None,
                "claim_expires_at": None,
                "last_synced_at": _iso(synced_at),
                "updated_at": utcnow().isoformat(),
            })
            return True

    def mark_file_failed(self, file_id, claim_token, error):
        with self._lock:
            row = self._files.get(file_id)
            if not row or row.get("claim_token") != claim_token:
                return False
            row.update({
                "status": "failed",
                "last_error": _sanitize_error(error),
                "claim_token": None,
                "claim_expires_at": None,
                "updated_at": utcnow().isoformat(),
            })
            return True

    def clear_document_mapping(self, document_id):
        with self._lock:
            changed = 0
            for row in self._files.values():
                if row.get("document_id") == document_id:
                    row["document_id"] = None
                    row["status"] = "discovered"
                    row["updated_at"] = utcnow().isoformat()
                    changed += 1
            return changed

    def create_run(self, connection_id, source_id, owner_id):
        run_id = str(uuid.uuid4())
        now = utcnow().isoformat()
        with self._lock:
            self._runs[run_id] = {
                "run_id": run_id,
                "connection_id": connection_id,
                "source_id": source_id,
                "owner_id": owner_id,
                "status": "running",
                "discovered": 0,
                "imported": 0,
                "updated": 0,
                "skipped": 0,
                "failed": 0,
                "error": None,
                "started_at": now,
                "finished_at": None,
            }
        return run_id

    def finish_run(self, run_id, status, discovered=0, imported=0, updated=0, skipped=0, failed=0, error=None):
        with self._lock:
            row = self._runs.get(run_id)
            if not row:
                return False
            row.update({
                "status": status,
                "discovered": discovered,
                "imported": imported,
                "updated": updated,
                "skipped": skipped,
                "failed": failed,
                "error": _sanitize_error(error),
                "finished_at": utcnow().isoformat(),
            })
            return True

    def list_runs(self, source_id, owner_id=None, limit=10):
        with self._lock:
            rows = [
                dict(row) for row in self._runs.values()
                if row["source_id"] == source_id
                and (owner_id is None or row["owner_id"] == owner_id)
            ]
        rows.sort(key=lambda item: item.get("started_at") or "", reverse=True)
        return rows[:limit]


class PostgresSyncStore:
    def list_connections(self, owner_id):
        _ensure_schema()
        with get_connection() as conn:
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                cur.execute(
                    f"SELECT {CONNECTION_COLUMNS} FROM sync_connections "
                    "WHERE owner_id = %s ORDER BY created_at DESC",
                    (owner_id,),
                )
                return [_normalize(row) for row in cur.fetchall()]

    def list_public_connections(self, owner_id):
        return [_public_connection(row) for row in self.list_connections(owner_id)]

    def get_connection(self, connection_id, owner_id=None):
        _ensure_schema()
        sql = f"SELECT {CONNECTION_COLUMNS} FROM sync_connections WHERE connection_id = %s"
        params = [connection_id]
        if owner_id is not None:
            sql += " AND owner_id = %s"
            params.append(owner_id)
        with get_connection() as conn:
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                cur.execute(sql, tuple(params))
                return _normalize(cur.fetchone())

    def get_connection_by_provider(self, owner_id, provider):
        _ensure_schema()
        with get_connection() as conn:
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                cur.execute(
                    f"SELECT {CONNECTION_COLUMNS} FROM sync_connections "
                    "WHERE owner_id = %s AND provider = %s",
                    (owner_id, provider),
                )
                return _normalize(cur.fetchone())

    @contextmanager
    def lock_connection(self, connection_id):
        _ensure_schema()
        with get_connection() as conn:
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                cur.execute(
                    f"SELECT {CONNECTION_COLUMNS} FROM sync_connections "
                    "WHERE connection_id = %s FOR UPDATE",
                    (connection_id,),
                )
                current = _normalize(cur.fetchone())

            def update_tokens(access_token_encrypted, refresh_token_encrypted, token_expires_at, scopes):
                sql = """
                UPDATE sync_connections SET
                    access_token_encrypted = %s,
                    refresh_token_encrypted = COALESCE(%s, refresh_token_encrypted),
                    token_expires_at = %s,
                    scopes = COALESCE(%s, scopes),
                    status = 'connected',
                    last_error = NULL,
                    updated_at = NOW()
                WHERE connection_id = %s
                """
                with conn.cursor() as cur:
                    cur.execute(sql, (
                        access_token_encrypted, refresh_token_encrypted,
                        token_expires_at, scopes, connection_id,
                    ))
                    return cur.rowcount > 0

            def update_status(status, last_error=None):
                with conn.cursor() as cur:
                    cur.execute(
                        "UPDATE sync_connections SET status = %s, last_error = %s, updated_at = NOW() "
                        "WHERE connection_id = %s",
                        (status, _sanitize_error(last_error), connection_id),
                    )
                    return cur.rowcount > 0

            yield _LockedConnection(current, update_tokens, update_status)

    def create_connection(
        self, owner_id, provider, account_email, access_token_encrypted,
        refresh_token_encrypted, token_expires_at, scopes, status="connected",
        provider_account_id=None,
    ):
        _ensure_schema()
        sql = f"""
        INSERT INTO sync_connections (
            connection_id, owner_id, provider, account_email, provider_account_id,
            access_token_encrypted, refresh_token_encrypted, token_expires_at, scopes, status
        ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        ON CONFLICT (owner_id, provider) DO UPDATE SET
            account_email = EXCLUDED.account_email,
            provider_account_id = EXCLUDED.provider_account_id,
            access_token_encrypted = EXCLUDED.access_token_encrypted,
            refresh_token_encrypted = EXCLUDED.refresh_token_encrypted,
            token_expires_at = EXCLUDED.token_expires_at,
            scopes = EXCLUDED.scopes,
            status = EXCLUDED.status,
            last_error = NULL,
            updated_at = NOW()
        RETURNING connection_id
        """
        with get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(sql, (
                    str(uuid.uuid4()), owner_id, provider, account_email,
                    provider_account_id, access_token_encrypted, refresh_token_encrypted,
                    token_expires_at, scopes, status,
                ))
                return cur.fetchone()[0]

    def update_connection_tokens(
        self, connection_id, access_token_encrypted, refresh_token_encrypted,
        token_expires_at, scopes=None, account_email=None, provider_account_id=None,
    ):
        _ensure_schema()
        sql = """
        UPDATE sync_connections SET
            access_token_encrypted = %s,
            refresh_token_encrypted = COALESCE(%s, refresh_token_encrypted),
            token_expires_at = %s,
            scopes = COALESCE(%s, scopes),
            account_email = COALESCE(%s, account_email),
            provider_account_id = COALESCE(%s, provider_account_id),
            status = 'connected',
            last_error = NULL,
            updated_at = NOW()
        WHERE connection_id = %s
        """
        with get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(sql, (
                    access_token_encrypted, refresh_token_encrypted,
                    token_expires_at, scopes, account_email, provider_account_id,
                    connection_id,
                ))
                return cur.rowcount > 0

    def update_connection_status(self, connection_id, status, last_error=None):
        _ensure_schema()
        with get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "UPDATE sync_connections SET status = %s, last_error = %s, updated_at = NOW() "
                    "WHERE connection_id = %s",
                    (status, _sanitize_error(last_error), connection_id),
                )
                return cur.rowcount > 0

    def delete_connection(self, connection_id, owner_id=None):
        _ensure_schema()
        sql = "DELETE FROM sync_connections WHERE connection_id = %s"
        params = [connection_id]
        if owner_id is not None:
            sql += " AND owner_id = %s"
            params.append(owner_id)
        with get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(sql, tuple(params))
                return cur.rowcount > 0

    def save_oauth_state(self, state_hash, owner_id, provider, redirect_uri, expires_at):
        _ensure_schema()
        with get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO sync_oauth_states (
                        state_hash, owner_id, provider, redirect_uri, expires_at
                    ) VALUES (%s, %s, %s, %s, %s)
                    """,
                    (state_hash, owner_id, provider, redirect_uri, expires_at),
                )

    def consume_oauth_state(self, state_hash, now=None):
        _ensure_schema()
        now = _timestamp(now) if now is not None else utcnow()
        with get_connection() as conn:
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                cur.execute(
                    """
                    UPDATE sync_oauth_states SET used_at = %s
                    WHERE state_hash = %s AND used_at IS NULL AND expires_at > %s
                    RETURNING state_hash, owner_id, provider, redirect_uri, expires_at, used_at, created_at
                    """,
                    (now, state_hash, now),
                )
                return _normalize(cur.fetchone())

    def create_source(self, owner_id, connection_id, provider, external_id, name):
        _ensure_schema()
        sql = f"""
        INSERT INTO sync_sources (
            source_id, owner_id, connection_id, provider, external_id, name
        ) VALUES (%s, %s, %s, %s, %s, %s)
        ON CONFLICT (connection_id, external_id) DO UPDATE SET
            name = EXCLUDED.name,
            status = 'ready',
            last_error = NULL,
            updated_at = NOW()
        RETURNING source_id
        """
        with get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(sql, (str(uuid.uuid4()), owner_id, connection_id, provider, external_id, name))
                source_id = cur.fetchone()[0]
        return self.get_source(source_id, owner_id)

    def _source_query(self):
        return f"""
        SELECT {SOURCE_COLUMNS},
               c.account_email AS account_email,
               c.status AS connection_status,
               (SELECT COUNT(*) FROM sync_external_files f WHERE f.source_id = s.source_id) AS tracked_files,
               (SELECT COUNT(*) FROM sync_external_files f WHERE f.source_id = s.source_id AND f.status = 'synced') AS synced_files,
               (SELECT COUNT(*) FROM sync_external_files f WHERE f.source_id = s.source_id AND f.status = 'failed') AS failed_files
        FROM sync_sources s
        JOIN sync_connections c ON c.connection_id = s.connection_id
        """

    def list_sources(self, owner_id, connection_id=None):
        _ensure_schema()
        sql = self._source_query() + " WHERE s.owner_id = %s"
        params = [owner_id]
        if connection_id is not None:
            sql += " AND s.connection_id = %s"
            params.append(connection_id)
        sql += " ORDER BY s.created_at DESC"
        with get_connection() as conn:
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                cur.execute(sql, tuple(params))
                return [_normalize(row) for row in cur.fetchall()]

    def list_sources_for_worker(self, limit=1000):
        _ensure_schema()
        sql = self._source_query() + " ORDER BY s.last_synced_at NULLS FIRST LIMIT %s"
        with get_connection() as conn:
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                cur.execute(sql, (int(limit),))
                return [_normalize(row) for row in cur.fetchall()]

    def get_source(self, source_id, owner_id=None):
        _ensure_schema()
        sql = self._source_query() + " WHERE s.source_id = %s"
        params = [source_id]
        if owner_id is not None:
            sql += " AND s.owner_id = %s"
            params.append(owner_id)
        with get_connection() as conn:
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                cur.execute(sql, tuple(params))
                return _normalize(cur.fetchone())

    def update_source(self, source_id, **fields):
        allowed = {"status", "last_synced_at", "last_error", "name"}
        changes = {key: value for key, value in fields.items() if key in allowed}
        if not changes:
            return False
        if "last_error" in changes:
            changes["last_error"] = _sanitize_error(changes["last_error"])
        for key in list(changes):
            if key in TIMESTAMP_FIELDS and changes[key] is not None:
                changes[key] = _timestamp(changes[key])
        assignments = ", ".join(f"{key} = %s" for key in changes)
        params = list(changes.values()) + [source_id]
        _ensure_schema()
        with get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    f"UPDATE sync_sources SET {assignments}, updated_at = NOW() WHERE source_id = %s",
                    tuple(params),
                )
                return cur.rowcount > 0

    def delete_source(self, source_id, owner_id=None):
        _ensure_schema()
        sql = "DELETE FROM sync_sources WHERE source_id = %s"
        params = [source_id]
        if owner_id is not None:
            sql += " AND owner_id = %s"
            params.append(owner_id)
        with get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(sql, tuple(params))
                return cur.rowcount > 0

    def record_discovered_file(self, source_id, owner_id, provider_file_id, name, modified_time, remote_version):
        _ensure_schema()
        sql = f"""
        INSERT INTO sync_external_files (
            file_id, source_id, owner_id, provider_file_id, name, modified_time, remote_version
        ) VALUES (%s, %s, %s, %s, %s, %s, %s)
        ON CONFLICT (source_id, provider_file_id) DO UPDATE SET
            name = EXCLUDED.name,
            modified_time = EXCLUDED.modified_time,
            updated_at = NOW()
        RETURNING {FILE_COLUMNS}
        """
        with get_connection() as conn:
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                cur.execute(sql, (
                    str(uuid.uuid4()), source_id, owner_id, provider_file_id,
                    name, modified_time, remote_version,
                ))
                return _normalize(cur.fetchone())

    def get_external_file(self, source_id, provider_file_id):
        _ensure_schema()
        with get_connection() as conn:
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                cur.execute(
                    f"SELECT {FILE_COLUMNS} FROM sync_external_files "
                    "WHERE source_id = %s AND provider_file_id = %s",
                    (source_id, provider_file_id),
                )
                return _normalize(cur.fetchone())

    def get_external_file_by_id(self, file_id, owner_id=None):
        _ensure_schema()
        sql = f"SELECT {FILE_COLUMNS} FROM sync_external_files WHERE file_id = %s"
        params = [file_id]
        if owner_id is not None:
            sql += " AND owner_id = %s"
            params.append(owner_id)
        with get_connection() as conn:
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                cur.execute(sql, tuple(params))
                return _normalize(cur.fetchone())

    def list_external_files(self, source_id, owner_id=None):
        _ensure_schema()
        sql = f"SELECT {FILE_COLUMNS} FROM sync_external_files WHERE source_id = %s"
        params = [source_id]
        if owner_id is not None:
            sql += " AND owner_id = %s"
            params.append(owner_id)
        sql += " ORDER BY lower(name)"
        with get_connection() as conn:
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                cur.execute(sql, tuple(params))
                return [_normalize(row) for row in cur.fetchall()]

    def claim_file(self, file_id, claim_token, now, expires_at):
        _ensure_schema()
        now = _timestamp(now)
        expires_at = _timestamp(expires_at)
        with get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    UPDATE sync_external_files SET
                        status = 'syncing',
                        claim_token = %s,
                        claim_expires_at = %s,
                        last_error = NULL,
                        updated_at = NOW()
                    WHERE file_id = %s
                      AND (status != 'syncing' OR claim_expires_at IS NULL OR claim_expires_at < %s)
                    """,
                    (claim_token, expires_at, file_id, now),
                )
                return cur.rowcount > 0

    def mark_file_synced(self, file_id, claim_token, document_id, remote_version, modified_time, name, synced_at):
        _ensure_schema()
        synced_at = _timestamp(synced_at)
        with get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    UPDATE sync_external_files SET
                        document_id = %s,
                        remote_version = %s,
                        modified_time = %s,
                        name = %s,
                        status = 'synced',
                        last_error = NULL,
                        claim_token = NULL,
                        claim_expires_at = NULL,
                        last_synced_at = %s,
                        updated_at = NOW()
                    WHERE file_id = %s AND claim_token = %s
                    """,
                    (document_id, remote_version, modified_time, name, synced_at, file_id, claim_token),
                )
                return cur.rowcount > 0

    def mark_file_failed(self, file_id, claim_token, error):
        _ensure_schema()
        with get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    UPDATE sync_external_files SET
                        status = 'failed',
                        last_error = %s,
                        claim_token = NULL,
                        claim_expires_at = NULL,
                        updated_at = NOW()
                    WHERE file_id = %s AND claim_token = %s
                    """,
                    (_sanitize_error(error), file_id, claim_token),
                )
                return cur.rowcount > 0

    def clear_document_mapping(self, document_id):
        _ensure_schema()
        with get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    UPDATE sync_external_files SET
                        document_id = NULL,
                        status = 'discovered',
                        updated_at = NOW()
                    WHERE document_id = %s
                    """,
                    (document_id,),
                )
                return cur.rowcount

    def create_run(self, connection_id, source_id, owner_id):
        _ensure_schema()
        run_id = str(uuid.uuid4())
        with get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO sync_runs (run_id, connection_id, source_id, owner_id)
                    VALUES (%s, %s, %s, %s)
                    """,
                    (run_id, connection_id, source_id, owner_id),
                )
        return run_id

    def finish_run(self, run_id, status, discovered=0, imported=0, updated=0, skipped=0, failed=0, error=None):
        _ensure_schema()
        with get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    UPDATE sync_runs SET
                        status = %s, discovered = %s, imported = %s, updated = %s,
                        skipped = %s, failed = %s, error = %s, finished_at = NOW()
                    WHERE run_id = %s
                    """,
                    (status, discovered, imported, updated, skipped, failed, _sanitize_error(error), run_id),
                )
                return cur.rowcount > 0

    def list_runs(self, source_id, owner_id=None, limit=10):
        _ensure_schema()
        sql = f"SELECT {RUN_COLUMNS} FROM sync_runs WHERE source_id = %s"
        params = [source_id]
        if owner_id is not None:
            sql += " AND owner_id = %s"
            params.append(owner_id)
        sql += " ORDER BY started_at DESC LIMIT %s"
        params.append(int(limit))
        with get_connection() as conn:
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                cur.execute(sql, tuple(params))
                return [_normalize(row) for row in cur.fetchall()]


_memory_store = MemorySyncStore()
_singleton_lock = threading.Lock()


def get_sync_store():
    if is_db_configured():
        return PostgresSyncStore()
    with _singleton_lock:
        return _memory_store


def reset_sync_store_for_tests():
    with _singleton_lock:
        _memory_store.reset()
