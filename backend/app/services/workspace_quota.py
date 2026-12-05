from datetime import datetime, timezone
from time import time
from uuid import uuid4

from fastapi import HTTPException

from app.core.database import get_db
from app.schemas.cloud_workspace import Quota

QUOTAS = {
    "FREE": Quota(panes=1, active_alerts=5, deep_agent_daily=3, concurrent_scans=1),
    "PRO": Quota(panes=4, active_alerts=40, deep_agent_daily=30, concurrent_scans=2),
    "ELITE": Quota(panes=8, active_alerts=200, deep_agent_daily=120, concurrent_scans=4),
}
LAYOUT_LIMIT = 30


def quota_for(tier):
    return QUOTAS.get(tier, QUOTAS["FREE"])


def settings_usage(conn, user):
    quotas = quota_for(user.tier)
    day = datetime.now(timezone.utc).date().isoformat()
    alerts = conn.execute("SELECT count(*) FROM workspace_alerts WHERE user_id=? AND enabled=1", (user.id,)).fetchone()[0]
    usage = conn.execute("SELECT used FROM cloud_daily_usage WHERE user_id=? AND day=?", (user.id, day)).fetchone()
    layouts = conn.execute("SELECT count(*) FROM cloud_workspaces WHERE user_id=? AND workspace_id!='_assets'", (user.id,)).fetchone()[0]
    return {"alerts": [alerts, quotas.active_alerts], "analysis": [usage[0] if usage else 0, quotas.deep_agent_daily],
            "layouts": [layouts, LAYOUT_LIMIT]}


def enforce_alerts(connection, owner):
    row = connection.execute("SELECT role, workspace_tier FROM users WHERE id=?", (owner,)).fetchone()
    limit = quota_for("ELITE" if row and row["role"] == "admin" else row["workspace_tier"] if row else "FREE").active_alerts
    count = connection.execute("SELECT COUNT(*) FROM workspace_alerts WHERE user_id=? AND enabled=1", (owner,)).fetchone()[0]
    if count >= limit:
        raise HTTPException(429, f"Active alert limit reached ({limit}).")


def use_deep_agent(user):
    limit = quota_for(user.tier).deep_agent_daily
    day = datetime.now(timezone.utc).date().isoformat()
    with get_db() as conn:
        result = conn.execute(
            """INSERT INTO cloud_daily_usage(user_id,day,used) VALUES(?,?,1)
               ON CONFLICT(user_id,day) DO UPDATE SET used=used+1 WHERE used<? RETURNING used""",
            (user.id, day, limit),
        ).fetchone()
    if result is None:
        raise HTTPException(429, f"Daily deep-agent limit reached ({limit}, resets at 00:00 UTC).")


def acquire_scan(owner, tier):
    lease_id = uuid4().hex
    stamp = int(time())
    cap = quota_for(tier).concurrent_scans
    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("DELETE FROM cloud_scan_leases WHERE expires<?", (stamp,))
        count = conn.execute("SELECT COUNT(*) FROM cloud_scan_leases WHERE owner=?", (owner,)).fetchone()[0]
        if count >= cap:
            raise HTTPException(429, f"Concurrent scan limit reached ({cap}).")
        conn.execute("INSERT INTO cloud_scan_leases VALUES(?,?,?)", (lease_id, owner, stamp + 900))
    return lease_id


def release_scan(lease_id):
    with get_db() as conn:
        conn.execute("DELETE FROM cloud_scan_leases WHERE id=?", (lease_id,))
