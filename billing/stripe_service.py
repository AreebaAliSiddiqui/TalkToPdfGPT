"""Stripe Checkout + subscription webhook handling (#24).

Uses the `stripe` SDK when installed; degrades to a clear 503 when
STRIPE_SECRET_KEY is unset so the rest of the app keeps running.
Webhook signature verification has a stdlib HMAC fallback.
"""
import hashlib
import hmac
import os
import time

from . import store
from .plans import PLANS, get_plan

PRICE_ENV = {"pro": "STRIPE_PRICE_PRO", "team": "STRIPE_PRICE_TEAM"}


def _stripe():
    key = os.environ.get("STRIPE_SECRET_KEY", "").strip()
    if not key:
        return None
    try:
        import stripe  # noqa: PLC0415 - optional dep, lazy import
    except ImportError:
        return None
    stripe.api_key = key
    return stripe


def create_checkout_session(workspace_id: str, plan_name: str, success_url: str, cancel_url: str) -> dict:
    stripe = _stripe()
    if stripe is None:
        raise RuntimeError("Stripe is not configured (set STRIPE_SECRET_KEY + install stripe)")
    price_id = os.environ.get(PRICE_ENV.get(plan_name, ""), "").strip()
    if plan_name not in PRICE_ENV or not price_id:
        raise RuntimeError(f"No Stripe price configured for plan '{plan_name}'")

    ws = store.ensure_workspace(workspace_id)
    kwargs = {
        "mode": "subscription",
        "line_items": [{"price": price_id, "quantity": 1}],
        "success_url": success_url,
        "cancel_url": cancel_url,
        "metadata": {"workspace_id": workspace_id, "plan": plan_name},
        "client_reference_id": workspace_id,
    }
    if ws.get("stripe_customer_id"):
        kwargs["customer"] = ws["stripe_customer_id"]
    session = stripe.checkout.Session.create(**kwargs)
    return {"id": session.id, "url": session.url}


def verify_webhook_signature(payload: bytes, signature_header: str, secret: str, tolerance: int = 300, now: float | None = None) -> bool:
    """Stdlib fallback verifier: `t=...,v1=...` HMAC-SHA256 of `t.payload`."""
    if not secret or not signature_header:
        return False
    now = time.time() if now is None else now
    timestamp = None
    signatures = []
    for part in signature_header.split(","):
        key, _, value = part.partition("=")
        if key.strip() == "t":
            try:
                timestamp = int(value.strip())
            except ValueError:
                return False
        elif key.strip() == "v1":
            signatures.append(value.strip())
    if timestamp is None or not signatures:
        return False
    if abs(now - timestamp) > tolerance:
        return False
    expected = hmac.new(secret.encode(), f"{timestamp}.".encode() + payload, hashlib.sha256).hexdigest()
    return any(hmac.compare_digest(expected, sig) for sig in signatures)


def plan_for_price(price_id: str) -> str | None:
    for plan, env_name in PRICE_ENV.items():
        if price_id and os.environ.get(env_name, "").strip() == price_id:
            return plan
    return None
