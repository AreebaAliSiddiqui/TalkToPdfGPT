import json
import logging
import os
import time
import uuid

from flask import Flask, Response, g, jsonify, render_template, request, stream_with_context

from config import (
    API_AUTH_TOKEN,
    FLASK_SECRET_KEY,
    LOG_LEVEL,
    MAX_PDF_SIZE_BYTES,
    RATE_LIMIT_REQUESTS,
    RATE_LIMIT_WINDOW_SECONDS,
)
from db.database import (
    check_db_health,
    db_delete_conversation,
    db_delete_document,
    db_list_documents,
    db_rename_conversation,
    db_rename_document,
    ensure_conversation,
    get_cached_insights,
    get_conversation_messages,
    is_db_configured,
    list_conversations,
    save_cached_insights,
    save_message,
)
from generation.generator import (
    DEFAULT_PLAYBOOKS,
    audit_document_playbook,
    compute_groundedness,
    detect_query_language,
    generate_answer,
    generate_answer_stream,
    generate_document_insights,
    generate_document_quiz,
    is_cross_lingual_query,
    rewrite_query_with_history,
)
from pipeline.ingest import ingest_pdf
from retrieval.retriever import retrieve, retrieve_per_document
from security import SlidingWindowRateLimiter, is_valid_pdf_stream, verify_bearer_token
from storage.pdf_store import render_pdf_page_png
from vectorstore.chroma_store import (
    delete_document,
    get_collection,
    get_document_chunks,
    list_documents,
)

logging.basicConfig(
    level=getattr(logging, LOG_LEVEL, logging.INFO),
    format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
)
logger = logging.getLogger(__name__)

app = Flask(__name__)
app.secret_key = FLASK_SECRET_KEY
app.config["MAX_CONTENT_LENGTH"] = MAX_PDF_SIZE_BYTES
app.config["TEMPLATES_AUTO_RELOAD"] = True
app.config["SEND_FILE_MAX_AGE_DEFAULT"] = 0

rate_limiter = SlidingWindowRateLimiter(
    max_requests=RATE_LIMIT_REQUESTS,
    window_seconds=RATE_LIMIT_WINDOW_SECONDS,
)

UPLOAD_FOLDER = os.path.join(app.root_path, "data", "uploads")
os.makedirs(UPLOAD_FOLDER, exist_ok=True)

NO_ANSWER_MESSAGE = "Your question doesn't seem to be answered by the active PDF."

_PROTECTED_PREFIXES = ("/upload", "/ask", "/documents")


@app.before_request
def _before_request():
    g.request_start = time.monotonic()

    if request.path.startswith(_PROTECTED_PREFIXES):
        expected_token = app.config.get("API_AUTH_TOKEN", API_AUTH_TOKEN)
        if not verify_bearer_token(request.headers.get("Authorization"), expected_token):
            return jsonify({"error": "Unauthorized"}), 401

    if request.path in ("/upload", "/ask", "/ask/stream") or request.path.endswith("/audit"):
        enforce = not app.config.get("TESTING") or app.config.get("ENABLE_RATE_LIMIT_IN_TESTS")
        if enforce:
            client_ip = request.remote_addr or "unknown"
            if not rate_limiter.is_allowed(client_ip):
                return jsonify({"error": "Rate limit exceeded. Please try again later."}), 429


@app.after_request
def _after_request(response):
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    if request.path.startswith("/static/"):
        response.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"

    start = getattr(g, "request_start", None)
    if start is not None:
        duration_ms = (time.monotonic() - start) * 1000
        logger.info("%s %s -> %s (%.1fms)", request.method, request.path, response.status_code, duration_ms)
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
    return render_template("index.html")


@app.route("/health", methods=["GET"])
def health():
    return jsonify({"status": "ok"}), 200


@app.route("/ready", methods=["GET"])
def ready():
    has_api_key = bool(os.getenv("GEMINI_API_KEY", "").strip())
    try:
        chunk_count = get_collection().count()
    except Exception:
        logger.exception("Readiness check failed: vector store unreachable")
        return jsonify({"status": "not_ready", "reason": "vector_store_unavailable"}), 503

    db_status = "disabled"
    if is_db_configured():
        try:
            check_db_health()
            db_status = "connected"
        except Exception:
            logger.exception("Readiness check failed: database unreachable")
            return jsonify({"status": "not_ready", "reason": "database_unavailable"}), 503

    if not has_api_key:
        return jsonify({"status": "not_ready", "reason": "missing_api_key", "database": db_status}), 503

    return jsonify({"status": "ready", "indexed_chunks": chunk_count, "database": db_status}), 200


