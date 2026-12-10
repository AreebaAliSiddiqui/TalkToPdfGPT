"""Subscription lifecycle -> entitlements + limit checks (#24)."""
import os

from . import store
from .plans import PLANS, get_plan
from .stripe_service import plan_for_price


def handle_webhook_event(event: dict) -> dict:
    """Stripe webhooks update workspace entitlements automatically."""
    etype = event.get("type", "")
    obj = (event.get("data") or {}).get("object") or {}
    metadata = obj.get("metadata") or {}

    if etype.startswith("customer.subscription."):
        workspace_id = metadata.get("workspace_id") or obj.get("client_reference_id")
        if not workspace_id:
            return {"handled": "ignored", "reason": "no workspace in metadata"}
        if etype == "customer.subscription.deleted":
            store.set_entitlement(workspace_id, "free", obj.get("customer"), obj.get("id"))
            return {"handled": "downgraded", "workspace_id": workspace_id}
        items = ((obj.get("items") or {}).get("data") or [])
        price_id = ((items[0].get("price") or {}).get("id") if items else None)
        plan = plan_for_price(price_id or "") or metadata.get("plan") or "pro"
        if plan not in PLANS:
            plan = "pro"
        store.set_entitlement(workspace_id, plan, obj.get("customer"), obj.get("id"))
        return {"handled": "entitled", "workspace_id": workspace_id, "plan": plan}

    if etype == "checkout.session.completed":
        workspace_id = metadata.get("workspace_id") or obj.get("client_reference_id")
        if workspace_id and obj.get("customer"):
            current = store.get_workspace(workspace_id) or {}
            store.set_entitlement(
                workspace_id, current.get("plan", "free"),
                obj.get("customer"), current.get("stripe_subscription_id"),
            )
            return {"handled": "customer_linked", "workspace_id": workspace_id}
        return {"handled": "ignored", "reason": "no workspace/customer on session"}

    return {"handled": "ignored", "reason": f"unhandled event type {etype}"}


def check_limits(workspace_id: str, *, pdfs: int = 0, pages: int = 0, queries: int = 0) -> dict:
    """Returns {'allowed': bool, 'reason': str|None, 'plan': Plan}."""
    ws = store.ensure_workspace(workspace_id)
    plan = get_plan(ws.get("plan", "free"))

    if pdfs and store.all_usage(workspace_id, "pdf") + pdfs > plan.max_pdfs:
        return {"allowed": False, "reason": f"PDF limit reached for plan '{plan.name}' ({plan.max_pdfs})", "plan": plan}
    if pages and pages > plan.max_pages_per_pdf:
        return {"allowed": False, "reason": f"PDF exceeds page limit for plan '{plan.name}' ({plan.max_pages_per_pdf})", "plan": plan}
    if queries and store.monthly_usage(workspace_id, "query") + queries > plan.monthly_queries:
        return {"allowed": False, "reason": f"Monthly query limit reached for plan '{plan.name}' ({plan.monthly_queries})", "plan": plan}
    return {"allowed": True, "reason": None, "plan": plan}


def stripe_price_env(plan_name: str) -> str:
    return {"pro": "STRIPE_PRICE_PRO", "team": "STRIPE_PRICE_TEAM"}.get(plan_name, "")


def has_stripe_prices() -> bool:
    return bool(os.environ.get("STRIPE_PRICE_PRO", "").strip())
