"""Tests for Hugging Face Spaces Docker & iframe/cookie configuration."""

from pathlib import Path

from app import app


def test_dockerfile_runs_flask_gunicorn_and_healthcheck():
    dockerfile = Path("Dockerfile").read_text(encoding="utf-8")
    assert "gunicorn" in dockerfile
    assert "app:app" in dockerfile
    assert "/health" in dockerfile
    assert "7860" in dockerfile


def test_allow_iframe_embed_omits_x_frame_options():
    client = app.test_client()

    app.config["ALLOW_IFRAME_EMBED"] = False
    resp_default = client.get("/health")
    assert resp_default.headers.get("X-Frame-Options") == "SAMEORIGIN"

    app.config["ALLOW_IFRAME_EMBED"] = True
    try:
        resp_embed = client.get("/health")
        assert "X-Frame-Options" not in resp_embed.headers
    finally:
        app.config["ALLOW_IFRAME_EMBED"] = False
