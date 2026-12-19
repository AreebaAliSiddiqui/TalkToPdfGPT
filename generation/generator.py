import json
import logging
import re

from config import GEMINI_GENERATION_MODEL, MAX_HISTORY_TURNS, get_gemini_client
from generation.usage import record_usage

logger = logging.getLogger(__name__)

PERSONA_INSTRUCTIONS = {
    "general": "Provide clear, accurate, concise answers.",
    "research": (
        "Adopt a rigorous Research Analyst tone: highlight methodology, evidence, "
        "quantitative metrics, and limitations stated in the text."
    ),
    "legal": (
        "Adopt a Legal Reviewer tone: surface obligations, liabilities, edge-case "
        "clauses, deadlines, and potential risks with exact page citations."
    ),
    "tutor": (
        "Adopt a patient Study Tutor tone: explain concepts step by step in plain "
        "language using examples from the document."
    ),
    "json": (
        "Return ONLY valid JSON conforming to the requested schema (or a clean "
        "structured JSON object) using only facts from the PDF context."
    ),
}

_CITATION_RE = re.compile(r"\[(\d+)\]")

_URDU_CHARS_RE = re.compile(r"[ٹڈڑںہھئےگچپژک]")
_ARABIC_SPECIFIC_RE = re.compile(r"[ةىأإ]")
_ARABIC_SCRIPT_RE = re.compile(r"[\u0600-\u06FF]")
_DEVANAGARI_RE = re.compile(r"[\u0900-\u097F]")
_CJK_RE = re.compile(r"[\u4E00-\u9FFF]")
_JAPANESE_RE = re.compile(r"[\u3040-\u30FF]")
_KOREAN_RE = re.compile(r"[\uAC00-\uD7AF]")
_CYRILLIC_RE = re.compile(r"[\u0400-\u04FF]")

_LATIN_LANGUAGE_MARKERS = {
    "Spanish": {
        "qué", "que", "cómo", "como", "cuál", "cual", "dónde", "donde",
        "cuándo", "cuando", "para", "sobre", "cuánto", "cuántos", "fue",
        "el", "la", "los", "las", "del", "una", "empresa", "documento",
        "en", "al", "pero", "este", "esta", "entre",
    },
    "French": {
        "quel", "quelle", "quels", "quelles", "comment", "pourquoi", "dans",
        "avec", "est-ce", "résumé", "est", "les", "des", "qui", "que",
        "du", "une", "societe", "société", "revenu", "annuel",
    },
    "German": {
        "wie", "warum", "welche", "welcher", "welches", "über", "und", "ist",
        "dokument", "der", "das", "im", "ein", "eine", "jahr", "hoch",
        "umsatz", "wurde", "nicht", "für",
    },
    "Portuguese": {
        "não", "nao", "como", "qual", "quais", "onde", "quando", "sobre",
        "para", "foi", "da", "do", "em", "uma", "receita", "empresa",
        "documento", "anual",
    },
}


def detect_query_language(query: str) -> str | None:
    """
    Lightweight heuristic to detect non-English query languages without external dependencies.
    Returns the language name (e.g., 'Urdu', 'Spanish', 'Arabic/Urdu') or None if English/undetermined.
    """
    text = (query or "").strip()
    if not text:
        return None

    if _JAPANESE_RE.search(text):
        return "Japanese"
    if _KOREAN_RE.search(text):
        return "Korean"
    if _CJK_RE.search(text):
        return "Chinese"
    if _DEVANAGARI_RE.search(text):
        return "Hindi"
    if _CYRILLIC_RE.search(text):
        return "Russian"
    if _ARABIC_SCRIPT_RE.search(text):
        if _URDU_CHARS_RE.search(text):
            return "Urdu"
        if _ARABIC_SPECIFIC_RE.search(text):
            return "Arabic"
        return "Arabic/Urdu"

    if any(ch in text for ch in "¿¡ñ"):
        return "Spanish"
    if any(ch in text for ch in "äöüßÄÖÜ"):
        return "German"
    if any(ch in text for ch in "ãõÃÕ"):
        return "Portuguese"
    if any(ch in text for ch in "œæçŒÆÇ"):
        return "French"

    words = set(re.findall(r"[^\W\d_]+(?:-[^\W\d_]+)*", text.lower()))
    for lang, markers in _LATIN_LANGUAGE_MARKERS.items():
        if len(words & markers) >= 2:
            return lang

    return None


