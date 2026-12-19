"""Team workspaces, shared PDF/thread collections, and read-only shareable citation links (#36)."""

import logging

from flask import Blueprint, Response, jsonify, render_template, request, url_for

from auth import current_owner_id, is_auth_enabled, resolve_current_user
from db.database import (
    add_workspace_conversation,
    add_workspace_document,
    conversation_belongs_to,
    count_workspace_owners,
    create_share_link,
    create_workspace,
    delete_workspace,
    document_belongs_to_owner,
    get_conversation_messages,
    get_user_by_email,
    get_user_by_username,
    get_workspace,
    get_workspace_member_role,
    is_db_configured,
    list_workspace_conversations,
    list_workspace_documents,
    list_workspace_members,
    list_workspaces_for_user,
    remove_workspace_conversation,
    remove_workspace_document,
    remove_workspace_member,
    resolve_share_link,
    revoke_share_links,
    upsert_workspace_member,
    workspace_has_conversation,
    workspace_has_document,
)
from storage.pdf_store import render_pdf_page_png

logger = logging.getLogger(__name__)

workspaces_bp = Blueprint("workspaces", __name__)

_VALID_ROLES = {"owner", "editor", "viewer"}


def _require_db():
    if not is_db_configured():
        return jsonify({"error": "DATABASE_URL is required for workspaces and share links."}), 503
    return None


def _current_user_id() -> str | None:
    if not is_auth_enabled():
        return None
    user = resolve_current_user()
    return user["id"] if user else None


def _require_workspace_role(workspace_id: str, allowed_roles: set[str]):
    """Return (role, error_response) enforcing workspace RBAC."""
    user_id = _current_user_id()
    if not user_id:
        return None, (jsonify({"error": "User authentication must be enabled for workspaces."}), 400)
    role = get_workspace_member_role(workspace_id, user_id)
    if role is None:
        return None, (jsonify({"error": "Workspace not found."}), 404)
    if role not in allowed_roles:
        return None, (jsonify({"error": "Insufficient workspace permissions."}), 403)
    return role, None


def _str_field(data, key: str) -> str:
    if not isinstance(data, dict):
        return ""
    val = data.get(key)
    return val.strip() if isinstance(val, str) else ""


def _parse_dpi(raw_dpi: str | None) -> int:
    try:
        dpi = int(raw_dpi or "150")
    except (TypeError, ValueError):
        dpi = 150
    return max(72, min(300, dpi))


def _is_citation_in_messages(messages: list[dict], document_id: str, page_number: int) -> bool:
    for msg in messages or []:
        for src in (msg.get("sources") or []):
            if not isinstance(src, dict):
                continue
            src_doc = src.get("document_id")
            src_page = src.get("page_number")
            try:
                if src_doc == document_id and int(src_page) == int(page_number):
                    return True
            except (TypeError, ValueError):
                continue
    return False


# ------------------------------------------------------------------
# Workspace CRUD & Membership
# ------------------------------------------------------------------

@workspaces_bp.route("/workspaces", methods=["GET"])
def list_workspaces():
    err = _require_db()
    if err:
        return err
    user_id = _current_user_id()
    if not user_id:
        return jsonify({"error": "User authentication must be enabled for workspaces."}), 400
    return jsonify({"workspaces": list_workspaces_for_user(user_id)})


@workspaces_bp.route("/workspaces", methods=["POST"])
def create_ws():
    err = _require_db()
    if err:
        return err
    user_id = _current_user_id()
    if not user_id:
        return jsonify({"error": "User authentication must be enabled for workspaces."}), 400
    data = request.get_json(silent=True) or {}
    name = _str_field(data, "name")
    if not name or len(name) > 120:
        return jsonify({"error": "Workspace name must be 1-120 characters."}), 400
    ws = create_workspace(name, user_id)
    return jsonify({"workspace": ws}), 201


