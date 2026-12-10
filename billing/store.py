"""SQLite-backed workspace/entitlement/metering store (#24).

Deliberately dependency-free (stdlib sqlite3) so the billing layer works in
the existing container without a DB migration step. Swap for Postgres later
behind the same functions.
"""
import os
import sqlite3
import threading
import time

_LOCK = threading.Lock()
_conn = None


def _db_path() -> str:
    return os.environ.get("BILLING_DB_PATH", "data/billing.db")


def _connect():
    global _conn
    if _conn is None:
        path = _db_path()
        directory = os.path.dirname(path)
        if directory:
            os.makedirs(directory, exist_ok=True)
        _conn = sqlite3.connect(path, check_same_thread=False)
        _conn.row_factory = sqlite3.Row
        _conn.execute(
            """CREATE TABLE IF NOT EXISTS workspaces (
                id TEXT PRIMARY KEY,
                plan TEXT NOT NULL DEFAULT 'free',
                stripe_customer_id TEXT,
                stripe_subscription_id TEXT,
                created_at REAL NOT NULL
            )"""
        )
        _conn.execute(
            """CREATE TABLE IF NOT EXISTS usage_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                workspace_id TEXT NOT NULL,
                kind TEXT NOT NULL,
                units INTEGER NOT NULL DEFAULT 1,
                detail TEXT,
                created_at REAL NOT NULL
            )"""
        )
        # Migrate pre-existing DBs created without `detail`.
        cols = [r["name"] for r in _conn.execute("PRAGMA table_info(usage_events)").fetchall()]
        if "detail" not in cols:
            _conn.execute("ALTER TABLE usage_events ADD COLUMN detail TEXT")
        _conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_usage_ws_kind_time "
            "ON usage_events(workspace_id, kind, created_at)"
        )
        _conn.commit()
    return _conn


def ensure_workspace(workspace_id: str) -> dict:
    with _LOCK:
        conn = _connect()
        conn.execute(
            "INSERT OR IGNORE INTO workspaces(id, created_at) VALUES (?, ?)",
            (workspace_id, time.time()),
        )
        conn.commit()
        row = conn.execute(
            "SELECT * FROM workspaces WHERE id = ?", (workspace_id,)
        ).fetchone()
        return dict(row)


def get_workspace(workspace_id: str) -> dict | None:
    with _LOCK:
        row = _connect().execute(
            "SELECT * FROM workspaces WHERE id = ?", (workspace_id,)
        ).fetchone()
        return dict(row) if row else None


def set_entitlement(workspace_id: str, plan: str,
                    stripe_customer_id: str | None = None,
                    stripe_subscription_id: str | None = None) -> dict:
    """Stripe webhooks update entitlements through here (#24 acceptance)."""
    ensure_workspace(workspace_id)
    with _LOCK:
        conn = _connect()
        conn.execute(
            "UPDATE workspaces SET plan = ?, "
            "stripe_customer_id = COALESCE(?, stripe_customer_id), "
            "stripe_subscription_id = COALESCE(?, stripe_subscription_id) "
            "WHERE id = ?",
            (plan, stripe_customer_id, stripe_subscription_id, workspace_id),
        )
        conn.commit()
    return get_workspace(workspace_id) or {}


def record_usage(workspace_id: str, kind: str, units: int = 1, detail: str | None = None) -> None:
    """kind: 'pdf' | 'page' | 'query' | 'llm_token'. detail = question text for queries."""
    ensure_workspace(workspace_id)
    with _LOCK:
        conn = _connect()
        conn.execute(
            "INSERT INTO usage_events(workspace_id, kind, units, detail, created_at) VALUES (?, ?, ?, ?, ?)",
            (workspace_id, kind, max(0, int(units)), detail, time.time()),
        )
        conn.commit()


def usage_since(workspace_id: str, kind: str, since_ts: float) -> int:
    with _LOCK:
        row = _connect().execute(
            "SELECT COALESCE(SUM(units), 0) AS total FROM usage_events "
            "WHERE workspace_id = ? AND kind = ? AND created_at >= ?",
            (workspace_id, kind, since_ts),
        ).fetchone()
        return int(row["total"])


def monthly_usage(workspace_id: str, kind: str, now: float | None = None) -> int:
    now = time.time() if now is None else now
    month_start = now - 30 * 24 * 60 * 60  # rolling 30d window (documented simplification)
    return usage_since(workspace_id, kind, month_start)


def all_usage(workspace_id: str, kind: str) -> int:
    return usage_since(workspace_id, kind, 0.0)


def analytics(workspace_id: str) -> dict:
    """Admin/workspace analytics view data (#24): volume + top questions + gaps."""
    with _LOCK:
        conn = _connect()
        by_kind = {
            r["kind"]: int(r["total"])
            for r in conn.execute(
                "SELECT kind, COALESCE(SUM(units),0) AS total FROM usage_events "
                "WHERE workspace_id = ? GROUP BY kind",
                (workspace_id,),
            ).fetchall()
        }
        top = [
            {"question": r["detail"], "count": int(r["n"])}
            for r in conn.execute(
                "SELECT detail, COUNT(*) AS n FROM usage_events "
                "WHERE workspace_id = ? AND kind = 'query' AND detail IS NOT NULL "
                "GROUP BY detail ORDER BY n DESC LIMIT 10",
                (workspace_id,),
            ).fetchall()
        ]
    return {"workspace_id": workspace_id, "usage_by_kind": by_kind, "top_questions": top}
