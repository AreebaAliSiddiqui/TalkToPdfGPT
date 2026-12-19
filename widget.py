"""Embeddable Ask-Our-Docs widget and scoped metered API keys (#35)."""

import json
import logging

from flask import Blueprint, Response, current_app, jsonify, request, stream_with_context

from auth import current_owner_id, is_auth_enabled
from db.database import (
    create_scoped_api_key,
    filter_owned_documents,
    is_db_configured,
    list_scoped_api_keys,
    resolve_and_meter_api_key,
    revoke_scoped_api_key,
)
from generation.generator import compute_groundedness, generate_answer_stream
from retrieval.retriever import retrieve
from security import SlidingWindowRateLimiter, extract_bearer_token

logger = logging.getLogger(__name__)

widget_bp = Blueprint("widget", __name__)
widget_limiter = SlidingWindowRateLimiter(max_requests=30, window_seconds=60)

_NO_ANSWER_MESSAGE = "Your question doesn't seem to be answered by the provided documentation."

_CORS_HEADERS = {
    "Access-Control-Allow-Origin": "*",
    "Access-Control-Allow-Headers": "Content-Type, Authorization, X-API-Key",
    "Access-Control-Allow-Methods": "POST, OPTIONS",
}

_WIDGET_JS = r"""(function () {
  var script = document.currentScript || (function () {
    var s = document.getElementsByTagName("script");
    return s[s.length - 1];
  })();
  var apiKey = (script && script.getAttribute("data-api-key")) || "";
  var baseUrl = (script && script.getAttribute("data-base-url")) || "";
  if (!baseUrl && script && script.src) {
    try { baseUrl = new URL(script.src).origin; } catch (e) { baseUrl = ""; }
  }
  baseUrl = baseUrl.replace(/\/+$/, "");
  var title = (script && script.getAttribute("data-title")) || "Ask our Docs";
  var rawAccent = (script && script.getAttribute("data-accent")) || "#0B6B63";
  var accent = /^#[0-9a-fA-F]{3,8}$/.test(rawAccent.trim()) ? rawAccent.trim() : "#0B6B63";
  var themeAttr = ((script && script.getAttribute("data-theme")) || "auto").toLowerCase();
  var isDark = themeAttr === "dark" || (themeAttr !== "light" && (
    document.documentElement.getAttribute("data-theme") === "dark" ||
    (window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches)
  ));

  if (!apiKey) {
    console.warn("[TalkToPdf Widget] Missing data-api-key attribute.");
    return;
  }

  var root = document.createElement("div");
  root.id = "talktopdf-widget-root";
  var shadow = root.attachShadow ? root.attachShadow({ mode: "open" }) : root;
  var themeVars = isDark
    ? "--w-bg:#161b18;--w-surface:#0f1311;--w-surface-2:#1d2420;--w-border:#28312c;--w-text:#ece8dd;--w-muted:#a8a394;"
    : "--w-bg:#fffdf8;--w-surface:#f6f1e7;--w-surface-2:#efe8da;--w-border:#e2d9c6;--w-text:#1b1a17;--w-muted:#5c574c;";

  shadow.innerHTML =
    '<style>' +
    ':host{all:initial;' + themeVars + 'font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif;}' +
    '.btn{position:fixed;right:20px;bottom:20px;z-index:2147483000;background:' + accent + ';color:#fff;border:none;border-radius:999px;padding:12px 18px;font-size:14px;font-weight:600;cursor:pointer;box-shadow:0 8px 24px rgba(0,0,0,.28);}' +
    '.panel{position:fixed;right:20px;bottom:76px;z-index:2147483000;width:370px;max-width:calc(100vw - 32px);height:500px;max-height:calc(100vh - 104px);background:var(--w-bg);color:var(--w-text);border:1px solid var(--w-border);border-radius:14px;box-shadow:0 20px 50px rgba(0,0,0,.35);display:none;flex-direction:column;overflow:hidden;}' +
    '.panel.open{display:flex;}' +
    '.head{padding:12px 14px;background:' + accent + ';color:#fff;display:flex;justify-content:space-between;align-items:center;gap:8px;font-weight:600;font-size:14px;}' +
    '.head-actions{display:flex;align-items:center;gap:8px;}' +
    '.clear-btn{background:rgba(255,255,255,.18);border:none;color:#fff;font-size:11px;padding:4px 8px;border-radius:6px;cursor:pointer;}' +
    '.clear-btn:hover{background:rgba(255,255,255,.28);}' +
    '.close{background:none;border:none;color:#fff;font-size:18px;cursor:pointer;line-height:1;}' +
    '.msgs{flex:1;overflow-y:auto;padding:12px;display:flex;flex-direction:column;gap:10px;background:var(--w-surface);}' +
    '.msg{padding:10px 12px;border-radius:10px;font-size:13px;line-height:1.55;max-width:90%;white-space:pre-wrap;word-break:break-word;}' +
    '.msg.user{align-self:flex-end;background:' + accent + ';color:#fff;}' +
    '.msg.bot{align-self:flex-start;background:var(--w-bg);border:1px solid var(--w-border);color:var(--w-text);}' +
    '.msg.bot.typing{color:var(--w-muted);font-style:italic;}' +
    '.meta{margin-top:8px;padding-top:6px;border-top:1px solid var(--w-border);display:flex;flex-wrap:wrap;gap:6px;align-items:center;}' +
    '.pill{font-size:11px;padding:2px 7px;border-radius:999px;background:var(--w-surface-2);color:var(--w-text);font-weight:600;}' +
    '.pill.High{background:rgba(31,122,77,.18);color:#4ade80;}' +
    '.pill.Medium{background:rgba(240,163,94,.18);color:#f0a35e;}' +
    '.pill.Low{background:rgba(240,138,147,.18);color:#f08a93;}' +
    '.src{font-size:11px;color:var(--w-muted);background:var(--w-surface);padding:2px 7px;border-radius:6px;border:1px solid var(--w-border);}' +
    '.form{display:flex;gap:8px;padding:10px;border-top:1px solid var(--w-border);background:var(--w-bg);}' +
    '.inp{flex:1;border:1px solid var(--w-border);border-radius:8px;padding:8px 10px;font-size:13px;outline:none;background:var(--w-surface);color:var(--w-text);}' +
    '.inp::placeholder{color:var(--w-muted);}' +
    '.inp:focus{border-color:' + accent + ';}' +
    '.send{background:' + accent + ';color:#fff;border:none;border-radius:8px;padding:8px 14px;font-size:13px;font-weight:600;cursor:pointer;}' +
    '.send:disabled{opacity:.5;cursor:not-allowed;}' +
    '</style>' +
    '<button class="btn" type="button" aria-label="Open docs assistant">' + title.replace(/</g, "&lt;") + '</button>' +
    '<div class="panel" role="dialog" aria-label="' + title.replace(/"/g, "&quot;") + '">' +
    '  <div class="head"><span>' + title.replace(/</g, "&lt;") + '</span><div class="head-actions"><button class="clear-btn" type="button">Clear</button><button class="close" type="button" aria-label="Close">×</button></div></div>' +
    '  <div class="msgs"><div class="msg bot">Ask anything about our documentation.</div></div>' +
    '  <form class="form"><input class="inp" type="text" placeholder="Ask a question..." required><button class="send" type="submit">Ask</button></form>' +
    '</div>';

  document.body.appendChild(root);
  var btn = shadow.querySelector(".btn");
  var panel = shadow.querySelector(".panel");
  var clearBtn = shadow.querySelector(".clear-btn");
  var closeBtn = shadow.querySelector(".close");
  var msgs = shadow.querySelector(".msgs");
  var form = shadow.querySelector(".form");
  var inp = shadow.querySelector(".inp");
  var send = shadow.querySelector(".send");

  btn.addEventListener("click", function () { panel.classList.toggle("open"); if (panel.classList.contains("open")) inp.focus(); });
  closeBtn.addEventListener("click", function () { panel.classList.remove("open"); });
  clearBtn.addEventListener("click", function () { msgs.innerHTML = '<div class="msg bot">Ask anything about our documentation.</div>'; });

  form.addEventListener("submit", async function (e) {
    e.preventDefault();
    var q = inp.value.trim();
    if (!q) return;
    inp.value = "";
    send.disabled = true;

    var uDiv = document.createElement("div");
    uDiv.className = "msg user";
    uDiv.textContent = q;
    msgs.appendChild(uDiv);

    var bDiv = document.createElement("div");
    bDiv.className = "msg bot typing";
    bDiv.textContent = "Searching documentation...";
    msgs.appendChild(bDiv);
    msgs.scrollTop = msgs.scrollHeight;

    try {
      var res = await fetch(baseUrl + "/api/widget/ask/stream", {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-API-Key": apiKey },
        body: JSON.stringify({ question: q })
      });
      if (!res.ok) {
        bDiv.classList.remove("typing");
        var err = await res.json().catch(function () { return {}; });
        bDiv.textContent = err.error || ("Request failed (" + res.status + ")");
        return;
      }
      var reader = res.body.getReader();
      var dec = new TextDecoder();
      var buf = "";
      var answer = "";
      var sources = [];
      var groundedness = null;
      while (true) {
        var chunk = await reader.read();
        if (chunk.done) break;
        buf += dec.decode(chunk.value, { stream: true });
        var parts = buf.split("\n\n");
        buf = parts.pop() || "";
        for (var i = 0; i < parts.length; i++) {
          var line = parts[i].trim();
          if (line.indexOf("data:") !== 0) continue;
          var ev = JSON.parse(line.slice(5).trim());
          if (ev.type === "sources") {
            sources = ev.sources || [];
            if (!answer) bDiv.textContent = "Writing answer...";
          } else if (ev.type === "token") {
            bDiv.classList.remove("typing");
            answer += ev.text;
            bDiv.textContent = answer;
            msgs.scrollTop = msgs.scrollHeight;
          } else if (ev.type === "done") {
            groundedness = ev.groundedness || null;
          } else if (ev.type === "error") {
            bDiv.classList.remove("typing");
            bDiv.textContent = ev.error || "Error generating answer.";
          }
        }
      }
      bDiv.classList.remove("typing");
      if (sources.length || groundedness) {
        var mDiv = document.createElement("div");
        mDiv.className = "meta";
        if (groundedness && groundedness.level) {
          var gSpan = document.createElement("span");
          gSpan.className = "pill " + groundedness.level;
          gSpan.textContent = groundedness.level + " grounding";
          mDiv.appendChild(gSpan);
        }
        for (var j = 0; j < sources.length; j++) {
          var s = sources[j];
          var sSpan = document.createElement("span");
          sSpan.className = "src";
          sSpan.textContent = "[" + (s.index || (j + 1)) + "] " + (s.filename || "Doc") + " p." + s.page_number;
          mDiv.appendChild(sSpan);
        }
        bDiv.appendChild(mDiv);
      }
    } catch (err) {
      bDiv.classList.remove("typing");
      bDiv.textContent = "Network error contacting docs assistant.";
    } finally {
      send.disabled = false;
      msgs.scrollTop = msgs.scrollHeight;
    }
  });
})();
"""


