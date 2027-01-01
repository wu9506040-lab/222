"""销售预测商业基础种子建表与需求侧业务事件查询模块。"""

from __future__ import annotations

import re
import sqlite3
from collections import defaultdict
from typing import Any

from backend.app.db.connection import now_iso
from backend.app.db.repositories import demand_forecast_repo, sku_repo
from backend.app.db.seed_state import assert_demo_seed_allowed
from backend.app.services.food_factory_seed import DEFAULT_PRICE_BY_CATEGORY as PRICE_BY_CATEGORY


DEMAND_EVENT_TYPES = ("促销", "上新", "大单/团购", "节后回落", "渠道压货", "价格调整")
SUPPLY_EVENT_TYPES = ("供应/缺货", "缺货", "停产", "供应", "产能", "产线超载", "设备检修")


def _ensure_v09_baseline(conn: sqlite3.Connection) -> None:
    """幂等补种 v0.9 基线，作为 S&OP Diff 的固定对比版本。"""
    has_v09 = int(conn.execute("SELECT COUNT(*) c FROM forecast_baseline WHERE version = 'v0.9'").fetchone()["c"])
    if has_v09 > 0:
        return
    has_v10 = int(conn.execute("SELECT COUNT(*) c FROM forecast_baseline WHERE version = 'v1.0'").fetchone()["c"])
    if has_v10 <= 0:
        return
    demand_forecast_repo.seed_v09_from_v10(conn)


