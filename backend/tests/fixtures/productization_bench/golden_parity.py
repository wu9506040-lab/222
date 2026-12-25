"""Golden Parity Snapshot — captures deterministic counts, checksums, and core KPIs across pages."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from typing import Any

from backend.app.services import cockpit, sop

CORE_TABLES = (
    "factories",
    "warehouses",
    "channels",
    "production_lines",
    "skus",
    "materials",
    "bom_items",
    "warehouse_sku_stock",
    "sales_history",
    "work_orders",
)


def table_checksum(conn: sqlite3.Connection, table: str) -> dict[str, Any]:
    try:
        cols = [str(r[1]) for r in conn.execute(f"PRAGMA table_info({table})").fetchall() if str(r[1]) not in ("updated_at", "created_at")]
        if not cols:
            return {"count": 0, "sha256": ""}
        rows = conn.execute(f"SELECT {', '.join(cols)} FROM {table} ORDER BY 1").fetchall()
        payload = json.dumps([[str(x) if x is not None else None for x in r] for r in rows], ensure_ascii=False, sort_keys=False)
        return {"count": len(rows), "sha256": hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]}
    except Exception:
        return {"count": 0, "sha256": ""}


def capture_table_checksums(conn: sqlite3.Connection, tables: tuple[str, ...] = CORE_TABLES) -> dict[str, dict[str, Any]]:
    return {t: table_checksum(conn, t) for t in tables}


def capture_parity_snapshot(conn: sqlite3.Connection) -> dict[str, Any]:
    """Capture deterministic KPI snapshot for Golden Parity comparison before/after cleansing."""
    ck = cockpit.get_cockpit_overview(conn, factory="all", horizon_weeks=12)
    ih = sop.get_inventory_health_v3(conn, factory="all")
    kpis = ck.get("kpis") or {}
    return {
        "counts": capture_table_checksums(conn),
        "cockpit_kpis": {
            "forecast_revenue": round(float(kpis.get("forecast_revenue_yuan") or kpis.get("forecast_revenue") or 0.0), 1),
            "inventory_on_hand_qty": round(float(kpis.get("inventory_on_hand_qty") or 0.0), 1),
            "kitting_rate_pct": round(float(kpis.get("kitting_rate_pct") or 0.0), 1),
            "bottleneck_load_pct": round(float(kpis.get("bottleneck_load_pct") or 0.0), 1),
        },
        "inventory_sku_count": len(ih.get("products") or []),
    }
