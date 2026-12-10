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
from generation.generator import (
    compute_groundedness,
    generate_answer,
    generate_answer_stream,
    generate_document_insights,
    generate_document_quiz,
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

    if request.path in ("/upload", "/ask", "/ask/stream"):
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

    if not has_api_key:
        return jsonify({"status": "not_ready", "reason": "missing_api_key"}), 503

    return jsonify({"status": "ready", "indexed_chunks": chunk_count}), 200


@app.route("/documents", methods=["GET"])
def get_documents():
    try:
        documents = list_documents()
    except Exception:
        logger.exception("Failed to list documents")
        return jsonify({"error": "Unable to load documents."}), 500
    return jsonify({"documents": documents})


@app.route("/documents/<document_id>", methods=["DELETE"])
def remove_document(document_id):
    try:
        deleted = delete_document(document_id)
    except Exception:
        logger.exception("Failed to delete document %s", document_id)
        return jsonify({"error": "Unable to delete document."}), 500

    if not deleted:
        return jsonify({"error": "Document not found"}), 404

    return jsonify({"message": "Document deleted"})


@app.route("/documents/<document_id>/page/<int:page_number>", methods=["GET"])
def get_document_page_preview(document_id, page_number):
    try:
        png_bytes = render_pdf_page_png(document_id, page_number)
    except FileNotFoundError:
        return jsonify({"error": "PDF file preview not available for this document."}), 404
    except IndexError as e:
        return jsonify({"error": str(e)}), 404
    except Exception:
        logger.exception("Failed to render page %s of %s", page_number, document_id)
        return jsonify({"error": "Unable to render PDF page."}), 500

    return Response(png_bytes, mimetype="image/png")


@app.route("/documents/<document_id>/insights", methods=["POST"])
def get_document_insights(document_id):
    chunks = get_document_chunks(document_id)
    if not chunks:
        return jsonify({"error": "Document not found"}), 404

    try:
        insights = generate_document_insights(chunks)
    except RuntimeError as e:
        return jsonify({"error": str(e)}), 503
    return jsonify(insights)


@app.route("/documents/<document_id>/quiz", methods=["POST"])
def get_document_quiz(document_id):
    chunks = get_document_chunks(document_id)
    if not chunks:
        return jsonify({"error": "Document not found"}), 404

    data = request.get_json(silent=True) or {}
    num_questions = data.get("num_questions", 4) if isinstance(data, dict) else 4
    num_questions = max(1, min(8, int(num_questions)))

    try:
        quiz = generate_document_quiz(chunks, num_questions=num_questions)
    except RuntimeError as e:
        return jsonify({"error": str(e)}), 503
    return jsonify(quiz)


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


@app.route("/ask", methods=["POST"])
def ask_question():
    data = request.get_json(silent=True) or {}
    question, target_docs, history = _parse_ask_payload(data)
    persona, compare_mode, json_schema = _parse_ask_options(data)

    if not question:
        return jsonify({"error": "No question provided"}), 400

    if not target_docs:
        return jsonify({"error": "No document selected"}), 400

    search_query = rewrite_query_with_history(question, history) if history else question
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
        return jsonify({"answer": NO_ANSWER_MESSAGE})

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

    return jsonify({
        "answer": answer,
        "sources": _format_sources(retrieved_chunks),
        "groundedness": compute_groundedness(retrieved_chunks, answer),
    })


@app.route("/ask/stream", methods=["POST"])
def ask_question_stream():
    data = request.get_json(silent=True) or {}
    question, target_docs, history = _parse_ask_payload(data)
    persona, compare_mode, json_schema = _parse_ask_options(data)

    if not question:
        return jsonify({"error": "No question provided"}), 400

    if not target_docs:
        return jsonify({"error": "No document selected"}), 400

    search_query = rewrite_query_with_history(question, history) if history else question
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
            yield f"data: {json.dumps({'type': 'token', 'text': NO_ANSWER_MESSAGE})}\n\n"
            yield f"data: {json.dumps({'type': 'done', 'groundedness': compute_groundedness([], '')})}\n\n"
            return

        yield f"data: {json.dumps({'type': 'sources', 'sources': _format_sources(retrieved_chunks)})}\n\n"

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
            groundedness = compute_groundedness(retrieved_chunks, "".join(accumulated))
            yield f"data: {json.dumps({'type': 'done', 'groundedness': groundedness})}\n\n"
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
