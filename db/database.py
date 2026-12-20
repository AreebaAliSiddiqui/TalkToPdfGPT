from contextlib import contextmanager
import hashlib
import json
import logging
import os
import threading
import uuid

import psycopg2
from psycopg2.extras import RealDictCursor
from psycopg2.pool import ThreadedConnectionPool

logger = logging.getLogger(__name__)

_SCHEMA_INITIALIZED = False
_POOL: ThreadedConnectionPool | None = None
_POOL_URL: str = ""
_POOL_LOCK = threading.Lock()


def get_database_url() -> str:
    return os.getenv("DATABASE_URL", "").strip()


def is_db_configured() -> bool:
    return bool(get_database_url())


def _get_pool() -> ThreadedConnectionPool:
    global _POOL, _POOL_URL
    url = get_database_url()
    if not url:
        raise RuntimeError("DATABASE_URL is not configured.")
    with _POOL_LOCK:
        if _POOL is None or _POOL_URL != url:
            if _POOL is not None:
                _POOL.closeall()
            _POOL = ThreadedConnectionPool(minconn=1, maxconn=10, dsn=url)
            _POOL_URL = url
    return _POOL


@contextmanager
def get_connection():
    """Yield a pooled PostgreSQL connection with automatic commit/rollback."""
    pool = _get_pool()
    conn = pool.getconn()
    try:
        # Handle stale/closed pooled connections gracefully
        if conn.closed:
            pool.putconn(conn, close=True)
            conn = pool.getconn()
        yield conn
        conn.commit()
    except psycopg2.OperationalError:
        try:
            conn.rollback()
        except Exception:
            pass
        pool.putconn(conn, close=True)
        raise
    except Exception:
        conn.rollback()
        pool.putconn(conn)
        raise
    else:
        pool.putconn(conn)