def _extract_widget_api_key() -> str:
    header_key = (request.headers.get("X-API-Key") or "").strip()
    if header_key:
        return header_key
    bearer = extract_bearer_token(request.headers.get("Authorization"))
    return (bearer or "").strip()


@widget_bp.route("/api-keys", methods=["GET"])
def get_api_keys():
    if not is_db_configured():
        return jsonify({"error": "DATABASE_URL is required for API keys."}), 503
    owner_id = current_owner_id()
    return jsonify({"api_keys": list_scoped_api_keys(owner_id=owner_id)})


@widget_bp.route("/api-keys", methods=["POST"])
def create_api_key_route():
    if not is_db_configured():
        return jsonify({"error": "DATABASE_URL is required for API keys."}), 503
    data = request.get_json(silent=True) or {}
    if not isinstance(data, dict):
        return jsonify({"error": "Invalid JSON body."}), 400

    raw_name = data.get("name")
    name = raw_name.strip() if isinstance(raw_name, str) else ""
    if not name or len(name) > 100:
        return jsonify({"error": "API key name must be 1-100 characters."}), 400

    doc_ids = data.get("document_ids")
    if not isinstance(doc_ids, list) or not doc_ids:
        return jsonify({"error": "document_ids must be a non-empty list."}), 400
    clean_req = [d.strip() for d in doc_ids if isinstance(d, str) and d.strip()]
    if len(clean_req) != len(doc_ids):
        return jsonify({"error": "document_ids must contain non-empty strings."}), 400

    owner_id = current_owner_id()
    if is_auth_enabled() and not owner_id:
        return jsonify({"error": "Unauthorized"}), 401
    owned_docs = filter_owned_documents(clean_req, owner_id if is_auth_enabled() else None)
    if len(owned_docs) != len(set(clean_req)) or not owned_docs:
        return jsonify({"error": "One or more document_ids were not found."}), 404

    created = create_scoped_api_key(name=name, document_ids=owned_docs, owner_id=owner_id)
    return jsonify({"api_key": created}), 201


