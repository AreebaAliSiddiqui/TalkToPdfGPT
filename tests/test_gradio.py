import sys
from unittest.mock import MagicMock, patch

# Allow testing gradio_app logic even in minimal environments without gradio installed
if "gradio" not in sys.modules:
    sys.modules["gradio"] = MagicMock()

from gradio_app import MAX_PDF_SIZE, answer_question, process_pdf


def test_gradio_process_pdf_validation_and_errors(tmp_path):
    assert process_pdf(None) == ("Please upload a PDF first.", None, [])
    assert process_pdf("notes.txt") == ("Only PDF files are supported.", None, [])

    big_pdf = tmp_path / "big.pdf"
    big_pdf.write_bytes(b"0" * (MAX_PDF_SIZE + 1))
    assert process_pdf(str(big_pdf)) == ("PDF exceeds the 10 MB size limit.", None, [])

    small_pdf = tmp_path / "small.pdf"
    small_pdf.write_bytes(b"%PDF-1.4")

    with patch("gradio_app.ingest_pdf", side_effect=ValueError("Corrupted PDF")):
        assert process_pdf(str(small_pdf)) == ("Corrupted PDF", None, [])

    with patch("gradio_app.ingest_pdf", side_effect=RuntimeError("Service down")):
        assert process_pdf(str(small_pdf)) == ("Service down", None, [])

    with patch("gradio_app.ingest_pdf", side_effect=Exception("boom")):
        msg, doc_id, hist = process_pdf(str(small_pdf))
        assert "Something went wrong" in msg
        assert doc_id is None
        assert hist == []


def test_gradio_process_pdf_success(tmp_path):
    pdf = tmp_path / "doc.pdf"
    pdf.write_bytes(b"%PDF-1.4")

    with patch("gradio_app.ingest_pdf", return_value="doc-99") as mock_ingest:
        msg, doc_id, hist = process_pdf(str(pdf))

    mock_ingest.assert_called_once_with(str(pdf), filename="doc.pdf")
    assert "successfully" in msg
    assert doc_id == "doc-99"
    assert hist == []


def test_gradio_answer_question_validation_and_fallback():
    results = list(answer_question("Hello?", None, []))
    assert results == [("Please upload and process a PDF first.", "", [])]

    results = list(answer_question("   ", "doc-1", []))
    assert results == [("Please enter a question.", "", [])]

    with patch("gradio_app.retrieve", return_value=[]):
        results = list(answer_question("Unknown?", "doc-1", []))
    assert results == [
        ("Your question doesn't seem to be answered by the active PDF.", "", [])
    ]


def test_gradio_answer_question_streams_and_updates_history():
    chunks = [{"text": "Revenue was $5M.", "page_number": 2, "chunk_number": 1}]
    history = [{"role": "user", "content": "What is this?"}, {"role": "assistant", "content": "A report."}]

    with patch("gradio_app.rewrite_query_with_history", return_value="What was Q1 revenue?") as mock_rw, patch(
        "gradio_app.retrieve", return_value=chunks
    ) as mock_ret, patch(
        "gradio_app.generate_answer_stream", return_value=iter(["Revenue ", "was $5M."])
    ):
        yields = list(answer_question("How much was it?", "doc-1", history))

    mock_rw.assert_called_once_with("How much was it?", history)
    mock_ret.assert_called_once_with("What was Q1 revenue?", "doc-1")

    assert yields[0][0] == "Revenue "
    assert yields[1][0] == "Revenue was $5M."
    final_ans, final_sources, final_history = yields[-1]
    assert final_ans == "Revenue was $5M."
    assert "Page 2, chunk 1" in final_sources
    assert len(final_history) == 4
    assert final_history[-2:] == [
        {"role": "user", "content": "How much was it?"},
        {"role": "assistant", "content": "Revenue was $5M."},
    ]


def test_gradio_answer_question_handles_runtime_error():
    with patch("gradio_app.retrieve", side_effect=RuntimeError("Chroma unavailable")):
        yields = list(answer_question("Q?", "doc-1", []))
    assert yields == [("Unable to process your question: Chroma unavailable", "", [])]