def init_db() -> bool:
    """Create application tables in PostgreSQL if they do not exist."""
    global _SCHEMA_INITIALIZED
    if not is_db_configured():
        return False

    ddl = """
    CREATE TABLE IF NOT EXISTS documents (
        document_id TEXT PRIMARY KEY,
        filename TEXT NOT NULL,
        document_hash TEXT NOT NULL,
        owner_id TEXT,
        page_count INTEGER NOT NULL DEFAULT 0,
        chunk_count INTEGER NOT NULL DEFAULT 0,
        uploaded_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
    );

    ALTER TABLE documents ADD COLUMN IF NOT EXISTS owner_id TEXT;
    ALTER TABLE documents DROP CONSTRAINT IF EXISTS documents_document_hash_key;
    CREATE UNIQUE INDEX IF NOT EXISTS idx_documents_owner_hash
        ON documents (COALESCE(owner_id, ''), document_hash);
    CREATE INDEX IF NOT EXISTS idx_documents_owner ON documents(owner_id);

    CREATE TABLE IF NOT EXISTS sync_connections (
        connection_id TEXT PRIMARY KEY,
        owner_id TEXT NOT NULL,
        provider TEXT NOT NULL,
        account_email TEXT,
        provider_account_id TEXT,
        access_token_encrypted TEXT,
        refresh_token_encrypted TEXT,
        token_expires_at TIMESTAMPTZ,
        scopes TEXT,
        status TEXT NOT NULL DEFAULT 'connected',
        last_error TEXT,
        created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
        updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
        UNIQUE (owner_id, provider)
    );
    ALTER TABLE sync_connections ADD COLUMN IF NOT EXISTS provider_account_id TEXT;

    CREATE TABLE IF NOT EXISTS sync_sources (
        source_id TEXT PRIMARY KEY,
        connection_id TEXT NOT NULL REFERENCES sync_connections(connection_id) ON DELETE CASCADE,
        owner_id TEXT NOT NULL,
        provider TEXT NOT NULL,
        external_id TEXT NOT NULL,
        name TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'ready',
        last_synced_at TIMESTAMPTZ,
        last_error TEXT,
        created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
        updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
        UNIQUE (connection_id, external_id)
    );
    CREATE INDEX IF NOT EXISTS idx_sync_sources_owner ON sync_sources(owner_id);

    CREATE TABLE IF NOT EXISTS sync_external_files (
        file_id TEXT PRIMARY KEY,
        source_id TEXT NOT NULL REFERENCES sync_sources(source_id) ON DELETE CASCADE,
        owner_id TEXT NOT NULL,
        provider_file_id TEXT NOT NULL,
        name TEXT NOT NULL,
        modified_time TEXT,
        remote_version TEXT,
        document_id TEXT,
        status TEXT NOT NULL DEFAULT 'discovered',
        last_error TEXT,
        claim_token TEXT,
        claim_expires_at TIMESTAMPTZ,
        last_synced_at TIMESTAMPTZ,
        created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
        updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
        UNIQUE (source_id, provider_file_id)
    );
    CREATE INDEX IF NOT EXISTS idx_sync_files_owner ON sync_external_files(owner_id);
    CREATE INDEX IF NOT EXISTS idx_sync_files_document ON sync_external_files(document_id);

    CREATE TABLE IF NOT EXISTS sync_runs (
        run_id TEXT PRIMARY KEY,
        connection_id TEXT NOT NULL REFERENCES sync_connections(connection_id) ON DELETE CASCADE,
        source_id TEXT NOT NULL REFERENCES sync_sources(source_id) ON DELETE CASCADE,
        owner_id TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'running',
        discovered INTEGER NOT NULL DEFAULT 0,
        imported INTEGER NOT NULL DEFAULT 0,
        updated INTEGER NOT NULL DEFAULT 0,
        skipped INTEGER NOT NULL DEFAULT 0,
        failed INTEGER NOT NULL DEFAULT 0,
        error TEXT,
        started_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
        finished_at TIMESTAMPTZ
    );
    CREATE INDEX IF NOT EXISTS idx_sync_runs_source ON sync_runs(source_id, started_at DESC);

    CREATE TABLE IF NOT EXISTS sync_oauth_states (
        state_hash TEXT PRIMARY KEY,
        owner_id TEXT NOT NULL,
        provider TEXT NOT NULL,
        redirect_uri TEXT NOT NULL,
        expires_at TIMESTAMPTZ NOT NULL,
        used_at TIMESTAMPTZ,
        created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
    );

    CREATE TABLE IF NOT EXISTS conversations (
        id TEXT PRIMARY KEY,
        title TEXT,
        owner_id TEXT,
        created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
        updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
    );

    CREATE TABLE IF NOT EXISTS messages (
        id BIGSERIAL PRIMARY KEY,
        conversation_id TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
        role TEXT NOT NULL,
        content TEXT NOT NULL,
        sources_json JSONB,
        groundedness_json JSONB,
        created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
    );

    CREATE TABLE IF NOT EXISTS document_insights (
        document_id TEXT PRIMARY KEY REFERENCES documents(document_id) ON DELETE CASCADE,
        insights_json JSONB NOT NULL,
        created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
    );

    CREATE TABLE IF NOT EXISTS usage_events (
        id BIGSERIAL PRIMARY KEY,
        owner_id TEXT,
        question TEXT NOT NULL,
        normalized_question TEXT NOT NULL,
        answered BOOLEAN NOT NULL DEFAULT TRUE,
        groundedness_level TEXT,
        groundedness_score INTEGER,
        tokens_used INTEGER NOT NULL DEFAULT 0,
        cached BOOLEAN NOT NULL DEFAULT FALSE,
        created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
    );
    CREATE INDEX IF NOT EXISTS idx_usage_events_owner_created ON usage_events(owner_id, created_at DESC);
    CREATE INDEX IF NOT EXISTS idx_usage_events_owner_answered ON usage_events(owner_id, answered);

    CREATE TABLE IF NOT EXISTS api_keys (
        id TEXT PRIMARY KEY,
        key_hash TEXT UNIQUE NOT NULL,
        key_prefix TEXT NOT NULL,
        name TEXT NOT NULL,
        owner_id TEXT,
        document_ids JSONB NOT NULL DEFAULT '[]'::jsonb,
        requests_count BIGINT NOT NULL DEFAULT 0,
        last_used_at TIMESTAMPTZ,
        revoked_at TIMESTAMPTZ,
        created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
    );
    CREATE INDEX IF NOT EXISTS idx_api_keys_owner ON api_keys(owner_id);

    CREATE TABLE IF NOT EXISTS workspaces (
        id TEXT PRIMARY KEY,
        name TEXT NOT NULL,
        created_by TEXT NOT NULL,
        created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
    );

    CREATE TABLE IF NOT EXISTS workspace_members (
        workspace_id TEXT NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
        user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        role TEXT NOT NULL CHECK (role IN ('owner', 'editor', 'viewer')),
        added_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
        PRIMARY KEY (workspace_id, user_id)
    );
    CREATE INDEX IF NOT EXISTS idx_workspace_members_user ON workspace_members(user_id);

    CREATE TABLE IF NOT EXISTS workspace_documents (
        workspace_id TEXT NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
        document_id TEXT NOT NULL REFERENCES documents(document_id) ON DELETE CASCADE,
        added_by TEXT NOT NULL,
        added_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
        PRIMARY KEY (workspace_id, document_id)
    );
    CREATE INDEX IF NOT EXISTS idx_workspace_documents_doc ON workspace_documents(document_id);

    CREATE TABLE IF NOT EXISTS workspace_conversations (
        workspace_id TEXT NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
        conversation_id TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
        added_by TEXT NOT NULL,
        added_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
        PRIMARY KEY (workspace_id, conversation_id)
    );
    CREATE INDEX IF NOT EXISTS idx_workspace_conversations_conv ON workspace_conversations(conversation_id);

    CREATE TABLE IF NOT EXISTS share_links (
        token_hash TEXT PRIMARY KEY,
        conversation_id TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
        created_by TEXT,
        expires_at TIMESTAMPTZ,
        revoked_at TIMESTAMPTZ,
        created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
    );
    CREATE INDEX IF NOT EXISTS idx_share_links_conv ON share_links(conversation_id);

    CREATE TABLE IF NOT EXISTS qa_cache (
        cache_key TEXT PRIMARY KEY,
        document_ids JSONB NOT NULL,
        question TEXT NOT NULL,
        persona TEXT NOT NULL DEFAULT 'general',
        answer TEXT NOT NULL,
        sources_json JSONB NOT NULL DEFAULT '[]'::jsonb,
        groundedness_json JSONB,
        hit_count INTEGER NOT NULL DEFAULT 0,
        created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
        last_hit_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
    );

    CREATE INDEX IF NOT EXISTS idx_qa_cache_doc_ids
        ON qa_cache USING GIN (document_ids);

    CREATE TABLE IF NOT EXISTS users (
        id TEXT PRIMARY KEY,
        username TEXT UNIQUE NOT NULL,
        password_hash TEXT NOT NULL,
        email TEXT,
        email_verified BOOLEAN NOT NULL DEFAULT FALSE,
        token_version INTEGER NOT NULL DEFAULT 1,
        created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
    );

    -- Email verification & token-revocation migrations for existing users tables.
    ALTER TABLE users ADD COLUMN IF NOT EXISTS email TEXT;
    ALTER TABLE users ADD COLUMN IF NOT EXISTS email_verified BOOLEAN NOT NULL DEFAULT FALSE;
    ALTER TABLE users ADD COLUMN IF NOT EXISTS token_version INTEGER NOT NULL DEFAULT 1;

    -- Sign-ups waiting for their emailed code. No user row exists until the code is
    -- confirmed, so an unverified sign-up never reserves a username or email.
    CREATE TABLE IF NOT EXISTS pending_signups (
        email TEXT PRIMARY KEY,
        username TEXT NOT NULL,
        password_hash TEXT NOT NULL,
        code_hash TEXT NOT NULL,
        signup_token TEXT,
        expires_at TIMESTAMPTZ NOT NULL,
        sent_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
        attempts INTEGER NOT NULL DEFAULT 0,
        created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
    );
    ALTER TABLE pending_signups ADD COLUMN IF NOT EXISTS signup_token TEXT;
    CREATE UNIQUE INDEX IF NOT EXISTS idx_users_email_lower
        ON users (LOWER(email)) WHERE email IS NOT NULL;

    -- Per-user ownership migration for databases created before owner_id existed.
    ALTER TABLE documents ADD COLUMN IF NOT EXISTS owner_id TEXT;
    ALTER TABLE conversations ADD COLUMN IF NOT EXISTS owner_id TEXT;
    ALTER TABLE documents DROP CONSTRAINT IF EXISTS documents_document_hash_key;
    CREATE UNIQUE INDEX IF NOT EXISTS idx_documents_owner_hash
        ON documents (COALESCE(owner_id, ''), document_hash);
    CREATE INDEX IF NOT EXISTS idx_documents_owner ON documents (owner_id);
    CREATE INDEX IF NOT EXISTS idx_conversations_owner ON conversations (owner_id);
    """

    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(ddl)

    _SCHEMA_INITIALIZED = True
    return True


