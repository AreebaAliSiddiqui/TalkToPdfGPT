from unittest.mock import MagicMock, patch

from app import app
from generation.generator import (
    _build_generation_prompt,
    detect_query_language,
    is_cross_lingual_query,
    rewrite_query_with_history,
)
from retrieval.retriever import bm25_rank_chunks


def test_detect_query_language_and_cross_lingual_flag():
    assert detect_query_language("2025 میں کمپنی کی آمدنی کیا تھی؟") == "Urdu"
    assert detect_query_language("ما هي إيرادات الشركة في عام 2025؟") == "Arabic"
    assert detect_query_language("¿Cuál fue el ingreso anual en 2025?") == "Spanish"
    assert detect_query_language("Cual fue el ingreso anual para la empresa?") == "Spanish"
    assert detect_query_language("Quel est le chiffre d'affaires annuel ?") == "French"
    assert detect_query_language("Quel est le revenu annuel de la societe?") == "French"
    assert detect_query_language("Wie hoch war der Umsatz im Jahr 2025?") == "German"
    assert detect_query_language("Qual foi a receita anual da empresa?") == "Portuguese"

    # Mixed Urdu + English without Urdu-specific characters should not force Arabic
    mixed = "What was the آمدنی in 2025?"
    assert detect_query_language(mixed) == "Arabic/Urdu"
    assert is_cross_lingual_query(mixed) is True

    # Ordinary English should not be misclassified
    assert detect_query_language("What was the annual revenue in 2025?") is None
    assert detect_query_language("What is the status of the document and resume?") is None
    assert is_cross_lingual_query("What was the annual revenue in 2025?") is False


def test_same_language_query_skips_translation_without_history():
    with patch("generation.generator.get_gemini_client") as mock_get_client:
        result = rewrite_query_with_history("What was the revenue in 2025?", history=None)
    assert result == "What was the revenue in 2025?"
    mock_get_client.assert_not_called()


def test_non_english_query_translated_for_retrieval():
    mock_client = MagicMock()
    mock_client.models.generate_content.return_value = MagicMock(text="annual revenue 2025")
    urdu_query = "2025 میں سالانہ آمدنی کیا تھی؟"

    with patch("generation.generator.get_gemini_client", return_value=mock_client):
        rewritten = rewrite_query_with_history(urdu_query, history=None)

    assert rewritten == "annual revenue 2025"
    call_prompt = mock_client.models.generate_content.call_args.kwargs["contents"]
    assert "Urdu" in call_prompt


def test_english_query_translated_for_non_english_document():
    mock_client = MagicMock()
    mock_client.models.generate_content.return_value = MagicMock(
        text="2025 میں سالانہ آمدنی"
    )

    with patch("generation.generator.get_gemini_client", return_value=mock_client):
        rewritten = rewrite_query_with_history(
            "What was the annual revenue in 2025?",
            history=None,
            target_language="Urdu",
        )

    assert rewritten == "2025 میں سالانہ آمدنی"
    call_prompt = mock_client.models.generate_content.call_args.kwargs["contents"]
    assert "Translate it into a concise Urdu search query" in call_prompt


def test_translation_failure_falls_back_gracefully():
    mock_client = MagicMock()
    mock_client.models.generate_content.side_effect = RuntimeError("API timeout")
    spanish_query = "¿Cuál fue el ingreso anual?"

    with patch("generation.generator.get_gemini_client", return_value=mock_client):
        fallback = rewrite_query_with_history(spanish_query, history=None)

    assert fallback == spanish_query


def test_mixed_urdu_english_prompt_does_not_force_arabic():
    chunks = [{"text": "Annual revenue was $18.4M.", "page_number": 2, "chunk_number": 1}]
    prompt = _build_generation_prompt("What was the آمدنی in 2025?", chunks)
    assert "Respond in Arabic" not in prompt
    assert "Respond in the exact same language as the USER QUESTION" in prompt


def test_generation_prompt_preserves_query_language_and_original_quotes():
    chunks = [
        {
            "text": "Annual recurring revenue reached $18.4 million in 2025.",
            "page_number": 2,
            "chunk_number": 1,
            "document_id": "doc-1",
            "filename": "report.pdf",
        }
    ]
    history = [
        {"role": "user", "content": "Tell me about the company overview."},
        {"role": "assistant", "content": "Acme Robotics was founded in 2021."},
    ]
    urdu_query = "2025 میں سالانہ آمدنی کیا تھی؟"

    prompt = _build_generation_prompt(urdu_query, chunks, history=history)

    assert "Respond in Urdu (matching the language of the USER QUESTION)" in prompt
    assert "regardless of the language of the PDF CONTEXT or CONVERSATION HISTORY" in prompt
    assert "preserve the original-language quotation from the PDF context" in prompt
    assert "Annual recurring revenue reached $18.4 million in 2025." in prompt


