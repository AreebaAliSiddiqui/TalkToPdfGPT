from datetime import datetime
from functools import lru_cache
import os

import chromadb

from config import (
    CHROMA_AUTH_TOKEN,
    CHROMA_COLLECTION_NAME,
    CHROMA_DB_PATH,
    CHROMA_HOST,
    CHROMA_PORT,
    CHROMA_SSL,
    DATABASE_URL,
    PGVECTOR_TABLE_NAME,
    VECTOR_STORE_BACKEND,
)
from storage.pdf_store import delete_pdf


def get_vector_store_backend() -> str:
    """Return the configured vector store backend ('chroma', 'chroma_http', or 'pgvector')."""
    backend = os.getenv("VECTOR_STORE_BACKEND", VECTOR_STORE_BACKEND).strip().lower()
    if backend in ("http", "remote", "remote_chroma"):
        return "chroma_http"
    return backend or "chroma"


@lru_cache(maxsize=4)
def _cached_chroma_client(backend: str, host: str, port: int, ssl: bool, token: str, db_path: str):
    if backend == "chroma_http":
        headers = {"Authorization": f"Bearer {token}"} if token else None
        return chromadb.HttpClient(host=host, port=port, ssl=ssl, headers=headers)
    if backend != "chroma":
        raise ValueError(
            f"Unsupported VECTOR_STORE_BACKEND={backend!r}. "
            "Expected 'chroma', 'chroma_http', or 'pgvector'."
        )
    return chromadb.PersistentClient(path=db_path)


def get_chroma_client():
    """Return a lazily initialized local PersistentClient or remote HttpClient."""
    backend = get_vector_store_backend()
    host = os.getenv("CHROMA_HOST", CHROMA_HOST).strip()
    port = int(os.getenv("CHROMA_PORT", str(CHROMA_PORT)) or str(CHROMA_PORT))
    ssl = os.getenv("CHROMA_SSL", str(CHROMA_SSL)).lower() == "true"
    token = os.getenv("CHROMA_AUTH_TOKEN", CHROMA_AUTH_TOKEN).strip()
    db_path = os.getenv("CHROMA_DB_PATH", CHROMA_DB_PATH)
    return _cached_chroma_client(backend, host, port, ssl, token, db_path)


@lru_cache(maxsize=4)
def _cached_pgvector_collection(table_name: str, _db_url: str):
    from vectorstore.pgvector_store import PgVectorCollection

    return PgVectorCollection(table_name=table_name)


@lru_cache(maxsize=4)
def _cached_chroma_collection(backend: str, host: str, port: int, ssl: bool, token: str, db_path: str, collection_name: str):
    client = _cached_chroma_client(backend, host, port, ssl, token, db_path)
    return client.get_or_create_collection(
        name=collection_name,
        embedding_function=None,
        metadata={
            "description": "Talk to PDF GPT documents",
            "created": str(datetime.now()),
        },
    )


def get_collection():
    """Return the lazily initialized vector collection (local Chroma, remote Chroma, or pgvector)."""
    backend = get_vector_store_backend()
    if backend == "pgvector":
        table_name = os.getenv("PGVECTOR_TABLE_NAME", PGVECTOR_TABLE_NAME).strip() or "document_chunks"
        db_url = os.getenv("DATABASE_URL", DATABASE_URL).strip()
        return _cached_pgvector_collection(table_name, db_url)
    if backend not in ("chroma", "chroma_http"):
        raise ValueError(
            f"Unsupported VECTOR_STORE_BACKEND={backend!r}. "
            "Expected 'chroma', 'chroma_http', or 'pgvector'."
        )
    host = os.getenv("CHROMA_HOST", CHROMA_HOST).strip()
    port = int(os.getenv("CHROMA_PORT", str(CHROMA_PORT)) or str(CHROMA_PORT))
    ssl = os.getenv("CHROMA_SSL", str(CHROMA_SSL)).lower() == "true"
    token = os.getenv("CHROMA_AUTH_TOKEN", CHROMA_AUTH_TOKEN).strip()
    db_path = os.getenv("CHROMA_DB_PATH", CHROMA_DB_PATH)
    collection_name = os.getenv("CHROMA_COLLECTION_NAME", CHROMA_COLLECTION_NAME)
    return _cached_chroma_collection(backend, host, port, ssl, token, db_path, collection_name)