def _ensure_schema():
    if is_db_configured() and not _SCHEMA_INITIALIZED:
        init_db()


def check_db_health() -> bool:
    if not is_db_configured():
        return False
    _ensure_schema()
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT 1")
            return cur.fetchone()[0] == 1


def upsert_document(
    document_id: str,
    filename: str,
    document_hash: str,
    page_count: int,
    chunk_count: int,
    owner_id: str | None = None,
) -> None:
    if not is_db_configured():
        return
    _ensure_schema()
    sql = """
    INSERT INTO documents (document_id, filename, document_hash, page_count, chunk_count, owner_id)
    VALUES (%s, %s, %s, %s, %s, %s)
    ON CONFLICT (document_id) DO UPDATE SET
        filename = EXCLUDED.filename,
        page_count = EXCLUDED.page_count,
        chunk_count = EXCLUDED.chunk_count;
    """
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(sql, (document_id, filename, document_hash, page_count, chunk_count, owner_id))


def _owner_clause(owner_id: str | None, column: str = "owner_id") -> tuple[str, tuple]:
    """Return an SQL AND-clause scoping rows to owner_id (empty when unscoped)."""
    if owner_id is None:
        return "", ()
    return f" AND {column} = %s", (owner_id,)
def db_list_documents(owner_id: str | None = None) -> list[dict]:
    if not is_db_configured():
        return []
    _ensure_schema()
    owner_sql, owner_params = _owner_clause(owner_id)
    sql = f"""
    SELECT document_id, filename, page_count, chunk_count,
           to_char(uploaded_at AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS"Z"') AS uploaded_at
    FROM documents
    WHERE TRUE{owner_sql}
    ORDER BY uploaded_at DESC;
    """
    with get_connection() as conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(sql, owner_params)
            return [dict(row) for row in cur.fetchall()]


def db_delete_document(document_id: str, owner_id: str | None = None) -> bool:
    if not is_db_configured():
        return False
    _ensure_schema()
    owner_sql, owner_params = _owner_clause(owner_id)
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                f"DELETE FROM documents WHERE document_id = %s{owner_sql}",
                (document_id, *owner_params),
            )
            deleted = cur.rowcount > 0
            if deleted or owner_id is None:
                cur.execute(
                    "DELETE FROM qa_cache WHERE document_ids @> %s::jsonb",
                    (json.dumps([document_id]),),
                )
            return deleted


def db_document_exists(document_id: str) -> bool:
    if not is_db_configured():
        return False
    _ensure_schema()
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT 1 FROM documents WHERE document_id = %s", (document_id,))
            return cur.fetchone() is not None


def db_rename_document(document_id: str, new_filename: str, owner_id: str | None = None) -> bool:
    if not is_db_configured():
        return False
    _ensure_schema()
    owner_sql, owner_params = _owner_clause(owner_id)
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                f"UPDATE documents SET filename = %s WHERE document_id = %s{owner_sql}",
                (new_filename, document_id, *owner_params),
            )
            return cur.rowcount > 0


def ensure_conversation(
    conversation_id: str | None = None,
    title: str | None = None,
    owner_id: str | None = None,
) -> str:
    """Create or touch a conversation and return its id.

    When owner_id is given, a conversation id that belongs to another user is
    never reused: a fresh conversation is created for the caller instead.
    """
    conv_id = conversation_id or str(uuid.uuid4())
    if not is_db_configured():
        return conv_id
    _ensure_schema()
    if owner_id is None:
        sql = """
        INSERT INTO conversations (id, title)
        VALUES (%s, %s)
        ON CONFLICT (id) DO UPDATE SET updated_at = NOW();
        """
        with get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(sql, (conv_id, title))
        return conv_id

    sql = """
    INSERT INTO conversations (id, title, owner_id)
    VALUES (%s, %s, %s)
    ON CONFLICT (id) DO UPDATE SET updated_at = NOW()
    WHERE conversations.owner_id = EXCLUDED.owner_id
    RETURNING id;
    """
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(sql, (conv_id, title, owner_id))
            if cur.fetchone() is None:
                conv_id = str(uuid.uuid4())
                cur.execute(
                    "INSERT INTO conversations (id, title, owner_id) VALUES (%s, %s, %s)",
                    (conv_id, title, owner_id),
                )
    return conv_id


def conversation_belongs_to(conversation_id: str, owner_id: str | None) -> bool:
    """Return True if the conversation exists and is owned by owner_id (any owner when None)."""
    if not is_db_configured():
        return False
    _ensure_schema()
    owner_sql, owner_params = _owner_clause(owner_id)
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                f"SELECT 1 FROM conversations WHERE id = %s{owner_sql}",
                (conversation_id, *owner_params),
            )
            return cur.fetchone() is not None


def save_message(
    conversation_id: str,
    role: str,
    content: str,
    sources: list | None = None,
    groundedness: dict | None = None,
) -> None:
    if not is_db_configured():
        return
    _ensure_schema()
    sql = """
    INSERT INTO messages (conversation_id, role, content, sources_json, groundedness_json)
    VALUES (%s, %s, %s, %s::jsonb, %s::jsonb);
    """
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                sql,
                (
                    conversation_id,
                    role,
                    content,
                    json.dumps(sources) if sources is not None else None,
                    json.dumps(groundedness) if groundedness is not None else None,
                ),
            )