def is_cross_lingual_query(query: str) -> bool:
    """Return True when the query appears to be in a non-English language."""
    return detect_query_language(query) is not None


def _format_history(history):
    if not history:
        return ""

    recent = history[-MAX_HISTORY_TURNS:]
    lines = []
    for turn in recent:
        if not isinstance(turn, dict):
            continue
        role = "User" if turn.get("role") == "user" else "Assistant"
        content = turn.get("content")
        if isinstance(content, str) and content.strip():
            lines.append(f"{role}: {content.strip()}")
    return "\n".join(lines)


def rewrite_query_with_history(query, history=None, target_language=None):
    """
    Rewrite a follow-up or cross-language question into a standalone search query
    in the target document language (defaulting to English) for PDF retrieval.
    Falls back to the original query if neither history nor cross-language
    translation is needed, or if rewriting fails.
    """
    formatted_history = _format_history(history)
    detected_lang = detect_query_language(query)
    target_lang = target_language or "English"
    needs_translation = (
        (detected_lang is not None and detected_lang != target_lang)
        or (target_language is not None and target_language != "English" and detected_lang != target_language)
    )
    if not formatted_history and not needs_translation:
        return query

    client = get_gemini_client()
    history_block = (
        f"CONVERSATION HISTORY:\n{formatted_history}\n\n"
        if formatted_history
        else ""
    )
    if needs_translation:
        source_desc = (
            "an Arabic-script language (such as Urdu or Arabic)"
            if detected_lang == "Arabic/Urdu"
            else (detected_lang or "English")
        )
        lang_instruction = (
            f"The question is in {source_desc}. Translate it into a concise {target_lang} "
            "search query for looking up passages in a PDF document, preserving any proper nouns or numbers. "
        )
    else:
        lang_instruction = (
            "for looking up passages in a PDF document. Resolve pronouns or references using the conversation history. "
        )
    prompt = (
        "Rewrite the latest user question into a concise standalone search query "
        f"{lang_instruction}Return ONLY the rewritten query text.\n\n"
        f"{history_block}"
        f"LATEST QUESTION:\n{query}"
    )

    try:
        response = client.models.generate_content(
            model=GEMINI_GENERATION_MODEL,
            contents=prompt,
        )
        record_usage("rewrite_query", getattr(response, "usage_metadata", None), GEMINI_GENERATION_MODEL)
        rewritten = (response.text or "").strip()
        return rewritten or query
    except Exception:
        logger.warning("Query rewriting failed; using original query", exc_info=True)
        return query


