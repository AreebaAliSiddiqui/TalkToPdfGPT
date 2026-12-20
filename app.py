from datetime import datetime, timedelta, timezone
import json
import logging
import os
import posixpath
import re
import time
import uuid
import zipfile

from flask import Flask, Response, g, has_request_context, jsonify, redirect, render_template, request, session, stream_with_context, url_for
from werkzeug.middleware.proxy_fix import ProxyFix

from auth import (
    AuthError,
    authenticate,
    code_ttl_seconds,
    complete_signup,
    current_owner_id,
    is_auth_enabled,
    is_email_verification_enabled,
    issue_token,
    login_session,
    logout_session,
    normalize_email,
    public_user,
    register_user,
    resend_signup_code,
    resolve_current_user,
    start_signup,
)
from analytics import analytics_bp
from cloud_sync.routes import cloud_sync_bp
from widget import widget_bp
from workspaces import workspaces_bp
from cloud_sync.store import get_sync_store
from config import (
    API_AUTH_TOKEN,
    AUTH_ENABLED,
    DEFAULT_INSECURE_SECRET_KEY,
    FLASK_SECRET_KEY,
    LOG_LEVEL,
    MAX_PDF_SIZE_BYTES,
    METRICS_AUTH_TOKEN,
    METRICS_ENABLED,
    OTEL_EXPORTER_OTLP_ENDPOINT,
    OTEL_SERVICE_NAME,
    RATE_LIMIT_REQUESTS,
    RATE_LIMIT_WINDOW_SECONDS,
    REDIS_KEY_PREFIX,
    REDIS_URL,
    SENTRY_DSN,
    SENTRY_ENVIRONMENT,
    SENTRY_TRACES_SAMPLE_RATE,
    TOKEN_BUDGET_PER_DAY,
    TRUSTED_PROXY_COUNT,
)
from db.database import (
    build_qa_cache_key,
    check_db_health,
    conversation_belongs_to,
    db_delete_conversation,
    db_delete_document,
    db_list_documents,
    db_rename_conversation,
    db_rename_document,
    ensure_conversation,
    get_cached_insights,
    get_cached_qa,
    get_conversation_messages,
    is_db_configured,
    list_conversations,
    record_query_usage,
    save_cached_insights,
    save_cached_qa,
    save_message,
)
from generation.generator import (
    compute_groundedness,
    detect_query_language,
    generate_answer,
    generate_answer_stream,
    generate_document_insights,
    generate_document_quiz,
    is_cross_lingual_query,
    rewrite_query_with_history,
)
from generation.usage import add_usage_listener
from jobs import enqueue_ingest_job, get_job_status
from observability import MetricsRegistry, init_otel, init_sentry
from pipeline.ingest import ingest_pdf
from retrieval.retriever import retrieve, retrieve_per_document
from mailer import MailError, send_verification_code_email
from security import (
    SlidingWindowRateLimiter,
    TokenBudget,
    create_rate_limiter,
    create_redis_client,
    is_valid_pdf_stream,
    verify_bearer_token,
)
from storage.pdf_store import render_pdf_page_png
from vectorstore.chroma_store import (
    delete_document,
    document_belongs_to,
    get_collection,
    get_document_chunks,
    get_vector_store_backend,
    list_documents,
)

logging.basicConfig(
    level=getattr(logging, LOG_LEVEL, logging.INFO),
    format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
)
logger = logging.getLogger(__name__)

app = Flask(__name__)
app.register_blueprint(cloud_sync_bp)
app.register_blueprint(analytics_bp)
app.register_blueprint(widget_bp)
app.register_blueprint(workspaces_bp)
app.secret_key = FLASK_SECRET_KEY
app.config["MAX_CONTENT_LENGTH"] = MAX_PDF_SIZE_BYTES
app.config["TEMPLATES_AUTO_RELOAD"] = True
app.config["SEND_FILE_MAX_AGE_DEFAULT"] = 0
app.config["AUTH_ENABLED"] = AUTH_ENABLED
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
app.config["SESSION_COOKIE_SECURE"] = os.getenv(
    "SESSION_COOKIE_SECURE",
    "true" if os.getenv("FLASK_ENV", "").lower() == "production" else "false",
).lower() == "true"


def validate_auth_secret_key(flask_app=app) -> None:
    """Refuse to run with AUTH_ENABLED=true and the default/empty secret key."""
    if not flask_app.config.get("AUTH_ENABLED"):
        return
    key = flask_app.secret_key or ""
    if not isinstance(key, str) or not key.strip() or key == DEFAULT_INSECURE_SECRET_KEY:
        raise RuntimeError(
            "AUTH_ENABLED=true requires a strong non-default FLASK_SECRET_KEY."
        )


app.config["METRICS_ENABLED"] = METRICS_ENABLED
app.config["METRICS_AUTH_TOKEN"] = METRICS_AUTH_TOKEN
metrics = MetricsRegistry()
add_usage_listener(metrics.record_gemini_tokens)
init_sentry(SENTRY_DSN, environment=SENTRY_ENVIRONMENT, traces_sample_rate=SENTRY_TRACES_SAMPLE_RATE)
init_otel(app, endpoint=OTEL_EXPORTER_OTLP_ENDPOINT, service_name=OTEL_SERVICE_NAME)

validate_auth_secret_key(app)
if TRUSTED_PROXY_COUNT > 0:
    # Use the real client IP from X-Forwarded-For when behind a load balancer.
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=TRUSTED_PROXY_COUNT, x_proto=TRUSTED_PROXY_COUNT)

