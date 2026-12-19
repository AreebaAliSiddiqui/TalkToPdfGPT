"""Object storage abstraction for uploaded PDFs.

Backends:
- ``local`` (default): files live only on the container's filesystem (dev / single host).
- ``s3``: any S3-compatible service (AWS S3, Supabase Storage, Cloudflare R2,
  Backblaze B2, MinIO, or GCS via its S3-interoperable endpoint + HMAC keys).

Select with ``STORAGE_BACKEND=local|s3``. The S3 backend is configured with
``S3_BUCKET``, ``S3_PREFIX``, ``S3_ENDPOINT_URL``, ``S3_REGION``,
``S3_ACCESS_KEY_ID`` and ``S3_SECRET_ACCESS_KEY`` (falls back to the standard
AWS credential chain when the keys are unset).
"""
from __future__ import annotations

from functools import lru_cache
import logging
import os
import shutil

logger = logging.getLogger(__name__)

SUPPORTED_BACKENDS = ("local", "s3")


class ObjectStoreError(RuntimeError):
    """Raised when the configured object store cannot complete an operation."""


class ObjectStore:
    """Minimal key/file interface shared by all storage backends."""

    is_remote = False

    def upload_file(self, local_path: str, key: str) -> None:
        raise NotImplementedError

    def download_file(self, key: str, local_path: str) -> bool:
        """Download key to local_path. Returns False if the object does not exist."""
        raise NotImplementedError

    def exists(self, key: str) -> bool:
        raise NotImplementedError

    def delete(self, key: str) -> bool:
        """Delete key. Returns True if an object was removed."""
        raise NotImplementedError


class LocalObjectStore(ObjectStore):
    """Filesystem-backed store rooted at a directory."""

    def __init__(self, root: str):
        self.root = root

    def _path(self, key: str) -> str:
        parts = [p for p in key.replace("\\", "/").split("/") if p not in ("", ".", "..")]
        if not parts:
            raise ValueError("Object key must not be empty.")
        return os.path.join(self.root, *parts)

    def upload_file(self, local_path: str, key: str) -> None:
        dest = self._path(key)
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        if os.path.abspath(local_path) != os.path.abspath(dest):
            shutil.copyfile(local_path, dest)

    def download_file(self, key: str, local_path: str) -> bool:
        src = self._path(key)
        if not os.path.exists(src):
            return False
        if os.path.abspath(src) != os.path.abspath(local_path):
            os.makedirs(os.path.dirname(local_path) or ".", exist_ok=True)
            shutil.copyfile(src, local_path)
        return True

    def exists(self, key: str) -> bool:
        return os.path.exists(self._path(key))

    def delete(self, key: str) -> bool:
        path = self._path(key)
        if os.path.exists(path):
            os.remove(path)
            return True
        return False


class S3ObjectStore(ObjectStore):
    """S3-compatible object store using boto3."""

    is_remote = True

    def __init__(
        self,
        bucket: str,
        prefix: str = "",
        endpoint_url: str | None = None,
        region: str | None = None,
        access_key_id: str | None = None,
        secret_access_key: str | None = None,
        client=None,
    ):
        if not bucket:
            raise ValueError("S3_BUCKET is required when STORAGE_BACKEND=s3.")
        self.bucket = bucket
        self.prefix = prefix.strip("/") + "/" if prefix.strip("/") else ""
        if client is None:
            try:
                import boto3
                from botocore.config import Config
            except ImportError as e:  # pragma: no cover - exercised only without boto3
                raise ObjectStoreError("boto3 is required for STORAGE_BACKEND=s3.") from e
            client = boto3.client(
                "s3",
                endpoint_url=endpoint_url or None,
                region_name=region or None,
                aws_access_key_id=access_key_id or None,
                aws_secret_access_key=secret_access_key or None,
                config=Config(retries={"max_attempts": 3, "mode": "standard"}),
            )
        self._client = client

    def _key(self, key: str) -> str:
        return f"{self.prefix}{key.lstrip('/')}"

    @staticmethod
    def _is_not_found(error) -> bool:
        response = getattr(error, "response", None) or {}
        code = str((response.get("Error") or {}).get("Code", ""))
        status = (response.get("ResponseMetadata") or {}).get("HTTPStatusCode")
        return code in ("404", "NoSuchKey", "NotFound") or status == 404

    def upload_file(self, local_path: str, key: str) -> None:
        try:
            self._client.upload_file(
                local_path,
                self.bucket,
                self._key(key),
                ExtraArgs={"ContentType": "application/pdf"},
            )
        except Exception as e:
            raise ObjectStoreError(f"Failed to upload {key} to object storage.") from e

    def download_file(self, key: str, local_path: str) -> bool:
        os.makedirs(os.path.dirname(local_path) or ".", exist_ok=True)
        tmp_path = f"{local_path}.part"
        try:
            self._client.download_file(self.bucket, self._key(key), tmp_path)
        except Exception as e:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
            if self._is_not_found(e):
                return False
            raise ObjectStoreError(f"Failed to download {key} from object storage.") from e
        os.replace(tmp_path, local_path)
        return True

    def exists(self, key: str) -> bool:
        try:
            self._client.head_object(Bucket=self.bucket, Key=self._key(key))
            return True
        except Exception as e:
            if self._is_not_found(e):
                return False
            raise ObjectStoreError(f"Failed to check {key} in object storage.") from e

    def delete(self, key: str) -> bool:
        existed = self.exists(key)
        try:
            self._client.delete_object(Bucket=self.bucket, Key=self._key(key))
        except Exception as e:
            raise ObjectStoreError(f"Failed to delete {key} from object storage.") from e
        return existed


def get_storage_backend() -> str:
    backend = os.getenv("STORAGE_BACKEND", "local").strip().lower() or "local"
    if backend in ("gcs", "r2", "b2", "minio", "supabase"):
        # All of these are reached through the S3-compatible API.
        return "s3"
    return backend


@lru_cache(maxsize=4)
def _cached_s3_store(bucket, prefix, endpoint_url, region, access_key_id, secret_access_key):
    return S3ObjectStore(
        bucket=bucket,
        prefix=prefix,
        endpoint_url=endpoint_url,
        region=region,
        access_key_id=access_key_id,
        secret_access_key=secret_access_key,
    )


def get_remote_store() -> ObjectStore | None:
    """Return the configured remote store, or None when STORAGE_BACKEND=local."""
    backend = get_storage_backend()
    if backend == "local":
        return None
    if backend != "s3":
        raise ValueError(
            f"Unsupported STORAGE_BACKEND={backend!r}. Expected one of {SUPPORTED_BACKENDS}."
        )
    return _cached_s3_store(
        os.getenv("S3_BUCKET", "").strip(),
        os.getenv("S3_PREFIX", "pdfs").strip(),
        os.getenv("S3_ENDPOINT_URL", "").strip(),
        os.getenv("S3_REGION", "").strip(),
        os.getenv("S3_ACCESS_KEY_ID", "").strip(),
        os.getenv("S3_SECRET_ACCESS_KEY", "").strip(),
    )