def list_conversations(limit: int = 20, owner_id: str | None = None) -> list[dict]:
    if not is_db_configured():
        return []
    _ensure_schema()
    owner_sql, owner_params = _owner_clause(owner_id)
    sql = f"""
    SELECT id, title,
           to_char(updated_at AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS"Z"') AS updated_at
    FROM conversations
    WHERE TRUE{owner_sql}
    ORDER BY updated_at DESC
    LIMIT %s;
    """
    with get_connection() as conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(sql, (*owner_params, limit))
            return [dict(row) for row in cur.fetchall()]


def get_conversation_messages(conversation_id: str) -> list[dict]:
    if not is_db_configured():
        return []
    _ensure_schema()
    sql = """
    SELECT role, content, sources_json AS sources, groundedness_json AS groundedness,
           to_char(created_at AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS"Z"') AS created_at
    FROM messages
    WHERE conversation_id = %s
    ORDER BY id ASC;
    """
    with get_connection() as conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(sql, (conversation_id,))
            return [dict(row) for row in cur.fetchall()]


def db_delete_conversation(conversation_id: str, owner_id: str | None = None) -> bool:
    if not is_db_configured():
        return False
    _ensure_schema()
    owner_sql, owner_params = _owner_clause(owner_id)
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                f"DELETE FROM conversations WHERE id = %s{owner_sql}",
                (conversation_id, *owner_params),
            )
            return cur.rowcount > 0


def db_rename_conversation(conversation_id: str, new_title: str, owner_id: str | None = None) -> bool:
    if not is_db_configured():
        return False
    _ensure_schema()
    owner_sql, owner_params = _owner_clause(owner_id)
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                f"UPDATE conversations SET title = %s, updated_at = NOW() WHERE id = %s{owner_sql}",
                (new_title, conversation_id, *owner_params),
            )
            return cur.rowcount > 0


def get_cached_insights(document_id: str) -> dict | None:
    if not is_db_configured():
        return None
    _ensure_schema()
    with get_connection() as conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(
                "SELECT insights_json FROM document_insights WHERE document_id = %s",
                (document_id,),
            )
            row = cur.fetchone()
            return row["insights_json"] if row else None


def save_cached_insights(document_id: str, insights: dict) -> None:
    if not is_db_configured():
        return
    _ensure_schema()
    sql = """
    INSERT INTO document_insights (document_id, insights_json)
    VALUES (%s, %s::jsonb)
    ON CONFLICT (document_id) DO UPDATE SET insights_json = EXCLUDED.insights_json;
    """
    try:
        with get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(sql, (document_id, json.dumps(insights)))
    except Exception:
        logger.warning("Skipping insights cache for %s (document not in DB)", document_id, exc_info=True)


def build_qa_cache_key(
    document_ids,
    question: str,
    persona: str = "general",
    compare_mode: bool = False,
    json_schema: str | None = None,
) -> str:
    """Build a deterministic SHA-256 key for standalone Q&A cache lookups."""
    if isinstance(document_ids, str):
        normalized_docs = [document_ids] if document_ids else []
    else:
        normalized_docs = sorted({str(d) for d in (document_ids or []) if d})

    normalized_question = " ".join((question or "").strip().lower().split())
    if isinstance(json_schema, str):
        normalized_schema = json_schema.strip() or None
    elif json_schema is not None:
        normalized_schema = json.dumps(json_schema, sort_keys=True, separators=(",", ":"))
    else:
        normalized_schema = None

    payload = {
        "document_ids": normalized_docs,
        "question": normalized_question,
        "persona": (persona or "general").strip().lower(),
        "compare_mode": bool(compare_mode),
        "json_schema": normalized_schema,
    }
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def get_cached_qa(cache_key: str) -> dict | None:
    if not is_db_configured() or not cache_key:
        return None
    _ensure_schema()
    sql = """
    UPDATE qa_cache
    SET hit_count = hit_count + 1,
        last_hit_at = NOW()
    WHERE cache_key = %s
    RETURNING answer, sources_json, groundedness_json;
    """
    with get_connection() as conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(sql, (cache_key,))
            row = cur.fetchone()
            if not row:
                return None
            return {
                "answer": row["answer"],
                "sources": row["sources_json"] or [],
                "groundedness": row["groundedness_json"],
            }


def save_cached_qa(
    cache_key: str,
    document_ids,
    question: str,
    persona: str,
    answer: str,
    sources: list | None = None,
    groundedness: dict | None = None,
) -> None:
    if not is_db_configured() or not cache_key or not answer:
        return
    _ensure_schema()
    if isinstance(document_ids, str):
        normalized_docs = [document_ids] if document_ids else []
    else:
        normalized_docs = sorted({str(d) for d in (document_ids or []) if d})

    sql = """
    INSERT INTO qa_cache (
        cache_key, document_ids, question, persona, answer, sources_json, groundedness_json
    )
    VALUES (%s, %s::jsonb, %s, %s, %s, %s::jsonb, %s::jsonb)
    ON CONFLICT (cache_key) DO UPDATE SET
        answer = EXCLUDED.answer,
        sources_json = EXCLUDED.sources_json,
        groundedness_json = EXCLUDED.groundedness_json,
        last_hit_at = NOW();
    """
    try:
        with get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    sql,
                    (
                        cache_key,
                        json.dumps(normalized_docs),
                        question,
                        (persona or "general").strip().lower(),
                        answer,
                        json.dumps(sources or []),
                        json.dumps(groundedness) if groundedness is not None else None,
                    ),
                )
    except Exception:
        logger.warning("Skipping Q&A cache write for key %s", cache_key, exc_info=True)


