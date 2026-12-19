from datetime import datetime, timezone
import hashlib
import logging
import os
import uuid

from db.database import db_document_exists, upsert_document
from embeddings.embedder import embed_chunks
from ingestion.chunker import chunk_text
from ingestion.pdf_loader import extract_text_from_pdf
from storage.pdf_store import delete_pdf, save_pdf
from vectorstore.chroma_store import add_chunks, find_document_by_hash

logger = logging.getLogger(__name__)


def calculate_file_hash(file_path):
    sha256 = hashlib.sha256()

    with open(file_path, "rb") as file:
        for chunk in iter(lambda: file.read(8192), b""):
            sha256.update(chunk)

    return sha256.hexdigest()


def _report_progress(progress_callback, stage, progress, message=None):
    if progress_callback is None:
        return
    try:
        progress_callback(stage, progress, message)
    except Exception:
        logger.warning("Ingestion progress callback failed", exc_info=True)


def ingest_pdf(file_path, filename=None, progress_callback=None, owner_id=None):
    _report_progress(progress_callback, "extracting", 5)

    document_hash = calculate_file_hash(file_path)

    if owner_id is not None:
        existing_document_id = find_document_by_hash(document_hash, owner_id=owner_id)
    else:
        existing_document_id = find_document_by_hash(document_hash)

    if existing_document_id:
        _report_progress(progress_callback, "saving", 55)
        save_pdf(file_path, existing_document_id)
        if not db_document_exists(existing_document_id):
            _report_progress(progress_callback, "extracting", 65)
            pages = extract_text_from_pdf(file_path)
            _report_progress(progress_callback, "chunking", 80)
            chunks = chunk_text(pages)
            display_name = filename or os.path.basename(file_path)
            if owner_id is not None:
                upsert_document(
                    existing_document_id, display_name, document_hash, len(pages), len(chunks),
                    owner_id=owner_id,
                )
            else:
                upsert_document(existing_document_id, display_name, document_hash, len(pages), len(chunks))
        _report_progress(progress_callback, "ready", 100)
        return existing_document_id

    pages = extract_text_from_pdf(file_path)

    _report_progress(progress_callback, "chunking", 35)
    chunks = chunk_text(pages)

    if not chunks:
        raise ValueError("This PDF contains no extractable text.")

    _report_progress(progress_callback, "embedding", 45)
    vectors = embed_chunks(chunks)

    document_id = str(uuid.uuid4())
    display_name = filename or os.path.basename(file_path)
    uploaded_at = datetime.now(timezone.utc).isoformat()

    metadata_list = []
    for chunk in chunks:
        metadata = {
            "page_number": chunk["page_number"],
            "chunk_number": chunk["chunk_number"],
            "document_id": document_id,
            "document_hash": document_hash,
            "filename": display_name,
            "uploaded_at": uploaded_at,
        }
        if owner_id is not None:
            metadata["owner_id"] = owner_id
        metadata_list.append(metadata)

    # Persist the PDF first so a storage failure never leaves vectors without a file.
    _report_progress(progress_callback, "saving", 75)
    save_pdf(file_path, document_id)
    _report_progress(progress_callback, "indexing", 85)
    try:
        add_chunks(chunks, vectors, metadata_list)
    except Exception:
        delete_pdf(document_id)
        raise
    if owner_id is not None:
        upsert_document(
            document_id, display_name, document_hash, len(pages), len(chunks),
            owner_id=owner_id,
        )
    else:
        upsert_document(document_id, display_name, document_hash, len(pages), len(chunks))
    _report_progress(progress_callback, "ready", 100)
    return document_id