def _build_generation_prompt(
    query,
    retrieved_chunks,
    history=None,
    persona="general",
    compare_mode=False,
    json_schema=None,
):
    context_parts = []
    for idx, chunk in enumerate(retrieved_chunks, start=1):
        filename = chunk.get("filename")
        prefix = f"{filename}, " if filename else ""
        context_parts.append(
            f"[{idx}] ({prefix}Page {chunk['page_number']}):\n{chunk['text']}"
        )

    context = "\n\n".join(context_parts)
    formatted_history = _format_history(history)
    history_section = (
        f"\nCONVERSATION HISTORY:\n{formatted_history}\n"
        if formatted_history
        else ""
    )

    persona_key = persona if persona in PERSONA_INSTRUCTIONS else "general"
    persona_instruction = PERSONA_INSTRUCTIONS[persona_key]

    compare_instruction = ""
    if compare_mode:
        compare_instruction = (
            "\nCOMPARE MODE ENABLED:\n"
            "Compare the selected documents side by side. Organize your response into:\n"
            "1. **Agreements / Shared Points**\n"
            "2. **Key Differences**\n"
            "3. **Contradictions or Conflicts** (if any)\n"
            "Include a Markdown comparison table when helpful.\n"
        )

    schema_instruction = ""
    if persona_key == "json" and json_schema:
        schema_instruction = f"\nTARGET JSON SCHEMA:\n{json_schema}\n"

    detected_lang = detect_query_language(query)
    if detected_lang and detected_lang != "Arabic/Urdu":
        language_instruction = (
            f"Respond in {detected_lang} (matching the language of the USER QUESTION), "
            "regardless of the language of the PDF CONTEXT or CONVERSATION HISTORY.\n"
        )
    else:
        language_instruction = (
            "Respond in the exact same language as the USER QUESTION, "
            "regardless of the language of the PDF CONTEXT or CONVERSATION HISTORY.\n"
        )

    return f"""
You are Talk to PDF GPT.
{persona_instruction}

Answer the user's question using ONLY the provided PDF context.
Use the conversation history only to understand follow-up references.
{language_instruction}When quoting passages from the PDF, preserve the original-language quotation from the PDF context.

If the answer cannot be found in the provided context,
say that the information was not found in the PDF.

Cite sources inline using bracketed numbers like [1], [2] matching the context blocks,
and mention the relevant page number when possible.
If the user asks for tabular data, format it as a clean Markdown table.
{compare_instruction}{schema_instruction}{history_section}
PDF CONTEXT:
{context}

USER QUESTION:
{query}
"""


def compute_groundedness(retrieved_chunks, answer_text=""):
    """
    Compute a lightweight groundedness score (0-100) and level (High/Medium/Low)
    from retrieval distances and inline citation coverage.
    """
    if not retrieved_chunks:
        return {"level": "Low", "score": 0, "cited_indices": []}

    distances = [c["distance"] for c in retrieved_chunks if c.get("distance") is not None]
    if distances:
        avg_dist = sum(distances) / len(distances)
        # Map typical L2 distance [0.0 .. 1.2] to [100 .. 40]
        retrieval_score = max(20.0, min(100.0, (1.4 - avg_dist) / 1.4 * 100.0))
    else:
        # Hybrid BM25 match without distance
        retrieval_score = 78.0

    max_idx = len(retrieved_chunks)
    cited = sorted({
        int(m) for m in _CITATION_RE.findall(answer_text or "")
        if 1 <= int(m) <= max_idx
    })
    citation_bonus = 10.0 if cited else 0.0
    final_score = round(min(100.0, retrieval_score * 0.9 + citation_bonus))

    if final_score >= 72:
        level = "High"
    elif final_score >= 48:
        level = "Medium"
    else:
        level = "Low"

    return {
        "level": level,
        "score": final_score,
        "cited_indices": cited,
    }


def generate_answer(
    query,
    retrieved_chunks,
    history=None,
    persona="general",
    compare_mode=False,
    json_schema=None,
):
    """
    Generates an answer based only on the retrieved PDF context.
    """
    client = get_gemini_client()
    prompt = _build_generation_prompt(
        query,
        retrieved_chunks,
        history=history,
        persona=persona,
        compare_mode=compare_mode,
        json_schema=json_schema,
    )

    try:
        response = client.models.generate_content(
            model=GEMINI_GENERATION_MODEL,
            contents=prompt,
        )
    except Exception as e:
        logger.exception("Answer generation failed")
        raise RuntimeError(
            "The AI generation service is currently unavailable. "
            "Please try again later."
        ) from e

    record_usage("generate_answer", getattr(response, "usage_metadata", None), GEMINI_GENERATION_MODEL)
    return response.text or ""


