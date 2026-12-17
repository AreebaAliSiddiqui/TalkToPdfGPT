import json
from unittest.mock import MagicMock, patch
import uuid

import chromadb
import pymupdf

from app import app
from generation.generator import (
    _build_generation_prompt,
    compute_groundedness,
    generate_document_insights,
    generate_document_quiz,
)
from retrieval.retriever import bm25_rank_chunks, retrieve, retrieve_per_document
from storage.pdf_store import delete_pdf, get_pdf_path, render_pdf_page_png, save_pdf


def _create_real_pdf(path, pages_text):
    doc = pymupdf.open()
    for text in pages_text:
        page = doc.new_page()
        page.insert_text((72, 72), text)
    doc.save(str(path))
    doc.close()


# -------------------------
# #4 Visual PDF Page Previews (Real PyMuPDF)
# -------------------------

def test_real_pdf_storage_and_page_png_rendering(tmp_path, monkeypatch):
    monkeypatch.setattr("storage.pdf_store.PDF_STORAGE_DIR", str(tmp_path / "pdfs"))
    sample_pdf = tmp_path / "sample.pdf"
    _create_real_pdf(sample_pdf, ["Hello Page One", "Hello Page Two"])

    doc_id = "doc-preview-1"
    save_pdf(str(sample_pdf), doc_id)
    assert get_pdf_path(doc_id) is not None

    png_bytes = render_pdf_page_png(doc_id, 2)
    assert png_bytes.startswith(b"\x89PNG")

    client = app.test_client()
    resp = client.get(f"/documents/{doc_id}/page/1")
    assert resp.status_code == 200
    assert resp.mimetype == "image/png"
    assert resp.data.startswith(b"\x89PNG")

    assert client.get(f"/documents/{doc_id}/page/99").status_code == 404
    assert delete_pdf(doc_id) is True
    assert client.get(f"/documents/{doc_id}/page/1").status_code == 404


# -------------------------
# #8 Hybrid BM25 + Vector RRF Search
# -------------------------

def test_bm25_and_hybrid_rrf_retrieval_finds_exact_keyword():
    docs = [
        "General architecture overview and cloud deployment.",
        "The compliance clause ISO-27001-A9 requires quarterly key rotation.",
    ]
    metas = [
        {"document_id": "d1", "page_number": 1, "chunk_number": 1, "filename": "sec.pdf"},
        {"document_id": "d1", "page_number": 2, "chunk_number": 1, "filename": "sec.pdf"},
    ]

    ranked = bm25_rank_chunks("ISO-27001-A9", docs, metas)
    assert len(ranked) == 1
    assert ranked[0][3]["page_number"] == 2

    # End-to-end hybrid RRF with real EphemeralClient where vector returns no close match
    ephemeral = chromadb.EphemeralClient()
    col = ephemeral.get_or_create_collection(name=f"hyb_{uuid.uuid4().hex}", embedding_function=None)
    col.add(
        ids=["d1_p1", "d1_p2"],
        embeddings=[[1.0, 0.0], [0.0, 1.0]],
        documents=docs,
        metadatas=metas,
    )

    with patch("retrieval.retriever.get_collection", return_value=col), patch(
        "retrieval.retriever.embed_query", return_value=[0.5, 0.5]
    ):
        results = retrieve("ISO-27001-A9", "d1", n_results=2, max_distance=0.1, hybrid=True)

    assert len(results) == 1
    assert results[0]["page_number"] == 2


# -------------------------
# #12 Groundedness & Inline Citations
# -------------------------

def test_compute_groundedness_and_numbered_context():
    chunks = [
        {"page_number": 1, "text": "Revenue was $10M.", "filename": "q1.pdf", "distance": 0.25},
        {"page_number": 2, "text": "Costs were $4M.", "filename": "q1.pdf", "distance": 0.35},
    ]
    prompt = _build_generation_prompt("What was revenue?", chunks)
    assert "[1] (q1.pdf, Page 1):" in prompt
    assert "[2] (q1.pdf, Page 2):" in prompt

    res = compute_groundedness(chunks, "Revenue was $10M [1].")
    assert res["level"] == "High"
    assert res["score"] >= 72
    assert res["cited_indices"] == [1]


