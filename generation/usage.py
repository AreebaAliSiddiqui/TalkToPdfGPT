"""Gemini token usage capture.

Every generation call reports its ``usage_metadata`` here. Usage is logged as one
structured line per call, accumulated on ``flask.g`` for the current request, and
forwarded to registered listeners (the app uses one to charge per-client token
budgets).
"""
import logging
from typing import Callable

from flask import g, has_request_context

logger = logging.getLogger("talktopdf.usage")

_listeners: list[Callable[[dict], None]] = []


def add_usage_listener(listener: Callable[[dict], None]) -> None:
    if listener not in _listeners:
        _listeners.append(listener)


def remove_usage_listener(listener: Callable[[dict], None]) -> None:
    if listener in _listeners:
        _listeners.remove(listener)


def _as_int(value) -> int:
    # Only accept real integers (the SDK uses int | None); ignore anything else.
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else 0


def extract_usage(usage_metadata) -> dict | None:
    """Normalise a GenerateContentResponseUsageMetadata (or dict) into token counts."""
    if usage_metadata is None:
        return None
    get = usage_metadata.get if isinstance(usage_metadata, dict) else lambda k: getattr(usage_metadata, k, None)
    prompt = _as_int(get("prompt_token_count"))
    output = _as_int(get("candidates_token_count"))
    thoughts = _as_int(get("thoughts_token_count"))
    total = _as_int(get("total_token_count")) or prompt + output + thoughts
    if not total:
        return None
    return {
        "prompt_tokens": prompt,
        "output_tokens": output,
        "thoughts_tokens": thoughts,
        "total_tokens": total,
    }


def record_usage(operation: str, usage_metadata, model: str | None = None) -> dict | None:
    """Log and accumulate the token usage of one Gemini call. Never raises."""
    try:
        usage = extract_usage(usage_metadata)
        if usage is None:
            return None
        usage = {"operation": operation, "model": model, **usage}
        logger.info(
            "gemini_usage operation=%s model=%s prompt_tokens=%d output_tokens=%d thoughts_tokens=%d total_tokens=%d",
            operation,
            model,
            usage["prompt_tokens"],
            usage["output_tokens"],
            usage["thoughts_tokens"],
            usage["total_tokens"],
        )
        if has_request_context():
            g.gemini_tokens = getattr(g, "gemini_tokens", 0) + usage["total_tokens"]
        for listener in list(_listeners):
            try:
                listener(usage)
            except Exception:
                logger.warning("Usage listener failed", exc_info=True)
        return usage
    except Exception:
        logger.warning("Failed to record Gemini usage", exc_info=True)
        return None


def request_token_total() -> int:
    """Total Gemini tokens recorded during the current request so far."""
    if not has_request_context():
        return 0
    return getattr(g, "gemini_tokens", 0)
