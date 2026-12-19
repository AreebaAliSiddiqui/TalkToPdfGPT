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
        document_hash TEXT UNIQUE NOT NULL,
        owner_id TEXT NOT NULL DEFAULT 'local',
        page_count INTEGER NOT NULL DEFAULT 0,
        chunk_count INTEGER NOT NULL DEFAULT 0,
        uploaded_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
    );

    ALTER TABLE documents ADD COLUMN IF NOT EXISTS owner_id TEXT NOT NULL DEFAULT 'local';
    ALTER TABLE documents DROP CONSTRAINT IF EXISTS documents_document_hash_key;
    CREATE UNIQUE INDEX IF NOT EXISTS idx_documents_owner_hash ON documents(owner_id, document_hash);
    CREATE INDEX IF NOT EXISTS idx_documents_owner ON documents(owner_id);

    CREATE TABLE IF NOT EXISTS sync_connections (
        connection_id TEXT PRIMARY KEY,
        owner_id TEXT NOT NULL,
        provider TEXT NOT NULL,
        account_email TEXT,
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
    if owner_id is None:
        sql = """
        INSERT INTO documents (document_id, filename, document_hash, page_count, chunk_count)
        VALUES (%s, %s, %s, %s, %s)
        ON CONFLICT (document_id) DO UPDATE SET
            filename = EXCLUDED.filename,
            page_count = EXCLUDED.page_count,
            chunk_count = EXCLUDED.chunk_count;
        """
        params = (document_id, filename, document_hash, page_count, chunk_count)
    else:
        sql = """
        INSERT INTO documents (document_id, filename, document_hash, owner_id, page_count, chunk_count)
        VALUES (%s, %s, %s, %s, %s, %s)
        ON CONFLICT (document_id) DO UPDATE SET
            filename = EXCLUDED.filename,
            page_count = EXCLUDED.page_count,
            chunk_count = EXCLUDED.chunk_count;
        """
        params = (document_id, filename, document_hash, owner_id, page_count, chunk_count)
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(sql, params)


def db_list_documents(owner_id: str | None = None) -> list[dict]:
    if not is_db_configured():
        return []
    _ensure_schema()
    sql = """
    SELECT document_id, filename, page_count, chunk_count,
           to_char(uploaded_at AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS"Z"') AS uploaded_at
    FROM documents
    {where}
    ORDER BY uploaded_at DESC;
    """
    params = ()
    where = ""
    if owner_id is not None:
        where = "WHERE owner_id = %s"
        params = (owner_id,)
    with get_connection() as conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(sql.format(where=where), params)
            return [dict(row) for row in cur.fetchall()]


def db_delete_document(document_id: str) -> bool:
    if not is_db_configured():
        return False
    _ensure_schema()
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "DELETE FROM qa_cache WHERE document_ids @> %s::jsonb",
                (json.dumps([document_id]),),
            )
            cur.execute("DELETE FROM documents WHERE document_id = %s", (document_id,))
            return cur.rowcount > 0


def db_document_exists(document_id: str) -> bool:
    if not is_db_configured():
        return False
    _ensure_schema()
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT 1 FROM documents WHERE document_id = %s", (document_id,))
            return cur.fetchone() is not None


def db_rename_document(document_id: str, new_filename: str) -> bool:
    if not is_db_configured():
        return False
    _ensure_schema()
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "UPDATE documents SET filename = %s WHERE document_id = %s",
                (new_filename, document_id),
            )
            return cur.rowcount > 0


def ensure_conversation(conversation_id: str | None = None, title: str | None = None) -> str:
    conv_id = conversation_id or str(uuid.uuid4())
    if not is_db_configured():
        return conv_id
    _ensure_schema()
    sql = """
    INSERT INTO conversations (id, title)
    VALUES (%s, %s)
    ON CONFLICT (id) DO UPDATE SET updated_at = NOW();
    """
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(sql, (conv_id, title))
    return conv_id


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


def list_conversations(limit: int = 20) -> list[dict]:
    if not is_db_configured():
        return []
    _ensure_schema()
    sql = """
    SELECT id, title,
           to_char(updated_at AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS"Z"') AS updated_at
    FROM conversations
    ORDER BY updated_at DESC
    LIMIT %s;
    """
    with get_connection() as conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(sql, (limit,))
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


def db_delete_conversation(conversation_id: str) -> bool:
    if not is_db_configured():
        return False
    _ensure_schema()
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("DELETE FROM conversations WHERE id = %s", (conversation_id,))
            return cur.rowcount > 0


def db_rename_conversation(conversation_id: str, new_title: str) -> bool:
    if not is_db_configured():
        return False
    _ensure_schema()
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "UPDATE conversations SET title = %s, updated_at = NOW() WHERE id = %s",
                (new_title, conversation_id),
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