redis_client = create_redis_client(REDIS_URL)
rate_limiter = create_rate_limiter(
    redis_client,
    max_requests=RATE_LIMIT_REQUESTS,
    window_seconds=RATE_LIMIT_WINDOW_SECONDS,
    prefix=REDIS_KEY_PREFIX,
)
token_budget = TokenBudget(TOKEN_BUDGET_PER_DAY, redis_client=redis_client, prefix=REDIS_KEY_PREFIX)
logger.info(
    "Rate limiting backend: %s; token budget: %s",
    "redis" if redis_client is not None else "memory",
    f"{TOKEN_BUDGET_PER_DAY}/day" if TOKEN_BUDGET_PER_DAY > 0 else "disabled",
)

UPLOAD_FOLDER = os.path.join(app.root_path, "data", "uploads")
os.makedirs(UPLOAD_FOLDER, exist_ok=True)

NO_ANSWER_MESSAGE = "Your question doesn't seem to be answered by the active PDF."

_PROTECTED_PREFIXES = ("/upload", "/ask", "/documents", "/conversations", "/jobs", "/sync", "/api-keys", "/workspaces", "/analytics")
_RATE_LIMITED_PATHS = ("/upload", "/ask", "/ask/stream", "/auth/login", "/auth/register")
_SYNC_CALLBACK_RE = re.compile(r"^/sync/[a-z0-9_]+/callback$")
_GENERATION_PATH_RE = re.compile(r"^/(ask|ask/stream|documents/[^/]+/(insights|quiz))$")
# Verification emails are a spam vector, so sign-ups and resends that send email
# share a much tighter per-IP limit.
resend_limiter = SlidingWindowRateLimiter(max_requests=5, window_seconds=600)
# Per-account attempts are capped too; this stops one IP guessing codes across many accounts.
verify_code_limiter = SlidingWindowRateLimiter(max_requests=20, window_seconds=600)

if AUTH_ENABLED and not is_db_configured():
    logger.error("AUTH_ENABLED=true but DATABASE_URL is not set; protected routes will return 503.")


def _client_key() -> str:
    """Identity used for rate limits and token budgets (client IP)."""
    return f"ip:{request.remote_addr or 'unknown'}"