@workspaces_bp.route("/workspaces/<workspace_id>", methods=["GET"])
def get_ws_detail(workspace_id):
    err = _require_db()
    if err:
        return err
    role, role_err = _require_workspace_role(workspace_id, _VALID_ROLES)
    if role_err:
        return role_err
    ws = get_workspace(workspace_id)
    if not ws:
        return jsonify({"error": "Workspace not found."}), 404
    ws["role"] = role
    return jsonify({
        "workspace": ws,
        "members": list_workspace_members(workspace_id),
        "documents": list_workspace_documents(workspace_id),
        "conversations": list_workspace_conversations(workspace_id),
    })


@workspaces_bp.route("/workspaces/<workspace_id>", methods=["DELETE"])
def delete_ws(workspace_id):
    err = _require_db()
    if err:
        return err
    _, role_err = _require_workspace_role(workspace_id, {"owner"})
    if role_err:
        return role_err
    if not delete_workspace(workspace_id):
        return jsonify({"error": "Workspace not found."}), 404
    return jsonify({"message": "Workspace deleted."})


@workspaces_bp.route("/workspaces/<workspace_id>/members", methods=["POST"])
def add_member(workspace_id):
    err = _require_db()
    if err:
        return err
    _, role_err = _require_workspace_role(workspace_id, {"owner"})
    if role_err:
        return role_err
    data = request.get_json(silent=True) or {}
    if not isinstance(data, dict):
        return jsonify({"error": "Invalid JSON body."}), 400

    role = _str_field(data, "role").lower() or "viewer"
    if role not in _VALID_ROLES:
        return jsonify({"error": "Role must be owner, editor, or viewer."}), 400

    identifier = _str_field(data, "username") or _str_field(data, "email")
    if not identifier:
        return jsonify({"error": "Username or email is required."}), 400

    target = get_user_by_email(identifier) if "@" in identifier else get_user_by_username(identifier)
    if not target:
        return jsonify({"error": "User not found."}), 404

    if get_workspace_member_role(workspace_id, target["id"]) == "owner" and role != "owner":
        if count_workspace_owners(workspace_id) <= 1:
            return jsonify({"error": "Cannot demote the last workspace owner."}), 400

    member = upsert_workspace_member(workspace_id, target["id"], role)
    member["username"] = target["username"]
    return jsonify({"member": member}), 200


@workspaces_bp.route("/workspaces/<workspace_id>/members/<user_id>", methods=["DELETE"])
def delete_member(workspace_id, user_id):
    err = _require_db()
    if err:
        return err
    _, role_err = _require_workspace_role(workspace_id, {"owner"})
    if role_err:
        return role_err
    if get_workspace_member_role(workspace_id, user_id) == "owner" and count_workspace_owners(workspace_id) <= 1:
        return jsonify({"error": "Cannot remove the last workspace owner."}), 400
    if not remove_workspace_member(workspace_id, user_id):
        return jsonify({"error": "Member not found."}), 404
    return jsonify({"message": "Member removed."})


# ------------------------------------------------------------------
# Shared Documents & Conversations
# ------------------------------------------------------------------

@workspaces_bp.route("/workspaces/<workspace_id>/documents", methods=["POST"])
def share_document_to_ws(workspace_id):
    err = _require_db()
    if err:
        return err
    _, role_err = _require_workspace_role(workspace_id, {"owner", "editor"})
    if role_err:
        return role_err
    data = request.get_json(silent=True) or {}
    document_id = _str_field(data, "document_id")
    if not document_id:
        return jsonify({"error": "document_id is required."}), 400

    owner_id = current_owner_id()
    if not document_belongs_to_owner(document_id, owner_id):
        return jsonify({"error": "Document not found."}), 404

    add_workspace_document(workspace_id, document_id, owner_id or "anonymous")
    return jsonify({"message": "Document shared to workspace.", "document_id": document_id}), 201