@app.route("/documents", methods=["GET"])
def get_documents():
    try:
        documents = db_list_documents() if is_db_configured() else list_documents()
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
    try:
        updated = db_rename_document(document_id, new_name)
    except Exception:
        logger.exception("Failed to rename document %s", document_id)
        return jsonify({"error": "Unable to rename document."}), 500
    if not updated:
        return jsonify({"error": "Document not found"}), 404
    return jsonify({"message": "Document renamed", "filename": new_name})


@app.route("/documents/<document_id>", methods=["DELETE"])
def remove_document(document_id):
    try:
        deleted_chroma = delete_document(document_id)
        deleted_db = db_delete_document(document_id) if is_db_configured() else False
        deleted = deleted_chroma or deleted_db
    except Exception:
        logger.exception("Failed to delete document %s", document_id)
        return jsonify({"error": "Unable to delete document."}), 500

    if not deleted:
        return jsonify({"error": "Document not found"}), 404

    return jsonify({"message": "Document deleted"})


@app.route("/conversations", methods=["GET"])
def get_conversations():
    if not is_db_configured():
        return jsonify({"conversations": []})
    try:
        return jsonify({"conversations": list_conversations()})
    except Exception:
        logger.exception("Failed to list conversations")
        return jsonify({"error": "Unable to load conversations."}), 500


@app.route("/conversations/<conversation_id>", methods=["GET"])
def get_conversation_detail(conversation_id):
    if not is_db_configured():
        return jsonify({"conversation_id": conversation_id, "messages": []})
    try:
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
        deleted = db_delete_conversation(conversation_id)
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
        updated = db_rename_conversation(conversation_id, new_title)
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
        headers={"Cache-Control": "public, max-age=86400"},
    )


@app.route("/documents/<document_id>/insights", methods=["POST"])
def get_document_insights(document_id):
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


MAX_AUDIT_RULES = 15
MAX_AUDIT_RULE_LENGTH = 500
MAX_AUDIT_CHUNKS = 60


@app.route("/playbooks", methods=["GET"])
def list_playbooks():
    return jsonify({"playbooks": list(DEFAULT_PLAYBOOKS.values())})


def _collect_audit_evidence(document_id: str, rules: list[str], all_chunks: list[dict]) -> tuple[list[dict], bool]:
    """Gather retrieved per-rule chunks merged with full-document chunks up to MAX_AUDIT_CHUNKS."""
    merged = {}
    for rule in rules:
        try:
            hits = retrieve(rule, document_id, n_results=3)
        except Exception:
            hits = []
        for c in hits:
            key = (c.get("page_number", 1), c.get("chunk_number", 1))
            merged.setdefault(key, c)

    for c in all_chunks:
        if len(merged) >= MAX_AUDIT_CHUNKS:
            break
        key = (c.get("page_number", 1), c.get("chunk_number", 1))
        merged.setdefault(key, c)

    complete_coverage = len(merged) >= len(all_chunks)
    ordered = [merged[k] for k in sorted(merged.keys())]
    return ordered, complete_coverage