def create_user(
    username: str,
    password_hash: str,
    email: str | None = None,
    email_verified: bool = False,
) -> dict | None:
    """Insert a new user. Returns {'id', 'username', 'email'} or None if the username/email is taken."""
    if not is_db_configured():
        raise RuntimeError("DATABASE_URL is required for user accounts.")
    _ensure_schema()
    user_id = str(uuid.uuid4())
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO users (id, username, password_hash, email, email_verified)
                VALUES (%s, %s, %s, %s, %s)
                ON CONFLICT DO NOTHING
                RETURNING id;
                """,
                (user_id, username, password_hash, email, bool(email_verified)),
            )
            if cur.fetchone() is None:
                return None
    return {"id": user_id, "username": username, "email": email, "token_version": 1}


_USER_COLUMNS = "id, username, password_hash, email, email_verified, COALESCE(token_version, 1) AS token_version"


def get_user_by_username(username: str) -> dict | None:
    if not is_db_configured():
        return None
    _ensure_schema()
    with get_connection() as conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(f"SELECT {_USER_COLUMNS} FROM users WHERE username = %s", (username,))
            row = cur.fetchone()
            return dict(row) if row else None


def get_user_by_email(email: str) -> dict | None:
    if not is_db_configured() or not email:
        return None
    _ensure_schema()
    with get_connection() as conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(f"SELECT {_USER_COLUMNS} FROM users WHERE LOWER(email) = LOWER(%s)", (email,))
            row = cur.fetchone()
            return dict(row) if row else None


def save_pending_signup(
    email: str,
    username: str,
    password_hash: str,
    code_hash: str,
    ttl_seconds: int,
    signup_token: str | None = None,
) -> None:
    """Create or replace the pending sign-up for email with a fresh code (attempts reset)."""
    if not is_db_configured():
        return
    _ensure_schema()
    with get_connection() as conn:
        with conn.cursor() as cur:
            # Opportunistic cleanup of sign-ups abandoned more than a day ago.
            cur.execute("DELETE FROM pending_signups WHERE expires_at < NOW() - INTERVAL '1 day'")
            cur.execute(
                """
                INSERT INTO pending_signups (email, username, password_hash, code_hash, signup_token, expires_at, sent_at, attempts)
                VALUES (%s, %s, %s, %s, %s, NOW() + make_interval(secs => %s), NOW(), 0)
                ON CONFLICT (email) DO UPDATE SET
                    username = EXCLUDED.username,
                    password_hash = EXCLUDED.password_hash,
                    code_hash = EXCLUDED.code_hash,
                    signup_token = EXCLUDED.signup_token,
                    expires_at = EXCLUDED.expires_at,
                    sent_at = NOW(),
                    attempts = 0
                """,
                (email, username, password_hash, code_hash, signup_token, int(ttl_seconds)),
            )


def update_pending_signup_details(email: str, username: str, password_hash: str) -> None:
    """Update the details of a pending sign-up without issuing a new code."""
    if not is_db_configured():
        return
    _ensure_schema()
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "UPDATE pending_signups SET username = %s, password_hash = %s WHERE email = %s",
                (username, password_hash, email),
            )


def refresh_pending_code(email: str, code_hash: str, ttl_seconds: int) -> bool:
    """Replace the code of an existing pending sign-up. Returns False if none exists."""
    if not is_db_configured():
        return False
    _ensure_schema()
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE pending_signups
                SET code_hash = %s,
                    expires_at = NOW() + make_interval(secs => %s),
                    sent_at = NOW(),
                    attempts = 0
                WHERE email = %s
                """,
                (code_hash, int(ttl_seconds), email),
            )
            return cur.rowcount > 0


def get_pending_signup(email: str) -> dict | None:
    if not is_db_configured() or not email:
        return None
    _ensure_schema()
    with get_connection() as conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(
                "SELECT email, username, signup_token, sent_at, expires_at <= NOW() AS expired FROM pending_signups WHERE email = %s",
                (email,),
            )
            row = cur.fetchone()
            return dict(row) if row else None


def consume_pending_attempt(email: str) -> dict | None:
    """Atomically count one code attempt and return the pending sign-up state.

    Counting before comparing means concurrent guesses can never exceed the limit.
    """
    if not is_db_configured():
        return None
    _ensure_schema()
    with get_connection() as conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(
                """
                UPDATE pending_signups
                SET attempts = attempts + 1
                WHERE email = %s
                RETURNING email, username, password_hash, code_hash,
                          expires_at <= NOW() AS expired, attempts
                """,
                (email,),
            )
            row = cur.fetchone()
            return dict(row) if row else None


def delete_pending_signup(email: str) -> None:
    if not is_db_configured():
        return
    _ensure_schema()
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("DELETE FROM pending_signups WHERE email = %s", (email,))


def get_user_by_id(user_id: str) -> dict | None:
    if not is_db_configured():
        return None
    _ensure_schema()
    with get_connection() as conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(
                "SELECT id, username, COALESCE(token_version, 1) AS token_version FROM users WHERE id = %s",
                (user_id,),
            )
            row = cur.fetchone()
            return dict(row) if row else None


def bump_user_token_version(user_id: str) -> None:
    """Increment token_version to immediately revoke all outstanding bearer tokens for user_id."""
    if not is_db_configured() or not user_id:
        return
    _ensure_schema()
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "UPDATE users SET token_version = COALESCE(token_version, 1) + 1 WHERE id = %s",
                (user_id,),
            )


# ------------------------------------------------------------------
# Team workspaces, shared collections & shareable citation links
# ------------------------------------------------------------------

def hash_share_token(token: str) -> str:
    return hashlib.sha256((token or "").encode("utf-8")).hexdigest()


def create_workspace(name: str, owner_user_id: str) -> dict:
    if not is_db_configured():
        raise RuntimeError("Database is not configured.")
    _ensure_schema()
    ws_id = str(uuid.uuid4())
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO workspaces (id, name, created_by) VALUES (%s, %s, %s)",
                (ws_id, name, owner_user_id),
            )
            cur.execute(
                "INSERT INTO workspace_members (workspace_id, user_id, role) VALUES (%s, %s, 'owner')",
                (ws_id, owner_user_id),
            )
    return {"id": ws_id, "name": name, "created_by": owner_user_id, "role": "owner"}


def list_workspaces_for_user(user_id: str) -> list[dict]:
    if not is_db_configured() or not user_id:
        return []
    _ensure_schema()
    with get_connection() as conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(
                """
                SELECT w.id, w.name, w.created_by, w.created_at, wm.role
                FROM workspaces w
                JOIN workspace_members wm ON wm.workspace_id = w.id
                WHERE wm.user_id = %s
                ORDER BY w.created_at DESC
                """,
                (user_id,),
            )
            return [dict(row) for row in cur.fetchall()]


