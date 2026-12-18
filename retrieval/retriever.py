from collections import Counter
import logging
import math
import re

from config import (
    DEFAULT_TOP_K,
    GEMINI_EMBEDDING_MODEL,
    HYBRID_SEARCH_ENABLED,
    MAX_RETRIEVAL_DISTANCE,
    get_gemini_client,
)
from vectorstore.chroma_store import get_collection

logger = logging.getLogger(__name__)

_TOKEN_RE = re.compile(r"[^\W_]+", re.UNICODE)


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


def _build_document_filter(document_id):
    if isinstance(document_id, (list, tuple, set)):
        doc_ids = [doc_id for doc_id in document_id if doc_id]
        if not doc_ids:
            return None
        if len(doc_ids) == 1:
            return {"document_id": doc_ids[0]}
        return {"document_id": {"$in": doc_ids}}
    return {"document_id": document_id} if document_id else None


def _build_where_filter(document_id, owner_id=None):
    doc_filter = _build_document_filter(document_id)
    if not doc_filter:
        return None
    if owner_id is None:
        return doc_filter
    return {"$and": [doc_filter, {"owner_id": owner_id}]}


def _tokenize(text: str) -> list[str]:
    return _TOKEN_RE.findall((text or "").lower())


def bm25_rank_chunks(query: str, documents: list[str], metadatas: list[dict], k1: float = 1.5, b: float = 0.75):
    """
    Compute BM25 lexical relevance scores over candidate chunks and return
    (chunk_key, score, doc, meta) sorted descending by score.
    """
    query_tokens = _tokenize(query)
    if not query_tokens or not documents:
        return []

    tokenized_docs = [_tokenize(doc) for doc in documents]
    num_docs = len(tokenized_docs)
    avg_dl = sum(len(d) for d in tokenized_docs) / max(num_docs, 1)

    df = Counter()
    for tokens in tokenized_docs:
        for tok in set(tokens):
            df[tok] += 1

    scored = []
    for doc, meta, tokens in zip(documents, metadatas, tokenized_docs):
        if not tokens:
            continue
        tf = Counter(tokens)
        dl = len(tokens)
        score = 0.0
        for q_tok in query_tokens:
            if q_tok not in tf:
                continue
            idf = math.log((num_docs - df[q_tok] + 0.5) / (df[q_tok] + 0.5) + 1.0)
            freq = tf[q_tok]
            denom = freq + k1 * (1.0 - b + b * (dl / max(avg_dl, 1.0)))
            score += idf * ((freq * (k1 + 1.0)) / max(denom, 1e-9))

        if score > 0.0:
            key = (meta["document_id"], meta["page_number"], meta["chunk_number"])
            scored.append((key, score, doc, meta))

    scored.sort(key=lambda item: item[1], reverse=True)
    return scored


def retrieve(
    query,
    document_id,
    n_results=DEFAULT_TOP_K,
    max_distance=MAX_RETRIEVAL_DISTANCE,
    hybrid=HYBRID_SEARCH_ENABLED,
    owner_id=None,
):
    """
    Embeds the user's query and retrieves the most relevant chunks from the active
    document(s) using dense vector similarity, optionally fused with BM25 via RRF.
    """
    where_filter = _build_where_filter(document_id, owner_id=owner_id)
    if not where_filter or not query or not query.strip():
        return []

    query_vector = embed_query(query)
    collection = get_collection()

    try:
        results = collection.query(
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

    vector_candidates = {}
    rrf_scores = Counter()
    chunk_records = {}

    for rank, (document, metadata) in enumerate(zip(documents, metadatas), start=1):
        distance = distances[rank - 1] if rank - 1 < len(distances) else None
        if distance is not None and max_distance is not None and distance > max_distance:
            continue

        key = (metadata["document_id"], metadata["page_number"], metadata["chunk_number"])
        vector_candidates[key] = distance
        rrf_scores[key] += 1.0 / (60 + rank)
        chunk_records[key] = {
            "text": document,
            "page_number": metadata["page_number"],
            "chunk_number": metadata["chunk_number"],
            "document_id": metadata["document_id"],
            "filename": metadata.get("filename"),
            "distance": distance,
        }

    # Hybrid BM25 fusion over the active document(s)
    if hybrid:
        try:
            corpus = collection.get(where=where_filter, include=["documents", "metadatas"])
            all_docs = corpus.get("documents") or []
            all_metas = corpus.get("metadatas") or []
            if isinstance(all_docs, list) and isinstance(all_metas, list):
                bm25_ranked = bm25_rank_chunks(query, all_docs, all_metas)
                for rank, (key, _bm25_score, doc, meta) in enumerate(bm25_ranked[:n_results], start=1):
                    if key in chunk_records or not vector_candidates:
                        rrf_scores[key] += 1.0 / (60 + rank)
                        chunk_records.setdefault(
                            key,
                            {
                                "text": doc,
                                "page_number": meta["page_number"],
                                "chunk_number": meta["chunk_number"],
                                "document_id": meta["document_id"],
                                "filename": meta.get("filename"),
                                "distance": None,
                            },
                        )
        except Exception:
            logger.debug("BM25 hybrid pass skipped", exc_info=True)

    ordered_keys = [k for k, _ in rrf_scores.most_common(n_results)]
    return [chunk_records[k] for k in ordered_keys]


def retrieve_per_document(
    query,
    document_ids,
    n_results_per_doc=3,
    max_distance=MAX_RETRIEVAL_DISTANCE,
    owner_id=None,
):
    """Retrieve balanced chunks from each selected document for cross-document comparison."""
    combined = []
    for doc_id in document_ids or []:
        combined.extend(
            retrieve(
                query,
                doc_id,
                n_results=n_results_per_doc,
                max_distance=max_distance,
                owner_id=owner_id,
            )
        )
    return combined
