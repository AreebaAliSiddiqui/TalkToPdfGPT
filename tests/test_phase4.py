import io
import sys
from unittest.mock import MagicMock, patch

if "gradio" not in sys.modules:
    sys.modules["gradio"] = MagicMock()

from app import app, rate_limiter
from gradio_app import process_pdf
from security import SlidingWindowRateLimiter


def test_health_and_security_headers():
    client = app.test_client()
    resp = client.get("/health")
    assert resp.status_code == 200
    assert resp.get_json() == {"status": "ok"}
    assert resp.headers["X-Content-Type-Options"] == "nosniff"
    assert resp.headers["X-Frame-Options"] == "SAMEORIGIN"
    assert resp.headers["Referrer-Policy"] == "strict-origin-when-cross-origin"


def test_ready_endpoint_reports_ready_and_not_ready(monkeypatch):
    client = app.test_client()
    mock_collection = MagicMock()
    mock_collection.count.return_value = 7

    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    with patch("app.get_collection", return_value=mock_collection):
        resp = client.get("/ready")
    assert resp.status_code == 200
    assert resp.get_json() == {
        "status": "ready",
        "indexed_chunks": 7,
        "database": "disabled",
        "vector_store": "chroma",
    }

    monkeypatch.setenv("GEMINI_API_KEY", "")
    with patch("app.get_collection", return_value=mock_collection):
        resp = client.get("/ready")
    assert resp.status_code == 503
    assert resp.get_json()["reason"] == "missing_api_key"


def test_upload_rejects_disguised_non_pdf_magic_bytes(tmp_path):
    client = app.test_client()
    resp = client.post(
        "/upload",
        data={"file": (io.BytesIO(b"<html>not a pdf</html>"), "evil.pdf")},
        content_type="multipart/form-data",
    )
    assert resp.status_code == 400
    assert resp.get_json()["error"] == "Invalid PDF file content."

    fake_pdf = tmp_path / "evil.pdf"
    fake_pdf.write_bytes(b"<html>not a pdf</html>")
    msg, doc_id, _ = process_pdf(str(fake_pdf))
    assert msg == "Invalid PDF file content."
    assert doc_id is None


def test_optional_bearer_auth_enforced_when_configured():
    client = app.test_client()
    app.config["API_AUTH_TOKEN"] = "super-secret"
    try:
        # Health stays public
        assert client.get("/health").status_code == 200

        # Protected endpoints require valid token
        assert client.get("/documents").status_code == 401
        assert client.get("/documents", headers={"Authorization": "Bearer wrong"}).status_code == 401

        with patch("app.list_documents", return_value=[]):
            ok_resp = client.get(
                "/documents",
                headers={"Authorization": "Bearer super-secret"},
            )
        assert ok_resp.status_code == 200
    finally:
        app.config.pop("API_AUTH_TOKEN", None)


def test_rate_limiter_blocks_after_threshold():
    limiter = SlidingWindowRateLimiter(max_requests=2, window_seconds=60)
    assert limiter.is_allowed("10.0.0.1") is True
    assert limiter.is_allowed("10.0.0.1") is True
    assert limiter.is_allowed("10.0.0.1") is False
    assert limiter.is_allowed("10.0.0.2") is True


def test_flask_rate_limit_returns_429():
    client = app.test_client()
    rate_limiter.reset()
    orig_max = rate_limiter.max_requests
    rate_limiter.max_requests = 1
    app.config["TESTING"] = True
    app.config["ENABLE_RATE_LIMIT_IN_TESTS"] = True
    try:
        r1 = client.post("/ask", json={})
        assert r1.status_code == 400

        r2 = client.post("/ask", json={})
        assert r2.status_code == 429
        assert "Rate limit exceeded" in r2.get_json()["error"]
    finally:
        rate_limiter.max_requests = orig_max
        rate_limiter.reset()
        app.config.pop("ENABLE_RATE_LIMIT_IN_TESTS", None)