def _seconds_until_utc_midnight() -> int:
    now = datetime.now(timezone.utc)
    midnight = (now + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    return max(1, int((midnight - now).total_seconds()))


def _charge_token_budget(usage: dict) -> None:
    if token_budget.enabled and has_request_context():
        key = getattr(g, "client_key", None)
        if key:
            token_budget.consume(key, usage.get("total_tokens", 0))


add_usage_listener(_charge_token_budget)


@app.before_request
def _before_request():
    g.request_start = time.monotonic()
    g.client_key = _client_key()

    is_oauth_callback = _SYNC_CALLBACK_RE.fullmatch(request.path) is not None
    if request.path.startswith(_PROTECTED_PREFIXES) and not is_oauth_callback:
        if is_auth_enabled():
            if not is_db_configured():
                return jsonify({"error": "User authentication requires DATABASE_URL."}), 503
            if resolve_current_user() is None:
                return jsonify({"error": "Unauthorized"}), 401
        else:
            expected_token = app.config.get("API_AUTH_TOKEN", API_AUTH_TOKEN)
            if not verify_bearer_token(request.headers.get("Authorization"), expected_token):
                return jsonify({"error": "Unauthorized"}), 401

    if request.path in _RATE_LIMITED_PATHS:
        enforce = not app.config.get("TESTING") or app.config.get("ENABLE_RATE_LIMIT_IN_TESTS")
        if enforce:
            if not rate_limiter.is_allowed(g.client_key):
                resp = jsonify({"error": "Rate limit exceeded. Please try again later."})
                resp.headers["Retry-After"] = str(rate_limiter.window_seconds)
                return resp, 429

    if request.method == "POST" and token_budget.enabled and _GENERATION_PATH_RE.match(request.path):
        if token_budget.is_exhausted(g.client_key):
            resp = jsonify({"error": "Daily AI token budget exhausted. Please try again tomorrow."})
            resp.headers["Retry-After"] = str(_seconds_until_utc_midnight())
            return resp, 429


@app.after_request
def _after_request(response):
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    if request.path.startswith("/static/"):
        response.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"

    tokens = getattr(g, "gemini_tokens", 0)
    if tokens:
        response.headers["X-Gemini-Tokens"] = str(tokens)
    if token_budget.enabled and _GENERATION_PATH_RE.match(request.path):
        response.headers["X-Token-Budget-Remaining"] = str(token_budget.remaining(g.client_key))

    start = getattr(g, "request_start", None)
    if start is not None:
        duration_seconds = time.monotonic() - start
        duration_ms = duration_seconds * 1000
        if request.path != "/metrics":
            route_label = request.url_rule.rule if request.url_rule is not None else "unmatched"
            metrics.record_request(request.method, route_label, response.status_code, duration_seconds)
        logger.info(
            "%s %s -> %s (%.1fms)%s",
            request.method,
            request.path,
            response.status_code,
            duration_ms,
            f" tokens={tokens}" if tokens else "",
        )
    return response


def _parse_ask_payload(data):
    if not isinstance(data, dict):
        return "", None, []

    raw_question = data.get("question")
    question = raw_question.strip() if isinstance(raw_question, str) else ""

    document_ids = data.get("document_ids")
    document_id = data.get("document_id")

    if isinstance(document_ids, list):
        seen = set()
        target_docs = []
        for doc in document_ids:
            if isinstance(doc, str) and doc.strip():
                clean_doc = doc.strip()
                if clean_doc not in seen:
                    seen.add(clean_doc)
                    target_docs.append(clean_doc)
    elif isinstance(document_id, str) and document_id.strip():
        target_docs = document_id.strip()
    else:
        target_docs = None

    raw_history = data.get("history")
    history = []
    if isinstance(raw_history, list):
        for item in raw_history:
            if isinstance(item, dict) and item.get("role") in ("user", "assistant"):
                content = item.get("content")
                if isinstance(content, str) and content.strip():
                    history.append({"role": item["role"], "content": content.strip()})

    return question, target_docs, history


def _parse_ask_options(data):
    if not isinstance(data, dict):
        return "general", False, None
    persona = data.get("persona") or "general"
    compare_mode = bool(data.get("compare_mode", False))
    json_schema = data.get("json_schema")
    return persona, compare_mode, json_schema


def _owner_kwargs():
    """Keyword args that scope a data-layer call to the current user (empty when auth is off)."""
    owner_id = current_owner_id()
    return {"owner_id": owner_id} if owner_id is not None else {}


def _deny_unowned_documents(document_ids):
    """Return a 404 response if any requested document is not owned by the current user."""
    owner_id = current_owner_id()
    if owner_id is None:
        return None
    ids = [document_ids] if isinstance(document_ids, str) else list(document_ids or [])
    try:
        for doc_id in ids:
            if not document_belongs_to(doc_id, owner_id):
                return jsonify({"error": "Document not found"}), 404
    except Exception:
        logger.exception("Document ownership check failed")
        return jsonify({"error": "Unable to verify document access."}), 500
    return None


def _format_sources(retrieved_chunks):
    sources = []
    for idx, chunk in enumerate(retrieved_chunks, start=1):
        text = chunk.get("text", "")
        snippet = text[:220].strip() + ("..." if len(text) > 220 else "")
        source = {
            "index": idx,
            "page_number": chunk["page_number"],
            "chunk_number": chunk["chunk_number"],
        }
        if chunk.get("document_id"):
            source["document_id"] = chunk["document_id"]
        if chunk.get("filename"):
            source["filename"] = chunk["filename"]
        if snippet:
            source["snippet"] = snippet
        sources.append(source)
    return sources


@app.errorhandler(413)
def file_too_large(error):
    return jsonify({
        "error": "PDF file is too large. Maximum allowed size is 10 MB."
    }), 413


@app.route("/")
def home():
    if is_auth_enabled() and (not is_db_configured() or resolve_current_user() is None):
        return redirect(url_for("login_page"))
    return render_template("index.html", auth_enabled=is_auth_enabled(), current_user=getattr(g, "current_user", None))


@app.route("/login", methods=["GET"])
def login_page():
    if not is_auth_enabled():
        return redirect(url_for("home"))
    if is_db_configured() and resolve_current_user() is not None:
        return redirect(url_for("home"))
    verification = is_email_verification_enabled()
    # "Change details" from the verify screen comes back here with the sign-up form pre-filled.
    pending = session.get(_PENDING_SESSION_KEY) if verification else None
    return render_template("login.html", email_verification=verification, pending=pending or {})


_PENDING_SESSION_KEY = "pending_signup"


@app.route("/verify", methods=["GET"])
def verify_page():
    if not is_auth_enabled() or not is_email_verification_enabled():
        return redirect(url_for("login_page"))
    if is_db_configured() and resolve_current_user() is not None:
        return redirect(url_for("home"))
    pending = session.get(_PENDING_SESSION_KEY)
    if not pending or not pending.get("email"):
        return redirect(url_for("login_page") + "#register")
    return render_template(
        "verify.html",
        masked_email=_mask_email(pending["email"]),
        email_sent=pending.get("email_sent", True),
        ttl_minutes=max(1, code_ttl_seconds() // 60),
        cooldown_seconds=app.config.get("EMAIL_VERIFICATION_RESEND_COOLDOWN_SECONDS", 60),
    )


def _pending_email(data: dict):
    """Email from the request body (API clients), else the browser's pending sign-up."""
    return data.get("email") or (session.get(_PENDING_SESSION_KEY) or {}).get("email")


def _auth_data() -> dict:
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        data = request.form.to_dict() if request.form else {}
    return data


def _auth_payload():
    data = _auth_data()
    return data.get("username"), data.get("password")


def _mask_email(email: str | None) -> str | None:
    if not email or "@" not in email:
        return None
    local, domain = email.split("@", 1)
    return f"{local[:1]}{'*' * max(1, min(len(local) - 1, 6))}@{domain}"


def _send_code(pending: dict) -> bool:
    """Email a pending sign-up its code; returns False (and logs) if sending failed."""
    try:
        send_verification_code_email(
            pending["email"], pending["username"], pending["code"], max(1, code_ttl_seconds() // 60)
        )
        return True
    except MailError:
        return False


def _rate_limit_enforced() -> bool:
    return not app.config.get("TESTING") or app.config.get("ENABLE_RATE_LIMIT_IN_TESTS")


def _auth_unavailable():
    if not is_auth_enabled():
        return jsonify({"error": "User authentication is not enabled."}), 404
    if not is_db_configured():
        return jsonify({"error": "User authentication requires DATABASE_URL."}), 503
    return None


@app.route("/auth/register", methods=["POST"])
def auth_register():
    unavailable = _auth_unavailable()
    if unavailable:
        return unavailable
    data = _auth_data()

    if is_email_verification_enabled():
        if _rate_limit_enforced() and not resend_limiter.is_allowed(request.remote_addr or "unknown"):
            return jsonify({"error": "Too many sign-up attempts. Please wait a few minutes and try again."}), 429
        session_pending = session.get(_PENDING_SESSION_KEY) or {}
        req_email = normalize_email(data.get("email"))
        presented_token = session_pending.get("signup_token") if req_email and session_pending.get("email") == req_email else None
        try:
            pending = start_signup(
                data.get("username"),
                data.get("password"),
                data.get("email"),
                signup_token=presented_token,
            )
        except AuthError as e:
            return jsonify({"error": str(e)}), 400
        except Exception:
            logger.exception("Starting sign-up failed")
            return jsonify({"error": "Unable to start sign-up."}), 500
        # A code sent moments ago is still valid (or suppressed to avoid enumeration/takeover), so don't send another.
        sent = _send_code(pending) if pending.get("code") else True
        session[_PENDING_SESSION_KEY] = {
            "email": pending["email"],
            "username": pending["username"],
            "email_sent": sent,
            "signup_token": pending.get("signup_token"),
        }
        return jsonify({
            "verification_required": True,
            "email_sent": sent,
            "email": _mask_email(pending["email"]),
            "next": url_for("verify_page"),
            "message": (
                "Enter the 6-digit code we emailed you to finish creating your account."
                if sent else
                "We couldn't send the verification email. Try resending the code."
            ),
        }), 202

    try:
        user = register_user(data.get("username"), data.get("password"), email=data.get("email"))
    except AuthError as e:
        status = 409 if "Unable to create account" in str(e) else 400
        return jsonify({"error": str(e)}), status
    except Exception:
        logger.exception("User registration failed")
        return jsonify({"error": "Unable to create account."}), 500
    login_session(user)
    return jsonify({"user": public_user(user), "token": issue_token(user["id"], user.get("token_version", 1))}), 201


@app.route("/auth/login", methods=["POST"])
def auth_login():
    unavailable = _auth_unavailable()
    if unavailable:
        return unavailable
    username, password = _auth_payload()
    try:
        user = authenticate(username, password)
    except Exception:
        logger.exception("Login failed")
        return jsonify({"error": "Unable to sign in."}), 500
    if user is None:
        return jsonify({"error": "Invalid username or password."}), 401
    login_session(user)
    return jsonify({"user": public_user(user), "token": issue_token(user["id"], user.get("token_version", 1))})


@app.route("/auth/resend-verification", methods=["POST"])
def auth_resend_verification():
    unavailable = _auth_unavailable()
    if unavailable:
        return unavailable
    if not is_email_verification_enabled():
        return jsonify({"error": "Email verification is not enabled."}), 404
    if _rate_limit_enforced() and not resend_limiter.is_allowed(request.remote_addr or "unknown"):
        return jsonify({"error": "Too many requests. Please wait a few minutes and try again."}), 429

    data = _auth_data()
    try:
        pending = resend_signup_code(_pending_email(data))
        if pending:
            sent = _send_code(pending)
            if session.get(_PENDING_SESSION_KEY):
                session[_PENDING_SESSION_KEY] = {**session[_PENDING_SESSION_KEY], "email_sent": sent}
    except Exception:
        logger.exception("Resending verification code failed")
    # Same answer whether or not a sign-up is pending, so this can't be used to probe emails.
    return jsonify({
        "message": "If a sign-up is waiting for that email, we've sent a new code.",
        "cooldown_seconds": app.config.get("EMAIL_VERIFICATION_RESEND_COOLDOWN_SECONDS", 60),
    })


_CODE_ERRORS = {
    "invalid": (400, "invalid_code", "That code isn't right. Check the email and try again."),
    "expired": (400, "code_expired", "This code has expired. Request a new one."),
    "locked": (400, "code_locked", "Too many attempts. Request a new code."),
    "taken": (409, "signup_conflict", "That username or email was just taken. Please sign up again with different details."),
}


@app.route("/auth/verify-code", methods=["POST"])
def auth_verify_code():
    unavailable = _auth_unavailable()
    if unavailable:
        return unavailable
    if not is_email_verification_enabled():
        return jsonify({"error": "Email verification is not enabled."}), 404
    if _rate_limit_enforced() and not verify_code_limiter.is_allowed(request.remote_addr or "unknown"):
        return jsonify({"error": "Too many attempts. Please wait a few minutes and try again."}), 429

    data = _auth_data()
    try:
        result, user = complete_signup(_pending_email(data), data.get("code"))
    except Exception:
        logger.exception("Verification code check failed")
        return jsonify({"error": "Unable to verify right now. Please try again."}), 500

    if result != "verified":
        status, code, message = _CODE_ERRORS[result]
        if result == "taken":
            session.pop(_PENDING_SESSION_KEY, None)
        return jsonify({"error": message, "code": code}), status

    login_session(user)  # also clears the pending sign-up from the session
    return jsonify({"user": public_user(user), "token": issue_token(user["id"], user.get("token_version", 1))}), 201


@app.route("/auth/logout", methods=["POST"])
def auth_logout():
    logout_session()
    return jsonify({"message": "Logged out"})


@app.route("/auth/me", methods=["GET"])
def auth_me():
    if not is_auth_enabled():
        return jsonify({"auth_enabled": False, "user": None})
    if not is_db_configured():
        return jsonify({"error": "User authentication requires DATABASE_URL."}), 503
    user = resolve_current_user()
    if user is None:
        return jsonify({"error": "Unauthorized"}), 401
    return jsonify({"auth_enabled": True, "user": user})


@app.route("/health", methods=["GET"])
def health():
    return jsonify({"status": "ok"}), 200


@app.route("/metrics", methods=["GET"])
def prometheus_metrics():
    if not app.config.get("METRICS_ENABLED", METRICS_ENABLED):
        return jsonify({"error": "Metrics are disabled."}), 404
    expected = app.config.get("METRICS_AUTH_TOKEN", METRICS_AUTH_TOKEN)
    if expected and not verify_bearer_token(request.headers.get("Authorization"), expected):
        return jsonify({"error": "Unauthorized"}), 401
    return Response(
        metrics.render_prometheus(),
        status=200,
        mimetype="text/plain; version=0.0.4; charset=utf-8",
    )


@app.route("/ready", methods=["GET"])
def ready():
    has_api_key = bool(os.getenv("GEMINI_API_KEY", "").strip())
    vector_backend = get_vector_store_backend()
    try:
        chunk_count = get_collection().count()
    except Exception:
        logger.exception("Readiness check failed: vector store (%s) unreachable", vector_backend)
        return jsonify({
            "status": "not_ready",
            "reason": "vector_store_unavailable",
            "vector_store": vector_backend,
        }), 503

    db_status = "disabled"
    if is_db_configured():
        try:
            check_db_health()
            db_status = "connected"
        except Exception:
            logger.exception("Readiness check failed: database unreachable")
            return jsonify({
                "status": "not_ready",
                "reason": "database_unavailable",
                "vector_store": vector_backend,
            }), 503

    if not has_api_key:
        return jsonify({
            "status": "not_ready",
            "reason": "missing_api_key",
            "database": db_status,
            "vector_store": vector_backend,
        }), 503

    payload = {
        "status": "ready",
        "indexed_chunks": chunk_count,
        "database": db_status,
        "vector_store": vector_backend,
    }
    if redis_client is not None:
        # Redis is optional: when unreachable, limits degrade to per-process memory
        # rather than failing readiness.
        try:
            redis_client.ping()
            payload["redis"] = "connected"
        except Exception:
            logger.warning("Redis unreachable; rate limits fall back to per-process memory", exc_info=True)
            payload["redis"] = "unreachable"
    return jsonify(payload), 200


@app.route("/documents", methods=["GET"])
def get_documents():
    try:
        owner_kwargs = _owner_kwargs()
        documents = db_list_documents(**owner_kwargs) if is_db_configured() else list_documents(**owner_kwargs)
    except Exception:
        logger.exception("Failed to list documents")
        return jsonify({"error": "Unable to load documents."}), 500
    return jsonify({"documents": documents})


@app.route("/documents/<document_id>", methods=["PATCH"])
def rename_document(document_id):
    if not is_db_configured():
        return jsonify({"message": "Document renamed locally"})
    data = request.get_json(silent=True) or {}
    new_name = (data.get("filename") or "").strip() if isinstance(data, dict) else ""
    if not new_name:
        return jsonify({"error": "Filename is required"}), 400
    denied = _deny_unowned_documents(document_id)
    if denied:
        return denied
    try:
        updated = db_rename_document(document_id, new_name, **_owner_kwargs())
    except Exception:
        logger.exception("Failed to rename document %s", document_id)
        return jsonify({"error": "Unable to rename document."}), 500
    if not updated:
        return jsonify({"error": "Document not found"}), 404
    return jsonify({"message": "Document renamed", "filename": new_name})


@app.route("/documents/<document_id>", methods=["DELETE"])
def remove_document(document_id):
    owner_kwargs = _owner_kwargs()
    try:
        deleted_chroma = delete_document(document_id, **owner_kwargs)
        deleted_db = db_delete_document(document_id, **owner_kwargs) if is_db_configured() else False
        deleted = deleted_chroma or deleted_db
    except Exception:
        logger.exception("Failed to delete document %s", document_id)
        return jsonify({"error": "Unable to delete document."}), 500

    try:
        get_sync_store().clear_document_mapping(document_id)
    except Exception:
        logger.warning("Failed to clear cloud sync mapping for document %s", document_id, exc_info=True)

    if not deleted:
        return jsonify({"error": "Document not found"}), 404

    return jsonify({"message": "Document deleted"})


@app.route("/conversations", methods=["GET"])
def get_conversations():
    if not is_db_configured():
        return jsonify({"conversations": []})
    try:
        return jsonify({"conversations": list_conversations(**_owner_kwargs())})
    except Exception:
        logger.exception("Failed to list conversations")
        return jsonify({"error": "Unable to load conversations."}), 500


@app.route("/conversations/<conversation_id>", methods=["GET"])
def get_conversation_detail(conversation_id):
    if not is_db_configured():
        return jsonify({"conversation_id": conversation_id, "messages": []})
    try:
        owner_id = current_owner_id()
        if owner_id is not None and not conversation_belongs_to(conversation_id, owner_id):
            return jsonify({"error": "Conversation not found"}), 404
        return jsonify({
            "conversation_id": conversation_id,
            "messages": get_conversation_messages(conversation_id),
        })
    except Exception:
        logger.exception("Failed to load conversation %s", conversation_id)
        return jsonify({"error": "Unable to load conversation."}), 500


@app.route("/conversations/<conversation_id>", methods=["DELETE"])
def remove_conversation(conversation_id):
    if not is_db_configured():
        return jsonify({"error": "Database not configured"}), 404
    try:
        deleted = db_delete_conversation(conversation_id, **_owner_kwargs())
    except Exception:
        logger.exception("Failed to delete conversation %s", conversation_id)
        return jsonify({"error": "Unable to delete conversation."}), 500

    if not deleted:
        return jsonify({"error": "Conversation not found"}), 404
    return jsonify({"message": "Conversation deleted"})


@app.route("/conversations/<conversation_id>", methods=["PATCH"])
def rename_conversation(conversation_id):
    if not is_db_configured():
        return jsonify({"message": "Conversation renamed locally"})
    data = request.get_json(silent=True) or {}
    new_title = (data.get("title") or "").strip() if isinstance(data, dict) else ""
    if not new_title:
        return jsonify({"error": "Title is required"}), 400
    try:
        updated = db_rename_conversation(conversation_id, new_title, **_owner_kwargs())
    except Exception:
        logger.exception("Failed to rename conversation %s", conversation_id)
        return jsonify({"error": "Unable to rename conversation."}), 500
    if not updated:
        return jsonify({"error": "Conversation not found"}), 404
    return jsonify({"message": "Conversation renamed", "title": new_title})


@app.route("/documents/<document_id>/page/<int:page_number>", methods=["GET"])
def get_document_page_preview(document_id, page_number):
    raw_dpi = request.args.get("dpi", "150")
    try:
        dpi = int(raw_dpi)
    except ValueError:
        dpi = 150
    highlight = request.args.get("highlight", "").strip() or None

    denied = _deny_unowned_documents(document_id)
    if denied:
        return denied

    try:
        png_bytes = render_pdf_page_png(document_id, page_number, dpi=dpi, highlight=highlight)
    except FileNotFoundError:
        return jsonify({"error": "PDF file preview not available for this document."}), 404
    except IndexError as e:
        return jsonify({"error": str(e)}), 404
    except Exception:
        logger.exception("Failed to render page %s of %s", page_number, document_id)
        return jsonify({"error": "Unable to render PDF page."}), 500

    return Response(
        png_bytes,
        mimetype="image/png",
        headers={"Cache-Control": ("private" if is_auth_enabled() else "public") + ", max-age=86400"},
    )


@app.route("/documents/<document_id>/insights", methods=["POST"])
def get_document_insights(document_id):
    denied = _deny_unowned_documents(document_id)
    if denied:
        return denied
    if is_db_configured():
        cached = get_cached_insights(document_id)
        if cached:
            return jsonify(cached)

    chunks = get_document_chunks(document_id)
    if not chunks:
        return jsonify({"error": "Document not found"}), 404

    try:
        insights = generate_document_insights(chunks)
    except RuntimeError as e:
        return jsonify({"error": str(e)}), 503

    if is_db_configured():
        save_cached_insights(document_id, insights)
    return jsonify(insights)


@app.route("/documents/<document_id>/quiz", methods=["POST"])
def get_document_quiz(document_id):
    denied = _deny_unowned_documents(document_id)
    if denied:
        return denied
    chunks = get_document_chunks(document_id)
    if not chunks:
        return jsonify({"error": "Document not found"}), 404

    data = request.get_json(silent=True) or {}
    raw_num = data.get("num_questions", 4) if isinstance(data, dict) else 4
    if raw_num is None:
        num_questions = 4
    else:
        try:
            num_questions = int(raw_num)
        except (TypeError, ValueError):
            return jsonify({"error": "num_questions must be an integer."}), 400
    num_questions = max(1, min(8, num_questions))

    try:
        quiz = generate_document_quiz(chunks, num_questions=num_questions)
    except RuntimeError as e:
        return jsonify({"error": str(e)}), 503
    return jsonify(quiz)


MAX_ZIP_FILES = 25
MAX_ZIP_UNCOMPRESSED_BYTES = 50 * 1024 * 1024  # 50 MB


def _handle_zip_upload(file):
    """Extract and ingest valid PDFs from an uploaded .zip archive safely."""
    zip_path = os.path.join(UPLOAD_FOLDER, f"{uuid.uuid4()}.zip")
    os.makedirs(UPLOAD_FOLDER, exist_ok=True)
    file.save(zip_path)

    ingested = []
    errors = []
    total_uncompressed = 0

    try:
        if not zipfile.is_zipfile(zip_path):
            return jsonify({"error": "Invalid ZIP archive."}), 400

        with zipfile.ZipFile(zip_path, "r") as zf:
            pdf_members = [
                info for info in zf.infolist()
                if not info.is_dir()
                and not info.filename.startswith("__MACOSX/")
                and not os.path.basename(info.filename).startswith("._")
                and info.filename.lower().endswith(".pdf")
            ]

            if not pdf_members:
                return jsonify({"error": "No PDF files found inside ZIP archive."}), 400

            if len(pdf_members) > MAX_ZIP_FILES:
                return jsonify({
                    "error": f"ZIP archive contains too many PDFs (max {MAX_ZIP_FILES})."
                }), 400

            for info in pdf_members:
                normalized_name = info.filename.replace("\\", "/")
                if normalized_name.startswith("__MACOSX/"):
                    continue
                safe_name = posixpath.basename(normalized_name) or "document.pdf"
                if safe_name.startswith("._"):
                    continue
                if info.file_size > MAX_PDF_SIZE_BYTES:
                    errors.append({"filename": safe_name, "error": "Exceeds 10 MB PDF size limit."})
                    continue

                if total_uncompressed + info.file_size > MAX_ZIP_UNCOMPRESSED_BYTES:
                    errors.append({"filename": safe_name, "error": "ZIP uncompressed size exceeds 50 MB limit."})
                    break

                member_path = os.path.join(UPLOAD_FOLDER, f"{uuid.uuid4()}.pdf")
                try:
                    with zf.open(info, "r") as src:
                        first_chunk = src.read(65536)
                        if not first_chunk.startswith(b"%PDF-"):
                            errors.append({"filename": safe_name, "error": "Invalid PDF file content."})
                            continue

                        bytes_written = len(first_chunk)
                        if bytes_written > MAX_PDF_SIZE_BYTES:
                            raise ValueError("Exceeds 10 MB PDF size limit.")
                        if total_uncompressed + bytes_written > MAX_ZIP_UNCOMPRESSED_BYTES:
                            raise ValueError("ZIP uncompressed size exceeds 50 MB limit.")

                        with open(member_path, "wb") as dst:
                            dst.write(first_chunk)
                            while True:
                                chunk = src.read(65536)
                                if not chunk:
                                    break
                                bytes_written += len(chunk)
                                if bytes_written > MAX_PDF_SIZE_BYTES:
                                    raise ValueError("Exceeds 10 MB PDF size limit.")
                                if total_uncompressed + bytes_written > MAX_ZIP_UNCOMPRESSED_BYTES:
                                    raise ValueError("ZIP uncompressed size exceeds 50 MB limit.")
                                dst.write(chunk)

                    total_uncompressed += bytes_written
                    doc_id = ingest_pdf(member_path, filename=safe_name, **_owner_kwargs())
                    ingested.append({"document_id": doc_id, "filename": safe_name})
                except ValueError as e:
                    errors.append({"filename": safe_name, "error": str(e)})
                except RuntimeError as e:
                    errors.append({"filename": safe_name, "error": str(e)})
                except Exception:
                    logger.exception("Unexpected error ingesting %s from ZIP", safe_name)
                    errors.append({"filename": safe_name, "error": "Failed to process PDF."})
                finally:
                    if os.path.exists(member_path):
                        os.remove(member_path)
    finally:
        if os.path.exists(zip_path):
            os.remove(zip_path)

    if not ingested:
        return jsonify({
            "error": errors[0]["error"] if errors else "No valid PDFs could be processed from ZIP.",
            "errors": errors,
        }), 400

    return jsonify({
        "message": f"Ingested {len(ingested)} PDF(s) from ZIP archive",
        "document_id": ingested[0]["document_id"],
        "filename": ingested[0]["filename"],
        "documents": ingested,
        "errors": errors,
    })


@app.route("/upload", methods=["POST"])
def upload_pdf():
    file = request.files.get("file")

    if not file:
        return jsonify({"error": "No file uploaded"}), 400

    if not file.filename:
        return jsonify({"error": "No file selected"}), 400

    lower_name = file.filename.lower()
    if lower_name.endswith(".zip"):
        return _handle_zip_upload(file)

    if not lower_name.endswith(".pdf"):
        return jsonify({"error": "Only PDF files are allowed"}), 400

    if not is_valid_pdf_stream(file.stream):
        return jsonify({"error": "Invalid PDF file content."}), 400

    filename = f"{uuid.uuid4()}.pdf"
    file_path = os.path.join(UPLOAD_FOLDER, filename)
    os.makedirs(UPLOAD_FOLDER, exist_ok=True)

    file.save(file_path)

    try:
        job_id = enqueue_ingest_job(
            file_path,
            filename=file.filename,
            ingest_fn=ingest_pdf,
            owner_id=current_owner_id(),
        )
    except Exception:
        if os.path.exists(file_path):
            os.remove(file_path)
        logger.exception("Unexpected error while queuing PDF ingestion")
        return jsonify({
            "error": "Something went wrong while queuing the PDF."
        }), 500

    status_url = f"/jobs/{job_id}"
    response = jsonify({
        "message": "PDF upload accepted for background processing",
        "job_id": job_id,
        "status": "queued",
        "status_url": status_url,
        "filename": file.filename,
    })
    response.status_code = 202
    response.headers["Location"] = status_url
    return response


@app.route("/jobs/<job_id>", methods=["GET"])
def get_ingest_job(job_id):
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", job_id):
        return jsonify({"error": "Job not found"}), 404
    job = get_job_status(job_id, **_owner_kwargs())
    if job is None:
        return jsonify({"error": "Job not found"}), 404
    return jsonify(job)


def _persist_turn(data, question, answer, sources=None, groundedness=None, cached=False):
    tokens_used = getattr(g, "gemini_tokens", 0) if has_request_context() else 0
    if is_db_configured():
        record_query_usage(
            owner_id=current_owner_id(),
            question=question,
            answered=(answer != NO_ANSWER_MESSAGE),
            groundedness=groundedness,
            tokens_used=tokens_used,
            cached=cached,
        )
    if not is_db_configured():
        return None
    conv_id = ensure_conversation(
        data.get("conversation_id") if isinstance(data, dict) else None,
        title=question[:80],
        **_owner_kwargs(),
    )
    save_message(conv_id, "user", question)
    save_message(conv_id, "assistant", answer, sources=sources, groundedness=groundedness)
    return conv_id


def _detect_active_document_language(target_docs):
    doc_id = target_docs[0] if isinstance(target_docs, list) else target_docs
    if not doc_id:
        return None
    try:
        chunks = get_document_chunks(doc_id, limit=2)
    except Exception:
        return None
    sample_text = " ".join(c.get("text", "") for c in (chunks or []) if isinstance(c, dict))
    return detect_query_language(sample_text)


def _prepare_search_query(question, history, target_docs):
    doc_language = _detect_active_document_language(target_docs)
    if doc_language and doc_language != "English":
        return rewrite_query_with_history(question, history, target_language=doc_language)
    if history or is_cross_lingual_query(question):
        return rewrite_query_with_history(question, history)
    return question


def _lookup_qa_cache(target_docs, question, persona, is_compare, json_schema, history):
    """Return (cache_key, cached_entry) for standalone questions when DB is configured."""
    if history or not is_db_configured():
        return None, None
    cache_key = build_qa_cache_key(
        target_docs,
        question,
        persona=persona,
        compare_mode=is_compare,
        json_schema=json_schema,
    )
    try:
        return cache_key, get_cached_qa(cache_key)
    except Exception:
        logger.warning("Q&A cache lookup failed", exc_info=True)
        return cache_key, None


@app.route("/ask", methods=["POST"])
def ask_question():
    data = request.get_json(silent=True) or {}
    question, target_docs, history = _parse_ask_payload(data)
    persona, compare_mode, json_schema = _parse_ask_options(data)

    if not question:
        return jsonify({"error": "No question provided"}), 400

    if not target_docs:
        return jsonify({"error": "No document selected"}), 400

    denied = _deny_unowned_documents(target_docs)
    if denied:
        return denied

    is_compare = compare_mode and isinstance(target_docs, list) and len(target_docs) >= 2
    cache_key, cached = _lookup_qa_cache(
        target_docs, question, persona, is_compare, json_schema, history
    )
    if cached:
        conv_id = _persist_turn(
            data,
            question,
            cached["answer"],
            sources=cached["sources"],
            groundedness=cached["groundedness"],
        )
        payload = {
            "answer": cached["answer"],
            "sources": cached["sources"],
            "groundedness": cached["groundedness"],
            "cached": True,
        }
        if conv_id:
            payload["conversation_id"] = conv_id
        return jsonify(payload)

    search_query = _prepare_search_query(question, history, target_docs)

    try:
        if is_compare:
            retrieved_chunks = retrieve_per_document(search_query, target_docs, **_owner_kwargs())
        else:
            retrieved_chunks = retrieve(search_query, target_docs, **_owner_kwargs())
    except RuntimeError as e:
        return jsonify({"error": str(e)}), 503
    except Exception:
        logger.exception("Unexpected error during retrieval")
        return jsonify({
            "error": "Something went wrong while retrieving information."
        }), 500

    if not retrieved_chunks:
        conv_id = _persist_turn(
            data,
            question,
            NO_ANSWER_MESSAGE,
            sources=[],
            groundedness=compute_groundedness([], ""),
        )
        payload = {"answer": NO_ANSWER_MESSAGE}
        if conv_id:
            payload["conversation_id"] = conv_id
        return jsonify(payload)

    try:
        if history or persona != "general" or is_compare or json_schema:
            answer = generate_answer(
                question,
                retrieved_chunks,
                history=history,
                persona=persona,
                compare_mode=is_compare,
                json_schema=json_schema,
            )
        else:
            answer = generate_answer(question, retrieved_chunks)
    except RuntimeError as e:
        return jsonify({"error": str(e)}), 503
    except Exception:
        logger.exception("Unexpected error during answer generation")
        return jsonify({
            "error": "Something went wrong while generating the answer."
        }), 500

    sources = _format_sources(retrieved_chunks)
    groundedness = compute_groundedness(retrieved_chunks, answer)
    if cache_key and answer != NO_ANSWER_MESSAGE:
        save_cached_qa(
            cache_key,
            target_docs,
            question,
            persona,
            answer,
            sources=sources,
            groundedness=groundedness,
        )
    conv_id = _persist_turn(data, question, answer, sources=sources, groundedness=groundedness)

    payload = {
        "answer": answer,
        "sources": sources,
        "groundedness": groundedness,
    }
    if conv_id:
        payload["conversation_id"] = conv_id
    return jsonify(payload)


@app.route("/ask/stream", methods=["POST"])
def ask_question_stream():
    data = request.get_json(silent=True) or {}
    question, target_docs, history = _parse_ask_payload(data)
    persona, compare_mode, json_schema = _parse_ask_options(data)

    if not question:
        return jsonify({"error": "No question provided"}), 400

    if not target_docs:
        return jsonify({"error": "No document selected"}), 400

    denied = _deny_unowned_documents(target_docs)
    if denied:
        return denied

    is_compare = compare_mode and isinstance(target_docs, list) and len(target_docs) >= 2
    cache_key, cached = _lookup_qa_cache(
        target_docs, question, persona, is_compare, json_schema, history
    )
    if cached:
        def cached_event_stream():
            if cached["sources"]:
                yield f"data: {json.dumps({'type': 'sources', 'sources': cached['sources']})}\n\n"
            yield f"data: {json.dumps({'type': 'token', 'text': cached['answer']})}\n\n"
            conv_id = None
            try:
                conv_id = _persist_turn(
                    data,
                    question,
                    cached["answer"],
                    sources=cached["sources"],
                    groundedness=cached["groundedness"],
                )
            except Exception:
                logger.warning("Failed to persist cached turn", exc_info=True)
            done_payload = {
                "type": "done",
                "groundedness": cached["groundedness"],
                "cached": True,
            }
            if conv_id:
                done_payload["conversation_id"] = conv_id
            yield f"data: {json.dumps(done_payload)}\n\n"

        return Response(
            stream_with_context(cached_event_stream()),
            mimetype="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "X-Accel-Buffering": "no",
            },
        )

    search_query = _prepare_search_query(question, history, target_docs)

    try:
        if is_compare:
            retrieved_chunks = retrieve_per_document(search_query, target_docs, **_owner_kwargs())
        else:
            retrieved_chunks = retrieve(search_query, target_docs, **_owner_kwargs())
    except RuntimeError as e:
        return jsonify({"error": str(e)}), 503
    except Exception:
        logger.exception("Unexpected error during streaming retrieval")
        return jsonify({
            "error": "Something went wrong while retrieving information."
        }), 500

    def event_stream():
        if not retrieved_chunks:
            empty_g = compute_groundedness([], "")
            conv_id = _persist_turn(data, question, NO_ANSWER_MESSAGE, sources=[], groundedness=empty_g)
            yield f"data: {json.dumps({'type': 'token', 'text': NO_ANSWER_MESSAGE})}\n\n"
            done_payload = {"type": "done", "groundedness": empty_g}
            if conv_id:
                done_payload["conversation_id"] = conv_id
            yield f"data: {json.dumps(done_payload)}\n\n"
            return

        sources = _format_sources(retrieved_chunks)
        yield f"data: {json.dumps({'type': 'sources', 'sources': sources})}\n\n"

        accumulated = []
        try:
            for token in generate_answer_stream(
                question,
                retrieved_chunks,
                history=history,
                persona=persona,
                compare_mode=is_compare,
                json_schema=json_schema,
            ):
                accumulated.append(token)
                yield f"data: {json.dumps({'type': 'token', 'text': token})}\n\n"
            full_answer = "".join(accumulated)
            groundedness = compute_groundedness(retrieved_chunks, full_answer)
            if cache_key and full_answer and full_answer != NO_ANSWER_MESSAGE:
                save_cached_qa(
                    cache_key,
                    target_docs,
                    question,
                    persona,
                    full_answer,
                    sources=sources,
                    groundedness=groundedness,
                )
            conv_id = _persist_turn(data, question, full_answer, sources=sources, groundedness=groundedness)
            done_payload = {"type": "done", "groundedness": groundedness}
            if conv_id:
                done_payload["conversation_id"] = conv_id
            yield f"data: {json.dumps(done_payload)}\n\n"
        except RuntimeError as e:
            yield f"data: {json.dumps({'type': 'error', 'error': str(e)})}\n\n"
        except Exception:
            logger.exception("Unexpected error during streaming generation")
            yield f"data: {json.dumps({'type': 'error', 'error': 'Something went wrong while generating the answer.'})}\n\n"

    return Response(
        stream_with_context(event_stream()),
        mimetype="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "5000"))
    app.run(host="127.0.0.1", port=port)
