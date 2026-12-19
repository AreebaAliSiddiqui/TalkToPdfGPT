"""Distributed Redis rate limiting and Gemini token budgets (issue #30)."""
import json
import sys
from unittest.mock import MagicMock, patch

import pytest

fakeredis = pytest.importorskip("fakeredis")

if "gradio" not in sys.modules:
    sys.modules["gradio"] = MagicMock()

import app as app_module
from app import app
from generation import generator
from generation.usage import extract_usage, record_usage
from google.genai import types
from security import (
    RedisRateLimiter,
    SlidingWindowRateLimiter,
    TokenBudget,
    create_rate_limiter,
    create_redis_client,
)


@pytest.fixture
def server():
    return fakeredis.FakeServer()


def _redis(server):
    return fakeredis.FakeRedis(server=server)


class BrokenRedis:
    """A Redis client whose every call fails, like an unreachable server."""

    def __getattr__(self, name):
        def fail(*args, **kwargs):
            raise ConnectionError("redis down")
        return fail


# ---------------------------------------------------------------- rate limiter

def test_redis_limiter_blocks_after_threshold(server):
    limiter = RedisRateLimiter(_redis(server), max_requests=2, window_seconds=60)
    assert limiter.is_allowed("ip:1") is True
    assert limiter.is_allowed("ip:1") is True
    assert limiter.is_allowed("ip:1") is False
    assert limiter.is_allowed("ip:2") is True


def test_redis_limit_is_shared_across_workers(server):
    # Two limiter instances = two Gunicorn workers / replicas pointing at one Redis.
    worker_a = RedisRateLimiter(_redis(server), max_requests=3, window_seconds=60)
    worker_b = RedisRateLimiter(_redis(server), max_requests=3, window_seconds=60)
    assert worker_a.is_allowed("ip:1")
    assert worker_b.is_allowed("ip:1")
    assert worker_a.is_allowed("ip:1")
    assert worker_b.is_allowed("ip:1") is False
    assert worker_a.is_allowed("ip:1") is False

    # In-memory limiters, by contrast, each allow the full quota (the original bug).
    mem_a = SlidingWindowRateLimiter(max_requests=3)
    mem_b = SlidingWindowRateLimiter(max_requests=3)
    assert sum(m.is_allowed("ip:1") for m in (mem_a, mem_b, mem_a, mem_b, mem_a, mem_b)) == 6


def test_redis_limiter_window_slides(server, monkeypatch):
    clock = {"now": 1_000_000.0}
    monkeypatch.setattr("security.time.time", lambda: clock["now"])
    limiter = RedisRateLimiter(_redis(server), max_requests=1, window_seconds=10)
    assert limiter.is_allowed("ip:1")
    assert limiter.is_allowed("ip:1") is False
    clock["now"] += 11
    assert limiter.is_allowed("ip:1")


def test_denied_requests_do_not_consume_quota(server, monkeypatch):
    clock = {"now": 2_000_000.0}
    monkeypatch.setattr("security.time.time", lambda: clock["now"])
    limiter = RedisRateLimiter(_redis(server), max_requests=1, window_seconds=10)
    assert limiter.is_allowed("ip:1")
    for _ in range(5):
        assert limiter.is_allowed("ip:1") is False
    assert _redis(server).zcard("talktopdf:ratelimit:ip:1") == 1


def test_redis_limiter_falls_back_to_memory_when_unreachable():
    limiter = RedisRateLimiter(BrokenRedis(), max_requests=2, window_seconds=60)
    assert limiter.is_allowed("ip:1") is True
    assert limiter.is_allowed("ip:1") is True
    assert limiter.is_allowed("ip:1") is False


def test_reset_clears_only_rate_limit_keys(server):
    client = _redis(server)
    client.set("unrelated", "1")
    limiter = RedisRateLimiter(client, max_requests=1, window_seconds=60)
    limiter.is_allowed("ip:1")
    limiter.reset()
    assert limiter.is_allowed("ip:1") is True
    assert client.get("unrelated") == b"1"


def test_factories_select_backend(server):
    assert create_redis_client("") is None
    assert isinstance(create_rate_limiter(None, 5, 60), SlidingWindowRateLimiter)
    assert isinstance(create_rate_limiter(_redis(server), 5, 60), RedisRateLimiter)
    client = create_redis_client("redis://localhost:6399/0")
    assert client.connection_pool.connection_kwargs["socket_timeout"] == 2


# ---------------------------------------------------------------- token budget

def test_token_budget_counts_and_caps(server):
    budget = TokenBudget(1000, redis_client=_redis(server))
    assert budget.remaining("ip:1") == 1000
    budget.consume("ip:1", 600)
    assert budget.is_exhausted("ip:1") is False
    budget.consume("ip:1", 500)
    assert budget.is_exhausted("ip:1") is True
    assert budget.remaining("ip:1") == 0
    assert budget.is_exhausted("ip:2") is False

    # Shared across workers, with a TTL so old days expire.
    other_worker = TokenBudget(1000, redis_client=_redis(server))
    assert other_worker.used("ip:1") == 1100
    key = next(iter(_redis(server).scan_iter(match="talktopdf:tokens:ip:1:*")))
    assert 0 < _redis(server).ttl(key) <= 2 * 24 * 3600


def test_token_budget_disabled_and_memory_fallback():
    assert TokenBudget(0).is_exhausted("ip:1") is False
    budget = TokenBudget(10, redis_client=BrokenRedis())
    budget.consume("ip:1", 10)
    assert budget.is_exhausted("ip:1") is True


# ---------------------------------------------------------------- usage capture