def test_bm25_unicode_tokenization_supports_non_latin_scripts():
    docs = [
        "کمپنی کی سالانہ آمدنی 2025 میں 18 ملین ڈالر تھی۔",
        "دفتر کا پتہ لاہور میں واقع ہے۔",
    ]
    metas = [
        {"document_id": "doc-ur", "page_number": 1, "chunk_number": 1},
        {"document_id": "doc-ur", "page_number": 2, "chunk_number": 1},
    ]
    ranked = bm25_rank_chunks("سالانہ آمدنی", docs, metas)
    assert len(ranked) == 1
    assert ranked[0][0] == ("doc-ur", 1, 1)


def test_ask_endpoint_english_pdf_urdu_query_preserves_citations():
    english_chunk = {
        "text": "Annual recurring revenue reached $18.4 million in 2025.",
        "page_number": 2,
        "chunk_number": 3,
        "document_id": "doc-en-1",
        "filename": "annual_report.pdf",
        "distance": 0.25,
    }
    urdu_answer = '2025 میں سالانہ آمدنی $18.4 ملین تھی [1] ("Annual recurring revenue reached $18.4 million in 2025.", صفحہ 2)۔'

    app.config["TESTING"] = True
    with (
        patch("app.get_document_chunks", return_value=[english_chunk]),
        patch("app.rewrite_query_with_history", return_value="annual recurring revenue 2025") as mock_rw,
        patch("app.retrieve", return_value=[english_chunk]) as mock_ret,
        patch("app.generate_answer", return_value=urdu_answer),
    ):
        with app.test_client() as client:
            resp = client.post(
                "/ask",
                json={
                    "question": "2025 میں سالانہ آمدنی کیا تھی؟",
                    "document_id": "doc-en-1",
                },
            )

    assert resp.status_code == 200
    data = resp.get_json()
    mock_rw.assert_called_once()
    mock_ret.assert_called_once_with("annual recurring revenue 2025", "doc-en-1")
    assert data["answer"] == urdu_answer
    assert data["sources"][0]["snippet"] == english_chunk["text"]
    assert data["sources"][0]["page_number"] == 2
    assert data["sources"][0]["chunk_number"] == 3


def test_ask_endpoint_spanish_pdf_english_query_bidirectional():
    spanish_chunk = {
        "text": "Los ingresos anuales recurrentes alcanzaron 18,4 millones de dólares en 2025.",
        "page_number": 4,
        "chunk_number": 2,
        "document_id": "doc-es-1",
        "filename": "informe.pdf",
        "distance": 0.22,
    }
    english_answer = 'Annual recurring revenue reached $18.4 million in 2025 [1] ("Los ingresos anuales recurrentes...", page 4).'

    app.config["TESTING"] = True
    with (
        patch("app.get_document_chunks", return_value=[spanish_chunk]),
        patch("app.rewrite_query_with_history", return_value="ingresos anuales recurrentes 2025") as mock_rw,
        patch("app.retrieve", return_value=[spanish_chunk]) as mock_ret,
        patch("app.generate_answer", return_value=english_answer) as mock_gen,
    ):
        with app.test_client() as client:
            resp = client.post(
                "/ask",
                json={
                    "question": "What was the annual recurring revenue in 2025?",
                    "document_id": "doc-es-1",
                },
            )

    assert resp.status_code == 200
    data = resp.get_json()
    mock_rw.assert_called_once_with(
        "What was the annual recurring revenue in 2025?", [], target_language="Spanish"
    )
    mock_ret.assert_called_once_with("ingresos anuales recurrentes 2025", "doc-es-1")
    # Original English question is preserved for answer generation
    assert mock_gen.call_args.args[0] == "What was the annual recurring revenue in 2025?"
    assert data["sources"][0]["snippet"] == spanish_chunk["text"]
    assert data["sources"][0]["page_number"] == 4


def test_ask_stream_endpoint_cross_language_behavior():
    english_chunk = {
        "text": "All customer PDFs are encrypted at rest using AES-256.",
        "page_number": 3,
        "chunk_number": 1,
        "document_id": "doc-sec-1",
        "filename": "security.pdf",
        "distance": 0.2,
    }

    app.config["TESTING"] = True
    with (
        patch("app.get_document_chunks", return_value=[english_chunk]),
        patch("app.rewrite_query_with_history", return_value="customer PDFs encryption at rest") as mock_rw,
        patch("app.retrieve", return_value=[english_chunk]) as mock_ret,
        patch("app.generate_answer_stream", return_value=iter(["تمام کسٹمر پی ڈی ایف ", "AES-256 سے محفوظ ہیں [1]۔"])),
    ):
        with app.test_client() as client:
            resp = client.post(
                "/ask/stream",
                json={
                    "question": "کسٹمر پی ڈی ایف کو کیسے محفوظ کیا جاتا ہے؟",
                    "document_id": "doc-sec-1",
                },
            )

    assert resp.status_code == 200
    body = resp.get_data(as_text=True)
    mock_rw.assert_called_once()
    mock_ret.assert_called_once_with("customer PDFs encryption at rest", "doc-sec-1")
    assert "All customer PDFs are encrypted at rest using AES-256." in body
    assert "AES-256" in body
