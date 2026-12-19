from functools import lru_cache
import os

from dotenv import load_dotenv
from google import genai

load_dotenv()

GEMINI_EMBEDDING_MODEL = os.getenv("GEMINI_EMBEDDING_MODEL", "gemini-embedding-2")
GEMINI_GENERATION_MODEL = os.getenv("GEMINI_GENERATION_MODEL", "gemini-3.6-flash")
CHROMA_DB_PATH = os.getenv("CHROMA_DB_PATH", "./chroma_db")
CHROMA_COLLECTION_NAME = os.getenv("CHROMA_COLLECTION_NAME", "documents_gemini")
VECTOR_STORE_BACKEND = os.getenv("VECTOR_STORE_BACKEND", "chroma").strip().lower()
CHROMA_HOST = os.getenv("CHROMA_HOST", "localhost").strip()
CHROMA_PORT = int(os.getenv("CHROMA_PORT", "8000") or "8000")
CHROMA_SSL = os.getenv("CHROMA_SSL", "false").lower() == "true"
CHROMA_AUTH_TOKEN = os.getenv("CHROMA_AUTH_TOKEN", "").strip()
PGVECTOR_TABLE_NAME = os.getenv("PGVECTOR_TABLE_NAME", "document_chunks").strip()
PDF_STORAGE_DIR = os.getenv("PDF_STORAGE_DIR", "./data/pdfs")
HYBRID_SEARCH_ENABLED = os.getenv("HYBRID_SEARCH_ENABLED", "true").lower() == "true"

MAX_PDF_SIZE_BYTES = 10 * 1024 * 1024  # 10 MB
CHUNK_SIZE = 2500
CHUNK_OVERLAP = 300
EMBEDDING_BATCH_SIZE = 100
DEFAULT_TOP_K = 5
MAX_RETRIEVAL_DISTANCE = float(os.getenv("MAX_RETRIEVAL_DISTANCE", "1.1"))
MAX_HISTORY_TURNS = 6

LOG_LEVEL = os.getenv("LOG_LEVEL", "INFO").upper()
DATABASE_URL = os.getenv("DATABASE_URL", "").strip()
DEFAULT_INSECURE_SECRET_KEY = "dev-insecure-secret-change-me"
FLASK_SECRET_KEY = os.getenv("FLASK_SECRET_KEY", DEFAULT_INSECURE_SECRET_KEY)
API_AUTH_TOKEN = os.getenv("API_AUTH_TOKEN", "").strip()
# Per-user accounts with document/conversation isolation (requires DATABASE_URL).
AUTH_ENABLED = os.getenv("AUTH_ENABLED", "false").strip().lower() == "true"
AUTH_TOKEN_MAX_AGE_SECONDS = int(os.getenv("AUTH_TOKEN_MAX_AGE_SECONDS", str(7 * 24 * 3600)))
# Email verification for new accounts; only active when SMTP_HOST and MAIL_FROM are set.
EMAIL_VERIFICATION_REQUIRED = os.getenv("EMAIL_VERIFICATION_REQUIRED", "true").strip().lower() == "true"
EMAIL_VERIFICATION_CODE_TTL_SECONDS = int(os.getenv("EMAIL_VERIFICATION_CODE_TTL_SECONDS", str(15 * 60)))
EMAIL_VERIFICATION_MAX_ATTEMPTS = int(os.getenv("EMAIL_VERIFICATION_MAX_ATTEMPTS", "5"))
EMAIL_VERIFICATION_RESEND_COOLDOWN_SECONDS = int(os.getenv("EMAIL_VERIFICATION_RESEND_COOLDOWN_SECONDS", "60"))
RATE_LIMIT_REQUESTS = int(os.getenv("RATE_LIMIT_REQUESTS", "60"))
RATE_LIMIT_WINDOW_SECONDS = int(os.getenv("RATE_LIMIT_WINDOW_SECONDS", "60"))
# Shared rate limiting / token budgets across workers and replicas (in-memory when unset).
REDIS_URL = os.getenv("REDIS_URL", "").strip()
REDIS_KEY_PREFIX = os.getenv("REDIS_KEY_PREFIX", "talktopdf").strip() or "talktopdf"
# Max Gemini tokens per client per UTC day; 0 disables the cap.
TOKEN_BUDGET_PER_DAY = int(os.getenv("TOKEN_BUDGET_PER_DAY", "0") or "0")
# Number of reverse proxies in front of the app whose X-Forwarded-For can be trusted.
TRUSTED_PROXY_COUNT = int(os.getenv("TRUSTED_PROXY_COUNT", "0") or "0")
# Observability & monitoring (all optional; /metrics works out of the box with no API key).
METRICS_ENABLED = os.getenv("METRICS_ENABLED", "true").strip().lower() == "true"
METRICS_AUTH_TOKEN = os.getenv("METRICS_AUTH_TOKEN", "").strip()
SENTRY_DSN = os.getenv("SENTRY_DSN", "").strip()
SENTRY_ENVIRONMENT = os.getenv("SENTRY_ENVIRONMENT", "").strip()
try:
    SENTRY_TRACES_SAMPLE_RATE = float(os.getenv("SENTRY_TRACES_SAMPLE_RATE", "0.0") or "0.0")
except ValueError:
    SENTRY_TRACES_SAMPLE_RATE = 0.0
OTEL_EXPORTER_OTLP_ENDPOINT = os.getenv("OTEL_EXPORTER_OTLP_ENDPOINT", "").strip()
OTEL_SERVICE_NAME = os.getenv("OTEL_SERVICE_NAME", "talktopdf").strip() or "talktopdf"


@lru_cache(maxsize=1)
def get_gemini_client() -> genai.Client:
    """Return a lazily initialized Gemini client, validating API key presence."""
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    if not api_key:
        raise RuntimeError(
            "GEMINI_API_KEY is not configured. "
            "Please set it in your environment or .env file."
        )
    return genai.Client(api_key=api_key)
