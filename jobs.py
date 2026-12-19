from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import inspect
import json
import logging
import os
import threading
import time
import uuid

from config import REDIS_KEY_PREFIX, REDIS_URL
from security import create_redis_client

logger = logging.getLogger(__name__)

JOB_TTL_SECONDS = int(os.getenv("INGEST_JOB_TTL_SECONDS", "604800") or "604800")
WORKER_COUNT = max(1, int(os.getenv("INGEST_WORKERS", "2") or "2"))

_QUEUE_KEY = f"{REDIS_KEY_PREFIX}:ingest:queue"
_JOB_PREFIX = f"{REDIS_KEY_PREFIX}:ingest:job:"
_memory_jobs = {}
_memory_lock = threading.Lock()
_executor = None
_executor_lock = threading.Lock()
_redis_client = create_redis_client(REDIS_URL)
_redis_ok = _redis_client is not None
_redis_lock = threading.Lock()

STAGE_MESSAGES = {
    "queued": "Waiting in the ingestion queue...",
    "extracting": "Extracting text and running OCR...",
    "chunking": "Splitting text into chunks...",
    "embedding": "Generating embeddings...",
    "saving": "Saving PDF...",
    "indexing": "Indexing chunks...",
    "ready": "Finalizing document...",
}


def _now():
    return datetime.now(timezone.utc).isoformat()


def _job_key(job_id):
    return f"{_JOB_PREFIX}{job_id}"


def _redis_enabled():
    if _redis_client is None or not _redis_ok:
        return False
    return True


def _write_redis_job(job):
    if not _redis_enabled():
        return False
    try:
        _redis_client.set(_job_key(job["job_id"]), json.dumps(job), ex=JOB_TTL_SECONDS)
        return True
    except Exception:
        global _redis_ok
        with _redis_lock:
            _redis_ok = False
        logger.warning("Redis job store unavailable; using in-memory job queue", exc_info=True)
        return False


def _save_job(job):
    job["updated_at"] = _now()
    with _memory_lock:
        _memory_jobs[job["job_id"]] = dict(job)
    if _redis_enabled():
        _write_redis_job(job)


def _load_job(job_id):
    if _redis_enabled():
        try:
            raw = _redis_client.get(_job_key(job_id))
            if raw:
                return json.loads(raw)
        except Exception:
            logger.warning("Failed to read job from Redis", exc_info=True)
    with _memory_lock:
        job = _memory_jobs.get(job_id)
        return dict(job) if job else None


def _update_job(job_id, **fields):
    job = _load_job(job_id)
    if job is None:
        job = {"job_id": job_id, "created_at": _now()}
    job.update(fields)
    _save_job(job)
    return job


def _install_job(job):
    _save_job(job)


def _submit_local(job_id, file_path, filename, ingest_fn=None, owner_id=None):
    global _executor
    with _executor_lock:
        if _executor is None:
            _executor = ThreadPoolExecutor(
                max_workers=WORKER_COUNT,
                thread_name_prefix="ingest-job",
            )
        _executor.submit(run_ingest_job, job_id, file_path, filename, ingest_fn, owner_id)


def enqueue_ingest_job(file_path, filename=None, ingest_fn=None, owner_id=None):
    job_id = str(uuid.uuid4())
    job = {
        "job_id": job_id,
        "status": "queued",
        "stage": "queued",
        "progress": 0,
        "message": STAGE_MESSAGES["queued"],
        "filename": filename or os.path.basename(file_path),
        "owner_id": owner_id,
        "created_at": _now(),
        "updated_at": _now(),
    }
    _install_job(job)

    if _redis_enabled():
        payload = json.dumps({
            "job_id": job_id,
            "file_path": os.path.abspath(file_path),
            "filename": job["filename"],
            "owner_id": owner_id,
        })
        try:
            _redis_client.lpush(_QUEUE_KEY, payload)
            return job_id
        except Exception:
            global _redis_ok
            with _redis_lock:
                _redis_ok = False
            logger.warning("Redis ingest queue unavailable; using in-process worker", exc_info=True)

    _submit_local(
        job_id,
        os.path.abspath(file_path),
        job["filename"],
        ingest_fn=ingest_fn,
        owner_id=owner_id,
    )
    return job_id


