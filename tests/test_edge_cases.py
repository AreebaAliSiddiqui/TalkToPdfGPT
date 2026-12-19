import io
import json
import time
import uuid
from unittest.mock import MagicMock, patch

import chromadb
import pytest

from app import app
from embeddings.embedder import embed_chunks
from generation.generator import generate_answer, rewrite_query_with_history
from ingestion.chunker import chunk_text
from ingestion.pdf_loader import extract_text_from_pdf
from pipeline.ingest import ingest_pdf
from retrieval.retriever import retrieve
from vectorstore.chroma_store import add_chunks, delete_document, list_documents


# -------------------------
# Chunker Edge Cases
# -------------------------

def test_chunk_text_handles_empty_and_whitespace_pages():
    assert chunk_text([]) == []
    assert chunk_text([{"page_number": 1, "text": ""}]) == []
    assert chunk_text([{"page_number": 1, "text": "   \n\t  "}]) == []


def test_chunk_text_accepts_raw_string_and_splits_large_page():
    long_text = ("Sentence number one. " * 250).strip()  # > 5000 chars
    chunks = chunk_text(long_text)
    assert len(chunks) >= 2
    assert all(c["page_number"] == 1 for c in chunks)
    assert [c["chunk_number"] for c in chunks] == list(range(1, len(chunks) + 1))


# -------------------------
# Embedder Edge Cases
# -------------------------

def test_embed_chunks_empty_list_skips_client():
    with patch("embeddings.embedder.get_gemini_client") as mock_get_client:
        result = embed_chunks([])
    assert result == []
    mock_get_client.assert_not_called()


def test_embed_chunks_batches_over_100_chunks():
    chunks = [{"text": f"chunk {i}"} for i in range(250)]

    def fake_embed_content(model, contents):
        return MagicMock(
            embeddings=[MagicMock(values=[float(idx)]) for idx in range(len(contents))]
        )

    mock_client = MagicMock()
    mock_client.models.embed_content.side_effect = fake_embed_content

    with patch("embeddings.embedder.get_gemini_client", return_value=mock_client):
        vectors = embed_chunks(chunks)

    assert len(vectors) == 250
    assert mock_client.models.embed_content.call_count == 3


# -------------------------
# PDF Loader Edge Cases
# -------------------------

def test_extract_text_corrupted_pdf_raises_value_error(tmp_path):
    bad_pdf = tmp_path / "corrupted.pdf"
    bad_pdf.write_bytes(b"definitely not a valid pdf")

    with pytest.raises(ValueError, match="corrupted or cannot be read"):
        extract_text_from_pdf(str(bad_pdf))


# -------------------------
# Chroma Store & Real Ephemeral Integration
# -------------------------

def test_add_chunks_empty_and_mismatched_lengths():
    mock_collection = MagicMock()
    with patch("vectorstore.chroma_store.get_collection", return_value=mock_collection):
        assert add_chunks([], [], []) is mock_collection
        mock_collection.add.assert_not_called()

        with pytest.raises(ValueError, match="same length"):
            add_chunks([{"text": "a"}], [[0.1]], [])


def test_end_to_end_ingest_retrieve_list_delete_with_ephemeral_chroma(tmp_path):
    ephemeral_client = chromadb.EphemeralClient()
    collection_name = f"test_col_{uuid.uuid4().hex}"
    test_collection = ephemeral_client.get_or_create_collection(
        name=collection_name,
        embedding_function=None,
    )

    pdf_a = tmp_path / "alpha.pdf"
    pdf_b = tmp_path / "beta.pdf"
    pdf_a.write_bytes(b"%PDF-1.4 alpha bytes")
    pdf_b.write_bytes(b"%PDF-1.4 beta bytes")

    def fake_extract(path):
        if "alpha" in path:
            return [{"page_number": 1, "text": "Alpha financial report revenue is 50M."}]
        return [{"page_number": 1, "text": "Beta engineering roadmap launches in Q4."}]

    def fake_embed_chunks(chunks):
        return [[1.0, 0.0, 0.0] if "Alpha" in c["text"] else [0.0, 1.0, 0.0] for c in chunks]

    with patch("vectorstore.chroma_store.get_collection", return_value=test_collection), patch(
        "retrieval.retriever.get_collection", return_value=test_collection
    ), patch("pipeline.ingest.extract_text_from_pdf", side_effect=fake_extract), patch(
        "pipeline.ingest.embed_chunks", side_effect=fake_embed_chunks
    ):
        doc_a = ingest_pdf(str(pdf_a), filename="alpha.pdf")
        doc_a_dup = ingest_pdf(str(pdf_a), filename="alpha.pdf")
        doc_b = ingest_pdf(str(pdf_b), filename="beta.pdf")

        # SHA-256 dedup returns same ID
        assert doc_a == doc_a_dup
        assert doc_a != doc_b

        docs = list_documents()
        assert {d["document_id"] for d in docs} == {doc_a, doc_b}

        # Isolated single-doc retrieval
        with patch("retrieval.retriever.embed_query", return_value=[1.0, 0.0, 0.0]):
            res_a = retrieve("revenue", doc_a, n_results=1, max_distance=2.0)
            assert len(res_a) == 1
            assert "Alpha" in res_a[0]["text"]

        # Multi-doc retrieval
        with patch("retrieval.retriever.embed_query", return_value=[0.5, 0.5, 0.0]):
            res_both = retrieve("summary", [doc_a, doc_b], n_results=2, max_distance=2.0)
            assert {r["document_id"] for r in res_both} == {doc_a, doc_b}

        # Delete doc_a leaves doc_b intact
        assert delete_document(doc_a) is True
        assert delete_document(doc_a) is False
        remaining = list_documents()
        assert [d["document_id"] for d in remaining] == [doc_b]


