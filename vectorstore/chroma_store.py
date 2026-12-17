from datetime import datetime
from functools import lru_cache

import chromadb

from config import CHROMA_COLLECTION_NAME, CHROMA_DB_PATH
from storage.pdf_store import delete_pdf


@lru_cache(maxsize=1)
def get_chroma_client():
    """Return a lazily initialized persistent Chroma client."""
    return chromadb.PersistentClient(path=CHROMA_DB_PATH)


@lru_cache(maxsize=1)
def get_collection():
    """Return the lazily initialized Chroma collection for PDF chunks."""
    client = get_chroma_client()
    return client.get_or_create_collection(
        name=CHROMA_COLLECTION_NAME,
        embedding_function=None,
        metadata={
            "description": "Talk to PDF GPT documents",
            "created": str(datetime.now()),
        },
    )


def find_document_by_hash(document_hash):
    results = get_collection().get(
        where={"document_hash": document_hash},
        include=["metadatas"],
    )

    if not results["metadatas"]:
        return None

    return results["metadatas"][0]["document_id"]


def list_documents():
    """Return a deduplicated list of ingested documents and their metadata."""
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


def delete_document(document_id):
    """Delete all chunks belonging to a document_id. Returns True if any existed."""
    collection = get_collection()
    existing = collection.get(
        where={"document_id": document_id},
        include=[],
    )
    if not existing.get("ids"):
        return False

    collection.delete(where={"document_id": document_id})
    delete_pdf(document_id)
    return True


def get_document_chunks(document_id, limit=12):
    """Return ordered chunks for a document (used for Executive Brief & Quiz)."""
    results = get_collection().get(
        where={"document_id": document_id},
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