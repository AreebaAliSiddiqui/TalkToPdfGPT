from unittest.mock import MagicMock, patch

import pytest

from config import MAX_HISTORY_TURNS
from generation.generator import _build_generation_prompt, _format_history, generate_answer_stream
from ingestion.pdf_loader import _ocr_page, extract_text_from_pdf
from pipeline.ingest import calculate_file_hash, ingest_pdf
from vectorstore.chroma_store import find_document_by_hash


def test_calculate_file_hash_is_deterministic(tmp_path):
    f1 = tmp_path / "a.pdf"
    f2 = tmp_path / "b.pdf"
    f1.write_bytes(b"identical-bytes")
    f2.write_bytes(b"identical-bytes")
    assert calculate_file_hash(str(f1)) == calculate_file_hash(str(f2))


def test_ingest_pdf_raises_value_error_when_no_text(tmp_path):
    pdf = tmp_path / "blank.pdf"
    pdf.write_bytes(b"%PDF-1.4")

    with patch("pipeline.ingest.find_document_by_hash", return_value=None), patch(
        "pipeline.ingest.extract_text_from_pdf",
        return_value=[{"page_number": 1, "text": ""}],
    ):
        with pytest.raises(ValueError, match="no extractable text"):
            ingest_pdf(str(pdf))


def test_pdf_loader_mixed_pages_and_ocr_fallback():
    page_with_text = MagicMock()
    page_with_text.extract_text.return_value = "Page 1 content"
    blank_page = MagicMock()
    blank_page.extract_text.return_value = ""

    fake_reader = MagicMock()
    fake_reader.pages = [page_with_text, blank_page]

    with patch("ingestion.pdf_loader.PdfReader", return_value=fake_reader), patch(
        "ingestion.pdf_loader._ocr_page", return_value="OCR Page 2"
    ) as mock_ocr:
        pages = extract_text_from_pdf("mixed.pdf")

    mock_ocr.assert_called_once_with("mixed.pdf", 1)
    assert pages == [
        {"page_number": 1, "text": "Page 1 content"},
        {"page_number": 2, "text": "OCR Page 2"},
    ]


def test_ocr_page_returns_empty_when_optional_deps_missing():
    with patch.dict("sys.modules", {"fitz": None}):
        assert _ocr_page("any.pdf", 0) == ""


def test_format_history_respects_max_turns():
    history = [
        {"role": "user" if i % 2 == 0 else "assistant", "content": f"msg-{i}"}
        for i in range(MAX_HISTORY_TURNS + 4)
    ]
    formatted = _format_history(history)
    assert "msg-0" not in formatted
    assert f"msg-{MAX_HISTORY_TURNS + 3}" in formatted


def test_build_generation_prompt_includes_filename_and_history():
    chunks = [{"page_number": 4, "text": "Key finding.", "filename": "study.pdf"}]
    history = [{"role": "user", "content": "Hi"}]
    prompt = _build_generation_prompt("Explain it", chunks, history=history)
    assert "[1] (study.pdf, Page 4):" in prompt
    assert "CONVERSATION HISTORY:" in prompt
    assert "USER QUESTION:\nExplain it" in prompt


def test_generate_answer_stream_wraps_sdk_error():
    mock_client = MagicMock()
    mock_client.models.generate_content_stream.side_effect = Exception("stream fail")

    with patch("generation.generator.get_gemini_client", return_value=mock_client):
        with pytest.raises(RuntimeError, match="AI generation service"):
            list(generate_answer_stream("Q?", [{"page_number": 1, "text": "ctx"}]))


def test_find_document_by_hash_found_and_not_found():
    mock_collection = MagicMock()
    mock_collection.get.return_value = {"metadatas": []}

    with patch("vectorstore.chroma_store.get_collection", return_value=mock_collection):
        assert find_document_by_hash("missing") is None

        mock_collection.get.return_value = {"metadatas": [{"document_id": "doc-xyz"}]}
        assert find_document_by_hash("present") == "doc-xyz"
