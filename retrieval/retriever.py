import logging

from config import (
    DEFAULT_TOP_K,
    GEMINI_EMBEDDING_MODEL,
    MAX_RETRIEVAL_DISTANCE,
    get_gemini_client,
)
from vectorstore.chroma_store import get_collection

logger = logging.getLogger(__name__)


def embed_query(query):
    """
    Takes a query string and returns its embedding vector.
    """
    client = get_gemini_client()
    try:
        response = client.models.embed_content(
            model=GEMINI_EMBEDDING_MODEL,
            contents=[query],
        )
        return response.embeddings[0].values
    except Exception as e:
        logger.exception("Query embedding failed")
        raise RuntimeError(
            "The AI embedding service is currently unavailable. "
            "Please try again later."
        ) from e


def _build_where_filter(document_id):
    if isinstance(document_id, (list, tuple, set)):
        doc_ids = [doc_id for doc_id in document_id if doc_id]
        if not doc_ids:
            return None
        if len(doc_ids) == 1:
            return {"document_id": doc_ids[0]}
        return {"document_id": {"$in": doc_ids}}
    return {"document_id": document_id} if document_id else None


def retrieve(
    query,
    document_id,
    n_results=DEFAULT_TOP_K,
    max_distance=MAX_RETRIEVAL_DISTANCE,
):
    """
    Embeds the user's query and retrieves the most relevant
    chunks from the active document(s), filtering out low-relevance matches.
    """
    where_filter = _build_where_filter(document_id)
    if not where_filter or not query or not query.strip():
        return []

    query_vector = embed_query(query)

    try:
        results = get_collection().query(
            query_embeddings=[query_vector],
            n_results=n_results,
            where=where_filter,
            include=["documents", "metadatas", "distances"],
        )
    except Exception as e:
        logger.exception("Vector store query failed")
        raise RuntimeError(
            "The vector store is currently unavailable. Please try again later."
        ) from e

    documents = (results.get("documents") or [[]])[0]
    metadatas = (results.get("metadatas") or [[]])[0]
    distances = (results.get("distances") or [[]])[0]

    retrieved_chunks = []

    for idx, (document, metadata) in enumerate(zip(documents, metadatas)):
        distance = distances[idx] if idx < len(distances) else None
        if distance is not None and max_distance is not None and distance > max_distance:
            continue

        retrieved_chunks.append({
            "text": document,
            "page_number": metadata["page_number"],
            "chunk_number": metadata["chunk_number"],
            "document_id": metadata["document_id"],
            "filename": metadata.get("filename"),
            "distance": distance,
        })

    return retrieved_chunks