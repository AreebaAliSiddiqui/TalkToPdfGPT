from collections import defaultdict, deque
from datetime import datetime, timezone
import hmac
import logging
import threading
import time
import uuid

logger = logging.getLogger(__name__)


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


class RedisRateLimiter:
    """Sliding-window rate limiter shared across workers/replicas via Redis.

    Each key is a sorted set of request timestamps. A request is added and the
    window counted inside one MULTI/EXEC transaction; if the count exceeds the
    limit the request is removed again and denied, so concurrent workers can never
    over-admit. If Redis is unreachable the limiter degrades to a per-process
    in-memory limiter instead of failing requests.
    """

    def __init__(self, redis_client, max_requests: int = 60, window_seconds: int = 60, prefix: str = "talktopdf"):
        self.redis = redis_client
        self.max_requests = max_requests
        self.window_seconds = window_seconds
        self.prefix = prefix
        self._fallback = SlidingWindowRateLimiter(max_requests, window_seconds)

    def _key(self, key: str) -> str:
        return f"{self.prefix}:ratelimit:{key}"

    def is_allowed(self, key: str) -> bool:
        now_ms = int(time.time() * 1000)
        window_ms = self.window_seconds * 1000
        member = f"{now_ms}-{uuid.uuid4().hex}"
        redis_key = self._key(key)
        try:
            pipe = self.redis.pipeline(transaction=True)
            pipe.zremrangebyscore(redis_key, 0, now_ms - window_ms)
            pipe.zadd(redis_key, {member: now_ms})
            pipe.zcard(redis_key)
            pipe.pexpire(redis_key, window_ms)
            _, _, count, _ = pipe.execute()
            if count > self.max_requests:
                self.redis.zrem(redis_key, member)
                return False
            return True
        except Exception:
            logger.warning("Redis rate limiter unavailable; using in-memory fallback", exc_info=True)
            self._fallback.max_requests = self.max_requests
            self._fallback.window_seconds = self.window_seconds
            return self._fallback.is_allowed(key)

    def reset(self) -> None:
        self._fallback.reset()
        try:
            keys = list(self.redis.scan_iter(match=self._key("*")))
            if keys:
                self.redis.delete(*keys)
        except Exception:
            logger.warning("Failed to reset Redis rate limiter", exc_info=True)


class TokenBudget:
    """Per-key daily cap on Gemini tokens (UTC day), backed by Redis or process memory.

    The cap is checked before a request and actual usage is charged afterwards, so a
    request that starts under budget may finish slightly over it.
    """

    def __init__(self, daily_limit: int, redis_client=None, prefix: str = "talktopdf"):
        self.daily_limit = daily_limit
        self.redis = redis_client
        self.prefix = prefix
        self._local: dict[tuple[str, str], int] = defaultdict(int)
        self._lock = threading.Lock()

    @property
    def enabled(self) -> bool:
        return self.daily_limit > 0

    @staticmethod
    def _day() -> str:
        return datetime.now(timezone.utc).strftime("%Y%m%d")

    def _key(self, key: str, day: str) -> str:
        return f"{self.prefix}:tokens:{key}:{day}"

    def _local_used(self, key: str, day: str) -> int:
        with self._lock:
            return self._local.get((key, day), 0)

    def used(self, key: str) -> int:
        day = self._day()
        if self.redis is not None:
            try:
                return int(self.redis.get(self._key(key, day)) or 0)
            except Exception:
                logger.warning("Redis token budget unavailable; using in-memory fallback", exc_info=True)
        return self._local_used(key, day)

    def remaining(self, key: str) -> int:
        return max(0, self.daily_limit - self.used(key))

    def is_exhausted(self, key: str) -> bool:
        return self.enabled and self.used(key) >= self.daily_limit

    def consume(self, key: str, tokens: int) -> None:
        if tokens <= 0:
            return
        day = self._day()
        if self.redis is not None:
            try:
                redis_key = self._key(key, day)
                pipe = self.redis.pipeline(transaction=True)
                pipe.incrby(redis_key, int(tokens))
                pipe.expire(redis_key, 2 * 24 * 3600)
                pipe.execute()
                return
            except Exception:
                logger.warning("Redis token budget unavailable; using in-memory fallback", exc_info=True)
        with self._lock:
            self._local[(key, day)] += int(tokens)

    def reset(self) -> None:
        with self._lock:
            self._local.clear()
        if self.redis is not None:
            try:
                keys = list(self.redis.scan_iter(match=f"{self.prefix}:tokens:*"))
                if keys:
                    self.redis.delete(*keys)
            except Exception:
                logger.warning("Failed to reset Redis token budget", exc_info=True)


def create_redis_client(redis_url: str):
    """Return a redis client for redis_url, or None when unset/unavailable."""
    if not redis_url:
        return None
    try:
        import redis
    except ImportError:
        logger.error("REDIS_URL is set but the 'redis' package is not installed; using in-memory limits.")
        return None
    return redis.Redis.from_url(
        redis_url,
        socket_connect_timeout=2,
        socket_timeout=2,
        health_check_interval=30,
    )


def create_rate_limiter(redis_client, max_requests: int, window_seconds: int, prefix: str = "talktopdf"):
    """Use the shared Redis limiter when a client is available, else the in-memory one."""
    if redis_client is None:
        return SlidingWindowRateLimiter(max_requests=max_requests, window_seconds=window_seconds)
    return RedisRateLimiter(redis_client, max_requests=max_requests, window_seconds=window_seconds, prefix=prefix)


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
