import io
import threading
import time
from unittest.mock import patch

import jobs
from app import app
from pipeline.ingest import ingest_pdf


def _wait_for_job(client, job_id, timeout=5.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        response = client.get(f"/jobs/{job_id}")
        assert response.status_code == 200
        job = response.get_json()
        if job["status"] in ("completed", "failed"):
            return job
        time.sleep(0.02)
    raise AssertionError(f"Ingestion job {job_id} did not finish in time")


def test_upload_returns_202_before_slow_ingestion_finishes_and_reports_progress():
    client = app.test_client()
    started = threading.Event()
    release = threading.Event()

    def slow_ingest(file_path, filename=None, progress_callback=None):
        if progress_callback:
            progress_callback("extracting", 10, "Extracting text and running OCR...")
        started.set()
        assert release.wait(5)
        if progress_callback:
            progress_callback("embedding", 50, "Generating embeddings...")
        return "doc-slow"

    with patch("app.ingest_pdf", side_effect=slow_ingest):
        response = client.post(
            "/upload",
            data={"file": (io.BytesIO(b"%PDF-1.4 slow content"), "slow.pdf")},
            content_type="multipart/form-data",
        )

        assert response.status_code == 202
        body = response.get_json()
        assert body["job_id"]
        assert response.headers["Location"] == body["status_url"]
        assert started.wait(2)

        processing = client.get(body["status_url"]).get_json()
        assert processing["status"] == "processing"
        assert processing["stage"] == "extracting"
        assert processing["progress"] == 10
        assert "OCR" in processing["message"]

        release.set()
        completed = _wait_for_job(client, body["job_id"], timeout=5)

    assert completed["status"] == "completed"
    assert completed["document_id"] == "doc-slow"
    assert completed["progress"] == 100


def test_ingest_pdf_reports_stage_progress(tmp_path):
    sample_pdf = tmp_path / "sample.pdf"
    sample_pdf.write_bytes(b"%PDF-1.4 sample")
    updates = []

    def fake_extract(path):
        return [{"page_number": 1, "text": "Hello world"}]

    def fake_embed(chunks):
        return [[0.1, 0.2] for _ in chunks]

    with patch("pipeline.ingest.find_document_by_hash", return_value=None), patch(
        "pipeline.ingest.extract_text_from_pdf", side_effect=fake_extract
    ), patch("pipeline.ingest.embed_chunks", side_effect=fake_embed), patch(
        "pipeline.ingest.save_pdf"
    ), patch("pipeline.ingest.add_chunks"), patch(
        "pipeline.ingest.db_document_exists", return_value=False
    ), patch("pipeline.ingest.upsert_document"):
        document_id = ingest_pdf(
            str(sample_pdf),
            filename="sample.pdf",
            progress_callback=lambda stage, progress, message=None: updates.append(
                (stage, progress)
            ),
        )

    assert document_id
    stages = [stage for stage, _ in updates]
    assert stages[0] == "extracting"
    assert "chunking" in stages
    assert "embedding" in stages
    assert "saving" in stages
    assert "indexing" in stages
    assert stages[-1] == "ready"
    assert updates[-1][1] == 100
    assert [progress for _, progress in updates] == sorted(
        progress for _, progress in updates
    )


def test_failed_job_exposes_error_and_cleans_up_temp_file():
    client = app.test_client()
    with patch("app.ingest_pdf", side_effect=ValueError("This PDF contains no extractable text.")):
        response = client.post(
            "/upload",
            data={"file": (io.BytesIO(b"%PDF-1.4 empty"), "empty.pdf")},
            content_type="multipart/form-data",
        )

    assert response.status_code == 202
    job = _wait_for_job(client, response.get_json()["job_id"])
    assert job["status"] == "failed"
    assert job["error"] == "This PDF contains no extractable text."


class _FakeRedis:
    def __init__(self):
        self.values = {}
        self.lists = {}

    def set(self, key, value, ex=None):
        self.values[key] = value

    def get(self, key):
        return self.values.get(key)

    def lpush(self, key, value):
        self.lists.setdefault(key, []).insert(0, value)

    def brpop(self, key, timeout=0):
        items = self.lists.get(key) or []
        if not items:
            return None
        return key, items.pop()


def test_redis_queue_enqueues_and_worker_completes_job(tmp_path, monkeypatch):
    fake_redis = _FakeRedis()
    monkeypatch.setattr(jobs, "_redis_client", fake_redis)
    monkeypatch.setattr(jobs, "_redis_ok", True)
    source = tmp_path / "queued.pdf"
    source.write_bytes(b"%PDF-1.4 queued content")
    seen = []

    def fake_ingest(file_path, filename=None, progress_callback=None):
        seen.append((file_path, filename))
        if progress_callback:
            progress_callback("indexing", 85)
        return "doc-from-redis"

    monkeypatch.setattr("pipeline.ingest.ingest_pdf", fake_ingest)
    job_id = jobs.enqueue_ingest_job(str(source), filename="queued.pdf")
    queued = jobs.get_job_status(job_id)
    assert queued["status"] == "queued"
    assert source.exists()
    assert fake_redis.lists[jobs._QUEUE_KEY]

    assert jobs.process_next_job(timeout=1) == "doc-from-redis"
    completed = jobs.get_job_status(job_id)
    assert completed["status"] == "completed"
    assert completed["document_id"] == "doc-from-redis"
    assert seen == [(str(source), "queued.pdf")]
    assert not source.exists()


def test_job_status_is_owner_scoped_when_auth_enabled(tmp_path, monkeypatch):
    import app as app_module

    source = tmp_path / "owned.pdf"
    source.write_bytes(b"%PDF-1.4 owned")
    monkeypatch.setattr(jobs, "_redis_client", None)
    monkeypatch.setattr(jobs, "_redis_ok", False)
    monkeypatch.setitem(app.config, "AUTH_ENABLED", True)
    monkeypatch.setattr(app_module, "is_auth_enabled", lambda: True)
    monkeypatch.setattr(app_module, "is_db_configured", lambda: True)

    def fake_ingest(file_path, filename=None, progress_callback=None, owner_id=None):
        return f"doc-{owner_id}"

    job_id = jobs.enqueue_ingest_job(
        str(source),
        filename="owned.pdf",
        ingest_fn=fake_ingest,
        owner_id="user-a",
    )

    client = app.test_client()
    monkeypatch.setattr(app_module, "resolve_current_user", lambda: {"id": "user-a", "username": "alice"})
    monkeypatch.setattr(app_module, "current_owner_id", lambda: "user-a")
    resp_a = client.get(f"/jobs/{job_id}")
    assert resp_a.status_code == 200
    assert resp_a.get_json()["owner_id"] == "user-a"

    monkeypatch.setattr(app_module, "resolve_current_user", lambda: {"id": "user-b", "username": "bob"})
    monkeypatch.setattr(app_module, "current_owner_id", lambda: "user-b")
    resp_b = client.get(f"/jobs/{job_id}")
    assert resp_b.status_code == 404


def test_redis_queue_passes_owner_id_to_worker_and_ingest(tmp_path, monkeypatch):
    import json

    fake_redis = _FakeRedis()
    monkeypatch.setattr(jobs, "_redis_client", fake_redis)
    monkeypatch.setattr(jobs, "_redis_ok", True)
    source = tmp_path / "redis_owned.pdf"
    source.write_bytes(b"%PDF-1.4 redis owned")
    seen = []

    def fake_ingest(file_path, filename=None, progress_callback=None, owner_id=None):
        seen.append((file_path, filename, owner_id))
        return "doc-redis-owned"

    monkeypatch.setattr("pipeline.ingest.ingest_pdf", fake_ingest)
    job_id = jobs.enqueue_ingest_job(str(source), filename="redis_owned.pdf", owner_id="user-a")

    raw_payload = fake_redis.lists[jobs._QUEUE_KEY][0]
    payload = json.loads(raw_payload)
    assert payload["owner_id"] == "user-a"

    assert jobs.get_job_status(job_id, owner_id="user-a")["owner_id"] == "user-a"
    assert jobs.get_job_status(job_id, owner_id="user-b") is None

    assert jobs.process_next_job(timeout=1) == "doc-redis-owned"
    assert seen == [(str(source), "redis_owned.pdf", "user-a")]
    assert not source.exists()


def test_job_status_works_without_owner_when_auth_disabled(tmp_path, monkeypatch):
    import app as app_module

    source = tmp_path / "no_auth.pdf"
    source.write_bytes(b"%PDF-1.4 no auth")
    monkeypatch.setattr(jobs, "_redis_client", None)
    monkeypatch.setattr(jobs, "_redis_ok", False)
    monkeypatch.setitem(app.config, "AUTH_ENABLED", False)
    monkeypatch.setattr(app_module, "is_auth_enabled", lambda: False)
    monkeypatch.setattr(app_module, "current_owner_id", lambda: None)

    job_id = jobs.enqueue_ingest_job(
        str(source),
        filename="no_auth.pdf",
        ingest_fn=lambda path, filename=None, progress_callback=None: "doc-no-auth",
    )

    client = app.test_client()
    resp = client.get(f"/jobs/{job_id}")
    assert resp.status_code == 200
    assert resp.get_json()["owner_id"] is None