def get_workspace(workspace_id: str) -> dict | None:
    if not is_db_configured() or not workspace_id:
        return None
    _ensure_schema()
    with get_connection() as conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute("SELECT id, name, created_by, created_at FROM workspaces WHERE id = %s", (workspace_id,))
            row = cur.fetchone()
            return dict(row) if row else None


def delete_workspace(workspace_id: str) -> bool:
    if not is_db_configured() or not workspace_id:
        return False
    _ensure_schema()
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("DELETE FROM workspaces WHERE id = %s", (workspace_id,))
            return cur.rowcount > 0


def get_workspace_member_role(workspace_id: str, user_id: str) -> str | None:
    if not is_db_configured() or not workspace_id or not user_id:
        return None
    _ensure_schema()
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT role FROM workspace_members WHERE workspace_id = %s AND user_id = %s",
                (workspace_id, user_id),
            )
            row = cur.fetchone()
            return row[0] if row else None


def list_workspace_members(workspace_id: str) -> list[dict]:
    if not is_db_configured() or not workspace_id:
        return []
    _ensure_schema()
    with get_connection() as conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(
                """
                SELECT u.id AS user_id, u.username, u.email, wm.role, wm.added_at
                FROM workspace_members wm
                JOIN users u ON u.id = wm.user_id
                WHERE wm.workspace_id = %s
                ORDER BY wm.added_at ASC
                """,
                (workspace_id,),
            )
            return [dict(row) for row in cur.fetchall()]


def upsert_workspace_member(workspace_id: str, user_id: str, role: str) -> dict:
    if not is_db_configured():
        raise RuntimeError("Database is not configured.")
    _ensure_schema()
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO workspace_members (workspace_id, user_id, role)
                VALUES (%s, %s, %s)
                ON CONFLICT (workspace_id, user_id) DO UPDATE SET role = EXCLUDED.role
                """,
                (workspace_id, user_id, role),
            )
    return {"workspace_id": workspace_id, "user_id": user_id, "role": role}


def count_workspace_owners(workspace_id: str) -> int:
    if not is_db_configured() or not workspace_id:
        return 0
    _ensure_schema()
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT COUNT(*) FROM workspace_members WHERE workspace_id = %s AND role = 'owner'",
                (workspace_id,),
            )
            row = cur.fetchone()
            return int(row[0]) if row else 0


def remove_workspace_member(workspace_id: str, user_id: str) -> bool:
    if not is_db_configured() or not workspace_id or not user_id:
        return False
    _ensure_schema()
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "DELETE FROM workspace_members WHERE workspace_id = %s AND user_id = %s",
                (workspace_id, user_id),
            )
            return cur.rowcount > 0


def add_workspace_document(workspace_id: str, document_id: str, added_by: str) -> None:
    if not is_db_configured():
        raise RuntimeError("Database is not configured.")
    _ensure_schema()
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO workspace_documents (workspace_id, document_id, added_by)
                VALUES (%s, %s, %s)
                ON CONFLICT (workspace_id, document_id) DO NOTHING
                """,
                (workspace_id, document_id, added_by),
            )


def remove_workspace_document(workspace_id: str, document_id: str) -> bool:
    if not is_db_configured():
        return False
    _ensure_schema()
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "DELETE FROM workspace_documents WHERE workspace_id = %s AND document_id = %s",
                (workspace_id, document_id),
            )
            return cur.rowcount > 0


def list_workspace_documents(workspace_id: str) -> list[dict]:
    if not is_db_configured() or not workspace_id:
        return []
    _ensure_schema()
    with get_connection() as conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(
                """
                SELECT d.document_id, d.filename, d.page_count, d.chunk_count, d.uploaded_at, wd.added_by, wd.added_at
                FROM workspace_documents wd
                JOIN documents d ON d.document_id = wd.document_id
                WHERE wd.workspace_id = %s
                ORDER BY wd.added_at DESC
                """,
                (workspace_id,),
            )
            return [dict(row) for row in cur.fetchall()]


def workspace_has_document(workspace_id: str, document_id: str) -> bool:
    if not is_db_configured() or not workspace_id or not document_id:
        return False
    _ensure_schema()
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT 1 FROM workspace_documents WHERE workspace_id = %s AND document_id = %s",
                (workspace_id, document_id),
            )
            return cur.fetchone() is not None


