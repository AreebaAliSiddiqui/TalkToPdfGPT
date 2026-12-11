"""
Lightweight RAG evaluation harness for TalktoPdfGPT.

Measures retrieval recall@K on answerable queries and refusal accuracy
(distance-threshold filtering) on out-of-domain queries using an isolated
in-memory Chroma collection.
"""

from dataclasses import dataclass
import hashlib
import math
from unittest.mock import patch
import uuid

import chromadb

from ingestion.chunker import chunk_text
from retrieval.retriever import retrieve
from vectorstore.chroma_store import add_chunks


@dataclass(frozen=True)
class EvalCase:
    question: str
    expected_page: int | None  # None indicates an unanswerable / out-of-domain query
    description: str


GOLDEN_PAGES = [
    {
        "page_number": 1,
        "text": "Company Overview: Acme Robotics was founded in 2021 in Austin, Texas.",
    },
    {
        "page_number": 2,
        "text": "Financial Highlights: Annual recurring revenue reached $18.4 million in 2025.",
    },
    {
        "page_number": 3,
        "text": "Security Architecture: All customer PDFs are encrypted at rest using AES-256.",
    },
]

GOLDEN_CASES = [
    EvalCase(
        question="Where and when was Acme Robotics founded?",
        expected_page=1,
        description="Answerable fact on page 1",
    ),
    EvalCase(
        question="What was the annual recurring revenue in 2025?",
        expected_page=2,
        description="Answerable metric on page 2",
    ),
    EvalCase(
        question="How are customer PDFs encrypted at rest?",
        expected_page=3,
        description="Answerable security detail on page 3",
    ),
    EvalCase(
        question="What is the capital city of France?",
        expected_page=None,
        description="Unanswerable out-of-domain geography question",
    ),
    EvalCase(
        question="Who won the 1998 World Cup?",
        expected_page=None,
        description="Unanswerable out-of-domain sports question",
    ),
]


def _deterministic_embedding(text: str) -> list[float]:
    """
    Create a deterministic 4D unit vector from domain keywords so evaluation
    runs reproducibly offline without calling external embedding APIs.
    """
    lowered = text.lower()
    vec = [
        1.0 if any(k in lowered for k in ("acme", "founded", "austin", "2021", "overview")) else 0.0,
        1.0 if any(k in lowered for k in ("revenue", "financial", "million", "2025", "18.4")) else 0.0,
        1.0 if any(k in lowered for k in ("security", "encrypted", "aes-256", "pdfs")) else 0.0,
        1.0 if not any(
            k in lowered
            for k in (
                "acme", "founded", "austin", "2021", "overview",
                "revenue", "financial", "million", "2025", "18.4",
                "security", "encrypted", "aes-256", "pdfs",
            )
        ) else 0.0,
    ]
    norm = math.sqrt(sum(v * v for v in vec)) or 1.0
    return [v / norm for v in vec]


def run_rag_evaluation(max_distance: float = 0.8) -> dict:
    """Run the golden evaluation suite and return accuracy metrics."""
    client = chromadb.EphemeralClient()
    collection = client.get_or_create_collection(
        name=f"eval_{uuid.uuid4().hex}",
        embedding_function=None,
    )

    chunks = chunk_text(GOLDEN_PAGES)
    vectors = [_deterministic_embedding(c["text"]) for c in chunks]
    doc_id = "eval-doc-1"
    doc_hash = hashlib.sha256(b"eval-doc").hexdigest()
    metadata = [
        {
            "page_number": c["page_number"],
            "chunk_number": c["chunk_number"],
            "document_id": doc_id,
            "document_hash": doc_hash,
            "filename": "eval_report.pdf",
        }
        for c in chunks
    ]

    answerable_total = 0
    answerable_hits = 0
    unanswerable_total = 0
    unanswerable_refusals = 0
    case_results = []

    with patch("vectorstore.chroma_store.get_collection", return_value=collection), patch(
        "retrieval.retriever.get_collection", return_value=collection
    ), patch(
        "retrieval.retriever.embed_query",
        side_effect=lambda q: _deterministic_embedding(q),
    ):
        add_chunks(chunks, vectors, metadata)

        for case in GOLDEN_CASES:
            retrieved = retrieve(case.question, doc_id, n_results=2, max_distance=max_distance)
            retrieved_pages = [r["page_number"] for r in retrieved]

            if case.expected_page is not None:
                answerable_total += 1
                passed = case.expected_page in retrieved_pages
                if passed:
                    answerable_hits += 1
            else:
                unanswerable_total += 1
                passed = len(retrieved) == 0
                if passed:
                    unanswerable_refusals += 1

            case_results.append({
                "question": case.question,
                "expected_page": case.expected_page,
                "retrieved_pages": retrieved_pages,
                "passed": passed,
            })

    total = answerable_total + unanswerable_total
    passed_total = answerable_hits + unanswerable_refusals

    return {
        "retrieval_recall": answerable_hits / answerable_total if answerable_total else 1.0,
        "refusal_accuracy": unanswerable_refusals / unanswerable_total if unanswerable_total else 1.0,
        "overall_pass_rate": passed_total / total if total else 1.0,
        "cases": case_results,
    }


if __name__ == "__main__":
    summary = run_rag_evaluation()
    print(f"Retrieval Recall:  {summary['retrieval_recall']:.0%}")
    print(f"Refusal Accuracy:  {summary['refusal_accuracy']:.0%}")
    print(f"Overall Pass Rate: {summary['overall_pass_rate']:.0%}")