def test_extract_usage_from_sdk_dict_and_mock():
    meta = types.GenerateContentResponseUsageMetadata(
        prompt_token_count=120, candidates_token_count=30, thoughts_token_count=5, total_token_count=155
    )
    assert extract_usage(meta) == {
        "prompt_tokens": 120, "output_tokens": 30, "thoughts_tokens": 5, "total_tokens": 155,
    }
    assert extract_usage({"prompt_token_count": 10, "candidates_token_count": 2})["total_tokens"] == 12
    assert extract_usage(None) is None
    assert extract_usage(MagicMock()) is None  # mocked clients must not count as usage


def test_generator_records_usage_for_answer_and_stream(caplog):
    meta = types.GenerateContentResponseUsageMetadata(prompt_token_count=100, candidates_token_count=20, total_token_count=120)
    client = MagicMock()
    client.models.generate_content.return_value = MagicMock(text="Answer [1]", usage_metadata=meta)
    first = MagicMock(text="Hel", usage_metadata=None)
    last = MagicMock(text="lo", usage_metadata=meta)
    client.models.generate_content_stream.return_value = iter([first, last])
    chunks = [{"text": "ctx", "page_number": 1, "chunk_number": 1}]

    seen = []
    with patch("generation.generator.get_gemini_client", return_value=client), patch(
        "generation.usage._listeners", [seen.append]
    ), caplog.at_level("INFO", logger="talktopdf.usage"):
        generator.generate_answer("q", chunks)
        assert "".join(generator.generate_answer_stream("q", chunks)) == "Hello"

    assert [u["operation"] for u in seen] == ["generate_answer", "generate_answer_stream"]
    assert all(u["total_tokens"] == 120 for u in seen)
    assert "gemini_usage operation=generate_answer" in caplog.text


def test_record_usage_never_raises():
    with patch("generation.usage._listeners", [MagicMock(side_effect=RuntimeError("boom"))]):
        assert record_usage("op", {"total_token_count": 5})["total_tokens"] == 5


# ---------------------------------------------------------------- app integration

@pytest.fixture
def app_budget(server, monkeypatch):
    budget = TokenBudget(500, redis_client=_redis(server))
    monkeypatch.setattr(app_module, "token_budget", budget)
    return budget


def _fake_generation(*args, **kwargs):
    record_usage("generate_answer", {"prompt_token_count": 300, "candidates_token_count": 50, "total_token_count": 350})
    return "The answer [1]."


CHUNKS = [{"text": "ctx", "page_number": 1, "chunk_number": 1, "document_id": "d1", "distance": 0.1}]


def test_ask_charges_budget_and_reports_tokens(app_budget):
    client = app.test_client()
    with patch("app.retrieve", return_value=CHUNKS), patch("app.generate_answer", side_effect=_fake_generation), patch(
        "app.get_document_chunks", return_value=[]
    ):
        resp = client.post("/ask", json={"question": "What?", "document_id": "d1"})
    assert resp.status_code == 200
    assert resp.headers["X-Gemini-Tokens"] == "350"
    assert resp.headers["X-Token-Budget-Remaining"] == "150"
    assert app_budget.used("ip:127.0.0.1") == 350


def test_ask_returns_429_when_budget_exhausted(app_budget):
    app_budget.consume("ip:127.0.0.1", 500)
    client = app.test_client()
    with patch("app.retrieve") as mock_retrieve:
        for path in ("/ask", "/ask/stream", "/documents/d1/insights", "/documents/d1/quiz"):
            resp = client.post(path, json={"question": "What?", "document_id": "d1"})
            assert resp.status_code == 429, path
            assert "token budget" in resp.get_json()["error"]
            assert 0 < int(resp.headers["Retry-After"]) <= 86400
    mock_retrieve.assert_not_called()
    # Non-generation routes are unaffected.
    assert client.get("/health").status_code == 200


def test_stream_charges_budget(app_budget):
    def fake_stream(*args, **kwargs):
        yield "Hi"
        record_usage("generate_answer_stream", {"total_token_count": 200})

    client = app.test_client()
    with patch("app.retrieve", return_value=CHUNKS), patch("app.generate_answer_stream", side_effect=fake_stream), patch(
        "app.get_document_chunks", return_value=[]
    ):
        resp = client.post("/ask/stream", json={"question": "What?", "document_id": "d1"})
        body = resp.get_data(as_text=True)
    events = [json.loads(line[6:]) for line in body.splitlines() if line.startswith("data: ")]
    assert events[-1]["type"] == "done"
    assert app_budget.used("ip:127.0.0.1") == 200


def test_rate_limit_uses_redis_and_sets_retry_after(server, monkeypatch):
    limiter = RedisRateLimiter(_redis(server), max_requests=1, window_seconds=30)
    monkeypatch.setattr(app_module, "rate_limiter", limiter)
    app.config["ENABLE_RATE_LIMIT_IN_TESTS"] = True
    try:
        client = app.test_client()
        assert client.post("/ask", json={}).status_code == 400
        resp = client.post("/ask", json={})
        assert resp.status_code == 429
        assert resp.headers["Retry-After"] == "30"
    finally:
        app.config.pop("ENABLE_RATE_LIMIT_IN_TESTS", None)


def test_ready_reports_redis_status(server, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    collection = MagicMock()
    collection.count.return_value = 1
    with patch("app.get_collection", return_value=collection):
        monkeypatch.setattr(app_module, "redis_client", None)
        assert "redis" not in app.test_client().get("/ready").get_json()
        monkeypatch.setattr(app_module, "redis_client", _redis(server))
        assert app.test_client().get("/ready").get_json()["redis"] == "connected"
        monkeypatch.setattr(app_module, "redis_client", BrokenRedis())
        resp = app.test_client().get("/ready")
        assert resp.status_code == 200 and resp.get_json()["redis"] == "unreachable"