def generate_answer_stream(
    query,
    retrieved_chunks,
    history=None,
    persona="general",
    compare_mode=False,
    json_schema=None,
):
    """
    Yields streamed answer text chunks based on the retrieved PDF context.
    """
    client = get_gemini_client()
    prompt = _build_generation_prompt(
        query,
        retrieved_chunks,
        history=history,
        persona=persona,
        compare_mode=compare_mode,
        json_schema=json_schema,
    )

    try:
        stream = client.models.generate_content_stream(
            model=GEMINI_GENERATION_MODEL,
            contents=prompt,
        )
        usage_metadata = None
        for chunk in stream:
            # The final chunk carries cumulative usage; keep the latest one seen.
            usage_metadata = getattr(chunk, "usage_metadata", None) or usage_metadata
            text = getattr(chunk, "text", None)
            if text:
                yield text
        record_usage("generate_answer_stream", usage_metadata, GEMINI_GENERATION_MODEL)
    except Exception as e:
        logger.exception("Streaming answer generation failed")
        raise RuntimeError(
            "The AI generation service is currently unavailable. "
            "Please try again later."
        ) from e


def _extract_json_object(raw_text: str) -> dict:
    cleaned = (raw_text or "").strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned)
        cleaned = re.sub(r"\s*```$", "", cleaned)
    return json.loads(cleaned)


def generate_document_insights(chunks: list[dict]) -> dict:
    """Generate an executive brief, key topics, and suggested questions from chunks."""
    client = get_gemini_client()
    context = "\n\n".join(
        f"Page {c['page_number']}:\n{c['text']}" for c in chunks[:10]
    )
    prompt = (
        "Analyze the following PDF excerpts and return ONLY valid JSON with keys:\n"
        '- "summary": array of 3 concise executive summary bullet strings\n'
        '- "key_topics": array of up to 5 short topic strings\n'
        '- "suggested_questions": array of 4 insightful questions a user can ask\n\n'
        f"PDF EXCERPTS:\n{context}"
    )

    try:
        response = client.models.generate_content(
            model=GEMINI_GENERATION_MODEL,
            contents=prompt,
        )
        record_usage("document_insights", getattr(response, "usage_metadata", None), GEMINI_GENERATION_MODEL)
        data = _extract_json_object(response.text or "{}")
        return {
            "summary": list(data.get("summary") or [])[:5],
            "key_topics": list(data.get("key_topics") or [])[:8],
            "suggested_questions": list(data.get("suggested_questions") or [])[:6],
        }
    except Exception as e:
        logger.exception("Insights generation failed")
        raise RuntimeError(
            "Unable to generate document insights right now."
        ) from e


def generate_document_quiz(chunks: list[dict], num_questions: int = 4) -> dict:
    """Generate grounded multiple-choice quiz questions from document chunks."""
    client = get_gemini_client()
    context = "\n\n".join(
        f"Page {c['page_number']}:\n{c['text']}" for c in chunks[:10]
    )
    prompt = (
        f"Create {num_questions} multiple-choice quiz questions grounded strictly in the PDF excerpts below. "
        "Return ONLY valid JSON with key \"questions\", an array of objects each having:\n"
        '- "question": string\n'
        '- "options": array of 4 option strings\n'
        '- "correct_index": integer 0..3\n'
        '- "explanation": short explanation referencing the page number\n'
        '- "page_number": integer\n\n'
        f"PDF EXCERPTS:\n{context}"
    )

    try:
        response = client.models.generate_content(
            model=GEMINI_GENERATION_MODEL,
            contents=prompt,
        )
        record_usage("document_quiz", getattr(response, "usage_metadata", None), GEMINI_GENERATION_MODEL)
        data = _extract_json_object(response.text or "{}")
        return {"questions": list(data.get("questions") or [])}
    except Exception as e:
        logger.exception("Quiz generation failed")
        raise RuntimeError(
            "Unable to generate document quiz right now."
        ) from e