# -------------------------
# Retriever Edge Cases
# -------------------------

def test_retrieve_empty_inputs_return_empty_without_querying():
    with patch("retrieval.retriever.embed_query") as mock_embed:
        assert retrieve("   ", "doc-1") == []
        assert retrieve("hello", "") == []
        assert retrieve("hello", []) == []
        assert retrieve("hello", ["", None]) == []
    mock_embed.assert_not_called()


def test_retrieve_handles_empty_nested_chroma_response():
    mock_collection = MagicMock()
    mock_collection.query.return_value = {"documents": [], "metadatas": [], "distances": []}

    with patch("retrieval.retriever.embed_query", return_value=[0.1]), patch(
        "retrieval.retriever.get_collection", return_value=mock_collection
    ):
        assert retrieve("hello", "doc-1") == []


# -------------------------
# Generator Edge Cases
# -------------------------

def test_generator_handles_malformed_history_and_none_text():
    mock_client = MagicMock()
    mock_client.models.generate_content.return_value = MagicMock(text=None)

    bad_history = ["not-a-dict", None, {"role": "user", "content": 123}, {"role": "user", "content": "  valid  "}]
    with patch("generation.generator.get_gemini_client", return_value=mock_client):
        ans = generate_answer("Q?", [{"page_number": 1, "text": "ctx"}], history=bad_history)
        rewritten = rewrite_query_with_history("Follow up", bad_history)

    assert ans == ""
    assert rewritten == "Follow up"


# -------------------------
# Flask Route Edge Cases
# -------------------------

def test_ask_and_stream_reject_non_dict_json_and_empty_doc_list():
    client = app.test_client()

    for endpoint in ("/ask", "/ask/stream"):
        resp_list = client.post(endpoint, json=[1, 2, 3])
        assert resp_list.status_code == 400
        assert resp_list.get_json()["error"] == "No question provided"

        resp_empty_docs = client.post(
            endpoint,
            json={"question": "Hello?", "document_ids": [" ", ""]},
        )
        assert resp_empty_docs.status_code == 400
        assert resp_empty_docs.get_json()["error"] == "No document selected"


def test_upload_accepts_uppercase_pdf_and_cleans_up_on_value_error():
    client = app.test_client()

    with patch("app.ingest_pdf", side_effect=ValueError("This PDF contains no extractable text.")):
        resp = client.post(
            "/upload",
            data={"file": (io.BytesIO(b"%PDF-1.4"), "SCAN.PDF")},
            content_type="multipart/form-data",
        )

    assert resp.status_code == 202
    job_id = resp.get_json()["job_id"]
    deadline = time.time() + 5
    job = {}
    while time.time() < deadline:
        job = client.get(f"/jobs/{job_id}").get_json()
        if job["status"] in ("completed", "failed"):
            break
        time.sleep(0.02)
    assert job["status"] == "failed"
    assert "no extractable text" in job["error"]


def test_ask_stream_handles_generation_runtime_error_gracefully():
    client = app.test_client()
    chunks = [{"text": "ctx", "page_number": 1, "chunk_number": 1}]

    with patch("app.retrieve", return_value=chunks), patch(
        "app.generate_answer_stream", side_effect=RuntimeError("Quota exceeded")
    ):
        resp = client.post(
            "/ask/stream",
            json={"question": "Hello?", "document_id": "doc-1"},
        )
        body = resp.get_data(as_text=True)

    events = [
        json.loads(line.replace("data: ", ""))
        for line in body.strip().split("\n\n")
        if line.startswith("data: ")
    ]
    assert events[-1] == {"type": "error", "error": "Quota exceeded"}