def combine_where(*conditions):
    """AND together Chroma-style where filters, skipping empty ones."""
    parts = [c for c in conditions if c]
    if not parts:
        return None
    if len(parts) == 1:
        return parts[0]
    return {"$and": parts}


def owner_filter(owner_id):
    """Return a where filter restricting chunks to owner_id (None = unscoped)."""
    return {"owner_id": owner_id} if owner_id is not None else None


def find_document_by_hash(document_hash, owner_id=None):
    results = get_collection().get(
        where=combine_where({"document_hash": document_hash}, owner_filter(owner_id)),
        include=["metadatas"],
    )

    if not results["metadatas"]:
        return None

    return results["metadatas"][0]["document_id"]


def list_documents(owner_id=None):
    """Return a deduplicated list of ingested documents and their metadata."""
    where = owner_filter(owner_id)
    if where:
        results = get_collection().get(where=where, include=["metadatas"])
    else:
        results = get_collection().get(include=["metadatas"])
    metadatas = results.get("metadatas") or []

    docs_by_id = {}
    for meta in metadatas:
        doc_id = meta.get("document_id")
        if not doc_id:
            continue

        entry = docs_by_id.setdefault(
            doc_id,
            {
                "document_id": doc_id,
                "filename": meta.get("filename", "Untitled PDF"),
                "uploaded_at": meta.get("uploaded_at", ""),
                "chunk_count": 0,
                "pages": set(),
            },
        )
        entry["chunk_count"] += 1
        if meta.get("page_number") is not None:
            entry["pages"].add(meta["page_number"])

    documents = []
    for entry in docs_by_id.values():
        documents.append({
            "document_id": entry["document_id"],
            "filename": entry["filename"],
            "uploaded_at": entry["uploaded_at"],
            "chunk_count": entry["chunk_count"],
            "page_count": len(entry["pages"]),
        })

    documents.sort(key=lambda d: d["uploaded_at"], reverse=True)
    return documents


def document_belongs_to(document_id, owner_id):
    """Return True if any chunk of document_id is tagged with owner_id."""
    if not document_id:
        return False
    existing = get_collection().get(
        where=combine_where({"document_id": document_id}, owner_filter(owner_id)),
        include=[],
    )
    return bool(existing.get("ids"))


def delete_document(document_id, owner_id=None):
    """Delete all chunks belonging to a document_id. Returns True if any existed."""
    collection = get_collection()
    where = combine_where({"document_id": document_id}, owner_filter(owner_id))
    existing = collection.get(
        where=where,
        include=[],
    )
    if not existing.get("ids"):
        return False

    collection.delete(where=where)
    delete_pdf(document_id)
    return True


def get_document_chunks(document_id, limit=12, owner_id=None):
    """Return ordered chunks for a document (used for Executive Brief & Quiz)."""
    results = get_collection().get(
        where=combine_where({"document_id": document_id}, owner_filter(owner_id)),
        include=["documents", "metadatas"],
    )
    docs = results.get("documents") or []
    metas = results.get("metadatas") or []

    combined = []
    for doc, meta in zip(docs, metas):
        combined.append({
            "text": doc,
            "page_number": meta.get("page_number", 1),
            "chunk_number": meta.get("chunk_number", 1),
            "document_id": meta.get("document_id", document_id),
            "filename": meta.get("filename"),
        })

    combined.sort(key=lambda c: (c["page_number"], c["chunk_number"]))
    return combined[:limit]


def add_chunks(chunks, vectors, metadata):
    collection = get_collection()
    if not chunks:
        return collection

    if not (len(chunks) == len(vectors) == len(metadata)):
        raise ValueError("chunks, vectors, and metadata must have the same length.")

    ids = [
        f"{item['document_id']}_page_{item['page_number']}_chunk_{item['chunk_number']}"
        for item in metadata
    ]

    documents = [chunk["text"] for chunk in chunks]

    collection.add(
        ids=ids,
        embeddings=vectors,
        documents=documents,
        metadatas=metadata,
    )

    return collection