# -------------------------
# #14 Personas & #16 Cross-Document Compare Mode
# -------------------------

def test_persona_and_compare_mode_prompts_and_per_doc_retrieval():
    chunks = [
        {"page_number": 1, "text": "Clause A", "filename": "v1.pdf"},
        {"page_number": 1, "text": "Clause B", "filename": "v2.pdf"},
    ]
    legal_prompt = _build_generation_prompt("Review risks", chunks, persona="legal", compare_mode=True)
    assert "Legal Reviewer" in legal_prompt
    assert "COMPARE MODE ENABLED" in legal_prompt

    json_prompt = _build_generation_prompt(
        "Extract", chunks, persona="json", json_schema='{"risk": "string"}'
    )
    assert "TARGET JSON SCHEMA" in json_prompt

    with patch("retrieval.retriever.retrieve", side_effect=[[{"page_number": 1}], [{"page_number": 2}]]) as mock_ret:
        combined = retrieve_per_document("diff", ["doc-a", "doc-b"], n_results_per_doc=2)
    assert len(combined) == 2
    assert mock_ret.call_count == 2


def test_ask_endpoint_uses_compare_mode_and_returns_groundedness():
    client = app.test_client()
    paired = [
        {"text": "v1 term", "page_number": 1, "chunk_number": 1, "document_id": "d1", "filename": "v1.pdf", "distance": 0.2},
        {"text": "v2 term", "page_number": 1, "chunk_number": 1, "document_id": "d2", "filename": "v2.pdf", "distance": 0.3},
    ]

    with patch("app.retrieve_per_document", return_value=paired) as mock_cmp, patch(
        "app.generate_answer", return_value="v1 says X [1], v2 says Y [2]."
    ):
        resp = client.post(
            "/ask",
            json={
                "question": "Compare terms",
                "document_ids": ["d1", "d2"],
                "compare_mode": True,
                "persona": "legal",
            },
        )

    assert resp.status_code == 200
    mock_cmp.assert_called_once()
    data = resp.get_json()
    assert data["groundedness"]["cited_indices"] == [1, 2]


# -------------------------
# #13 Executive Brief & Quiz Endpoints
# -------------------------

def test_insights_and_quiz_generation_and_routes():
    mock_client = MagicMock()
    mock_client.models.generate_content.return_value = MagicMock(
        text=json.dumps({
            "summary": ["Point 1", "Point 2"],
            "key_topics": ["AI", "RAG"],
            "suggested_questions": ["What is RAG?"],
        })
    )
    chunks = [{"page_number": 1, "chunk_number": 1, "text": "RAG combines retrieval and generation."}]

    with patch("generation.generator.get_gemini_client", return_value=mock_client):
        insights = generate_document_insights(chunks)
    assert insights["summary"] == ["Point 1", "Point 2"]

    mock_client.models.generate_content.return_value = MagicMock(
        text=json.dumps({
            "questions": [{
                "question": "What does RAG combine?",
                "options": ["A", "B", "C", "D"],
                "correct_index": 0,
                "explanation": "Page 1.",
                "page_number": 1,
            }]
        })
    )
    with patch("generation.generator.get_gemini_client", return_value=mock_client):
        quiz = generate_document_quiz(chunks, num_questions=1)
    assert len(quiz["questions"]) == 1

    client = app.test_client()
    with patch("app.get_document_chunks", return_value=chunks), patch(
        "app.generate_document_insights", return_value=insights
    ), patch("app.generate_document_quiz", return_value=quiz):
        r1 = client.post("/documents/d1/insights")
        r2 = client.post("/documents/d1/quiz", json={"num_questions": 2})
    assert r1.status_code == 200
    assert r2.status_code == 200
    assert r2.get_json()["questions"][0]["correct_index"] == 0

    with patch("app.get_document_chunks", return_value=[]):
        assert client.post("/documents/missing/insights").status_code == 404
        assert client.post("/documents/missing/quiz").status_code == 404
