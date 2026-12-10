"""Billing/metering/webhook tests (#24). Runs without Stripe keys or network."""
import hashlib
import hmac
import os
import tempfile
import time

import pytest

# Isolate the SQLite store per test session (store connects lazily).
_TMP = tempfile.mkdtemp(prefix="billing-test-")
os.environ["BILLING_DB_PATH"] = os.path.join(_TMP, "billing.db")
os.environ.pop("BILLING_ENFORCED", None)

from billing import store  # noqa: E402
from billing.plans import get_plan  # noqa: E402
from billing.stripe_service import verify_webhook_signature  # noqa: E402
from billing.webhook import check_limits, handle_webhook_event  # noqa: E402


@pytest.fixture(autouse=True)
def _fresh_workspace():
    ws = f"ws-{time.time_ns()}"
    yield ws


def test_free_plan_limits_enforced(_fresh_workspace):
    ws = _fresh_workspace
    store.record_usage(ws, "pdf", 1)
    # free max_pdfs=1 -> second pdf denied
    assert check_limits(ws, pdfs=1)["allowed"] is False
    # pages over free limit denied even with zero pdfs used
    assert check_limits(ws, pages=999)["allowed"] is False


def test_pro_upgrade_via_webhook_allows_more(_fresh_workspace):
    ws = _fresh_workspace
    store.record_usage(ws, "pdf", 1)
    result = handle_webhook_event({
        "type": "customer.subscription.updated",
        "data": {"object": {
            "id": "sub_1", "customer": "cus_1",
            "metadata": {"workspace_id": ws, "plan": "pro"},
            "items": {"data": [{"price": {"id": "price_unmapped"}}]},
        }},
    })
    assert result["handled"] == "entitled" and result["plan"] == "pro"
    assert check_limits(ws, pdfs=1)["allowed"] is True


def test_subscription_deleted_downgrades(_fresh_workspace):
    ws = _fresh_workspace
    handle_webhook_event({
        "type": "customer.subscription.created",
        "data": {"object": {
            "id": "sub_2", "customer": "cus_2",
            "metadata": {"workspace_id": ws, "plan": "team"}, "items": {"data": []},
        }},
    })
    assert store.get_workspace(ws)["plan"] == "team"
    handle_webhook_event({
        "type": "customer.subscription.deleted",
        "data": {"object": {"id": "sub_2", "customer": "cus_2",
                            "metadata": {"workspace_id": ws}}},
    })
    assert store.get_workspace(ws)["plan"] == "free"


def test_query_metering_and_analytics(_fresh_workspace):
    ws = _fresh_workspace
    store.record_usage(ws, "query", 1, detail="what is chapter 3?")
    store.record_usage(ws, "query", 1, detail="what is chapter 3?")
    store.record_usage(ws, "query", 1, detail="unanswered gap?")
    analytics = store.analytics(ws)
    assert analytics["usage_by_kind"]["query"] == 3
    assert analytics["top_questions"][0] == {"question": "what is chapter 3?", "count": 2}


def test_webhook_signature_verification():
    secret = "whsec_test"
    payload = b'{"type":"customer.subscription.updated"}'
    ts = int(time.time())
    expected = hmac.new(secret.encode(), f"{ts}.".encode() + payload, hashlib.sha256).hexdigest()
    header = f"t={ts},v1={expected}"
    assert verify_webhook_signature(payload, header, secret, now=ts) is True
    assert verify_webhook_signature(payload, header, "wrong", now=ts) is False
    # stale timestamp rejected
    assert verify_webhook_signature(payload, header, secret, now=ts + 10_000) is False


def test_plan_catalog_matches_issue_tiers():
    assert get_plan("free").monthly_queries == 20
    assert get_plan("pro").monthly_queries == 1000
    assert get_plan("team").monthly_queries == 10000