def add_workspace_conversation(workspace_id: str, conversation_id: str, added_by: str) -> None:
    if not is_db_configured():
        raise RuntimeError("Database is not configured.")
    _ensure_schema()
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO workspace_conversations (workspace_id, conversation_id, added_by)
                VALUES (%s, %s, %s)
                ON CONFLICT (workspace_id, conversation_id) DO NOTHING
                """,
                (workspace_id, conversation_id, added_by),
            )


def remove_workspace_conversation(workspace_id: str, conversation_id: str) -> bool:
    if not is_db_configured():
        return False
    _ensure_schema()
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "DELETE FROM workspace_conversations WHERE workspace_id = %s AND conversation_id = %s",
                (workspace_id, conversation_id),
            )
            return cur.rowcount > 0


def list_workspace_conversations(workspace_id: str) -> list[dict]:
    if not is_db_configured() or not workspace_id:
        return []
    _ensure_schema()
    with get_connection() as conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(
                """
                SELECT c.id, c.title, c.created_at, c.updated_at, wc.added_by, wc.added_at
                FROM workspace_conversations wc
                JOIN conversations c ON c.id = wc.conversation_id
                WHERE wc.workspace_id = %s
                ORDER BY wc.added_at DESC
                """,
                (workspace_id,),
            )
            return [dict(row) for row in cur.fetchall()]


def workspace_has_conversation(workspace_id: str, conversation_id: str) -> bool:
    if not is_db_configured() or not workspace_id or not conversation_id:
        return False
    _ensure_schema()
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT 1 FROM workspace_conversations WHERE workspace_id = %s AND conversation_id = %s",
                (workspace_id, conversation_id),
            )
            return cur.fetchone() is not None


def create_share_link(conversation_id: str, created_by: str | None = None, ttl_seconds: int | None = None) -> dict:
    """Create a read-only share link for a conversation, storing only the SHA-256 token hash."""
    import secrets

    if not is_db_configured():
        raise RuntimeError("Database is not configured.")
    _ensure_schema()
    token = secrets.token_urlsafe(32)
    token_hash = hash_share_token(token)
    with get_connection() as conn:
        with conn.cursor() as cur:
            if ttl_seconds and int(ttl_seconds) > 0:
                cur.execute(
                    """
                    INSERT INTO share_links (token_hash, conversation_id, created_by, expires_at)
                    VALUES (%s, %s, %s, NOW() + make_interval(secs => %s))
                    RETURNING expires_at
                    """,
                    (token_hash, conversation_id, created_by, int(ttl_seconds)),
                )
            else:
                cur.execute(
                    """
                    INSERT INTO share_links (token_hash, conversation_id, created_by, expires_at)
                    VALUES (%s, %s, %s, NULL)
                    RETURNING expires_at
                    """,
                    (token_hash, conversation_id, created_by),
                )
            row = cur.fetchone()
            expires_at = row[0].isoformat() if row and row[0] else None
    return {"token": token, "conversation_id": conversation_id, "expires_at": expires_at}


def resolve_share_link(token: str) -> dict | None:
    """Return active (non-revoked, non-expired) share link metadata + conversation title."""
    if not is_db_configured() or not token:
        return None
    _ensure_schema()
    token_hash = hash_share_token(token)
    with get_connection() as conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(
                """
                SELECT s.conversation_id, s.created_by, s.expires_at, s.created_at, c.title
                FROM share_links s
                JOIN conversations c ON c.id = s.conversation_id
                WHERE s.token_hash = %s
                  AND s.revoked_at IS NULL
                  AND (s.expires_at IS NULL OR s.expires_at > NOW())
                """,
                (token_hash,),
            )
            row = cur.fetchone()
            return dict(row) if row else None


def revoke_share_links(conversation_id: str) -> int:
    if not is_db_configured() or not conversation_id:
        return 0
    _ensure_schema()
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "UPDATE share_links SET revoked_at = NOW() WHERE conversation_id = %s AND revoked_at IS NULL",
                (conversation_id,),
            )
            return cur.rowcount


def document_belongs_to_owner(document_id: str, owner_id: str | None) -> bool:
    if not is_db_configured() or not document_id:
        return False
    _ensure_schema()
    with get_connection() as conn:
        with conn.cursor() as cur:
            if owner_id is None:
                cur.execute("SELECT 1 FROM documents WHERE document_id = %s", (document_id,))
            else:
                cur.execute(
                    "SELECT 1 FROM documents WHERE document_id = %s AND owner_id = %s",
                    (document_id, owner_id),
                )
            return cur.fetchone() is not None


# ------------------------------------------------------------------
# Scoped API keys & metering (#35)
# ------------------------------------------------------------------

def hash_api_key(raw_key: str) -> str:
    return hashlib.sha256((raw_key or "").encode("utf-8")).hexdigest()


def create_scoped_api_key(name: str, document_ids: list[str], owner_id: str | None = None) -> dict:
    import secrets

    if not is_db_configured():
        raise RuntimeError("Database is not configured.")
    _ensure_schema()
    key_id = str(uuid.uuid4())
    raw_key = f"sk-{secrets.token_urlsafe(32)}"
    key_hash = hash_api_key(raw_key)
    key_prefix = raw_key[:10]
    clean_docs = sorted({str(d).strip() for d in (document_ids or []) if isinstance(d, str) and d.strip()})
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO api_keys (id, key_hash, key_prefix, name, owner_id, document_ids)
                VALUES (%s, %s, %s, %s, %s, %s::jsonb)
                """,
                (key_id, key_hash, key_prefix, name, owner_id, json.dumps(clean_docs)),
            )
    return {
        "id": key_id,
        "api_key": raw_key,
        "key_prefix": key_prefix,
        "name": name,
        "document_ids": clean_docs,
        "requests_count": 0,
    }


def list_scoped_api_keys(owner_id: str | None = None) -> list[dict]:
    if not is_db_configured():
        return []
    _ensure_schema()
    with get_connection() as conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            if owner_id is None:
                cur.execute(
                    """
                    SELECT id, key_prefix, name, document_ids, requests_count, last_used_at, revoked_at, created_at
                    FROM api_keys
                    ORDER BY created_at DESC
                    """
                )
            else:
                cur.execute(
                    """
                    SELECT id, key_prefix, name, document_ids, requests_count, last_used_at, revoked_at, created_at
                    FROM api_keys
                    WHERE owner_id = %s
                    ORDER BY created_at DESC
                    """,
                    (owner_id,),
                )
            return [dict(row) for row in cur.fetchall()]


def revoke_scoped_api_key(key_id: str, owner_id: str | None = None) -> bool:
    if not is_db_configured() or not key_id:
        return False
    _ensure_schema()
    with get_connection() as conn:
        with conn.cursor() as cur:
            if owner_id is None:
                cur.execute(
                    "UPDATE api_keys SET revoked_at = NOW() WHERE id = %s AND revoked_at IS NULL",
                    (key_id,),
                )
            else:
                cur.execute(
                    "UPDATE api_keys SET revoked_at = NOW() WHERE id = %s AND owner_id = %s AND revoked_at IS NULL",
                    (key_id, owner_id),
                )
            return cur.rowcount > 0


def resolve_and_meter_api_key(raw_key: str) -> dict | None:
    """Validate a scoped sk-... API key, increment requests_count, and return its metadata."""
    if not is_db_configured() or not raw_key or not raw_key.startswith("sk-"):
        return None
    _ensure_schema()
    key_hash = hash_api_key(raw_key)
    with get_connection() as conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(
                """
                UPDATE api_keys
                SET requests_count = requests_count + 1,
                    last_used_at = NOW()
                WHERE key_hash = %s
                  AND revoked_at IS NULL
                RETURNING id, key_prefix, name, owner_id, document_ids, requests_count
                """,
                (key_hash,),
            )
            row = cur.fetchone()
            return dict(row) if row else None


