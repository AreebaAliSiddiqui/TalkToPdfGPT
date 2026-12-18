"""PostgreSQL + pgvector vector store adapter matching the Chroma collection interface."""

import math
import os
import re

from psycopg2.extras import Json, execute_values

from config import PGVECTOR_TABLE_NAME
from db.database import get_connection, is_db_configured

_VALID_TABLE_RE = re.compile(r"^[a-zA-Z_][a-zA-Z0-9_]*$")


def _validated_table_name() -> str:
    table_name = os.getenv("PGVECTOR_TABLE_NAME", PGVECTOR_TABLE_NAME).strip() or "document_chunks"
    if not _VALID_TABLE_RE.match(table_name):
        raise ValueError(f"Invalid PGVECTOR_TABLE_NAME: {table_name!r}")
    return table_name


def _format_vector(values) -> str:
    floats = [float(v) for v in values]
    if not floats:
        raise ValueError("Embedding vector must not be empty.")
    if not all(math.isfinite(v) for v in floats):
        raise ValueError("Embedding vector contains non-finite values.")
    return "[" + ",".join(f"{v:.10g}" for v in floats) + "]"


def _build_sql_where(where: dict | None) -> tuple[str, list]:
    if not where:
        return "", []

    clauses = []
    params = []
    for key, value in where.items():
        if key == "$and":
            for sub in value or []:
                sub_sql, sub_params = _build_sql_where(sub)
                if sub_sql:
                    clauses.append("(" + sub_sql[len("WHERE "):] + ")")
                    params.extend(sub_params)
        elif key == "document_id":
            if isinstance(value, dict) and "$in" in value:
                doc_ids = [d for d in (value.get("$in") or []) if d]
                if not doc_ids:
                    clauses.append("FALSE")
                else:
                    clauses.append("document_id = ANY(%s)")
                    params.append(doc_ids)
            else:
                clauses.append("document_id = %s")
                params.append(value)
        elif key == "document_hash":
            clauses.append("document_hash = %s")
            params.append(value)
        else:
            clauses.append("metadata ->> %s = %s")
            params.extend([str(key), str(value)])

    return ("WHERE " + " AND ".join(clauses)) if clauses else "", params


class PgVectorCollection:
    """Chroma-compatible collection backed by PostgreSQL + pgvector."""

    def __init__(self, table_name: str | None = None):
        if not is_db_configured():
            raise RuntimeError(
                "DATABASE_URL must be configured when VECTOR_STORE_BACKEND=pgvector."
            )
        self.table_name = table_name or _validated_table_name()
        if not _VALID_TABLE_RE.match(self.table_name):
            raise ValueError(f"Invalid pgvector table name: {self.table_name!r}")
        self._schema_ready = False

    def _ensure_schema(self) -> None:
        if self._schema_ready:
            return
        with get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute("CREATE EXTENSION IF NOT EXISTS vector;")
                cur.execute(
                    f"""
                    CREATE TABLE IF NOT EXISTS {self.table_name} (
                        id TEXT PRIMARY KEY,
                        document_id TEXT NOT NULL,
                        document_hash TEXT,
                        page_number INTEGER,
                        chunk_number INTEGER,
                        filename TEXT,
                        uploaded_at TEXT,
                        content TEXT NOT NULL,
                        metadata JSONB NOT NULL,
                        embedding vector NOT NULL
                    );
                    """
                )
                cur.execute(
                    f"CREATE INDEX IF NOT EXISTS idx_{self.table_name}_doc_id "
                    f"ON {self.table_name}(document_id);"
                )
                cur.execute(
                    f"CREATE INDEX IF NOT EXISTS idx_{self.table_name}_doc_hash "
                    f"ON {self.table_name}(document_hash);"
                )
        self._schema_ready = True

    def count(self) -> int:
        self._ensure_schema()
        with get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(f"SELECT COUNT(*) FROM {self.table_name};")
                row = cur.fetchone()
                return int(row[0]) if row else 0

    def add(self, ids, embeddings, documents, metadatas):
        if not ids:
            return
        self._ensure_schema()
        rows = []
        for chunk_id, vec, doc_text, meta in zip(ids, embeddings, documents, metadatas):
            meta_dict = dict(meta or {})
            rows.append((
                chunk_id,
                meta_dict.get("document_id", ""),
                meta_dict.get("document_hash"),
                meta_dict.get("page_number"),
                meta_dict.get("chunk_number"),
                meta_dict.get("filename"),
                meta_dict.get("uploaded_at"),
                doc_text,
                Json(meta_dict),
                _format_vector(vec),
            ))

        with get_connection() as conn:
            with conn.cursor() as cur:
                execute_values(
                    cur,
                    f"""
                    INSERT INTO {self.table_name} (
                        id, document_id, document_hash, page_number,
                        chunk_number, filename, uploaded_at, content,
                        metadata, embedding
                    )
                    VALUES %s
                    ON CONFLICT (id) DO UPDATE SET
                        document_id = EXCLUDED.document_id,
                        document_hash = EXCLUDED.document_hash,
                        page_number = EXCLUDED.page_number,
                        chunk_number = EXCLUDED.chunk_number,
                        filename = EXCLUDED.filename,
                        uploaded_at = EXCLUDED.uploaded_at,
                        content = EXCLUDED.content,
                        metadata = EXCLUDED.metadata,
                        embedding = EXCLUDED.embedding;
                    """,
                    rows,
                    template="(%s, %s, %s, %s, %s, %s, %s, %s, %s, %s::vector)",
                )

    def get(self, where=None, include=None):
        self._ensure_schema()
        include_set = set(["documents", "metadatas"] if include is None else include)
        where_sql, params = _build_sql_where(where)

        with get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    f"SELECT id, content, metadata FROM {self.table_name} {where_sql};",
                    params,
                )
                rows = cur.fetchall()

        ids = [r[0] for r in rows]
        result = {"ids": ids}
        if "documents" in include_set:
            result["documents"] = [r[1] for r in rows]
        if "metadatas" in include_set:
            result["metadatas"] = [r[2] for r in rows]
        return result

    def query(self, query_embeddings, n_results=5, where=None, include=None):
        self._ensure_schema()
        if not query_embeddings:
            return {"ids": [[]], "documents": [[]], "metadatas": [[]], "distances": [[]]}

        query_vec_str = _format_vector(query_embeddings[0])
        where_sql, params = _build_sql_where(where)
        sql = (
            f"SELECT id, content, metadata, (embedding <=> %s::vector) AS distance "
            f"FROM {self.table_name} {where_sql} "
            f"ORDER BY embedding <=> %s::vector ASC LIMIT %s;"
        )
        full_params = [query_vec_str, *params, query_vec_str, int(n_results)]

        with get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(sql, full_params)
                rows = cur.fetchall()

        return {
            "ids": [[r[0] for r in rows]],
            "documents": [[r[1] for r in rows]],
            "metadatas": [[r[2] for r in rows]],
            "distances": [[float(r[3]) for r in rows]],
        }

    def delete(self, where=None):
        self._ensure_schema()
        where_sql, params = _build_sql_where(where)
        if not where_sql:
            return
        with get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(f"DELETE FROM {self.table_name} {where_sql};", params)
