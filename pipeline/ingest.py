
from datetime import datetime, timezone
import hashlib
import os
import uuid

from db.database import db_document_exists, upsert_document
from embeddings.embedder import embed_chunks
from ingestion.chunker import chunk_text
from ingestion.pdf_loader import extract_text_from_pdf
from storage.pdf_store import save_pdf
from vectorstore.chroma_store import add_chunks, find_document_by_hash


def calculate_file_hash(file_path):
    sha256 = hashlib.sha256()

    with open(file_path, "rb") as file:
        for chunk in iter(lambda: file.read(8192), b""):
            sha256.update(chunk)

    return sha256.hexdigest()


def ingest_pdf(file_path, filename=None, owner_id=None):
    """Ingest a PDF and return its document_id.

    Deduplication is per owner: the same file uploaded by two users produces two
    independent documents, so neither can see or delete the other's copy.
    """
    document_hash = calculate_file_hash(file_path)
    owner_kwargs = {"owner_id": owner_id} if owner_id is not None else {}

    existing_document_id = find_document_by_hash(document_hash, **owner_kwargs)

    if existing_document_id:
        save_pdf(file_path, existing_document_id)
        if not db_document_exists(existing_document_id):
            pages = extract_text_from_pdf(file_path)
            chunks = chunk_text(pages)
            display_name = filename or os.path.basename(file_path)
            upsert_document(
                existing_document_id, display_name, document_hash, len(pages), len(chunks), **owner_kwargs
            )
        return existing_document_id

    pages = extract_text_from_pdf(file_path)

    chunks = chunk_text(pages)

    if not chunks:
        raise ValueError("This PDF contains no extractable text.")

    vectors = embed_chunks(chunks)

    document_id = str(uuid.uuid4())
    display_name = filename or os.path.basename(file_path)
    uploaded_at = datetime.now(timezone.utc).isoformat()

    metadata_list = [
        {
            "page_number": chunk["page_number"],
            "chunk_number": chunk["chunk_number"],
            "document_id": document_id,
            "document_hash": document_hash,
            "filename": display_name,
            "uploaded_at": uploaded_at,
        }
        for chunk in chunks
    ]
    if owner_id is not None:
        for meta in metadata_list:
            meta["owner_id"] = owner_id

    add_chunks(chunks, vectors, metadata_list)
    save_pdf(file_path, document_id)
    upsert_document(document_id, display_name, document_hash, len(pages), len(chunks), **owner_kwargs)
    return document_id