@app.route("/documents/<document_id>/audit", methods=["POST"])
def audit_document(document_id):
    all_chunks = get_document_chunks(document_id, limit=None)
    if not all_chunks:
        return jsonify({"error": "Document not found"}), 404

    data = request.get_json(silent=True)
    if data is None:
        data = {}
    if not isinstance(data, dict):
        return jsonify({"error": "Invalid JSON payload."}), 400

    raw_playbook_id = data.get("playbook_id")
    raw_rules = data.get("rules")

    playbook_id = raw_playbook_id.strip() if isinstance(raw_playbook_id, str) else ""
    playbook_name = "Custom Playbook"

    if raw_rules is not None:
        if not isinstance(raw_rules, list):
            return jsonify({"error": "rules must be a list of rule strings."}), 400
        rules = []
        for item in raw_rules:
            if not isinstance(item, str):
                return jsonify({"error": "Each rule must be a string."}), 400
            clean_rule = item.strip()
            if not clean_rule:
                continue
            if len(clean_rule) > MAX_AUDIT_RULE_LENGTH:
                return jsonify({
                    "error": f"Each rule must be at most {MAX_AUDIT_RULE_LENGTH} characters."
                }), 400
            rules.append(clean_rule)
        if not rules:
            return jsonify({"error": "At least one non-empty rule is required."}), 400
        if len(rules) > MAX_AUDIT_RULES:
            return jsonify({
                "error": f"At most {MAX_AUDIT_RULES} rules are allowed per audit."
            }), 400
        if playbook_id in DEFAULT_PLAYBOOKS:
            playbook_name = DEFAULT_PLAYBOOKS[playbook_id]["name"]
    elif playbook_id:
        preset = DEFAULT_PLAYBOOKS.get(playbook_id)
        if not preset:
            return jsonify({"error": "Unknown playbook_id."}), 400
        playbook_name = preset["name"]
        rules = list(preset["rules"])
    else:
        preset = DEFAULT_PLAYBOOKS["msa"]
        playbook_id = preset["id"]
        playbook_name = preset["name"]
        rules = list(preset["rules"])

    evidence_chunks, complete_coverage = _collect_audit_evidence(document_id, rules, all_chunks)

    try:
        audit_result = audit_document_playbook(
            rules,
            evidence_chunks,
            complete_coverage=complete_coverage,
        )
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    except RuntimeError as e:
        return jsonify({"error": str(e)}), 503

    return jsonify({
        "document_id": document_id,
        "playbook_id": playbook_id or None,
        "playbook_name": playbook_name,
        "summary": audit_result["summary"],
        "results": audit_result["results"],
    })


@app.route("/upload", methods=["POST"])
def upload_pdf():
    file = request.files.get("file")

    if not file:
        return jsonify({"error": "No file uploaded"}), 400

    if not file.filename:
        return jsonify({"error": "No file selected"}), 400

    if not file.filename.lower().endswith(".pdf"):
        return jsonify({"error": "Only PDF files are allowed"}), 400

    if not is_valid_pdf_stream(file.stream):
        return jsonify({"error": "Invalid PDF file content."}), 400

    filename = f"{uuid.uuid4()}.pdf"
    file_path = os.path.join(UPLOAD_FOLDER, filename)
    os.makedirs(UPLOAD_FOLDER, exist_ok=True)

    file.save(file_path)

    try:
        document_id = ingest_pdf(file_path, filename=file.filename)
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    except RuntimeError as e:
        return jsonify({"error": str(e)}), 503
    except Exception:
        logger.exception("Unexpected error during PDF ingestion")
        return jsonify({
            "error": "Something went wrong while processing the PDF."
        }), 500
    finally:
        if os.path.exists(file_path):
            os.remove(file_path)

    return jsonify({
        "message": "PDF uploaded and ingested successfully",
        "document_id": document_id,
        "filename": file.filename,
    })


def _persist_turn(data, question, answer, sources=None, groundedness=None):
    if not is_db_configured():
        return None
    conv_id = ensure_conversation(
        data.get("conversation_id") if isinstance(data, dict) else None,
        title=question[:80],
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


@app.route("/ask", methods=["POST"])
def ask_question():
    data = request.get_json(silent=True) or {}
    question, target_docs, history = _parse_ask_payload(data)
    persona, compare_mode, json_schema = _parse_ask_options(data)

    if not question:
        return jsonify({"error": "No question provided"}), 400

    if not target_docs:
        return jsonify({"error": "No document selected"}), 400

    search_query = _prepare_search_query(question, history, target_docs)
    is_compare = compare_mode and isinstance(target_docs, list) and len(target_docs) >= 2

    try:
        if is_compare:
            retrieved_chunks = retrieve_per_document(search_query, target_docs)
        else:
            retrieved_chunks = retrieve(search_query, target_docs)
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

    search_query = _prepare_search_query(question, history, target_docs)
    is_compare = compare_mode and isinstance(target_docs, list) and len(target_docs) >= 2

    try:
        if is_compare:
            retrieved_chunks = retrieve_per_document(search_query, target_docs)
        else:
            retrieved_chunks = retrieve(search_query, target_docs)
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
