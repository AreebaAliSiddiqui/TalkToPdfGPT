"""Tiered plans (#24): Free / Pro / Team limits enforced per workspace.

Billing is opt-in: with no STRIPE_SECRET_KEY configured the app keeps its
current single-user behaviour (plan 'free' limits still apply to the default
workspace only when BILLING_ENFORCED=true). Set BILLING_ENFORCED=true in
production once Stripe prices exist.
"""
import os
from dataclasses import dataclass


@dataclass(frozen=True)
class Plan:
    name: str
    max_pdfs: int
    max_pages_per_pdf: int
    monthly_queries: int


PLANS = {
    "free": Plan("free", max_pdfs=1, max_pages_per_pdf=20, monthly_queries=20),
    "pro": Plan("pro", max_pdfs=25, max_pages_per_pdf=500, monthly_queries=1000),
    "team": Plan("team", max_pdfs=200, max_pages_per_pdf=2000, monthly_queries=10000),
}


def billing_enforced() -> bool:
    return os.environ.get("BILLING_ENFORCED", "").strip().lower() == "true"


def get_plan(name: str) -> Plan:
    return PLANS.get(name, PLANS["free"])


# Default workspace used until real auth exists (header X-Workspace-Id wins).
DEFAULT_WORKSPACE = os.environ.get("DEFAULT_WORKSPACE_ID", "default")
