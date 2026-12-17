import json
from unittest.mock import MagicMock, patch

from app import app
from generation.generator import generate_answer_stream, rewrite_query_with_history
from ingestion.pdf_loader import extract_text_from_pdf
from retrieval.retriever import retrieve
from vectorstore.chroma_store import delete_document, list_documents


def test_retrieve_filters_out_high_distance_chunks():
    mock_collection = MagicMock()
    mock_collection.query.return_value = {
        "documents": [["relevant chunk", "irrelevant chunk"]],
        "metadatas": [[
            {"page_number": 1, "chunk_number": 1, "document_id": "doc-1", "filename": "a.pdf"},
            {"page_number": 2, "chunk_number": 1, "document_id": "doc-1", "filename": "a.pdf"},
        ]],
        "distances": [[0.42, 1.85]],
    }

    with patch("retrieval.retriever.embed_query", return_value=[0.1, 0.2]), patch(
        "retrieval.retriever.get_collection", return_value=mock_collection
    ):
        results = retrieve("test query", "doc-1", max_distance=1.1)

    assert len(results) == 1
    assert results[0]["text"] == "relevant chunk"
    assert results[0]["filename"] == "a.pdf"


def test_retrieve_supports_multiple_document_ids():
    mock_collection = MagicMock()
    mock_collection.query.return_value = {
        "documents": [[]],
        "metadatas": [[]],
        "distances": [[]],
    }

    with patch("retrieval.retriever.embed_query", return_value=[0.1, 0.2]), patch(
        "retrieval.retriever.get_collection", return_value=mock_collection
    ):
        retrieve("query", ["doc-1", "doc-2"])

    call_kwargs = mock_collection.query.call_args.kwargs
    assert call_kwargs["where"] == {"document_id": {"$in": ["doc-1", "doc-2"]}}


def test_rewrite_query_with_history_uses_gemini_and_falls_back():
    mock_client = MagicMock()
    mock_client.models.generate_content.return_value = MagicMock(
        text="What is the revenue growth in Q3?"
    )

    history = [
        {"role": "user", "content": "Tell me about Q3 revenue."},
        {"role": "assistant", "content": "Q3 revenue was $10M."},
    ]

    with patch("generation.generator.get_gemini_client", return_value=mock_client):
        rewritten = rewrite_query_with_history("What about its growth?", history)

    assert rewritten == "What is the revenue growth in Q3?"

    # Falls back cleanly on SDK error
    mock_client.models.generate_content.side_effect = Exception("boom")
    with patch("generation.generator.get_gemini_client", return_value=mock_client):
        fallback = rewrite_query_with_history("What about its growth?", history)

    assert fallback == "What about its growth?"


def test_generate_answer_stream_yields_tokens():
    mock_client = MagicMock()
    mock_client.models.generate_content_stream.return_value = [
        MagicMock(text="Hello "),
        MagicMock(text="world!"),
    ]

    with patch("generation.generator.get_gemini_client", return_value=mock_client):
        tokens = list(
            generate_answer_stream(
                "Say hi",
                [{"page_number": 1, "text": "Hello world!"}],
            )
        )

    assert tokens == ["Hello ", "world!"]


def test_list_and_delete_documents():
    mock_collection = MagicMock()
    mock_collection.get.return_value = {
        "ids": ["id1", "id2"],
        "metadatas": [
            {
                "document_id": "doc-1",
                "filename": "report.pdf",
                "page_number": 1,
                "uploaded_at": "2026-01-01T00:00:00Z",
            },
            {
                "document_id": "doc-1",
                "filename": "report.pdf",
                "page_number": 2,
                "uploaded_at": "2026-01-01T00:00:00Z",
            },
        ],
    }

    with patch("vectorstore.chroma_store.get_collection", return_value=mock_collection):
        docs = list_documents()
        assert len(docs) == 1
        assert docs[0]["document_id"] == "doc-1"
        assert docs[0]["page_count"] == 2
        assert docs[0]["chunk_count"] == 2

        assert delete_document("doc-1") is True
        mock_collection.delete.assert_called_once_with(where={"document_id": "doc-1"})


def test_documents_endpoints():
    client = app.test_client()

    with patch("app.list_documents", return_value=[{"document_id": "d1", "filename": "a.pdf"}]):
        resp = client.get("/documents")
        assert resp.status_code == 200
        assert resp.get_json()["documents"] == [{"document_id": "d1", "filename": "a.pdf"}]

    with patch("app.delete_document", return_value=True):
        resp = client.delete("/documents/d1")
        assert resp.status_code == 200

    with patch("app.delete_document", return_value=False):
        resp = client.delete("/documents/missing")
        assert resp.status_code == 404


def test_ask_stream_endpoint():
    client = app.test_client()
    chunks = [
        {"text": "Answer text", "page_number": 3, "chunk_number": 1, "filename": "guide.pdf"}
    ]

    with patch("app.retrieve", return_value=chunks), patch(
        "app.generate_answer_stream", return_value=iter(["Part 1 ", "Part 2"])
    ):
        resp = client.post(
            "/ask/stream",
            json={"question": "What is it?", "document_ids": ["doc-1"]},
        )
        assert resp.status_code == 200
        body = resp.get_data(as_text=True)
    events = [
        json.loads(line.replace("data: ", ""))
        for line in body.strip().split("\n\n")
        if line.startswith("data: ")
    ]
    assert events[0]["type"] == "sources"
    assert events[0]["sources"][0]["page_number"] == 3
    assert events[1] == {"type": "token", "text": "Part 1 "}
    assert events[2] == {"type": "token", "text": "Part 2"}
    assert events[3]["type"] == "done"
    assert "groundedness" in events[3]


def test_pdf_loader_triggers_ocr_when_page_text_is_empty():
    fake_page = MagicMock()
    fake_page.extract_text.return_value = "   "
    fake_reader = MagicMock()
    fake_reader.pages = [fake_page]

    with patch("ingestion.pdf_loader.PdfReader", return_value=fake_reader), patch(
        "ingestion.pdf_loader._ocr_page", return_value="Scanned text"
    ) as mock_ocr:
        pages = extract_text_from_pdf("scanned.pdf")

    mock_ocr.assert_called_once_with("scanned.pdf", 0)
    assert pages == [{"page_number": 1, "text": "Scanned text"}]