@workspaces_bp.route("/workspaces/<workspace_id>/documents/<document_id>", methods=["DELETE"])
def unshare_document_from_ws(workspace_id, document_id):
    err = _require_db()
    if err:
        return err
    _, role_err = _require_workspace_role(workspace_id, {"owner", "editor"})
    if role_err:
        return role_err
    if not remove_workspace_document(workspace_id, document_id):
        return jsonify({"error": "Document not found in workspace."}), 404
    return jsonify({"message": "Document removed from workspace."})


@workspaces_bp.route("/workspaces/<workspace_id>/documents/<document_id>/page/<int:page_number>", methods=["GET"])
def workspace_document_page(workspace_id, document_id, page_number):
    err = _require_db()
    if err:
        return err
    _, role_err = _require_workspace_role(workspace_id, _VALID_ROLES)
    if role_err:
        return role_err
    if not workspace_has_document(workspace_id, document_id):
        return jsonify({"error": "Document not found in workspace."}), 404

    highlight = request.args.get("highlight", "").strip() or None
    dpi = _parse_dpi(request.args.get("dpi"))
    try:
        png_bytes = render_pdf_page_png(document_id, page_number, dpi=dpi, highlight=highlight)
    except (FileNotFoundError, IndexError):
        return jsonify({"error": "Page preview unavailable."}), 404
    except Exception:
        logger.exception("Failed to render workspace page %s of %s", page_number, document_id)
        return jsonify({"error": "Unable to render PDF page."}), 500
    return Response(png_bytes, mimetype="image/png", headers={"Cache-Control": "public, max-age=3600"})


@workspaces_bp.route("/workspaces/<workspace_id>/conversations", methods=["POST"])
def share_conversation_to_ws(workspace_id):
    err = _require_db()
    if err:
        return err
    _, role_err = _require_workspace_role(workspace_id, {"owner", "editor"})
    if role_err:
        return role_err
    data = request.get_json(silent=True) or {}
    conv_id = _str_field(data, "conversation_id")
    if not conv_id:
        return jsonify({"error": "conversation_id is required."}), 400

    owner_id = current_owner_id()
    if owner_id is not None and not conversation_belongs_to(conv_id, owner_id):
        return jsonify({"error": "Conversation not found."}), 404

    add_workspace_conversation(workspace_id, conv_id, owner_id or "anonymous")
    return jsonify({"message": "Conversation shared to workspace.", "conversation_id": conv_id}), 201


@workspaces_bp.route("/workspaces/<workspace_id>/conversations/<conversation_id>", methods=["GET"])
def get_ws_conversation(workspace_id, conversation_id):
    err = _require_db()
    if err:
        return err
    _, role_err = _require_workspace_role(workspace_id, _VALID_ROLES)
    if role_err:
        return role_err
    if not workspace_has_conversation(workspace_id, conversation_id):
        return jsonify({"error": "Conversation not found in workspace."}), 404
    return jsonify({
        "workspace_id": workspace_id,
        "conversation_id": conversation_id,
        "messages": get_conversation_messages(conversation_id),
    })


@workspaces_bp.route("/workspaces/<workspace_id>/conversations/<conversation_id>", methods=["DELETE"])
def unshare_conversation_from_ws(workspace_id, conversation_id):
    err = _require_db()
    if err:
        return err
    _, role_err = _require_workspace_role(workspace_id, {"owner", "editor"})
    if role_err:
        return role_err
    if not remove_workspace_conversation(workspace_id, conversation_id):
        return jsonify({"error": "Conversation not found in workspace."}), 404
    return jsonify({"message": "Conversation removed from workspace."})


# ------------------------------------------------------------------
# Read-only Shareable Citation Links
# ------------------------------------------------------------------

