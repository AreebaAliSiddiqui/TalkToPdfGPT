"""Tests for CD workflow, Prometheus /metrics, and optional Sentry/OpenTelemetry hooks (#31)."""

from pathlib import Path
from unittest.mock import MagicMock
import sys

import pytest

import app as app_module
from app import app
import observability


def test_metrics_registry_renders_counters_and_latency_histogram():
    reg = observability.MetricsRegistry(buckets=(0.1, 0.5, 1.0))
    reg.record_request("GET", "/health", 200, 0.05)
    reg.record_request("GET", "/health", 200, 0.4)
    reg.record_request("POST", "/ask", 500, 1.5)
    reg.record_gemini_tokens({"prompt_tokens": 120, "output_tokens": 30, "total_tokens": 150})

    out = reg.render_prometheus()
    assert 'http_requests_total{method="GET",path="/health",status="200"} 2' in out
    assert 'http_requests_total{method="POST",path="/ask",status="500"} 1' in out
    assert 'http_request_duration_seconds_bucket{method="GET",path="/health",le="0.1"} 1' in out
    assert 'http_request_duration_seconds_bucket{method="GET",path="/health",le="0.5"} 2' in out
    assert 'http_request_duration_seconds_bucket{method="GET",path="/health",le="+Inf"} 2' in out
    assert 'http_request_duration_seconds_count{method="GET",path="/health"} 2' in out
    assert 'gemini_tokens_total{type="total"} 150' in out


def test_metrics_endpoint_tracks_requests_and_respects_flags():
    app_module.metrics.reset()
    client = app.test_client()

    assert client.get("/health").status_code == 200
    resp = client.get("/metrics")
    assert resp.status_code == 200
    assert resp.mimetype == "text/plain"
    body = resp.get_data(as_text=True)
    assert 'http_requests_total{method="GET",path="/health",status="200"} 1' in body
    assert 'path="/metrics"' not in body

    app.config["METRICS_AUTH_TOKEN"] = "scrape-secret"
    try:
        assert client.get("/metrics").status_code == 401
        assert client.get("/metrics", headers={"Authorization": "Bearer wrong"}).status_code == 401
        assert client.get("/metrics", headers={"Authorization": "Bearer scrape-secret"}).status_code == 200
    finally:
        app.config["METRICS_AUTH_TOKEN"] = ""

    app.config["METRICS_ENABLED"] = False
    try:
        assert client.get("/metrics").status_code == 404
    finally:
        app.config["METRICS_ENABLED"] = True


def test_init_sentry_optional_behavior(monkeypatch):
    assert observability.init_sentry(dsn="") is False

    fake_sentry = MagicMock()
    fake_flask_mod = MagicMock()
    fake_flask_mod.FlaskIntegration = MagicMock(return_value="flask-int")
    monkeypatch.setitem(sys.modules, "sentry_sdk", fake_sentry)
    monkeypatch.setitem(sys.modules, "sentry_sdk.integrations", MagicMock())
    monkeypatch.setitem(sys.modules, "sentry_sdk.integrations.flask", fake_flask_mod)

    assert observability.init_sentry(
        dsn="https://examplePublicKey@o0.ingest.sentry.io/0",
        environment="production",
        traces_sample_rate=0.25,
    ) is True
    fake_sentry.init.assert_called_once()
    kwargs = fake_sentry.init.call_args.kwargs
    assert kwargs["environment"] == "production"
    assert kwargs["traces_sample_rate"] == 0.25
    assert kwargs["send_default_pii"] is False

    # Malformed DSN / SDK init error must not crash the app
    fake_sentry.init.side_effect = ValueError("bad dsn")
    assert observability.init_sentry(dsn="not-a-valid-dsn") is False


def test_metrics_registry_ignores_non_numeric_token_counts():
    reg = observability.MetricsRegistry()
    reg.record_gemini_tokens({"prompt_tokens": "bad", "output_tokens": None, "total_tokens": 42})
    out = reg.render_prometheus()
    assert 'gemini_tokens_total{type="total"} 42' in out
    assert 'gemini_tokens_total{type="prompt"}' not in out


def test_init_otel_noop_when_unconfigured():
    assert observability.init_otel(app, endpoint="") is False


def test_cd_workflow_exists_and_targets_ghcr():
    wf = Path(".github/workflows/cd.yml")
    assert wf.is_file()
    content = wf.read_text(encoding="utf-8")
    assert "ghcr.io/${{ github.repository }}" in content
    assert "docker/build-push-action" in content
    assert "branches: [\"main\"]" in content