def get_job_status(job_id, owner_id=None):
    job = _load_job(job_id)
    if job is None:
        return None
    if owner_id is not None and job.get("owner_id") != owner_id:
        return None
    return job


def _call_ingest(ingest_fn, file_path, filename, progress_callback, owner_id=None):
    try:
        params = inspect.signature(ingest_fn).parameters
    except (TypeError, ValueError):
        params = {}
    has_var_kwargs = any(
        p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()
    )
    kwargs = {"filename": filename}
    if "progress_callback" in params or has_var_kwargs:
        kwargs["progress_callback"] = progress_callback
    if owner_id is not None and ("owner_id" in params or has_var_kwargs):
        kwargs["owner_id"] = owner_id
    return ingest_fn(file_path, **kwargs)


def _progress_callback(job_id):
    def callback(stage, progress, message=None):
        progress = max(0, min(100, int(progress)))
        job = _load_job(job_id) or {}
        current = int(job.get("progress") or 0)
        if job.get("status") == "processing" and progress < current:
            progress = current
        _update_job(
            job_id,
            status="processing",
            stage=stage,
            progress=progress,
            message=message or STAGE_MESSAGES.get(stage, stage.replace("_", " ").title()),
        )

    return callback


def _remove_temp_file(file_path):
    if file_path and os.path.exists(file_path):
        try:
            os.remove(file_path)
        except OSError:
            logger.warning("Failed to remove upload temp file %s", file_path, exc_info=True)


def run_ingest_job(job_id, file_path, filename=None, ingest_fn=None, owner_id=None):
    progress_callback = _progress_callback(job_id)
    _update_job(
        job_id,
        status="processing",
        stage="extracting",
        progress=max(5, int((_load_job(job_id) or {}).get("progress") or 0)),
        message=STAGE_MESSAGES["extracting"],
    )
    try:
        if ingest_fn is None:
            from pipeline.ingest import ingest_pdf

            ingest_fn = ingest_pdf
        document_id = _call_ingest(
            ingest_fn,
            file_path,
            filename,
            progress_callback,
            owner_id=owner_id,
        )
        _remove_temp_file(file_path)
        _update_job(
            job_id,
            status="completed",
            stage="ready",
            progress=100,
            message="PDF indexed and ready.",
            document_id=document_id,
            result={"document_id": document_id, "filename": filename},
        )
        return document_id
    except ValueError as exc:
        _remove_temp_file(file_path)
        _update_job(
            job_id,
            status="failed",
            progress=100,
            error=str(exc),
            message=str(exc),
        )
        return None
    except RuntimeError as exc:
        _remove_temp_file(file_path)
        _update_job(
            job_id,
            status="failed",
            progress=100,
            error=str(exc),
            message=str(exc),
        )
        return None
    except Exception:
        logger.exception("Unexpected error during background ingestion for job %s", job_id)
        _remove_temp_file(file_path)
        message = "Something went wrong while processing the PDF."
        _update_job(
            job_id,
            status="failed",
            progress=100,
            error=message,
            message=message,
        )
        return None
    finally:
        _remove_temp_file(file_path)


def process_next_job(timeout=5):
    if _redis_client is None:
        raise RuntimeError("REDIS_URL must be configured to run the ingest worker.")
    item = _redis_client.brpop(_QUEUE_KEY, timeout=timeout)
    if not item:
        return None
    _, raw = item
    payload = json.loads(raw)
    return run_ingest_job(
        payload["job_id"],
        payload["file_path"],
        payload.get("filename"),
        owner_id=payload.get("owner_id"),
    )


def worker_main():
    logging.basicConfig(
        level=getattr(logging, os.getenv("LOG_LEVEL", "INFO").upper(), logging.INFO),
        format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
    )
    if _redis_client is None:
        raise SystemExit("REDIS_URL must be configured to run the ingest worker.")
    logger.info("Ingestion worker started, listening on %s", _QUEUE_KEY)
    while True:
        try:
            process_next_job()
        except KeyboardInterrupt:
            break
        except Exception:
            logger.exception("Ingestion worker loop failed")
            time.sleep(1)


def reset_jobs_for_tests():
    global _executor
    with _memory_lock:
        _memory_jobs.clear()
    with _executor_lock:
        if _executor is not None:
            _executor.shutdown(wait=False)
            _executor = None


if __name__ == "__main__":
    worker_main()
