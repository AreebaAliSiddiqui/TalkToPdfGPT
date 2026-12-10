from flask import Flask, render_template, request, jsonify
from pipeline.ingest import ingest_pdf

import json
import os
import uuid

from retrieval.retriever import retrieve
from generation.generator import generate_answer

# --- Billing (#24): tiered plans, metering, Stripe ---------------------------
from billing import store as billing_store
from billing.plans import DEFAULT_WORKSPACE, billing_enforced
from billing.stripe_service import create_checkout_session, verify_webhook_signature
from billing.webhook import check_limits, handle_webhook_event


def _workspace_id() -> str:
    return request.headers.get("X-Workspace-Id") or DEFAULT_WORKSPACE


def _limit_reached(check: dict):
    return jsonify({"error": check["reason"] or "Plan limit reached", "plan": check["plan"].name}), 402

app = Flask(__name__)

app.config["MAX_CONTENT_LENGTH"] = 10 * 1024 * 1024  # 10 MB

UPLOAD_FOLDER = os.path.join(app.root_path, "data", "uploads")
os.makedirs(UPLOAD_FOLDER, exist_ok=True)


@app.errorhandler(413)
def file_too_large(error):
    return jsonify({
        "error": "PDF file is too large. Maximum allowed size is 10 MB."
    }), 413


@app.route("/")
def home():
    return render_template("index.html")


# --- Billing routes (#24) -----------------------------------------------------

@app.route("/billing/checkout", methods=["POST"])
def billing_checkout():
    data = request.get_json(silent=True) or {}
    plan = data.get("plan", "pro")
    base = os.environ.get("APP_BASE_URL", request.host_url.rstrip("/"))
    try:
        session = create_checkout_session(
            _workspace_id(), plan,
            success_url=f"{base}/billing/success",
            cancel_url=f"{base}/billing/cancelled",
        )
    except RuntimeError as e:
        return jsonify({"error": str(e)}), 503
    return jsonify(session)


@app.route("/billing/webhook", methods=["POST"])
def billing_webhook():
    secret = os.environ.get("STRIPE_WEBHOOK_SECRET", "")
    payload = request.get_data(cache=False)
    signature = request.headers.get("Stripe-Signature", "")
    if not verify_webhook_signature(payload, signature, secret):
        return jsonify({"error": "Invalid signature"}), 400
    try:
        event = json.loads(payload.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return jsonify({"error": "Invalid JSON"}), 400
    result = handle_webhook_event(event)
    return jsonify({"received": True, **result})


@app.route("/billing/analytics")
def billing_analytics():
    return jsonify(billing_store.analytics(_workspace_id()))


@app.route("/upload", methods=["POST"])
def upload_pdf():
    file = request.files.get("file")

    if not file:
        return jsonify({"error": "No file uploaded"}), 400

    if file.filename == "":
        return jsonify({"error": "No file selected"}), 400

    if not file.filename.lower().endswith(".pdf"):
        return jsonify({"error": "Only PDF files are allowed"}), 400

    # Billing (#24): enforce plan PDF-count limit when enabled.
    workspace_id = _workspace_id()
    if billing_enforced():
        check = check_limits(workspace_id, pdfs=1)
        if not check["allowed"]:
            return _limit_reached(check)

    filename = f"{uuid.uuid4()}.pdf"
    file_path = os.path.join(UPLOAD_FOLDER, filename)

    file.save(file_path)
   
    try:
        
        document_id = ingest_pdf(file_path)

    except ValueError as e:
        if os.path.exists(file_path):
            os.remove(file_path)

        return jsonify({"error": str(e)}), 400

    except RuntimeError as e:
        if os.path.exists(file_path):
            os.remove(file_path)

        return jsonify({
            "error": str(e)
        }), 503

    except Exception:
        if os.path.exists(file_path):
            os.remove(file_path)

        return jsonify({
            "error": "Something went wrong while processing the PDF."
        }), 500

    # Billing (#24): meter the upload (1 pdf). Page metering needs the
    # ingester to return a page count — recorded when available.
    billing_store.record_usage(workspace_id, "pdf", 1)
    return jsonify({
        "message": "PDF uploaded and ingested successfully",
        "document_id": document_id
    })


@app.route("/ask", methods=["POST"])
def ask_question():
    data = request.get_json(silent=True) or {}


    question = data.get("question")
    document_id = data.get("document_id")

    if not question:
        return jsonify({"error": "No question provided"}), 400

    if not document_id:
        return jsonify({"error": "No document selected"}), 400

    # Billing (#24): enforce monthly query limit when enabled.
    workspace_id = _workspace_id()
    if billing_enforced():
        check = check_limits(workspace_id, queries=1)
        if not check["allowed"]:
            return _limit_reached(check)

    try:
        retrieved_chunks = retrieve(
            question,
            document_id
        )

    except RuntimeError as e:
        return jsonify({"error": str(e)}), 503

    except Exception:
        return jsonify({
            "error": "Something went wrong while retrieving information."
        }), 500

    if not retrieved_chunks:
        return jsonify({
            "answer": "Your question doesn't seem to be answered by the active PDF."
        })

    try:
        answer = generate_answer(question, retrieved_chunks)

    except RuntimeError as e:
        return jsonify({"error": str(e)}), 503

    except Exception:
        return jsonify({
            "error": "Something went wrong while generating the answer."
        }), 500

    # Billing (#24): meter the answered query (question kept for analytics gaps).
    billing_store.record_usage(workspace_id, "query", 1, detail=question)

    sources = []

    for chunk in retrieved_chunks:
        sources.append({
            "page_number": chunk["page_number"],
            "chunk_number": chunk["chunk_number"]
    })
    return jsonify({
    "answer": answer,
    "sources":sources
})


if __name__ == "__main__":
    app.run()

