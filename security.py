from collections import defaultdict, deque
import hmac
import threading
import time


class SlidingWindowRateLimiter:
    """Thread-safe in-memory sliding-window rate limiter keyed by client IP."""

    def __init__(self, max_requests: int = 60, window_seconds: int = 60):
        self.max_requests = max_requests
        self.window_seconds = window_seconds
        self._hits: dict[str, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def is_allowed(self, key: str) -> bool:
        now = time.monotonic()
        cutoff = now - self.window_seconds

        with self._lock:
            bucket = self._hits[key]
            while bucket and bucket[0] <= cutoff:
                bucket.popleft()

            if len(bucket) >= self.max_requests:
                return False

            bucket.append(now)
            return True

    def reset(self) -> None:
        with self._lock:
            self._hits.clear()


def is_valid_pdf_stream(stream) -> bool:
    """Verify that a binary stream starts with the %PDF- magic header."""
    pos = stream.tell()
    try:
        header = stream.read(5)
        return header == b"%PDF-"
    finally:
        stream.seek(pos)


def is_valid_pdf_file(file_path: str) -> bool:
    """Verify that a file on disk starts with the %PDF- magic header."""
    try:
        with open(file_path, "rb") as f:
            return f.read(5) == b"%PDF-"
    except OSError:
        return False


def extract_bearer_token(auth_header: str | None) -> str | None:
    """Return the token from an 'Authorization: Bearer <token>' header, if present."""
    if not auth_header or not auth_header.startswith("Bearer "):
        return None
    token = auth_header[len("Bearer "):].strip()
    return token or None


def verify_bearer_token(auth_header: str | None, expected_token: str) -> bool:
    """Constant-time comparison for optional Bearer token authentication."""
    if not expected_token:
        return True
    if not auth_header or not auth_header.startswith("Bearer "):
        return False
    provided = auth_header[len("Bearer "):].strip()
    return hmac.compare_digest(provided, expected_token)