@workspaces_bp.route("/conversations/<conversation_id>/share", methods=["POST"])
def create_conv_share_link(conversation_id):
    err = _require_db()
    if err:
        return err
    owner_id = current_owner_id()
    if owner_id is not None and not conversation_belongs_to(conversation_id, owner_id):
        return jsonify({"error": "Conversation not found."}), 404

    data = request.get_json(silent=True) or {}
    raw_ttl = data.get("ttl_seconds") if isinstance(data, dict) else None
    ttl_seconds = None
    if raw_ttl is not None:
        try:
            ttl_seconds = max(60, int(raw_ttl))
        except (TypeError, ValueError):
            return jsonify({"error": "ttl_seconds must be an integer."}), 400

    try:
        link = create_share_link(conversation_id, created_by=owner_id, ttl_seconds=ttl_seconds)
    except Exception:
        logger.exception("Failed to create share link for conversation %s", conversation_id)
        return jsonify({"error": "Conversation not found."}), 404
    share_url = url_for("workspaces.view_shared_conversation", token=link["token"], _external=True)
    return jsonify({
        "token": link["token"],
        "url": share_url,
        "conversation_id": conversation_id,
        "expires_at": link["expires_at"],
    }), 201


@workspaces_bp.route("/conversations/<conversation_id>/share", methods=["DELETE"])
def revoke_conv_share_links(conversation_id):
    err = _require_db()
    if err:
        return err
    owner_id = current_owner_id()
    if owner_id is not None and not conversation_belongs_to(conversation_id, owner_id):
        return jsonify({"error": "Conversation not found."}), 404
    count = revoke_share_links(conversation_id)
    return jsonify({"message": "Share links revoked.", "revoked": count})


@workspaces_bp.route("/api/shared/<token>", methods=["GET"])
def api_shared_conversation(token):
    err = _require_db()
    if err:
        return err
    link = resolve_share_link(token)
    if not link:
        return jsonify({"error": "Share link not found or expired."}), 404
    messages = get_conversation_messages(link["conversation_id"])
    return jsonify({
        "conversation_id": link["conversation_id"],
        "title": link.get("title") or "Shared conversation",
        "expires_at": link["expires_at"].isoformat() if hasattr(link.get("expires_at"), "isoformat") else link.get("expires_at"),
        "messages": messages,
    })


@workspaces_bp.route("/shared/<token>", methods=["GET"])
def view_shared_conversation(token):
    err = _require_db()
    if err:
        return err
    link = resolve_share_link(token)
    if not link:
        return render_template("shared.html", error="This share link is invalid, revoked, or expired.", token=token, title="Unavailable", messages=[]), 404
    messages = get_conversation_messages(link["conversation_id"])
    return render_template(
        "shared.html",
        error=None,
        token=token,
        title=link.get("title") or "Shared conversation",
        messages=messages,
    )


@workspaces_bp.route("/shared/<token>/page/<document_id>/<int:page_number>", methods=["GET"])
def shared_cited_page_preview(token, document_id, page_number):
    """Serve a rendered PDF page ONLY if that (document_id, page_number) is cited in the shared thread."""
    err = _require_db()
    if err:
        return err
    link = resolve_share_link(token)
    if not link:
        return jsonify({"error": "Share link not found or expired."}), 404
    messages = get_conversation_messages(link["conversation_id"])
    if not _is_citation_in_messages(messages, document_id, page_number):
        return jsonify({"error": "Page is not cited in this shared conversation."}), 404

    highlight = request.args.get("highlight", "").strip() or None
    dpi = _parse_dpi(request.args.get("dpi"))
    try:
        png_bytes = render_pdf_page_png(document_id, page_number, dpi=dpi, highlight=highlight)
    except (FileNotFoundError, IndexError):
        return jsonify({"error": "Page preview unavailable."}), 404
    except Exception:
        logger.exception("Failed to render shared page %s of %s", page_number, document_id)
        return jsonify({"error": "Unable to render PDF page."}), 500
    return Response(png_bytes, mimetype="image/png", headers={"Cache-Control": "public, max-age=3600"})