@widget_bp.route("/api-keys/<key_id>", methods=["DELETE"])
def revoke_api_key_route(key_id):
    if not is_db_configured():
        return jsonify({"error": "DATABASE_URL is required for API keys."}), 503
    owner_id = current_owner_id()
    if not revoke_scoped_api_key(key_id, owner_id=owner_id if is_auth_enabled() else None):
        return jsonify({"error": "API key not found."}), 404
    return jsonify({"message": "API key revoked."})


@widget_bp.route("/widget.js", methods=["GET"])
def serve_widget_js():
    return Response(
        _WIDGET_JS,
        status=200,
        mimetype="application/javascript; charset=utf-8",
        headers={"Cache-Control": "public, max-age=300"},
    )


@widget_bp.route("/api/widget/ask/stream", methods=["OPTIONS"])
def widget_ask_preflight():
    return Response("", status=204, headers=_CORS_HEADERS)


@widget_bp.route("/api/widget/ask/stream", methods=["POST"])
def widget_ask_stream():
    if not is_db_configured():
        return jsonify({"error": "DATABASE_URL is required for widget API keys."}), 503, _CORS_HEADERS

    raw_key = _extract_widget_api_key()
    key_record = resolve_and_meter_api_key(raw_key)
    if not key_record:
        return jsonify({"error": "Invalid or revoked API key."}), 401, _CORS_HEADERS

    enforce_rl = not current_app.config.get("TESTING") or current_app.config.get("ENABLE_RATE_LIMIT_IN_TESTS")
    if enforce_rl and not widget_limiter.is_allowed(f"key:{key_record['id']}"):
        return jsonify({"error": "Widget rate limit exceeded. Please try again later."}), 429, _CORS_HEADERS

    data = request.get_json(silent=True) or {}
    if not isinstance(data, dict):
        return jsonify({"error": "Invalid JSON body."}), 400, _CORS_HEADERS

    raw_q = data.get("question")
    question = raw_q.strip() if isinstance(raw_q, str) else ""
    if not question:
        return jsonify({"error": "No question provided."}), 400, _CORS_HEADERS

    allowed_docs = [str(d) for d in (key_record.get("document_ids") or []) if d]
    requested_docs = data.get("document_ids")
    if isinstance(requested_docs, list) and requested_docs:
        target_docs = [str(d).strip() for d in requested_docs if isinstance(d, str) and d.strip()]
        if not target_docs or any(d not in allowed_docs for d in target_docs):
            return jsonify({"error": "API key is not scoped for the requested document(s)."}), 403, _CORS_HEADERS
    else:
        target_docs = allowed_docs

    if not target_docs:
        return jsonify({"error": "No documents scoped to this API key."}), 403, _CORS_HEADERS

    owner_id = key_record.get("owner_id")
    retrieve_kwargs = {"owner_id": owner_id} if owner_id else {}
    try:
        chunks = retrieve(question, target_docs, **retrieve_kwargs)
    except RuntimeError as e:
        return jsonify({"error": str(e)}), 503, _CORS_HEADERS
    except Exception:
        logger.exception("Widget retrieval failed")
        return jsonify({"error": "Failed to retrieve documentation."}), 500, _CORS_HEADERS

    def event_stream():
        if not chunks:
            yield f"data: {json.dumps({'type': 'token', 'text': _NO_ANSWER_MESSAGE})}\n\n"
            yield f"data: {json.dumps({'type': 'done', 'groundedness': compute_groundedness([], '')})}\n\n"
            return

        sources = [
            {
                "index": i,
                "page_number": c.get("page_number"),
                "filename": c.get("filename") or "Document",
                "snippet": (c.get("text") or "")[:240],
                "document_id": c.get("document_id"),
            }
            for i, c in enumerate(chunks, start=1)
        ]
        yield f"data: {json.dumps({'type': 'sources', 'sources': sources})}\n\n"
        acc = []
        try:
            for token in generate_answer_stream(question, chunks):
                acc.append(token)
                yield f"data: {json.dumps({'type': 'token', 'text': token})}\n\n"
            groundedness = compute_groundedness(chunks, "".join(acc))
            yield f"data: {json.dumps({'type': 'done', 'groundedness': groundedness})}\n\n"
        except RuntimeError as e:
            yield f"data: {json.dumps({'type': 'error', 'error': str(e)})}\n\n"
        except Exception:
            logger.exception("Widget stream generation failed")
            yield f"data: {json.dumps({'type': 'error', 'error': 'Unable to generate response.'})}\n\n"

    return Response(
        stream_with_context(event_stream()),
        mimetype="text/event-stream",
        headers={
            **_CORS_HEADERS,
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )
