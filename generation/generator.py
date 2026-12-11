import logging

from config import GEMINI_GENERATION_MODEL, MAX_HISTORY_TURNS, get_gemini_client

logger = logging.getLogger(__name__)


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


def rewrite_query_with_history(query, history=None):
    """
    Rewrite a follow-up question into a standalone search query using recent
    conversation history. Falls back to the original query if history is empty
    or rewriting fails.
    """
    formatted_history = _format_history(history)
    if not formatted_history:
        return query

    client = get_gemini_client()
    prompt = (
        "Rewrite the latest user question into a concise standalone search query "
        "for looking up passages in a PDF document. Resolve pronouns or references "
        "using the conversation history. Return ONLY the rewritten query text.\n\n"
        f"CONVERSATION HISTORY:\n{formatted_history}\n\n"
        f"LATEST QUESTION:\n{query}"
    )

    try:
        response = client.models.generate_content(
            model=GEMINI_GENERATION_MODEL,
            contents=prompt,
        )
        rewritten = (response.text or "").strip()
        return rewritten or query
    except Exception:
        logger.warning("Query rewriting failed; using original query", exc_info=True)
        return query


def _build_generation_prompt(query, retrieved_chunks, history=None):
    context_parts = []
    for chunk in retrieved_chunks:
        filename = chunk.get("filename")
        prefix = f"[{filename}] " if filename else ""
        context_parts.append(
            f"{prefix}Page {chunk['page_number']}:\n{chunk['text']}"
        )

    context = "\n\n".join(context_parts)
    formatted_history = _format_history(history)
    history_section = (
        f"\nCONVERSATION HISTORY:\n{formatted_history}\n"
        if formatted_history
        else ""
    )

    return f"""
You are Talk to PDF GPT.

Answer the user's question using ONLY the provided PDF context.
Use the conversation history only to understand follow-up references.

If the answer cannot be found in the provided context,
say that the information was not found in the PDF.

Always mention the relevant page number when possible.
{history_section}
PDF CONTEXT:
{context}

USER QUESTION:
{query}
"""


def generate_answer(query, retrieved_chunks, history=None):
    """
    Generates an answer based only on the retrieved PDF context.
    """
    client = get_gemini_client()
    prompt = _build_generation_prompt(query, retrieved_chunks, history=history)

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

    return response.text or ""


def generate_answer_stream(query, retrieved_chunks, history=None):
    """
    Yields streamed answer text chunks based on the retrieved PDF context.
    """
    client = get_gemini_client()
    prompt = _build_generation_prompt(query, retrieved_chunks, history=history)

    try:
        stream = client.models.generate_content_stream(
            model=GEMINI_GENERATION_MODEL,
            contents=prompt,
        )
        for chunk in stream:
            text = getattr(chunk, "text", None)
            if text:
                yield text
    except Exception as e:
        logger.exception("Streaming answer generation failed")
        raise RuntimeError(
            "The AI generation service is currently unavailable. "
            "Please try again later."
        ) from e



def generate_answer_stream(query, retrieved_chunks, history=None):
    """
    Yields streamed answer text chunks based on the retrieved PDF context.
    """
    client = get_gemini_client()
    prompt = _build_generation_prompt(query, retrieved_chunks, history=history)

    try:
        stream = client.models.generate_content_stream(
            model=GEMINI_GENERATION_MODEL,
            contents=prompt,
        )
        for chunk in stream:
            text = getattr(chunk, "text", None)
            if text:
                yield text
    except Exception as e:
        logger.exception("Streaming answer generation failed")
        raise RuntimeError(
            "The AI generation service is currently unavailable. "
            "Please try again later."
        ) from e