def filter_owned_documents(document_ids: list[str], owner_id: str | None) -> list[str]:
    """Return subset of document_ids that exist (and belong to owner_id if provided)."""
    clean_docs = sorted({str(d).strip() for d in (document_ids or []) if isinstance(d, str) and d.strip()})
    if not is_db_configured() or not clean_docs:
        return []
    _ensure_schema()
    with get_connection() as conn:
        with conn.cursor() as cur:
            if owner_id is None:
                cur.execute("SELECT document_id FROM documents WHERE document_id = ANY(%s)", (clean_docs,))
            else:
                cur.execute(
                    "SELECT document_id FROM documents WHERE document_id = ANY(%s) AND owner_id = %s",
                    (clean_docs, owner_id),
                )
            return [row[0] for row in cur.fetchall()]


# ------------------------------------------------------------------
# Usage metering & analytics dashboard (#39 non-billing scope)
# ------------------------------------------------------------------

def record_query_usage(
    owner_id: str | None,
    question: str,
    answered: bool = True,
    groundedness: dict | None = None,
    tokens_used: int = 0,
    cached: bool = False,
) -> None:
    """Persist one query metering event in PostgreSQL without failing the request on DB error."""
    if not is_db_configured() or not question or not question.strip():
        return
    _ensure_schema()
    clean_q = question.strip()
    norm_q = " ".join(clean_q.lower().split())[:300]
    level = groundedness.get("level") if isinstance(groundedness, dict) else None
    raw_score = groundedness.get("score") if isinstance(groundedness, dict) else None
    try:
        score = int(raw_score) if raw_score is not None else None
    except (TypeError, ValueError):
        score = None
    try:
        tokens = max(0, int(tokens_used or 0))
    except (TypeError, ValueError):
        tokens = 0

    try:
        with get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO usage_events (
                        owner_id, question, normalized_question, answered,
                        groundedness_level, groundedness_score, tokens_used, cached
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                    """,
                    (owner_id, clean_q[:500], norm_q, bool(answered), level, score, tokens, bool(cached)),
                )
    except Exception:
        logger.warning("Failed to record query usage event", exc_info=True)


def get_usage_analytics(owner_id: str | None = None, days: int = 30) -> dict:
    """Return query volume, top questions, unanswered gaps, and document/token totals."""
    days = max(1, min(90, int(days or 30)))
    empty = {
        "days": days,
        "summary": {
            "total_queries": 0,
            "answered_queries": 0,
            "unanswered_queries": 0,
            "total_tokens": 0,
            "cached_hits": 0,
            "total_documents": 0,
            "total_pages": 0,
            "total_chunks": 0,
        },
        "daily_volume": [],
        "top_questions": [],
        "unanswered_gaps": [],
    }
    if not is_db_configured():
        return empty
    _ensure_schema()

    owner_filter = "WHERE owner_id IS NOT DISTINCT FROM %s" if owner_id is not None else ""
    owner_and = "AND owner_id IS NOT DISTINCT FROM %s" if owner_id is not None else ""
    owner_params = (owner_id,) if owner_id is not None else ()

    with get_connection() as conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(
                f"""
                SELECT
                    COUNT(*)::int AS total_queries,
                    COUNT(*) FILTER (WHERE answered)::int AS answered_queries,
                    COUNT(*) FILTER (WHERE NOT answered)::int AS unanswered_queries,
                    COALESCE(SUM(tokens_used), 0)::bigint AS total_tokens,
                    COUNT(*) FILTER (WHERE cached)::int AS cached_hits
                FROM usage_events
                WHERE created_at >= NOW() - make_interval(days => %s)
                {owner_and}
                """,
                (days, *owner_params),
            )
            q_row = dict(cur.fetchone() or {})

            cur.execute(
                f"""
                SELECT
                    COUNT(*)::int AS total_documents,
                    COALESCE(SUM(page_count), 0)::int AS total_pages,
                    COALESCE(SUM(chunk_count), 0)::int AS total_chunks
                FROM documents
                {owner_filter}
                """,
                owner_params,
            )
            d_row = dict(cur.fetchone() or {})

            cur.execute(
                f"""
                SELECT
                    TO_CHAR(created_at AT TIME ZONE 'UTC', 'YYYY-MM-DD') AS date,
                    COUNT(*)::int AS queries,
                    COUNT(*) FILTER (WHERE NOT answered)::int AS unanswered
                FROM usage_events
                WHERE created_at >= NOW() - make_interval(days => %s)
                {owner_and}
                GROUP BY 1
                ORDER BY 1 ASC
                """,
                (days, *owner_params),
            )
            daily = [dict(r) for r in cur.fetchall()]

            cur.execute(
                f"""
                SELECT
                    MIN(question) AS question,
                    COUNT(*)::int AS count,
                    COUNT(*) FILTER (WHERE answered)::int AS answered_count
                FROM usage_events
                WHERE created_at >= NOW() - make_interval(days => %s)
                {owner_and}
                GROUP BY normalized_question
                ORDER BY count DESC
                LIMIT 10
                """,
                (days, *owner_params),
            )
            top_q = [dict(r) for r in cur.fetchall()]

            cur.execute(
                f"""
                SELECT
                    MIN(question) AS question,
                    COUNT(*)::int AS count,
                    MAX(created_at) AS last_asked_at
                FROM usage_events
                WHERE created_at >= NOW() - make_interval(days => %s)
                  AND (NOT answered OR groundedness_level = 'Low')
                {owner_and}
                GROUP BY normalized_question
                ORDER BY count DESC, last_asked_at DESC
                LIMIT 10
                """,
                (days, *owner_params),
            )
            gaps = [
                {
                    "question": r["question"],
                    "count": r["count"],
                    "last_asked_at": r["last_asked_at"].isoformat() if r.get("last_asked_at") else None,
                }
                for r in cur.fetchall()
            ]

    return {
        "days": days,
        "summary": {
            "total_queries": int(q_row.get("total_queries") or 0),
            "answered_queries": int(q_row.get("answered_queries") or 0),
            "unanswered_queries": int(q_row.get("unanswered_queries") or 0),
            "total_tokens": int(q_row.get("total_tokens") or 0),
            "cached_hits": int(q_row.get("cached_hits") or 0),
            "total_documents": int(d_row.get("total_documents") or 0),
            "total_pages": int(d_row.get("total_pages") or 0),
            "total_chunks": int(d_row.get("total_chunks") or 0),
        },
        "daily_volume": daily,
        "top_questions": top_q,
        "unanswered_gaps": gaps,
    }