def ensure_commercial_seed(conn: sqlite3.Connection, *, force_demo_seed: bool = False) -> None:
    """幂等建表（WP-D3：仅允许 demo_pack 显式安装时写价格/分仓权重/经营目标）。"""
    assert_demo_seed_allowed("consensus_commercial_seed.ensure_commercial_seed")
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS sop_consensus (
            version TEXT NOT NULL,
            week_start TEXT NOT NULL,
            sku_id TEXT NOT NULL DEFAULT 'ALL',
            baseline_qty REAL NOT NULL DEFAULT 0,
            seasonal_qty REAL NOT NULL DEFAULT 0,
            activity_qty REAL NOT NULL DEFAULT 0,
            pullforward_qty REAL NOT NULL DEFAULT 0,
            sales_target_qty REAL NOT NULL DEFAULT 0,
            consensus_qty REAL NOT NULL DEFAULT 0,
            manual_adj_qty REAL NOT NULL DEFAULT 0,
            prev_consensus_qty REAL NOT NULL DEFAULT 0,
            updated_by TEXT NOT NULL DEFAULT '',
            updated_at TEXT NOT NULL DEFAULT '',
            PRIMARY KEY(version, week_start, sku_id)
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS sop_consensus_split (
            version TEXT NOT NULL,
            week_start TEXT NOT NULL,
            parent_sku TEXT NOT NULL,
            child_key TEXT NOT NULL,
            weight REAL NOT NULL DEFAULT 0,
            qty REAL NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL DEFAULT '',
            PRIMARY KEY(version, week_start, child_key)
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS sku_warehouse_split (
            sku_id TEXT NOT NULL,
            warehouse_code TEXT NOT NULL,
            warehouse_name TEXT NOT NULL,
            share REAL NOT NULL DEFAULT 0,
            PRIMARY KEY(sku_id, warehouse_code)
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS sop_publish_log (
            receipt_no TEXT PRIMARY KEY,
            version TEXT NOT NULL,
            weeks TEXT NOT NULL,
            total_qty REAL NOT NULL DEFAULT 0,
            actor TEXT NOT NULL DEFAULT '',
            published_at TEXT NOT NULL DEFAULT ''
        )
        """
    )

    if not force_demo_seed:
        return

    sku_rows = conn.execute("SELECT sku_id, category, unit_price, unit_cost FROM skus ORDER BY sku_id").fetchall()
    for row in sku_rows:
        sid = str(row["sku_id"])
        price = float(row["unit_price"] or 0.0)
        cost = float(row["unit_cost"] or 0.0)
        if price > 0 and cost > 0:
            continue
        base_price, base_cost = PRICE_BY_CATEGORY.get(str(row["category"]), PRICE_BY_CATEGORY["其他"])
        try:
            seq = int(sid.rsplit("-", 1)[-1])
        except ValueError:
            seq = 1
        factor = 0.94 + (seq % 7) * 0.025
        sku_repo.update_sku_price_cost(conn, sid, round(base_price * factor, 2), round(base_cost * factor, 2))
        demand_forecast_repo.backfill_missing_unit_price_for_sku(conn, sid, round(base_price * factor, 2))

    demand_forecast_repo.backfill_missing_unit_prices_from_skus(conn)

    warehouses = (
        ("WH-DG", "华南东莞总仓", 0.52),
        ("WH-JX", "华东嘉兴中转仓", 0.30),
        ("WH-TJ", "华北天津分仓", 0.18),
    )
    for row in sku_rows:
        sid = str(row["sku_id"])
        for code, name, share in warehouses:
            conn.execute(
                """
                INSERT INTO sku_warehouse_split (sku_id, warehouse_code, warehouse_name, share)
                VALUES (?,?,?,?)
                ON CONFLICT(sku_id, warehouse_code) DO UPDATE SET warehouse_name=excluded.warehouse_name, share=excluded.share
                """,
                (sid, code, name, share),
            )

    _ensure_v09_baseline(conn)

    targets = (
        ("target:gross_profit_8w", "4200000"),
        ("target:revenue_8w", "11800000"),
        ("target:fill_rate_pct", "92"),
    )
    for key, val in targets:
        from backend.app.db.repositories import enterprise_config_repo
        enterprise_config_repo.set_kv(conn, key, val, updated_at=now_iso()[:10], on_conflict="ignore")


def _side(event_type: str, reason: str) -> str:
    if event_type in SUPPLY_EVENT_TYPES:
        return "supply"
    text = f"{event_type}{reason}"
    if any(key in text for key in ("产线超载", "超载", "设备检修", "停机", "缺料", "供应中断", "产能受限")):
        return "supply"
    if event_type in DEMAND_EVENT_TYPES:
        return "demand"
    return "demand"



_UNIT_JIAN_RE = re.compile(r"(\d[\d,.]*)\s*件")


def _box_unit(text: Any) -> str:
    """展示口径统一：将业务事件/清洗说明中残留的「N 件」统一换算显示为「N 箱」。"""
    return _UNIT_JIAN_RE.sub(r"\1 箱", str(text or ""))

def list_demand_events(
    conn: sqlite3.Connection,
    *,
    sku_id: str | None = None,
    status: str | None = None,
    factory: str = "all",
) -> list[dict[str, Any]]:
    """需求侧事件清单：严格排除产线超载/缺料等供给侧异常，并支持按工厂隔离。"""
    sql = "SELECT * FROM demand_events WHERE 1=1"
    params: list[Any] = []
    fac = (factory or "all").strip() or "all"
    if fac != "all":
        sql += " AND (sku_id = 'ALL' OR sku_id IN (SELECT sku_id FROM skus WHERE factory_code = ?))"
        params.append(fac)
    if sku_id:
        sql += " AND sku_id = ?"
        params.append(sku_id)
    if status:
        sql += " AND status = ?"
        params.append(status)
    sql += " ORDER BY created_at DESC, event_id DESC"
    rows = conn.execute(sql, params).fetchall()
    weeks: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for w in conn.execute(
        "SELECT event_id, week_start, week_end, delta_qty FROM event_weekly_impacts ORDER BY week_start"
    ).fetchall():
        weeks[str(w["event_id"])].append(
            {
                "week_start": str(w["week_start"] or ""),
                "week_end": str(w["week_end"] or ""),
                "delta_qty": float(w["delta_qty"] or 0.0),
            }
        )
    out: list[dict[str, Any]] = []
    for r in rows:
        item = dict(r)
        item["side"] = _side(str(item.get("event_type") or ""), str(item.get("reason") or ""))
        item["weeks"] = weeks.get(str(item["event_id"]), [])
        item["reason"] = _box_unit(item.get("reason"))
        if item.get("notes"):
            item["notes"] = _box_unit(item.get("notes"))
        if item["side"] == "demand":
            out.append(item)
    return out
