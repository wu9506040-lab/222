"""V8 核心主闭环服务：全要素企业配置底座、可执行生产计划表、报工/入库/质检放行/出货/实绩回流。

设计边界：
- 外围模块（经营概览、多仓调拨参考、沙箱推演、治理中心）保持可用，不在此重复实现；
- 本模块聚焦真实工厂主链路：配置 → 计划表 → 车间执行 → 库存与预测回流。
"""

from __future__ import annotations

import csv
import io
import json
import math
import sqlite3
import uuid
from collections import defaultdict
from datetime import date, datetime, timedelta
from typing import Any

from backend.app.db.cache import bump_write_version
from backend.app.db.connection import append_audit, now_iso


# ============================================================================
# 1. Schema / 基础配置种子
# ============================================================================


def _cols(conn: sqlite3.Connection, table: str) -> set[str]:
    from backend.app.db.adapter import table_columns

    return set(table_columns(conn, table))


def _add_col(conn: sqlite3.Connection, table: str, col: str, ddl: str) -> bool:
    if col in _cols(conn, table):
        return False
    conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {ddl}")
    return True


def _anchor_date(conn: sqlite3.Connection) -> date:
    row = conn.execute("SELECT as_of_date FROM enterprise_config WHERE id = 1").fetchone()
    try:
        return date.fromisoformat(str(row["as_of_date"])[:10]) if row and row["as_of_date"] else date.today()
    except ValueError:
        return date.today()


_V8_ENSURED_DBS: set[str] = set()


def ensure_v8_schema(conn: sqlite3.Connection) -> None:
    """幂等建表/加列：工艺副资源、执行进度、成品批次、出货、报工、客户效期红线与类比映射（只读连接安全跳过）。"""
    from backend.app.db.cache import get_conn_db_key, is_readonly_conn

    db_key = get_conn_db_key(conn)
    if db_key in _V8_ENSURED_DBS or is_readonly_conn(conn):
        return
    # 工艺路线：最大等待时限、班组/模具副资源、主备标记
    _add_col(conn, "routing_operations", "max_wait_hours", "REAL NOT NULL DEFAULT 0.0")
    _add_col(conn, "routing_operations", "crew_count", "INTEGER NOT NULL DEFAULT 0")
    _add_col(conn, "routing_operations", "mold_count", "INTEGER NOT NULL DEFAULT 0")
    _add_col(conn, "routing_operations", "is_primary", "INTEGER NOT NULL DEFAULT 1")

    # 工单执行进度与收货
    _add_col(conn, "work_orders", "completed_qty", "REAL NOT NULL DEFAULT 0.0")
    _add_col(conn, "work_orders", "scrap_qty", "REAL NOT NULL DEFAULT 0.0")
    _add_col(conn, "work_orders", "original_plan_qty", "REAL NOT NULL DEFAULT 0.0")
    _add_col(conn, "work_orders", "received_qty", "REAL NOT NULL DEFAULT 0.0")
    _add_col(conn, "work_orders", "remaining_qty", "REAL NOT NULL DEFAULT 0.0")
    _add_col(conn, "work_orders", "material_usable_date", "TEXT NOT NULL DEFAULT ''")
    _add_col(conn, "work_orders", "material_qa_hold_hours", "REAL NOT NULL DEFAULT 0.0")
    _add_col(conn, "work_orders", "exec_status", "TEXT NOT NULL DEFAULT '未开工'")

    _add_col(conn, "sales_orders", "shipped_qty", "REAL NOT NULL DEFAULT 0.0")
    _add_col(conn, "sales_orders", "shipped_at", "TEXT NOT NULL DEFAULT ''")

    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS customer_shelf_life_rules (
            rule_id TEXT PRIMARY KEY,
            customer_name TEXT NOT NULL DEFAULT '',
            channel TEXT NOT NULL DEFAULT '',
            min_accept_pct REAL NOT NULL DEFAULT 33.33,
            qa_hold_hours REAL NOT NULL DEFAULT 0.0,
            priority INTEGER NOT NULL DEFAULT 10,
            notes TEXT NOT NULL DEFAULT '',
            updated_at TEXT NOT NULL DEFAULT ''
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS finished_goods_batches (
            batch_no TEXT PRIMARY KEY,
            sku_id TEXT NOT NULL,
            sku_name TEXT NOT NULL,
            mo_id TEXT NOT NULL DEFAULT '',
            line_code TEXT NOT NULL DEFAULT '',
            warehouse_code TEXT NOT NULL DEFAULT 'WH-DG',
            production_date TEXT NOT NULL,
            expiry_date TEXT NOT NULL,
            total_shelf_life_days INTEGER NOT NULL DEFAULT 180,
            qty REAL NOT NULL DEFAULT 0.0,
            remaining_qty REAL NOT NULL DEFAULT 0.0,
            status TEXT NOT NULL DEFAULT '待检',
            qa_release_at TEXT NOT NULL DEFAULT '',
            qa_checked_at TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL DEFAULT '',
            updated_at TEXT NOT NULL DEFAULT ''
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS sales_shipments (
            shipment_id TEXT PRIMARY KEY,
            order_id TEXT NOT NULL DEFAULT '',
            customer TEXT NOT NULL DEFAULT '',
            channel TEXT NOT NULL DEFAULT '',
            sku_id TEXT NOT NULL,
            sku_name TEXT NOT NULL DEFAULT '',
            batch_no TEXT NOT NULL DEFAULT '',
            qty REAL NOT NULL DEFAULT 0.0,
            warehouse_code TEXT NOT NULL DEFAULT '',
            ship_date TEXT NOT NULL DEFAULT '',
            actor TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL DEFAULT ''
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS mes_production_reports (
            report_id TEXT PRIMARY KEY,
            mo_id TEXT NOT NULL,
            report_date TEXT NOT NULL DEFAULT '',
            good_qty REAL NOT NULL DEFAULT 0.0,
            scrap_qty REAL NOT NULL DEFAULT 0.0,
            actual_hours REAL NOT NULL DEFAULT 0.0,
            operator TEXT NOT NULL DEFAULT '',
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL DEFAULT ''
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS stock_ledger (
            ledger_id TEXT PRIMARY KEY,
            move_type TEXT NOT NULL DEFAULT '',
            ref_id TEXT NOT NULL DEFAULT '',
            sku_id TEXT NOT NULL DEFAULT '',
            material_id TEXT NOT NULL DEFAULT '',
            batch_no TEXT NOT NULL DEFAULT '',
            warehouse_code TEXT NOT NULL DEFAULT '',
            qty REAL NOT NULL DEFAULT 0.0,
            occurred_at TEXT NOT NULL DEFAULT '',
            notes TEXT NOT NULL DEFAULT ''
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS sku_analog_map (
            sku_id TEXT PRIMARY KEY,
            analog_sku_id TEXT NOT NULL DEFAULT '',
            scale_factor REAL NOT NULL DEFAULT 1.0,
            updated_at TEXT NOT NULL DEFAULT ''
        )
        """
    )

    _ensure_default_routes(conn)
    _seed_customer_rules(conn)
    _V8_ENSURED_DBS.add(db_key)


def _ensure_default_routes(conn: sqlite3.Connection) -> int:
    """确保每个在售 SKU 至少有一条可执行工艺路线（缺省从 SKU×产线节拍/产线节拍生成单工序，不写死箱数）。"""
    try:
        from backend.app.services import aps_cpsat

        aps_cpsat.ensure_routing_and_matrix_seeded(conn)
    except Exception:
        pass
    existing = {str(r[0]) for r in conn.execute("SELECT DISTINCT sku_id FROM routing_operations").fetchall()}
    lines = {
        str(r["line_code"]): dict(r)
        for r in conn.execute("SELECT * FROM production_lines ORDER BY line_code").fetchall()
    }
    if not lines:
        return 0
    rates = {(str(r["sku_id"]), str(r["line_code"])): dict(r) for r in conn.execute("SELECT * FROM sku_line_rates").fetchall()}
    created = 0
    for s in conn.execute("SELECT sku_id, sku_name, category, main_line, status FROM skus ORDER BY sku_id").fetchall():
        sid = str(s["sku_id"])
        if sid in existing or str(s["status"] or "") in ("停产", "半成品"):
            continue
        primary = next((rec for (s2, lc), rec in rates.items() if s2 == sid and int(rec.get("is_primary") or 0) == 1), None)
        lc = str(primary["line_code"]) if primary else str(s["main_line"] or "")
        if lc not in lines:
            lc = next(iter(lines.keys()))
        rate = float(primary["net_rate"]) if primary and float(primary.get("net_rate") or 0) > 0 else 0.0
        if rate <= 0 and (sid, lc) in rates:
            rate = float(rates[(sid, lc)].get("net_rate") or 0.0)
        if rate <= 0:
            rate = float(lines[lc].get("net_rate") or 60.0)
        conn.execute(
            """
            INSERT INTO routing_operations
            (sku_id, op_seq, op_name, line_code, std_rate, wait_after_hours, notes, station_count, aux_resource,
             max_wait_hours, crew_count, mold_count, is_primary)
            VALUES (?,?,?,?,?,0,'默认工艺路线（可在核心配置中心调整多工序/主备线/节拍）',1,'',0,0,0,1)
            """,
            (sid, 1, f"{s['category'] or '通用'}标准工序", lc, round(max(1.0, rate), 2)),
        )
        created += 1
    return created


def _seed_customer_rules(conn: sqlite3.Connection) -> None:
    if int(conn.execute("SELECT COUNT(*) AS c FROM customer_shelf_life_rules").fetchone()["c"] or 0) > 0:
        return
    ts = now_iso()
    for rid, customer, channel, pct, qa, prio, notes in (
        ("CSL-SUPERMARKET", "", "商超", 33.33, 0.0, 20, "商超渠道默认剩余保质期须 ≥ 1/3（33.33%）"),
        ("CSL-ECOM", "", "电商", 50.0, 0.0, 20, "电商渠道默认剩余保质期须 ≥ 50%"),
        ("CSL-DEFAULT", "", "", 33.33, 0.0, 1, "兜底客户允收红线（可在配置中心按客户/渠道覆盖）"),
    ):
        conn.execute(
            "INSERT INTO customer_shelf_life_rules (rule_id, customer_name, channel, min_accept_pct, qa_hold_hours, priority, notes, updated_at) VALUES (?,?,?,?,?,?,?,?) ON CONFLICT DO NOTHING",
            (rid, customer, channel, pct, qa, prio, notes, ts),
        )


# ============================================================================
# 2. 配置读取与在线修改
# ============================================================================


def _policy(conn: sqlite3.Connection) -> dict[str, Any]:
    from backend.app.services import planning_policy

    return planning_policy.get_shared_policy(conn)["policy"]


def customer_acceptance_rule(
    conn: sqlite3.Connection,
    *,
    customer: str = "",
    channel: str = "",
    policy: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """解析客户/渠道效期允收红线与质检放行时长：客户专属 > 渠道 > 默认 > 全局策略。"""
    pol = policy or _policy(conn)
    rows = [
        dict(r)
        for r in conn.execute("SELECT * FROM customer_shelf_life_rules ORDER BY priority DESC, rule_id ASC").fetchall()
    ]
    cust = (customer or "").strip()
    chan = (channel or "").strip()
    matched = None
    for r in rows:
        rc = str(r.get("customer_name") or "").strip()
        rch = str(r.get("channel") or "").strip()
        if rc and rc == cust:
            matched = r
            break
    if matched is None:
        for r in rows:
            rc = str(r.get("customer_name") or "").strip()
            rch = str(r.get("channel") or "").strip()
            if not rc and rch and rch == chan:
                matched = r
                break
    if matched is None:
        for r in rows:
            if str(r.get("rule_id") or "") == "CSL-DEFAULT" or (
                not str(r.get("customer_name") or "").strip() and not str(r.get("channel") or "").strip()
            ):
                matched = r
                break
    if matched is not None:
        pct = float(matched.get("min_accept_pct") or 0.0)
        ratio = pct / 100.0 if pct > 1.0 else pct
        qa_rule = float(matched.get("qa_hold_hours") or 0.0)
        return {
            "rule_id": str(matched.get("rule_id") or "default"),
            "min_accept_ratio": round(max(0.0, min(1.0, ratio)), 4),
            "min_accept_pct": round(max(0.0, min(1.0, ratio)) * 100.0, 2),
            "qa_hold_hours": qa_rule if qa_rule > 0 else float(pol.get("fg_qa_hold_hours") or 0.0),
        }
    return {
        "rule_id": "policy",
        "min_accept_ratio": round(max(0.0, min(1.0, float(pol.get("shelf_life_acceptance_ratio") or 0.333))), 4),
        "min_accept_pct": round(max(0.0, min(1.0, float(pol.get("shelf_life_acceptance_ratio") or 0.333))) * 100.0, 2),
        "qa_hold_hours": float(pol.get("fg_qa_hold_hours") or 0.0),
    }


def get_core_config(conn: sqlite3.Connection) -> dict[str, Any]:
    """核心主闭环配置视图：预测规则 / 库存策略 / 质检红线 / 工艺路线与换线 / 多级 BOM / 类比映射。"""
    ensure_v8_schema(conn)
    pol = _policy(conn)
    lines = [dict(r) for r in conn.execute("SELECT * FROM production_lines ORDER BY line_code").fetchall()]
    skus = [
        dict(r)
        for r in conn.execute(
            "SELECT sku_id, sku_name, category, main_line, factory_code, unit, shelf_life_days, status FROM skus ORDER BY sku_id"
        ).fetchall()
    ]
    routes: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in conn.execute("SELECT * FROM routing_operations ORDER BY sku_id, op_seq").fetchall():
        d = dict(r)
        routes[str(d["sku_id"])].append(d)
    bom: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in conn.execute("SELECT * FROM bom_items ORDER BY sku_id, id").fetchall():
        bom[str(r["sku_id"])].append(dict(r))
    return {
        "policy": {k: pol.get(k) for k in (
            "order_consume_window_days", "promo_cannibalization_pct", "cold_start_enabled",
            "cold_start_analog_source", "cold_start_min_weeks", "dynamic_safety_stock_enabled",
            "safety_stock_service_level_pct", "safety_stock_lead_time_cv_pct",
            "peak_prebuild_weeks", "peak_prebuild_uplift_pct", "fg_qa_hold_hours", "raw_qa_hold_hours",
            "shelf_life_acceptance_ratio", "default_safety_stock_days", "default_transit_lead_days",
            "consumption_mode", "lot_sizing_rule", "lot_multiple_cases", "moq_cases",
            "process_scrap_pct", "wo_release_fence_days", "parallel_stations_enabled",
        )},
        "customer_shelf_life_rules": [dict(r) for r in conn.execute("SELECT * FROM customer_shelf_life_rules ORDER BY priority DESC, rule_id").fetchall()],
        "routes": [{"sku_id": sid, "operations": ops} for sid, ops in sorted(routes.items())],
        "line_rates": [dict(r) for r in conn.execute("SELECT * FROM sku_line_rates ORDER BY sku_id, is_primary DESC, line_code").fetchall()],
        "asymmetric_changeover": [dict(r) for r in conn.execute("SELECT * FROM sku_changeover_matrix ORDER BY line_code, from_tag, to_tag").fetchall()],
        "boms": [{"sku_id": sid, "items": items} for sid, items in sorted(bom.items())],
        "analog_map": [dict(r) for r in conn.execute("SELECT * FROM sku_analog_map ORDER BY sku_id").fetchall()],
        "skus": skus,
        "lines": lines,
        "lines_map": {str(x["line_code"]): x for x in lines},
        "warehouses": [dict(r) for r in conn.execute("SELECT * FROM warehouses ORDER BY warehouse_code").fetchall()],
        "materials": [dict(r) for r in conn.execute("SELECT material_id, material_name, unit, on_hand, safety_stock, in_transit, eta_date, lead_time_days, supplier FROM material_inventory ORDER BY material_id").fetchall()],
    }


def update_forecast_and_inventory_policy(conn: sqlite3.Connection, patch: dict[str, Any], actor: str = "计划经理") -> dict[str, Any]:
    """更新预测/库存/质检等企业策略参数（配置驱动，即时联动净需求与排程）。"""
    from backend.app.services import planning_policy

    allowed = {
        "order_consume_window_days", "promo_cannibalization_pct", "cold_start_enabled",
        "cold_start_analog_source", "cold_start_min_weeks", "dynamic_safety_stock_enabled",
        "safety_stock_service_level_pct", "safety_stock_lead_time_cv_pct",
        "peak_prebuild_weeks", "peak_prebuild_uplift_pct", "fg_qa_hold_hours", "raw_qa_hold_hours",
        "shelf_life_acceptance_ratio", "default_safety_stock_days", "default_transit_lead_days",
        "consumption_mode", "lot_sizing_rule", "lot_multiple_cases", "moq_cases", "process_scrap_pct",
        "wo_release_fence_days", "safety_stock_deadband_pct", "qc_hold_hours_default",
        "allergen_cip_minutes", "standard_changeover_minutes",
    }
    clean = {k: v for k, v in (patch or {}).items() if k in allowed}
    if not clean:
        raise ValueError("未提供可更新的策略字段")
    # 额外显式范围校验（_coerce 内部还会 clamp，防止绕过 UI 的极端值）
    if "order_consume_window_days" in clean and not (1 <= int(float(clean["order_consume_window_days"])) <= 28):
        raise ValueError("订单冲减窗口须在 1~28 天之间")
    if "promo_cannibalization_pct" in clean and not (0.0 <= float(clean["promo_cannibalization_pct"]) <= 80.0):
        raise ValueError("促销跨品蚕食比例须在 0%~80% 之间")
    if "safety_stock_service_level_pct" in clean and not (50.0 <= float(clean["safety_stock_service_level_pct"]) <= 99.9):
        raise ValueError("安全库存服务水平须在 50%~99.9% 之间")
    if "fg_qa_hold_hours" in clean and not (0.0 <= float(clean["fg_qa_hold_hours"]) <= 72.0):
        raise ValueError("成品质检放行时长须在 0~72 小时之间")
    if "raw_qa_hold_hours" in clean and not (0.0 <= float(clean["raw_qa_hold_hours"]) <= 72.0):
        raise ValueError("原料质检放行时长须在 0~72 小时之间")
    res = planning_policy.update_shared_policy(conn, patch=clean, actor=actor)
    bump_write_version(conn)
    return {"policy": res["policy"], "updated": clean}


def upsert_customer_rule(conn: sqlite3.Connection, payload: dict[str, Any], actor: str = "计划经理") -> dict[str, Any]:
    rid = str(payload.get("rule_id") or "").strip()
    customer = str(payload.get("customer_name") or "").strip()
    channel = str(payload.get("channel") or "").strip()
    if not rid:
        rid = "CSL-" + uuid.uuid4().hex[:8].upper()
    pct = float(payload.get("min_accept_pct") if payload.get("min_accept_pct") is not None else 33.33)
    if pct > 1.0:
        pct = pct
    else:
        pct = pct * 100.0
    if not (0.0 <= pct <= 100.0):
        raise ValueError("客户效期允收红线须在 0%~100% 之间")
    qa = float(payload.get("qa_hold_hours") if payload.get("qa_hold_hours") is not None else 0.0)
    if not (0.0 <= qa <= 72.0):
        raise ValueError("客户专属质检放行时长须在 0~72 小时之间")
    if rid != "CSL-DEFAULT" and not customer and not channel:
        raise ValueError("客户专属规则须至少填写客户名称或渠道")
    prio = int(payload.get("priority") or (50 if customer else (30 if channel else 1)))
    conn.execute(
        """
        INSERT INTO customer_shelf_life_rules
        (rule_id, customer_name, channel, min_accept_pct, qa_hold_hours, priority, notes, updated_at)
        VALUES (?,?,?,?,?,?,?,?)
        ON CONFLICT(rule_id) DO UPDATE SET
            customer_name=excluded.customer_name, channel=excluded.channel,
            min_accept_pct=excluded.min_accept_pct, qa_hold_hours=excluded.qa_hold_hours,
            priority=excluded.priority, notes=excluded.notes, updated_at=excluded.updated_at
        """,
        (rid, customer, channel, round(pct, 2), round(qa, 2), prio, str(payload.get("notes") or ""), now_iso()),
    )
    append_audit(
        conn, actor=actor, action_type="配置客户效期红线", target_obj=rid,
        before_val="—", after_val=f"{customer or channel or '默认'} ≥{pct:.2f}% · QA {qa:g}h",
        approval_status="已生效", notes="净需求与销售出货校验即时生效",
    )
    bump_write_version(conn)
    return customer_acceptance_rule(conn, customer=customer, channel=channel)


def upsert_sku_routing(conn: sqlite3.Connection, sku_id: str, payload: dict[str, Any], actor: str = "工艺工程师") -> dict[str, Any]:
    """更新 SKU 多工序路线 / 主备产线 / 工序节拍 / 等待上下限 / 班组模具副资源。"""
    sid = sku_id.strip().upper()
    sku = conn.execute("SELECT * FROM skus WHERE sku_id = ?", (sid,)).fetchone()
    if sku is None:
        raise ValueError(f"未找到 SKU：{sid}")
    ops = payload.get("operations")
    if not isinstance(ops, list) or not ops:
        raise ValueError("至少配置 1 道工序")
    valid_lines = {str(r["line_code"]) for r in conn.execute("SELECT line_code FROM production_lines").fetchall()}
    for idx, op in enumerate(ops, start=1):
        if not isinstance(op, dict):
            raise ValueError("工序配置格式错误")
        lc = str(op.get("line_code") or "").strip()
        if lc not in valid_lines:
            raise ValueError(f"工序 {idx} 产线不存在：{lc}")
        rate = float(op.get("std_rate") or 0.0)
        if not (0.5 <= rate <= 100000.0):
            raise ValueError(f"工序 {idx} 标准节拍须在 0.5~100000 箱/h 之间")
        wait_h = float(op.get("wait_after_hours") or 0.0)
        max_wait = float(op.get("max_wait_hours") or 0.0)
        if wait_h < 0 or max_wait < 0:
            raise ValueError(f"工序 {idx} 等待时长不能为负数")
        if max_wait > 0 and max_wait < wait_h:
            raise ValueError(f"工序 {idx} 最大等待时限不得小于最小静置时长")
        if int(op.get("station_count") or 1) < 1:
            raise ValueError(f"工序 {idx} 工位数至少为 1")
        if int(op.get("crew_count") or 0) < 0 or int(op.get("mold_count") or 0) < 0:
            raise ValueError(f"工序 {idx} 班组/模具数量不能为负")

    # 先清后插（同一 SKU 路线整体替换）
    old_rows = [dict(r) for r in conn.execute("SELECT * FROM routing_operations WHERE sku_id = ? ORDER BY op_seq", (sid,)).fetchall()]
    conn.execute("DELETE FROM routing_operations WHERE sku_id = ?", (sid,))
    for idx, op in enumerate(ops, start=1):
        conn.execute(
            """
            INSERT INTO routing_operations
            (sku_id, op_seq, op_name, line_code, std_rate, wait_after_hours, notes, station_count, aux_resource,
             max_wait_hours, crew_count, mold_count, is_primary)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                sid, int(op.get("op_seq") or idx), str(op.get("op_name") or f"工序{idx}"),
                str(op.get("line_code")).strip(), round(float(op["std_rate"]), 2),
                round(float(op.get("wait_after_hours") or 0.0), 2), str(op.get("notes") or ""),
                int(op.get("station_count") or 1), str(op.get("aux_resource") or ""),
                round(float(op.get("max_wait_hours") or 0.0), 2),
                int(op.get("crew_count") or 0), int(op.get("mold_count") or 0),
                1 if op.get("is_primary", True) else 0,
            ),
        )
    # 主/备产线节拍矩阵同步：末道工序为成品主产线，其它工序产线记录备选节拍
    last_line = str(ops[-1].get("line_code")).strip()
    conn.execute("UPDATE sku_line_rates SET is_primary = 0 WHERE sku_id = ?", (sid,))
    seen_lines: set[str] = set()
    for op in reversed(ops):
        lc = str(op.get("line_code")).strip()
        if lc in seen_lines:
            continue
        seen_lines.add(lc)
        is_primary = 1 if lc == last_line else 0
        rate = round(float(op["std_rate"]), 2)
        conn.execute(
            """
            INSERT INTO sku_line_rates (sku_id, line_code, net_rate, eff_factor, is_primary, updated_at)
            VALUES (?,?,?,?,?,?)
            ON CONFLICT(sku_id, line_code) DO UPDATE SET
                net_rate=excluded.net_rate, eff_factor=excluded.eff_factor,
                is_primary=excluded.is_primary, updated_at=excluded.updated_at
            """,
            (sid, lc, rate, 0.95, is_primary, now_iso()),
        )
    # 主备产线：显式 backup_lines 以非主产线 0.88x 效率写入 SKU×产线节拍矩阵
    for bl in payload.get("backup_lines") or []:
        blc = str(bl.get("line_code") if isinstance(bl, dict) else bl).strip()
        if blc not in valid_lines or blc == last_line:
            continue
        lrow = conn.execute("SELECT net_rate FROM production_lines WHERE line_code = ?", (blc,)).fetchone()
        brate = float(bl.get("net_rate") if isinstance(bl, dict) and bl.get("net_rate") else (float(lrow["net_rate"] or 60.0) * 0.88 if lrow else 52.8))
        conn.execute(
            """
            INSERT INTO sku_line_rates (sku_id, line_code, net_rate, eff_factor, is_primary, updated_at)
            VALUES (?,?,?,?,0,?)
            ON CONFLICT(sku_id, line_code) DO UPDATE SET net_rate=excluded.net_rate, eff_factor=excluded.eff_factor, is_primary=0, updated_at=excluded.updated_at
            """,
            (sid, blc, round(max(1.0, brate), 2), 0.88, now_iso()),
        )
    # 已生成但未完工的工单按新路线重算工时，排程立即响应
    line_rate_map = {str(op.get("line_code")).strip(): float(op["std_rate"]) for op in ops}
    last_rate = float(ops[-1]["std_rate"])
    open_wos = conn.execute(
        "SELECT mo_id, line_code, plan_qty FROM work_orders WHERE sku_id = ? AND COALESCE(exec_status,'') != '已完工' AND COALESCE(plan_qty,0) > 0",
        (sid,),
    ).fetchall()
    for wo in open_wos:
        rate = line_rate_map.get(str(wo["line_code"]), last_rate)
        qty = float(wo["plan_qty"] or 0.0)
        conn.execute("UPDATE work_orders SET plan_hours = ?, net_rate = ? WHERE mo_id = ?", (round(max(0.5, qty / max(rate, 1.0)), 2), rate, str(wo["mo_id"])))
    conn.execute("DELETE FROM active_aps_meta")
    conn.execute("DELETE FROM active_aps_schedule")
    append_audit(
        conn, actor=actor, action_type="配置SKU工艺路线与节拍", target_obj=sid,
        before_val=f"{len(old_rows)} 道工序", after_val=f"{len(ops)} 道工序 / 主产线 {last_line}",
        approval_status="已生效", notes="工序、等待时限、副资源与主备线节拍即时作用于净需求与排程",
    )
    bump_write_version(conn)
    return {"sku_id": sid, "operations": [dict(r) for r in conn.execute("SELECT * FROM routing_operations WHERE sku_id = ? ORDER BY op_seq", (sid,)).fetchall()]}


def upsert_asymmetric_changeover(conn: sqlite3.Connection, payload: dict[str, Any], actor: str = "工艺工程师") -> dict[str, Any]:
    line_code = str(payload.get("line_code") or "ALL").strip().upper()
    from_tag = str(payload.get("from_tag") or "").strip()
    to_tag = str(payload.get("to_tag") or "").strip()
    if not from_tag or not to_tag:
        raise ValueError("换线矩阵须填写 from_tag 与 to_tag")
    if line_code != "ALL":
        ok = conn.execute("SELECT 1 FROM production_lines WHERE line_code = ?", (line_code,)).fetchone()
        if not ok:
            raise ValueError(f"产线不存在：{line_code}")
    dur = float(payload.get("duration_min") if payload.get("duration_min") is not None else 15.0)
    if not (0.0 <= dur <= 600.0):
        raise ValueError("换线/CIP 时长须在 0~600 分钟之间")
    cip = 1 if payload.get("needs_cip") else 0
    existing = conn.execute(
        "SELECT id FROM sku_changeover_matrix WHERE line_code = ? AND from_tag = ? AND to_tag = ?",
        (line_code, from_tag, to_tag),
    ).fetchone()
    if existing:
        conn.execute(
            "UPDATE sku_changeover_matrix SET duration_min = ?, needs_cip = ?, notes = ? WHERE id = ?",
            (round(dur, 1), cip, str(payload.get("notes") or ""), int(existing["id"])),
        )
    else:
        conn.execute(
            "INSERT INTO sku_changeover_matrix (line_code, from_tag, to_tag, duration_min, needs_cip, notes) VALUES (?,?,?,?,?,?)",
            (line_code, from_tag, to_tag, round(dur, 1), cip, str(payload.get("notes") or "")),
        )
    conn.execute("DELETE FROM active_aps_meta")
    conn.execute("DELETE FROM active_aps_schedule")
    append_audit(
        conn, actor=actor, action_type="配置非对称换线/CIP矩阵", target_obj=f"{line_code} {from_tag}→{to_tag}",
        before_val="—", after_val=f"{dur:g} 分钟 · CIP={bool(cip)}", approval_status="已生效",
        notes="排程换线工时可解释可复算",
    )
    bump_write_version(conn)
    return {"line_code": line_code, "from_tag": from_tag, "to_tag": to_tag, "duration_min": dur, "needs_cip": bool(cip)}


def upsert_bom_config(conn: sqlite3.Connection, sku_id: str, payload: dict[str, Any], actor: str = "工艺工程师") -> dict[str, Any]:
    """更新产品多级 BOM（支持半成品节点：child_type='半成品' 的 material_id 可继续在另一 SKU/BOM 组中展开）。"""
    sid = sku_id.strip().upper()
    _sku_row = conn.execute("SELECT sku_name FROM skus WHERE sku_id = ?", (sid,)).fetchone()
    if _sku_row is None and not sid.startswith("SFG-"):
        raise ValueError(f"未找到 SKU：{sid}")
    _sku_name_for_bom = str(_sku_row["sku_name"]) if _sku_row is not None else str(payload.get("sku_name") or sid)
    items = payload.get("items")
    if not isinstance(items, list) or not items:
        raise ValueError("BOM 至少包含 1 行物料")
    clean: list[dict[str, Any]] = []
    for idx, it in enumerate(items, start=1):
        if not isinstance(it, dict):
            raise ValueError("BOM 行格式错误")
        mid = str(it.get("material_id") or "").strip()
        if not mid:
            raise ValueError(f"第 {idx} 行缺少物料编码")
        qty = float(it.get("usage_per_unit") or 0.0)
        if not (0.0 < qty <= 100000.0):
            raise ValueError(f"第 {idx} 行单耗必须为正数且在合理范围")
        clean.append(
            {
                "material_id": mid,
                "material_name": str(it.get("material_name") or mid).strip(),
                "unit": str(it.get("unit") or "kg").strip() or "kg",
                "usage_per_unit": round(qty, 4),
                "child_type": str(it.get("child_type") or ("半成品" if mid.upper().startswith("SFG-") else "原料")).strip(),
                "stage_name": str(it.get("stage_name") or "").strip(),
                "parent_code": str(it.get("parent_code") or "").strip(),
            }
        )
    conn.execute("DELETE FROM bom_items WHERE sku_id = ?", (sid,))
    for it in clean:
        conn.execute(
            """
            INSERT INTO bom_items
            (sku_id, sku_name, material_id, material_name, unit, usage_per_unit, notes, parent_code, child_type, stage_name)
            VALUES (?,?,?,?,?,?,?,?,?,?)
            """,
            (
                sid, _sku_name_for_bom,
                it["material_id"], it["material_name"], it["unit"], it["usage_per_unit"],
                f"V8 BOM 配置（{it['child_type']}）", it["parent_code"], it["child_type"], it["stage_name"],
            ),
        )
        if it["child_type"] != "半成品":
            # 原料/包材登记到 materials（库存记录由采购/库存导入维护，不覆盖已有库存）
            conn.execute(
                "INSERT INTO materials (material_id, material_name, unit, supplier, lead_time_days) VALUES (?,?,?,'待补全',7) ON CONFLICT DO NOTHING",
                (it["material_id"], it["material_name"], it["unit"]),
            )
    conn.execute("DELETE FROM active_aps_meta")
    conn.execute("DELETE FROM active_aps_schedule")
    append_audit(
        conn, actor=actor, action_type="配置多级BOM", target_obj=sid,
        before_val="—", after_val=f"{len(clean)} 行（含 {sum(1 for x in clean if x['child_type']=='半成品')} 个半成品）",
        approval_status="已生效", notes="净需求展开、齐套校验与动态物料追溯即时生效",
    )
    bump_write_version(conn)
    return {"sku_id": sid, "items": clean}


def upsert_sku_analog(conn: sqlite3.Connection, sku_id: str, analog_sku_id: str, scale_factor: float = 1.0, actor: str = "计划经理") -> dict[str, Any]:
    sid = sku_id.strip().upper()
    aid = analog_sku_id.strip().upper()
    if conn.execute("SELECT 1 FROM skus WHERE sku_id = ?", (sid,)).fetchone() is None:
        raise ValueError(f"未找到新品 SKU：{sid}")
    if aid and conn.execute("SELECT 1 FROM skus WHERE sku_id = ?", (aid,)).fetchone() is None:
        raise ValueError(f"未找到类比品 SKU：{aid}")
    sf = float(scale_factor or 1.0)
    if not (0.05 <= sf <= 20.0):
        raise ValueError("类比缩放系数须在 0.05~20 之间")
    if aid:
        conn.execute(
            "INSERT INTO sku_analog_map (sku_id, analog_sku_id, scale_factor, updated_at) VALUES (?,?,?,?) "
            "ON CONFLICT(sku_id) DO UPDATE SET analog_sku_id=excluded.analog_sku_id, scale_factor=excluded.scale_factor, updated_at=excluded.updated_at",
            (sid, aid, round(sf, 4), now_iso()),
        )
    else:
        conn.execute("DELETE FROM sku_analog_map WHERE sku_id = ?", (sid,))
    append_audit(conn, actor=actor, action_type="配置新品冷启动类比源", target_obj=sid, before_val="—", after_val=f"{aid or '同品类自动'} × {sf:g}", approval_status="已生效", notes="新品预测冷启动即时生效")
    bump_write_version(conn)
    return {"sku_id": sid, "analog_sku_id": aid, "scale_factor": sf}


# ============================================================================
# 3. 多级 BOM / 动态安全库存 / 旺季备货 / 质检放行辅助
# ============================================================================


def expand_bom_tree(conn: sqlite3.Connection, sku_id: str, qty: float = 1.0, *, max_level: int = 5) -> dict[str, Any]:
    """递归展开多级 BOM（成品 → 半成品 → 原辅料/包材），返回树、半成品节点与叶子原料需求汇总。"""
    rows_by_sku: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in conn.execute("SELECT * FROM bom_items ORDER BY id").fetchall():
        rows_by_sku[str(r["sku_id"])].append(dict(r))
    semi_nodes: list[dict[str, Any]] = []
    leaf_need: dict[str, dict[str, Any]] = {}

    def walk(parent: str, parent_qty: float, level: int, path: list[str]) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for b in rows_by_sku.get(parent, []):
            mid = str(b["material_id"])
            usage = float(b["usage_per_unit"] or 0.0)
            need = round(parent_qty * usage, 4)
            is_semi = str(b.get("child_type") or "") == "半成品" or bool(rows_by_sku.get(mid))
            node: dict[str, Any] = {
                "level": level,
                "sku_id": parent,
                "material_id": mid,
                "material_name": str(b.get("material_name") or mid),
                "unit": str(b.get("unit") or "kg"),
                "usage_per_unit": usage,
                "qty": need,
                "child_type": str(b.get("child_type") or ("半成品" if is_semi else "原料")),
                "stage_name": str(b.get("stage_name") or ""),
                "parent_code": str(b.get("parent_code") or ""),
                "is_semi_finished": is_semi,
            }
            if is_semi:
                semi_nodes.append(
                    {
                        "semi_id": mid,
                        "semi_name": node["material_name"],
                        "parent_sku_id": parent,
                        "qty": need,
                        "usage_per_unit": usage,
                        "unit": node["unit"],
                        "level": level,
                        "stage_name": node["stage_name"],
                    }
                )
                if level < max_level and mid not in path:
                    node["children"] = walk(mid, need, level + 1, path + [mid])
            else:
                if mid not in leaf_need:
                    leaf_need[mid] = {
                        "material_id": mid,
                        "material_name": node["material_name"],
                        "unit": node["unit"],
                        "qty": 0.0,
                    }
                leaf_need[mid]["qty"] = round(float(leaf_need[mid]["qty"]) + need, 4)
            out.append(node)
        return out

    tree = walk(sku_id, qty, 1, [sku_id])
    return {
        "sku_id": sku_id,
        "qty": qty,
        "tree": tree,
        "semi_finished": semi_nodes,
        "leaf_requirements": list(leaf_need.values()),
        "has_multi_level": bool(semi_nodes),
    }


def dynamic_safety_stock(conn: sqlite3.Connection, sku_id: str, policy: dict[str, Any], transit_days: int) -> dict[str, Any]:
    """按需求波动、供应交期波动与目标服务水平动态计算安全库存。"""
    anchor = _anchor_date(conn)
    rows = conn.execute(
        """
        SELECT week_start, SUM(COALESCE(uncensored_qty, actual_qty, 0)) AS qty
        FROM sales_history
        WHERE sku_id = ? AND is_duplicate = '否' AND week_start <= ?
        GROUP BY week_start ORDER BY week_start DESC LIMIT 52
        """,
        (sku_id, anchor.isoformat()),
    ).fetchall()
    vals = [max(0.0, float(r["qty"] or 0.0)) for r in reversed(rows)]
    service = max(0.5, min(0.999, float(policy.get("safety_stock_service_level_pct") or 95.0) / 100.0))
    lt_cv = max(0.0, min(1.0, float(policy.get("safety_stock_lead_time_cv_pct") or 20.0) / 100.0))
    raw_hold_h = max(0.0, float(policy.get("raw_qa_hold_hours") or 0.0))
    lead_days = max(0.0, float(transit_days) + raw_hold_h / 24.0)
    if len(vals) < 4:
        return {"available": False, "safety_stock_qty": None, "reason": f"历史样本不足（{len(vals)} 周）"}
    mean_wk = sum(vals) / len(vals)
    var_wk = sum((v - mean_wk) ** 2 for v in vals) / max(1, len(vals) - 1)
    std_wk = math.sqrt(max(0.0, var_wk))
    try:
        from statistics import NormalDist

        z = NormalDist().inv_cdf(service)
    except Exception:
        z = 1.65
    daily_mean = mean_wk / 7.0
    sigma_demand = math.sqrt(max(0.0, lead_days * var_wk))
    sigma_lead = abs(daily_mean) * lead_days * lt_cv
    safety = z * math.sqrt(sigma_demand**2 + sigma_lead**2)
    return {
        "available": True,
        "safety_stock_qty": round(max(0.0, safety), 0),
        "weekly_mean": round(mean_wk, 1),
        "weekly_std": round(std_wk, 1),
        "lead_time_days": round(lead_days, 2),
        "z_value": round(z, 3),
        "service_level_pct": round(service * 100.0, 1),
    }


def peak_prebuild_qty(conn: sqlite3.Connection, sku_id: str, source_week: str, avg_wk: float, policy: dict[str, Any]) -> dict[str, Any]:
    """旺季分时段提前备货：在下一需求峰值周到来前 N 周自动抬升安全库存水位（可配置窗口/抬升幅度）。"""
    weeks = max(0, int(policy.get("peak_prebuild_weeks") or 0))
    uplift_pct = max(0.0, float(policy.get("peak_prebuild_uplift_pct") or 0.0))
    if weeks <= 0 or uplift_pct <= 0 or avg_wk <= 0:
        return {"prebuild_qty": 0.0, "peak_month": None, "in_window": False, "peak_week": None}
    try:
        source_dt = date.fromisoformat(source_week[:10])
    except ValueError:
        return {"prebuild_qty": 0.0, "peak_month": None, "in_window": False, "peak_week": None}
    # 优先使用当前生效预测基线，识别未来 N 周内的需求峰值周
    peak_week = ""
    peak_q = 0.0
    try:
        ent = conn.execute("SELECT active_version FROM enterprise_config WHERE id = 1").fetchone()
        ver = str(ent["active_version"]) if ent and ent["active_version"] else ""
        if ver:
            rows = conn.execute(
                """
                SELECT week_start, baseline_qty FROM forecast_baseline
                WHERE version = ? AND sku_id = ? AND week_start >= ? AND week_start < ?
                ORDER BY week_start
                """,
                (ver, sku_id, source_dt.isoformat(), (source_dt + timedelta(days=(weeks + 1) * 7)).isoformat()),
            ).fetchall()
            for r in rows:
                q = float(r["baseline_qty"] or 0.0)
                if q > peak_q:
                    peak_q = q
                    peak_week = str(r["week_start"])[:10]
    except Exception:
        peak_week = ""
    if peak_week:
        try:
            peak_dt = date.fromisoformat(peak_week)
        except ValueError:
            peak_dt = source_dt
        in_window = source_dt < peak_dt <= source_dt + timedelta(days=weeks * 7)
        qty = round(avg_wk * uplift_pct / 100.0, 0) if in_window else 0.0
        return {
            "prebuild_qty": qty,
            "peak_month": peak_dt.month,
            "peak_week": peak_week,
            "window_start": source_dt.isoformat(),
            "in_window": in_window,
        }
    # 兜底：按历史月度均值峰值月判断
    rows = conn.execute(
        """
        SELECT substr(week_start, 6, 2) AS mm, AVG(qty) AS avg_q
        FROM (
            SELECT week_start, SUM(COALESCE(uncensored_qty, actual_qty, 0)) AS qty
            FROM sales_history WHERE sku_id = ? AND is_duplicate = '否'
            GROUP BY week_start
        ) t GROUP BY substr(week_start, 6, 2)
        """,
        (sku_id,),
    ).fetchall()
    if not rows:
        return {"prebuild_qty": 0.0, "peak_month": None, "in_window": False, "peak_week": None}
    peak_mm, _peak_avg = max(((str(r["mm"]), float(r["avg_q"] or 0.0)) for r in rows), key=lambda x: x[1])
    try:
        peak_month = int(peak_mm)
        peak_start = date(source_dt.year, peak_month, 1)
        if peak_start <= source_dt:
            peak_start = date(source_dt.year + 1, peak_month, 1)
    except ValueError:
        return {"prebuild_qty": 0.0, "peak_month": None, "in_window": False, "peak_week": None}
    window_start = peak_start - timedelta(days=weeks * 7)
    in_window = window_start <= source_dt < peak_start
    qty = round(avg_wk * uplift_pct / 100.0, 0) if in_window else 0.0
    return {
        "prebuild_qty": qty,
        "peak_month": peak_month,
        "peak_start": peak_start.isoformat(),
        "window_start": window_start.isoformat(),
        "in_window": in_window,
    }


def pending_qa_qty_by_sku(conn: sqlite3.Connection) -> dict[str, float]:
    try:
        rows = conn.execute(
            "SELECT sku_id, SUM(remaining_qty) AS q FROM finished_goods_batches WHERE status = '待检' GROUP BY sku_id"
        ).fetchall()
    except sqlite3.OperationalError:
        return {}
    return {str(r["sku_id"]): round(float(r["q"] or 0.0), 1) for r in rows}


def trace_material_impact(conn: sqlite3.Connection, material_id: str) -> dict[str, Any]:
    """动态物料追溯：原料异常 → 受影响半成品/成品 SKU → 在排工单 → 客户订单（含 pegging 关联单号）。"""
    mid = material_id.strip().upper()
    mat = conn.execute("SELECT * FROM material_inventory WHERE material_id = ?", (mid,)).fetchone()
    material = dict(mat) if mat else {"material_id": mid, "material_name": mid}
    # 反向递归：找出直接/间接使用该原料的 SKU
    bom_rows = [dict(r) for r in conn.execute("SELECT * FROM bom_items ORDER BY sku_id, id").fetchall()]
    by_parent: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for b in bom_rows:
        by_parent[str(b["sku_id"])].append(b)
    affected_semi: set[str] = set()
    affected_fg: set[str] = set()
    for b in bom_rows:
        if str(b["material_id"]).upper() == mid:
            parent = str(b["sku_id"])
            if str(b.get("child_type") or "") == "半成品" or parent.upper().startswith("SFG-"):
                affected_semi.add(parent)
            else:
                affected_fg.add(parent)
    # 半成品向上反查成品
    changed = True
    while changed:
        changed = False
        for b in bom_rows:
            if str(b["material_id"]) in affected_semi and str(b["sku_id"]) not in affected_fg and str(b["sku_id"]) not in affected_semi:
                affected_fg.add(str(b["sku_id"]))
                changed = True
    sku_ids = sorted(affected_fg | affected_semi)
    wos: list[dict[str, Any]] = []
    if sku_ids:
        ph = ",".join(["?"] * len(sku_ids))
        for r in conn.execute(
            f"SELECT mo_id, sku_id, sku_name, line_code, plan_qty, due_date, kitting_status, material_eta_date, notes FROM work_orders WHERE sku_id IN ({ph}) ORDER BY due_date, mo_id",
            tuple(sku_ids),
        ).fetchall():
            wos.append(dict(r))
    orders: list[dict[str, Any]] = []
    fg_ids = sorted(affected_fg)
    if fg_ids:
        ph = ",".join(["?"] * len(fg_ids))
        for r in conn.execute(
            f"SELECT order_id, customer, channel, sku_id, sku_name, qty, due_date, status, linked_mo FROM sales_orders WHERE sku_id IN ({ph}) AND status NOT IN ('已取消','已关闭') ORDER BY due_date, order_id",
            tuple(fg_ids),
        ).fetchall():
            orders.append(dict(r))
    return {
        "material": material,
        "downstream": {
            "semi_finished": sorted(affected_semi),
            "finished_skus": fg_ids,
            "affected_skus": sku_ids,
        },
        "affected_work_orders": wos,
        "affected_orders": orders,
        "summary": f"原料 {mid} 影响 {len(sku_ids)} 个 SKU / {len(wos)} 张在排工单 / {len(orders)} 张客户订单",
    }


# ============================================================================
# 4. 可执行生产计划表（可下发车间）
# ============================================================================


def _clock(hour_val: float) -> str:
    try:
        h = float(hour_val)
    except (TypeError, ValueError):
        return "—"
    h = max(0.0, min(48.0, h))
    hh = int(h) % 24
    mm = int(round((h - int(h)) * 60))
    if mm >= 60:
        hh = (hh + 1) % 24
        mm = 0
    return f"{hh:02d}:{mm:02d}"


def _shift_name(start_hour: float) -> str:
    h = float(start_hour or 0.0) % 24
    if 6.0 <= h < 14.0:
        return "早班"
    if 14.0 <= h < 22.0:
        return "中班"
    return "夜班"


def build_executable_plan(
    conn: sqlite3.Connection,
    *,
    factory: str = "all",
    horizon_days: int = 14,
    start_date: str | None = None,
    actor: str = "计划经理",
) -> dict[str, Any]:
    """生成按 产线 × 日期 × 班次 组织的可执行生产计划表（含开机起止时刻/工序/换线CIP/领料清单/交期注意事项）。"""
    from backend.app.db.cache import cached_read

    return cached_read(
        conn,
        "core:executable_plan",
        (str(factory or "all"), int(horizon_days), str(start_date or "")),
        lambda: _build_executable_plan_uncached(conn, factory=factory, horizon_days=horizon_days, start_date=start_date, actor=actor),
        ttl_sec=120.0,
    )


def _build_executable_plan_uncached(
    conn: sqlite3.Connection,
    *,
    factory: str = "all",
    horizon_days: int = 14,
    start_date: str | None = None,
    actor: str = "计划经理",
) -> dict[str, Any]:
    ensure_v8_schema(conn)
    from backend.app.services import aps

    ov = aps.get_aps_overview(conn, factory=factory, horizon_days=horizon_days, start_date=start_date, include_alternatives=False)
    plan = ov.get("active_plan") or {}
    week_start = str(ov.get("start_date") or date.today().isoformat())[:10]
    day_labels = list(ov.get("day_labels") or [])
    day_dates = [str(d.get("date") or "")[:10] for d in day_labels]
    items = list(plan.get("items") or [])
    routes: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in conn.execute("SELECT * FROM routing_operations ORDER BY sku_id, op_seq").fetchall():
        routes[str(r["sku_id"])].append(dict(r))
    bom_by_sku: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in conn.execute("SELECT * FROM bom_items ORDER BY id").fetchall():
        bom_by_sku[str(r["sku_id"])].append(dict(r))
    mat_stock = {
        str(r["material_id"]): dict(r)
        for r in conn.execute("SELECT material_id, material_name, unit, on_hand, in_transit, eta_date, supplier FROM material_inventory").fetchall()
    }
    calendar = ov.get("active_plan", {}).get("daily_calendar_matrix") or {}
    # 从排程日负荷明细中提取每个 产线 × 日期 × 班次 的切片（真实小时级起止）
    rows: list[dict[str, Any]] = []
    # 逐条工单按其 start_day/end_day 及 day_usage_map（如有）拆分到日；若缺失按跨日均分
    for it in items:
        if str(it.get("status") or "") != "已排产":
            continue
        sid = str(it.get("sku_id") or "")
        mo_id = str(it.get("mo_id") or "")
        sday = it.get("start_day")
        eday = it.get("end_day")
        if sday is None or eday is None:
            continue
        sday, eday = int(sday), int(eday)
        span_dates = [day_dates[d] if 0 <= d < len(day_dates) else "" for d in range(max(0, sday), min(len(day_dates), eday) + 1)]
        span_dates = [d for d in span_dates if d]
        if not span_dates:
            continue
        qty_total = float(it.get("plan_qty") or 0.0)
        usage_map = it.get("day_usage_map") if isinstance(it.get("day_usage_map"), dict) else {}
        # 工单在每日的切片：优先取当日日负荷 ledger 中该工单的切片，缺省按天均分
        line_code = str(it.get("line_code") or "")
        lcal = calendar.get(line_code) or []
        day_qty_map: dict[str, float] = defaultdict(float)
        day_time_map: dict[str, tuple[float, float]] = {}
        for d_iso in span_dates:
            cell = next((c for c in lcal if str(c.get("plan_date") or "")[:10] == d_iso), None)
            if cell:
                runs = [s for s in (cell.get("slices") or []) if str(s.get("mo_id") or "") == mo_id and str(s.get("kind") or "run") != "cip"]
                if runs:
                    st = min(float(s.get("start_hour") or 8.0) for s in runs)
                    en = max(float(s.get("end_hour") or st + 1.0) for s in runs)
                    day_time_map[d_iso] = (st, en)
                    day_qty_map[d_iso] = sum(float(s.get("qty") or 0.0) for s in runs)
        if not day_qty_map:
            for d_iso in span_dates:
                day_qty_map[d_iso] = round(qty_total / max(1, len(span_dates)), 1)
                day_time_map[d_iso] = (float(it.get("start_hour") or 8.0), min(24.0, float(it.get("start_hour") or 8.0) + float(it.get("plan_hours") or 1.0) / max(1, len(span_dates))))
        # 工序：路由中匹配当前产线的工序（优先），否则该 SKU 的主工序/末道
        sku_ops = routes.get(sid, [])
        line_ops = [op for op in sku_ops if str(op.get("line_code") or "") == line_code]
        op = line_ops[0] if line_ops else (sku_ops[-1] if sku_ops else None)
        op_name = str(op.get("op_name") if op else f"{it.get('sku_name') or sid} 生产")
        std_rate = float(op.get("std_rate") if op else (it.get("net_rate") or 0.0))
        # 换线/CIP 窗口：当日该工单切片前 setup 时长
        setup_h = float(it.get("setup_hours") or 0.0)
        setup_note = str(it.get("setup_type") or "")
        for d_iso in span_dates:
            if d_iso not in day_qty_map:
                continue
            st_h, en_h = day_time_map.get(d_iso, (8.0, 8.0 + max(1.0, float(it.get("plan_hours") or 1.0))))
            # 若首日含换线，开工时刻前移显示 CIP/换线窗口
            cip_start = st_h - setup_h if (d_iso == span_dates[0] and setup_h > 0 and st_h - setup_h >= 0) else None
            q_d = round(float(day_qty_map[d_iso]), 1)
            # 逐日 BOM 领料清单（多级展开）
            tree = expand_bom_tree(conn, sid, q_d)
            pick_rows: list[dict[str, Any]] = []
            for leaf in tree["leaf_requirements"]:
                mid = leaf["material_id"]
                st = mat_stock.get(mid) or {}
                need = round(float(leaf["qty"]), 2)
                on_hand = float(st.get("on_hand") or 0.0)
                transit = float(st.get("in_transit") or 0.0)
                pick_rows.append(
                    {
                        "material_id": mid,
                        "material_name": leaf["material_name"],
                        "unit": leaf["unit"],
                        "required_qty": need,
                        "on_hand": round(on_hand, 2),
                        "in_transit": round(transit, 2),
                        "adequate": on_hand + transit + 1e-6 >= need,
                        "eta_date": str(st.get("eta_date") or ""),
                    }
                )
            # 半成品投料（若有）也列出
            for semi in tree["semi_finished"]:
                pick_rows.append(
                    {
                        "material_id": semi["semi_id"],
                        "material_name": f"{semi['semi_name']}（半成品）",
                        "unit": semi["unit"],
                        "required_qty": round(float(semi["qty"]), 2),
                        "on_hand": None,
                        "in_transit": None,
                        "adequate": True,
                        "eta_date": "",
                    }
                )
            due = str(it.get("due_date") or "")
            notes_parts = []
            if it.get("is_frozen"):
                notes_parts.append("冻结区锁定")
            if str(it.get("kitting_status") or "") == "缺料":
                notes_parts.append(f"缺料：{it.get('shortage_detail') or '待齐套'}")
            if it.get("root_cause_detail"):
                notes_parts.append(str(it.get("root_cause_detail")))
            rows.append(
                {
                    "plan_date": d_iso,
                    "day_label": next((str(d.get("label") or "") for d in day_labels if str(d.get("date") or "")[:10] == d_iso), ""),
                    "factory_code": str(it.get("factory_code") or ""),
                    "line_code": line_code,
                    "line_name": str(it.get("line_name") or line_code),
                    "shift": _shift_name(st_h),
                    "shift_hours": f"{_clock(st_h)}-{_clock(en_h)}",
                    "start_clock": _clock(st_h),
                    "end_clock": _clock(en_h),
                    "mo_id": mo_id,
                    "sku_id": sid,
                    "sku_name": str(it.get("sku_name") or sid),
                    "op_seq": int(op.get("op_seq") or 1) if op else 1,
                    "op_name": op_name,
                    "std_rate": round(std_rate, 2),
                    "plan_qty": q_d,
                    "plan_hours": round(max(0.0, en_h - st_h), 2),
                    "cip_window": f"{_clock(cip_start)}-{_clock(st_h)} {setup_note or '换线/CIP'}" if cip_start is not None else "",
                    "setup_hours": round(setup_h, 2) if d_iso == span_dates[0] else 0.0,
                    "due_date": due,
                    "priority": str(it.get("priority") or ""),
                    "operation_waits": [
                        {
                            "op_seq": int(x.get("op_seq") or i + 1),
                            "op_name": str(x.get("op_name") or ""),
                            "line_code": str(x.get("line_code") or ""),
                            "wait_after_hours": float(x.get("wait_after_hours") or 0.0),
                            "max_wait_hours": float(x.get("max_wait_hours") or 0.0),
                        }
                        for i, x in enumerate(sku_ops)
                    ],
                    "picking_list": pick_rows,
                    "notes": "；".join(notes_parts),
                }
            )
    # 按 产线 → 日期 → 开机时刻 排序
    rows.sort(key=lambda x: (x["line_code"], x["plan_date"], x["start_clock"], x["mo_id"]))
    # 每日每线汇总
    summaries: dict[tuple[str, str], dict[str, Any]] = {}
    for r in rows:
        key = (r["line_code"], r["plan_date"])
        s = summaries.setdefault(
            key,
            {"line_code": r["line_code"], "line_name": r["line_name"], "plan_date": r["plan_date"], "orders": set(), "total_qty": 0.0, "total_hours": 0.0, "cip_hours": 0.0, "shifts": set()},
        )
        s["orders"].add(r["mo_id"])
        s["total_qty"] = round(s["total_qty"] + r["plan_qty"], 1)
        s["total_hours"] = round(s["total_hours"] + r["plan_hours"], 2)
        s["cip_hours"] = round(s["cip_hours"] + r["setup_hours"], 2)
        s["shifts"].add(r["shift"])
    summary_rows = [
        {**{k: v for k, v in s.items() if k not in ("orders", "shifts")}, "order_count": len(s["orders"]), "shifts": sorted(s["shifts"])}
        for _, s in sorted(summaries.items(), key=lambda kv: (kv[0][0], kv[0][1]))
    ]
    return {
        "factory": factory or "all",
        "plan_id": str(plan.get("plan_id") or ov.get("selected_plan_id") or ""),
        "start_date": week_start,
        "horizon_days": horizon_days,
        "generated_at": now_iso(),
        "generated_by": actor,
        "columns": ["产线", "日期", "班次", "开机-收工", "工单号", "SKU/品名", "工序", "节拍(箱/h)", "计划产量(箱)", "换线/CIP窗口", "交期", "领料清单", "注意事项"],
        "summary": summary_rows,
        "rows": rows,
        "totals": {
            "row_count": len(rows),
            "mo_count": len({r["mo_id"] for r in rows}),
            "plan_qty": round(sum(r["plan_qty"] for r in rows), 1),
            "plan_hours": round(sum(r["plan_hours"] for r in rows), 2),
            "setup_hours": round(sum(r["setup_hours"] for r in rows), 2),
        },
    }


def export_executable_plan_xlsx(conn: sqlite3.Connection, *, factory: str = "all", horizon_days: int = 14, start_date: str | None = None) -> tuple[bytes, str]:
    """生成可下发车间的 Excel 生产计划表（含汇总页 + 明细页 + 领料清单页）。"""
    import openpyxl
    from openpyxl.styles import Alignment, Font, PatternFill

    plan = build_executable_plan(conn, factory=factory, horizon_days=horizon_days, start_date=start_date)
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "可执行生产计划表"
    headers = ["产线", "日期", "班次", "开机-收工", "工单号", "SKU", "品名", "工序", "节拍(箱/h)", "计划产量(箱)", "换线/CIP窗口", "交期", "注意事项"]
    ws.append(headers)
    for c in ws[1]:
        c.font = Font(bold=True, color="FFFFFF")
        c.fill = PatternFill("solid", fgColor="1D4ED8")
        c.alignment = Alignment(horizontal="center", vertical="center")
    for r in plan["rows"]:
        ws.append([
            f"{r['line_code']} {r['line_name']}", r["plan_date"], r["shift"], f"{r['start_clock']}-{r['end_clock']}",
            r["mo_id"], r["sku_id"], r["sku_name"], r["op_name"], r["std_rate"], r["plan_qty"], r["cip_window"], r["due_date"], r["notes"],
        ])
    widths = [16, 12, 8, 13, 16, 11, 18, 18, 10, 11, 20, 12, 28]
    for i, w in enumerate(widths, start=1):
        ws.column_dimensions[openpyxl.utils.get_column_letter(i)].width = w

    ws2 = wb.create_sheet("领料清单")
    ws2.append(["日期", "产线", "工单号", "SKU", "物料编码（半成品）", "物料名称", "单位", "需求量", "可用在库", "在途", "是否齐套", "到货ETA"])
    for c in ws2[1]:
        c.font = Font(bold=True, color="FFFFFF")
        c.fill = PatternFill("solid", fgColor="0F766E")
    for r in plan["rows"]:
        for p in r["picking_list"]:
            ws2.append([
                r["plan_date"], r["line_code"], r["mo_id"], r["sku_id"], p["material_id"], p["material_name"],
                p["unit"], p["required_qty"], p["on_hand"], p["in_transit"], "是" if p["adequate"] else "否", p["eta_date"],
            ])
    for i, w in enumerate([12, 8, 16, 11, 16, 22, 7, 11, 10, 8, 9, 12], start=1):
        ws2.column_dimensions[openpyxl.utils.get_column_letter(i)].width = w

    ws3 = wb.create_sheet("产线日汇总")
    ws3.append(["产线", "日期", "班次", "工单数", "计划产量(箱)", "占用工时(h)", "换线/CIP(h)"])
    for srow in plan["summary"]:
        ws3.append([f"{srow['line_code']} {srow['line_name']}", srow["plan_date"], " / ".join(srow["shifts"]), srow["order_count"], srow["total_qty"], srow["total_hours"], srow["cip_hours"]])
    for i, w in enumerate([18, 12, 14, 9, 12, 12, 12], start=1):
        ws3.column_dimensions[openpyxl.utils.get_column_letter(i)].width = w

    buf = io.BytesIO()
    wb.save(buf)
    fname = f"可执行生产计划表_{plan['start_date']}_{plan['horizon_days']}天.xlsx"
    return buf.getvalue(), fname


# ============================================================================
# 5. 车间执行闭环：报工 → 完工入库 → 质检放行 → FEFO 销售出货 → 实绩回流
# ============================================================================


def _next_id(conn: sqlite3.Connection, table: str, col: str, prefix: str) -> str:
    rows = conn.execute(f"SELECT {col} AS v FROM {table}").fetchall()
    nums = []
    for r in rows:
        s = str(r["v"] or "")
        if s.startswith(prefix):
            tail = s[len(prefix):]
            digits = "".join(ch for ch in tail if ch.isdigit())
            if digits.isdigit():
                nums.append(int(digits))
    n = max(nums, default=0) + 1
    return f"{prefix}{n:04d}"


def report_work_order(
    conn: sqlite3.Connection,
    *,
    mo_id: str,
    good_qty: float,
    scrap_qty: float = 0.0,
    actual_hours: float = 0.0,
    report_date: str | None = None,
    operator: str = "车间班长",
    notes: str = "",
) -> dict[str, Any]:
    """车间报工：记录实际完工与报废；剩余未完量自动收缩并钉到次日续排，完工则关闭工单。"""
    ensure_v8_schema(conn)
    mid = mo_id.strip()
    wo = conn.execute("SELECT * FROM work_orders WHERE mo_id = ?", (mid,)).fetchone()
    if wo is None:
        raise ValueError(f"未找到工单：{mid}")
    cancel_status = str(wo["exec_status"] or "")
    if cancel_status == "已完工":
        raise ValueError(f"工单 {mid} 已完工，不能继续报工")
    gq = float(good_qty or 0.0)
    sq = float(scrap_qty or 0.0)
    ah = float(actual_hours or 0.0)
    if gq <= 0 and sq <= 0:
        raise ValueError("完工数量与报废数量不能同时为 0")
    if gq < 0 or sq < 0 or ah < 0:
        raise ValueError("报工数量与工时不能为负数")
    rem_before = float(wo["plan_qty"] or 0.0)
    if gq + sq > rem_before + 0.01:
        raise ValueError(f"本次良品 {gq:g} + 报废 {sq:g} 超过工单剩余可报量 {rem_before:g} 箱")
    anchor = _anchor_date(conn)
    rdate = str(report_date or anchor.isoformat())[:10]
    try:
        rdt = date.fromisoformat(rdate)
    except ValueError as exc:
        raise ValueError(f"报工日期非法：{report_date}") from exc
    # 冻结区/未开工也要允许报工（在排工单可执行）；仅已完工拦截
    orig = float(wo["original_plan_qty"] or 0.0)
    if orig <= 0:
        orig = rem_before + float(wo["completed_qty"] or 0.0) + float(wo["scrap_qty"] or 0.0)
    remaining = round(max(0.0, rem_before - gq - sq), 2)
    completed = round(float(wo["completed_qty"] or 0.0) + gq, 2)
    scrap_total = round(float(wo["scrap_qty"] or 0.0) + sq, 2)
    rate = float(wo["net_rate"] or 0.0)
    if rate <= 0:
        try:
            from backend.app.services import aps_closed_loop

            rate = aps_closed_loop.resolve_sku_line_rate(conn, str(wo["sku_id"]), str(wo["line_code"]))
        except Exception:
            rate = 60.0
    new_hours = round(remaining / max(rate, 1.0), 2) if remaining > 0.01 else 0.0
    next_day = (rdt + timedelta(days=1)).isoformat() if remaining > 0.01 else ""
    exec_status = "在制续排" if remaining > 0.01 else "已完工"
    conn.execute(
        """
        UPDATE work_orders
        SET original_plan_qty = ?, completed_qty = ?, scrap_qty = ?, plan_qty = ?, remaining_qty = ?,
            plan_hours = ?, exec_status = ?, pinned_start_date = CASE WHEN ? != '' THEN ? ELSE pinned_start_date END,
            is_frozen = CASE WHEN ? != '' THEN 0 ELSE is_frozen END,
            is_locked = CASE WHEN ? != '' THEN 0 ELSE is_locked END,
            notes = ?
        WHERE mo_id = ?
        """,
        (
            orig, completed, scrap_total, remaining, remaining, new_hours, exec_status,
            next_day, next_day, next_day, next_day,
            f"报工良品累计 {completed:,.0f} 箱 / 报废 {scrap_total:,.0f} 箱；"
            + (f"剩余 {remaining:,.0f} 箱自动滚入 {next_day} 在制续排" if remaining > 0.01 else "已全部报工完工"),
            mid,
        ),
    )
    rid = _next_id(conn, "mes_production_reports", "report_id", "RPT-")
    ts = now_iso()
    conn.execute(
        "INSERT INTO mes_production_reports (report_id, mo_id, report_date, good_qty, scrap_qty, actual_hours, operator, notes, created_at) VALUES (?,?,?,?,?,?,?,?,?)",
        (rid, mid, rdate, round(gq, 2), round(sq, 2), round(ah, 2), operator, notes, ts),
    )
    # 同步旧执行总览表（累计口径），保持历史外围功能与报表不变
    try:
        tot_rep = conn.execute(
            "SELECT SUM(good_qty) AS g, SUM(scrap_qty) AS s, SUM(actual_hours) AS h FROM mes_production_reports WHERE mo_id = ?",
            (mid,),
        ).fetchone()
        cum_g = float(tot_rep["g"] or 0.0)
        cum_s = float(tot_rep["s"] or 0.0)
        cum_h = float(tot_rep["h"] or 0.0)
        wk = rdt - timedelta(days=rdt.weekday())
        ach = round(cum_g / max(orig, 1e-6), 4)
        on_time = "是" if ach >= 0.95 else "否"
        conn.execute(
            """
            INSERT INTO work_order_reports
            (mo_id, sku_id, sku_name, line_code, line_name, week_start, week_end, plan_hours, actual_hours, dev_hours,
             plan_qty, actual_qty, achieve_rate, dev_cause, on_time_flag, on_time_label, notes)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(mo_id) DO UPDATE SET
                actual_hours=excluded.actual_hours, dev_hours=excluded.dev_hours, actual_qty=excluded.actual_qty,
                achieve_rate=excluded.achieve_rate, on_time_flag=excluded.on_time_flag, on_time_label=excluded.on_time_label, notes=excluded.notes
            """,
            (
                mid, str(wo["sku_id"]), str(wo["sku_name"]), str(wo["line_code"]), str(wo["line_name"]),
                wk.isoformat(), (wk + timedelta(days=6)).isoformat(), float(wo["plan_hours"] or 0.0), round(cum_h, 2),
                round(cum_h - float(wo["plan_hours"] or 0.0), 2), orig, cum_g, ach,
                "正常" if on_time == "是" else "报废/效率偏差", on_time, "准时" if on_time == "是" else "延期",
                f"V8 报工回流（{rid}）",
            ),
        )
    except Exception:
        pass
    # 清除排程缓存以便下一次 APS 立即承接剩余量
    conn.execute("DELETE FROM active_aps_meta")
    conn.execute("DELETE FROM active_aps_schedule")
    append_audit(
        conn, actor=operator, action_type="车间报工", target_obj=f"{mid} ({rid})",
        before_val=f"剩余待产 {rem_before:,.0f} 箱", after_val=f"良品 {gq:,.0f} / 报废 {sq:,.0f} / 剩余 {remaining:,.0f} 箱（{exec_status}）",
        approval_status="已生效", notes=f"报工日期 {rdate}；{notes or 'MES 报工回流'}",
    )
    bump_write_version(conn)
    return {
        "report_id": rid,
        "mo_id": mid,
        "sku_id": str(wo["sku_id"]),
        "good_qty": round(gq, 2),
        "scrap_qty": round(sq, 2),
        "remaining_qty": remaining,
        "completed_qty": completed,
        "remaining_hours": new_hours,
        "exec_status": exec_status,
        "next_day_continuation_date": next_day,
        "achievement_pct": round((completed / max(orig, 1.0)) * 100.0, 1),
    }


def receipt_finished_goods(
    conn: sqlite3.Connection,
    *,
    mo_id: str,
    qty: float,
    warehouse_code: str = "WH-DG",
    production_date: str | None = None,
    auto_release: bool = False,
    operator: str = "仓库管理员",
) -> dict[str, Any]:
    """完工入库：按实际合格完工量生成带生产日期/保质期的成品批次（待检），扣减多级 BOM 原料库存。"""
    ensure_v8_schema(conn)
    mid = mo_id.strip()
    wo = conn.execute("SELECT * FROM work_orders WHERE mo_id = ?", (mid,)).fetchone()
    if wo is None:
        raise ValueError(f"未找到工单：{mid}")
    q = float(qty or 0.0)
    if q <= 0:
        raise ValueError("入库数量必须大于 0")
    completed = float(wo["completed_qty"] or 0.0)
    received = float(wo["received_qty"] or 0.0)
    if completed <= 0:
        raise ValueError(f"工单 {mid} 尚未报工合格完工，不能完工入库")
    if q > completed - received + 0.01:
        raise ValueError(f"入库数量 {q:g} 超过待入库合格完工量 {max(0.0, completed - received):g} 箱（已完工 {completed:g} / 已入库 {received:g}）")
    sid = str(wo["sku_id"])
    sku = conn.execute("SELECT * FROM skus WHERE sku_id = ?", (sid,)).fetchone()
    sku_name = str(sku["sku_name"] if sku else wo["sku_name"])
    shelf_days = int(sku["shelf_life_days"] or 180) if sku else 180
    anchor = _anchor_date(conn)
    pdate_s = str(production_date or anchor.isoformat())[:10]
    try:
        pdate = date.fromisoformat(pdate_s)
    except ValueError as exc:
        raise ValueError(f"生产日期非法：{production_date}") from exc
    exp_date = (pdate + timedelta(days=shelf_days)).isoformat()
    wh = (warehouse_code or "WH-DG").strip().upper()
    wh_row = conn.execute("SELECT * FROM warehouses WHERE warehouse_code = ?", (wh,)).fetchone()
    if wh_row is None:
        raise ValueError(f"未知仓库：{wh}")
    ts = now_iso()
    seq = len(conn.execute("SELECT batch_no FROM finished_goods_batches WHERE production_date = ?", (pdate_s,)).fetchall()) + 1
    batch_no = f"FG-{sid}-{pdate_s.replace('-', '')}-{seq:02d}"
    pol = _policy(conn)
    qa_hold_h = float(pol.get("fg_qa_hold_hours") or 0.0)
    qa_at = (datetime.fromisoformat(pdate_s + "T08:00:00") + timedelta(hours=qa_hold_h)).strftime("%Y-%m-%d %H:%M") if qa_hold_h > 0 else ts[:16]
    status = "待检"
    conn.execute(
        """
        INSERT INTO finished_goods_batches
        (batch_no, sku_id, sku_name, mo_id, line_code, warehouse_code, production_date, expiry_date,
         total_shelf_life_days, qty, remaining_qty, status, qa_release_at, qa_checked_at, created_at, updated_at)
        VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
        """,
        (batch_no, sid, sku_name, mid, str(wo["line_code"] or ""), wh, pdate_s, exp_date, shelf_days, round(q, 2), round(q, 2), status, qa_at, "", ts, ts),
    )
    # 成品在库增加（待检批次计入在库但净需求可用量中单列扣除，放行后才可用于销售出货）
    ws_row = conn.execute("SELECT * FROM warehouse_sku_stock WHERE warehouse_code = ? AND sku_id = ?", (wh, sid)).fetchone()
    if ws_row is None:
        conn.execute(
            "INSERT INTO warehouse_sku_stock (warehouse_code, sku_id, on_hand, in_transit, safety_stock, avg_wk_demand, min_shelf_life_days, total_shelf_life_days) VALUES (?,?,?,0,0,0,?,?)",
            (wh, sid, round(q, 2), shelf_days, shelf_days),
        )
    else:
        conn.execute(
            "UPDATE warehouse_sku_stock SET on_hand = ROUND(on_hand + ?, 2), total_shelf_life_days = MAX(total_shelf_life_days, ?) WHERE warehouse_code = ? AND sku_id = ?",
            (round(q, 2), shelf_days, wh, sid),
        )
    fg_row = conn.execute("SELECT * FROM finished_goods_inventory WHERE sku_id = ?", (sid,)).fetchone()
    if fg_row:
        conn.execute("UPDATE finished_goods_inventory SET on_hand = ROUND(on_hand + ?, 2) WHERE sku_id = ?", (round(q, 2), sid))
    # 按多级 BOM 实际消耗扣减原料库存
    tree = expand_bom_tree(conn, sid, q)
    consumed: list[dict[str, Any]] = []
    for leaf in tree["leaf_requirements"]:
        mat_id = leaf["material_id"]
        need = round(float(leaf["qty"]), 3)
        mi = conn.execute("SELECT * FROM material_inventory WHERE material_id = ?", (mat_id,)).fetchone()
        if mi is not None:
            old = float(mi["on_hand"] or 0.0)
            new = round(old - need, 3)
            conn.execute("UPDATE material_inventory SET on_hand = ? WHERE material_id = ?", (new, mat_id))
            consumed.append({"material_id": mat_id, "material_name": leaf["material_name"], "unit": leaf["unit"], "deducted": need, "on_hand_before": round(old, 3), "on_hand_after": new})
            lid = _next_id(conn, "stock_ledger", "ledger_id", "LED-")
            conn.execute(
                "INSERT INTO stock_ledger (ledger_id, move_type, ref_id, sku_id, material_id, batch_no, warehouse_code, qty, occurred_at, notes) VALUES (?,?,?,?,?,?,?,?,?,?)",
                (lid, "完工入库-原料耗用", mid, sid, mat_id, batch_no, wh, round(-need, 3), ts, f"按 BOM 耗用扣减（{batch_no}）"),
            )
        else:
            consumed.append({"material_id": mat_id, "material_name": leaf["material_name"], "unit": leaf["unit"], "deducted": need, "on_hand_before": None, "on_hand_after": None, "warning": "原料库存无台账记录"})
    conn.execute("UPDATE work_orders SET received_qty = ROUND(received_qty + ?, 2) WHERE mo_id = ?", (round(q, 2), mid))
    lid2 = _next_id(conn, "stock_ledger", "ledger_id", "LED-")
    conn.execute(
        "INSERT INTO stock_ledger (ledger_id, move_type, ref_id, sku_id, material_id, batch_no, warehouse_code, qty, occurred_at, notes) VALUES (?,?,?,?,?,?,?,?,?,?)",
        (lid2, "完工入库", mid, sid, "", batch_no, wh, round(q, 2), ts, f"完工入库生成批次 {batch_no}（{status}）"),
    )
    append_audit(
        conn, actor=operator, action_type="完工入库", target_obj=f"{mid} → 批次 {batch_no}",
        before_val=f"待入库 {max(0.0, completed - received):,.0f} 箱", after_val=f"入库 {q:,.0f} 箱（{wh}，效期至 {exp_date}，状态 {status}）",
        approval_status="已生效", notes=f"按 BOM 扣减 {len([x for x in consumed if x.get('on_hand_after') is not None])} 项原料库存",
    )
    release_res = release_finished_batch(conn, batch_no=batch_no, actor=operator) if auto_release else None
    bump_write_version(conn)
    return {
        "batch_no": batch_no,
        "mo_id": mid,
        "sku_id": sid,
        "sku_name": sku_name,
        "qty": round(q, 2),
        "warehouse_code": wh,
        "production_date": pdate_s,
        "expiry_date": exp_date,
        "total_shelf_life_days": shelf_days,
        "status": "已放行" if auto_release else status,
        "qa_release_at": qa_at,
        "materials_consumed": consumed,
        "auto_release": release_res,
    }


def release_finished_batch(
    conn: sqlite3.Connection,
    *,
    batch_no: str = "",
    mo_id: str = "",
    decision: str = "release",
    actor: str = "质检员",
) -> dict[str, Any]:
    """质检放行/拒收/冻结：待检批次状态流转；放行后可用于 FEFO 销售出货。"""
    ensure_v8_schema(conn)
    rows = []
    if batch_no:
        rows = conn.execute("SELECT * FROM finished_goods_batches WHERE batch_no = ?", (batch_no.strip(),)).fetchall()
    elif mo_id:
        rows = conn.execute("SELECT * FROM finished_goods_batches WHERE mo_id = ? AND status = '待检' ORDER BY expiry_date", (mo_id.strip(),)).fetchall()
    if not rows:
        raise ValueError("未找到待检/目标成品批次")
    dec = (decision or "release").strip().lower()
    target = {"release": "已放行", "reject": "已拒收", "freeze": "已冻结"}.get(dec)
    if target is None:
        raise ValueError(f"不支持的质检处置动作：{decision}")
    ts = now_iso()
    out = []
    for r in rows:
        old = str(r["status"])
        if target == "已放行" and old not in ("待检", "已冻结"):
            raise ValueError(f"批次 {r['batch_no']} 当前状态为 {old}，不可放行")
        if target == "已拒收" and old == "已拒收":
            raise ValueError(f"批次 {r['batch_no']} 已拒收，无需重复处置")
        rem = float(r["remaining_qty"] or 0.0)
        new_rem = rem
        if target == "已拒收" and old in ("待检", "已放行", "已冻结"):
            # 完工入库即计入在库；待检/已放行/已冻结批次拒收或报废时均须冲减在库，防止库存永久虚增
            if rem > 0:
                conn.execute(
                    "UPDATE warehouse_sku_stock SET on_hand = MAX(0, ROUND(on_hand - ?, 2)) WHERE warehouse_code = ? AND sku_id = ?",
                    (rem, str(r["warehouse_code"]), str(r["sku_id"])),
                )
                conn.execute(
                    "UPDATE finished_goods_inventory SET on_hand = MAX(0, ROUND(on_hand - ?, 2)) WHERE sku_id = ?",
                    (rem, str(r["sku_id"])),
                )
                lid = _next_id(conn, "stock_ledger", "ledger_id", "LED-")
                conn.execute(
                    "INSERT INTO stock_ledger (ledger_id, move_type, ref_id, sku_id, material_id, batch_no, warehouse_code, qty, occurred_at, notes) VALUES (?,?,?,?,?,?,?,?,?,?)",
                    (lid, "质检拒收冲减", str(r["mo_id"] or r["batch_no"]), str(r["sku_id"]), "", str(r["batch_no"]), str(r["warehouse_code"]), round(-rem, 2), ts, f"质检拒收/报废冲减（原状态：{old}）"),
                )
            new_rem = 0.0
        conn.execute(
            "UPDATE finished_goods_batches SET status = ?, remaining_qty = ?, qa_checked_at = ?, updated_at = ? WHERE batch_no = ?",
            (target, new_rem, ts, ts, str(r["batch_no"])),
        )
        out.append({"batch_no": str(r["batch_no"]), "old_status": old, "new_status": target, "remaining_qty": new_rem, "deducted_qty": round(rem, 2) if target == "已拒收" and old in ("待检", "已放行", "已冻结") else 0.0})
    append_audit(
        conn, actor=actor, action_type="质检放行处置", target_obj=batch_no or mo_id,
        before_val=f"{len(out)} 个批次", after_val=f"→ {target}", approval_status="已生效",
        notes="待检放行流转完成" if target == "已放行" else f"质检处置：{target}",
    )
    bump_write_version(conn)
    return {"decision": target, "batches": out}


def _writeback_actual_sales(
    conn: sqlite3.Connection,
    *,
    sku_id: str,
    sku_name: str,
    channel: str,
    ship_date: str,
    qty: float,
    ship_ref: str,
) -> dict[str, Any]:
    """销售出货实绩回写 sales_history（按周幂等累加，并保留出货单号审计），返回回写行。"""
    dt = date.fromisoformat(ship_date[:10])
    wk = (dt - timedelta(days=dt.weekday())).isoformat()
    wk_end = (date.fromisoformat(wk) + timedelta(days=6)).isoformat()
    ch = (channel or "商超").strip()[:40]
    sku = conn.execute("SELECT sku_name, category FROM skus WHERE sku_id = ?", (sku_id,)).fetchone()
    sku_nm = str(sku["sku_name"] if sku else sku_name)
    cat = str(sku["category"] if sku else "")
    row = conn.execute(
        "SELECT id, actual_qty, raw_qty FROM sales_history WHERE sku_id = ? AND week_start = ? AND channel = ? AND is_duplicate = '否' ORDER BY id LIMIT 1",
        (sku_id, wk, ch),
    ).fetchone()
    ts = now_iso()
    if row is not None:
        new_qty = round(float(row["actual_qty"] or 0.0) + qty, 2)
        conn.execute(
            "UPDATE sales_history SET actual_qty = ?, raw_qty = MAX(COALESCE(raw_qty,0), ?), uncensored_qty = MAX(COALESCE(uncensored_qty,0), ?), quality_flag = '实销出货回写', anomaly_note = ?, clean_batch_id = COALESCE(NULLIF(clean_batch_id,''), 'SHIP') WHERE id = ?",
            (new_qty, new_qty, new_qty, f"V8 销售出货实绩回写 {ship_ref} +{qty:g} 箱 ({ts[:16]})", int(row["id"])),
        )
        rid = int(row["id"])
        old_q = float(row["actual_qty"] or 0.0)
    else:
        cur = conn.execute(
            """
            INSERT INTO sales_history
            (week_start, week_end, sku_id, sku_name, category, channel, order_qty, raw_qty, clean_adj,
             actual_qty, stockout_days, is_duplicate, quality_flag, anomaly_note, uncensored_qty, clean_batch_id)
            VALUES (?,?,?,?,?,?,?,?,0.0,?,0,'否','实销出货回写',?,?,'SHIP')
            """,
            (wk, wk_end, sku_id, sku_nm, cat, ch, qty, qty, qty, f"V8 销售出货实绩回写 {ship_ref} +{qty:g} 箱 ({ts[:16]})", qty),
        )
        rid = int(cur.lastrowid)
        old_q = 0.0
    return {"history_id": rid, "sku_id": sku_id, "week_start": wk, "channel": ch, "added_qty": round(qty, 2), "avg_before": round(old_q, 1), "new_qty": round(old_q + qty, 2)}


_SUB_PACK_UNITS = {"瓶", "袋", "盒", "包", "支", "罐", "个"}


def _convert_qty_to_base(
    conn: sqlite3.Connection,
    sku_id: str,
    qty: float,
    unit: str | None,
) -> tuple[float, float, str]:
    """将订单/单据单位换算为 SKU 基础库存单位（通常为箱）。优先读配置中心 sku_unit_conversions，缺省回退 skus.carton_qty。"""
    sku_row = conn.execute("SELECT unit, carton_qty FROM skus WHERE sku_id = ?", (sku_id,)).fetchone()
    base_unit = str(sku_row["unit"] or "箱").strip() if sku_row else "箱"
    u = (unit or "").strip()
    q = float(qty or 0.0)
    if not u or u == base_unit:
        return round(q, 2), 1.0, base_unit
    from backend.app.db.adapter import safe_execute_optional

    cur = safe_execute_optional(
        conn,
        "SELECT factor_to_base FROM sku_unit_conversions WHERE sku_id = ? AND unit_name = ?",
        (sku_id, u),
    )
    row = cur.fetchone() if cur is not None else None
    if row is None:
        cur_g = safe_execute_optional(
            conn,
            "SELECT factor_to_base FROM sku_unit_conversions WHERE sku_id = '*' AND unit_name = ?",
            (u,),
        )
        row = cur_g.fetchone() if cur_g is not None else None
    if row is not None and row["factor_to_base"]:
        factor = float(row["factor_to_base"])
        return round(q * factor, 2), round(factor, 6), base_unit
    if base_unit == "箱" and u in _SUB_PACK_UNITS:
        carton = max(1.0, float((sku_row["carton_qty"] if sku_row else 24) or 24))
        factor = 1.0 / carton
        return round(q * factor, 2), round(factor, 6), base_unit
    return round(q, 2), 1.0, base_unit


def ensure_initial_finished_batches(conn: sqlite3.Connection) -> int:
    """若 finished_goods_batches 为空但 warehouse_sku_stock 有现货，则按各仓现货与剩余效期自动初始化一批真实已放行成品批次，解除初始死锁。"""
    from backend.app.db.cache import is_readonly_conn

    if is_readonly_conn(conn):
        return 0
    ensure_v8_schema(conn)
    cnt = int(conn.execute("SELECT COUNT(*) AS c FROM finished_goods_batches").fetchone()["c"] or 0)
    if cnt > 0:
        return 0
    try:
        ws_cnt = int(conn.execute("SELECT COUNT(*) AS c FROM warehouse_sku_stock").fetchone()["c"] or 0)
    except Exception:
        ws_cnt = 0
    if ws_cnt == 0:
        # WP-D3: 读路径禁止偷写库存种子
        return 0
    rows = conn.execute(
        """
        SELECT ws.warehouse_code, ws.sku_id, ws.on_hand, ws.min_shelf_life_days, ws.total_shelf_life_days,
               COALESCE(s.sku_name, ws.sku_id) AS sku_name,
               COALESCE(s.main_line, '') AS main_line,
               COALESCE(s.shelf_life_days, 180) AS sku_shelf_life_days
        FROM warehouse_sku_stock ws
        LEFT JOIN skus s ON s.sku_id = ws.sku_id
        WHERE COALESCE(ws.on_hand, 0) > 0
        ORDER BY ws.sku_id, ws.warehouse_code
        """
    ).fetchall()
    if not rows:
        return 0
    anchor = _anchor_date(conn)
    ts = now_iso()
    created = 0
    for r in rows:
        sid = str(r["sku_id"])
        wh = str(r["warehouse_code"])
        oh = round(float(r["on_hand"] or 0.0), 2)
        if oh <= 0:
            continue
        tot_life = max(30, int(r["total_shelf_life_days"] or r["sku_shelf_life_days"] or 180))
        rem_life = max(1, min(tot_life, int(r["min_shelf_life_days"] or int(tot_life * 0.7))))
        exp_date = (anchor + timedelta(days=rem_life)).isoformat()
        prod_date = (anchor + timedelta(days=rem_life - tot_life)).isoformat()
        batch_no = f"INIT-{sid}-{wh}-{anchor.strftime('%Y%m%d')}"
        conn.execute(
            """
            INSERT INTO finished_goods_batches
            (batch_no, sku_id, sku_name, mo_id, line_code, warehouse_code, production_date, expiry_date,
             total_shelf_life_days, qty, remaining_qty, status, qa_release_at, qa_checked_at, created_at, updated_at)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT DO NOTHING
            """,
            (
                batch_no, sid, str(r["sku_name"]), "INIT-STOCK", str(r["main_line"] or ""), wh,
                prod_date, exp_date, tot_life, oh, oh, "已放行", ts[:16], ts, ts, ts,
            ),
        )
        created += 1
    return created


def ship_sales_order(
    conn: sqlite3.Connection,
    *,
    order_id: str | None = None,
    sku_id: str | None = None,
    qty: float | None = None,
    customer: str = "",
    channel: str = "",
    ship_date: str | None = None,
    warehouse_code: str | None = None,
    actor: str = "仓库发货员",
    refresh_forecast: bool = True,
) -> dict[str, Any]:
    """销售出货：客户效期红线校验 → FEFO 扣减已放行成品批次 → 核销订单 → 实绩回写历史销量 → 刷新预测。"""
    ensure_v8_schema(conn)
    anchor = _anchor_date(conn)
    ship_d = str(ship_date or anchor.isoformat())[:10]
    try:
        ship_dt = date.fromisoformat(ship_d)
    except ValueError as exc:
        raise ValueError(f"出货日期非法：{ship_date}") from exc
    order = None
    order_unit = ""
    raw_order_ship_qty = 0.0
    if order_id:
        order = conn.execute("SELECT * FROM sales_orders WHERE order_id = ?", (order_id.strip(),)).fetchone()
        if order is None:
            raise ValueError(f"未找到销售订单：{order_id}")
        sid = str(order["sku_id"])
        order_unit = str(order["unit"] or "").strip()
        raw_order_ship_qty = float(qty if qty is not None else (float(order["qty"] or 0.0) - float(order["shipped_qty"] or 0.0)))
        customer_name = str(order["customer"] or customer)
        chan = str(channel or order["channel"] or "")
    else:
        sid = str(sku_id or "").strip().upper()
        if not sid:
            raise ValueError("销售出货须指定 order_id 或 sku_id")
        raw_order_ship_qty = float(qty or 0.0)
        customer_name = customer
        chan = channel
        if raw_order_ship_qty <= 0:
            # 未明确订单与数量时，默认按该 SKU 最早未发货订单整单出货
            auto_order = conn.execute(
                "SELECT * FROM sales_orders WHERE sku_id = ? AND status NOT IN ('已取消','已关闭','已发货') AND COALESCE(qty,0) > COALESCE(shipped_qty,0) ORDER BY due_date, order_id LIMIT 1",
                (sid,),
            ).fetchone()
            if auto_order is not None:
                order = auto_order
                order_id = str(auto_order["order_id"])
                order_unit = str(auto_order["unit"] or "").strip()
                raw_order_ship_qty = float(auto_order["qty"] or 0.0) - float(auto_order["shipped_qty"] or 0.0)
                customer_name = str(auto_order["customer"] or customer_name)
                chan = str(chan or auto_order["channel"] or "")
        if raw_order_ship_qty <= 0:
            raise ValueError("出货数量必须大于 0")
    if raw_order_ship_qty <= 0:
        raise ValueError("订单已全部发货或无剩余待发数量")
    sku_row = conn.execute("SELECT * FROM skus WHERE sku_id = ?", (sid,)).fetchone()
    if sku_row is None:
        raise ValueError(f"未找到 SKU：{sid}")
    sku_name = str(sku_row["sku_name"])
    base_unit = str(sku_row["unit"] or "箱").strip()
    eff_order_unit = order_unit or base_unit
    need_qty, conv_factor, base_unit = _convert_qty_to_base(conn, sid, raw_order_ship_qty, eff_order_unit)
    if need_qty <= 0:
        need_qty = 0.01
    pol = _policy(conn)
    rule = customer_acceptance_rule(conn, customer=customer_name, channel=chan, policy=pol)
    accept_ratio = float(rule["min_accept_ratio"])
    shelf_days = int(sku_row["shelf_life_days"] or 180)
    # 候选批次：已放行、有剩余、未过期；按失效日升序（先到期先出 FEFO）
    sql = "SELECT * FROM finished_goods_batches WHERE sku_id = ? AND status = '已放行' AND remaining_qty > 0 ORDER BY expiry_date ASC, production_date ASC, batch_no ASC"
    params: list[Any] = [sid]
    if warehouse_code:
        sql = "SELECT * FROM finished_goods_batches WHERE sku_id = ? AND status = '已放行' AND remaining_qty > 0 AND warehouse_code = ? ORDER BY expiry_date ASC, production_date ASC, batch_no ASC"
        params = [sid, warehouse_code.strip().upper()]
    batches = [dict(r) for r in conn.execute(sql, params).fetchall()]
    eligible: list[dict[str, Any]] = []
    rejected: list[dict[str, Any]] = []
    for b in batches:
        try:
            exp = date.fromisoformat(str(b["expiry_date"])[:10])
        except ValueError:
            continue
        rem_days = (exp - ship_dt).days
        total_days = max(1, int(b["total_shelf_life_days"] or shelf_days))
        ratio = rem_days / total_days
        if rem_days < 0:
            rejected.append({"batch_no": b["batch_no"], "reason": "已过期"})
            continue
        if ratio + 1e-9 < accept_ratio:
            rejected.append({"batch_no": b["batch_no"], "reason": f"剩余效期 {max(0, rem_days)}/{total_days} 天（{ratio*100:.1f}%）低于客户允收红线 {accept_ratio*100:.2f}%", "remaining_days": rem_days})
            continue
        eligible.append({**b, "_ratio": ratio, "_rem_days": rem_days})
    avail = sum(float(b["remaining_qty"] or 0.0) for b in eligible)
    if avail + 1e-6 < need_qty:
        reason = f"可用合格批次不足：需 {need_qty:g} 箱，客户允收效期红线 {accept_ratio*100:.2f}% 下可用 {avail:g} 箱"
        if rejected:
            reason += f"（拦截临期/过期批次 {len(rejected)} 个：{rejected[0]['reason']}）"
        raise ValueError(reason)
    remain_need = need_qty
    shipments: list[dict[str, Any]] = []
    ts = now_iso()
    for b in eligible:
        if remain_need <= 1e-6:
            break
        take = min(remain_need, float(b["remaining_qty"] or 0.0))
        if take <= 1e-6:
            continue
        new_rem = round(float(b["remaining_qty"] or 0.0) - take, 2)
        new_status = "已耗尽" if new_rem <= 0.01 else "已放行"
        conn.execute(
            "UPDATE finished_goods_batches SET remaining_qty = ?, status = ?, updated_at = ? WHERE batch_no = ?",
            (new_rem, new_status, ts, b["batch_no"]),
        )
        wh = str(b["warehouse_code"] or "")
        conn.execute(
            "UPDATE warehouse_sku_stock SET on_hand = MAX(0, ROUND(on_hand - ?, 2)) WHERE warehouse_code = ? AND sku_id = ?",
            (round(take, 2), wh, sid),
        )
        conn.execute("UPDATE finished_goods_inventory SET on_hand = MAX(0, ROUND(on_hand - ?, 2)) WHERE sku_id = ?", (round(take, 2), sid))
        shp_id = _next_id(conn, "sales_shipments", "shipment_id", "SHP-")
        conn.execute(
            """
            INSERT INTO sales_shipments
            (shipment_id, order_id, customer, channel, sku_id, sku_name, batch_no, qty, warehouse_code, ship_date, actor, created_at)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (shp_id, order_id or "", customer_name, chan, sid, sku_name, str(b["batch_no"]), round(take, 2), wh, ship_d, actor, ts),
        )
        lid = _next_id(conn, "stock_ledger", "ledger_id", "LED-")
        conn.execute(
            "INSERT INTO stock_ledger (ledger_id, move_type, ref_id, sku_id, material_id, batch_no, warehouse_code, qty, occurred_at, notes) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (lid, "销售出货", shp_id, sid, "", str(b["batch_no"]), wh, round(-take, 2), ts, f"FEFO 出货（剩余效期 {b['_rem_days']} 天 / {b['_ratio']*100:.1f}%）"),
        )
        shipments.append(
            {
                "shipment_id": shp_id,
                "batch_no": str(b["batch_no"]),
                "warehouse_code": wh,
                "qty": round(take, 2),
                "expiry_date": str(b["expiry_date"]),
                "remaining_shelf_life_days": int(b["_rem_days"]),
                "remaining_shelf_life_pct": round(b["_ratio"] * 100.0, 2),
                "batch_remaining": new_rem,
            }
        )
        remain_need = round(remain_need - take, 2)
    if remain_need > 0.01:
        raise ValueError(f"FEFO 分配后仍差 {remain_need:g} 箱，出货已中止")
    # 核销销售订单
    order_out = None
    if order is not None and order_id:
        shipped_total = float(order["shipped_qty"] or 0.0) + raw_order_ship_qty
        new_status = "已发货" if shipped_total + 0.01 >= float(order["qty"] or 0.0) else "部分发货"
        conn.execute(
            "UPDATE sales_orders SET shipped_qty = ?, shipped_at = ?, status = ? WHERE order_id = ?",
            (round(shipped_total, 2), ts, new_status, order_id),
        )
        order_out = {
            "order_id": order_id,
            "shipped_qty": round(shipped_total, 2),
            "order_qty": float(order["qty"] or 0.0),
            "order_unit": eff_order_unit,
            "base_qty_shipped": round(need_qty, 2),
            "base_unit": base_unit,
            "conversion_factor": conv_factor,
            "status": new_status,
        }
    # 实绩回写预测历史
    wb_res = _writeback_actual_sales(
        conn, sku_id=sid, sku_name=sku_name, channel=chan or str(sku_row["main_channel"] or "商超"),
        ship_date=ship_d, qty=need_qty, ship_ref=",".join(s["shipment_id"] for s in shipments) or "ship",
    )
    forecast_info: dict[str, Any] = {"refreshed": False}
    if refresh_forecast:
        try:
            from backend.app.services import forecasting

            pipe = forecasting.run_demand_pipeline(conn, trigger_by=f"出货实绩回流 {shipments[0]['shipment_id']}", actor=actor)
            forecast_info = {
                "refreshed": True,
                "version": pipe.get("version"),
                "versions_created": 1,
                "trigger": "真实销售出货回写历史销量并触发需求预测重算",
            }
        except Exception as exc:
            forecast_info = {"refreshed": False, "error": str(exc)[:160]}
    append_audit(
        conn, actor=actor, action_type="销售出货及实绩回流", target_obj=order_id or sid,
        before_val=f"{sid} 需发 {need_qty:g} 箱", after_val=f"FEFO 扣减 {len(shipments)} 个批次 / 实绩回写 {wb_res['week_start']} +{need_qty:g} 箱 / 预测刷新 {forecast_info.get('version') or forecast_info.get('refreshed')}",
        approval_status="已生效", notes=f"客户允收红线 {accept_ratio*100:.2f}% · 拦截不可发批次 {len(rejected)} 个",
    )
    bump_write_version(conn)
    return {
        "sku_id": sid,
        "sku_name": sku_name,
        "qty": round(need_qty, 2),
        "base_unit": base_unit,
        "order_qty_shipped": round(raw_order_ship_qty, 2),
        "order_unit": eff_order_unit,
        "conversion_factor": conv_factor,
        "customer": customer_name,
        "channel": chan,
        "ship_date": ship_d,
        "acceptance_rule": rule,
        "shipments": shipments,
        "blocked_batches": rejected,
        "order": order_out,
        "actual_writeback": wb_res,
        "forecast_refresh": forecast_info,
    }


def get_execution_dashboard(conn: sqlite3.Connection, factory: str | None = None) -> dict[str, Any]:
    """车间执行工作台数据：可报工/待入库工单、报工记录、待检/已放行批次、销售订单（含多单位换算）与出货记录。"""
    ensure_v8_schema(conn)
    ensure_initial_finished_batches(conn)
    fac = (factory or "all").strip() or "all"
    wos = [
        dict(r)
        for r in conn.execute(
            """
            SELECT w.mo_id, w.sku_id, w.sku_name, w.line_code, w.line_name, w.factory_code, w.plan_qty, w.plan_hours,
                   w.due_date, w.priority, w.kitting_status, w.is_frozen, COALESCE(w.exec_status,'未开工') AS exec_status,
                   COALESCE(w.completed_qty,0) AS completed_qty, COALESCE(w.scrap_qty,0) AS scrap_qty,
                   COALESCE(w.original_plan_qty,0) AS original_plan_qty, COALESCE(w.received_qty,0) AS received_qty,
                   w.pinned_start_date
            FROM work_orders w
            WHERE (? = 'all' OR w.factory_code = ?)
              AND (COALESCE(w.plan_qty, 0) > 0 OR COALESCE(w.completed_qty, 0) > COALESCE(w.received_qty, 0))
            ORDER BY w.due_date, w.mo_id
            """,
            (fac, fac),
        ).fetchall()
    ]
    reports = [
        dict(r)
        for r in conn.execute(
            """
            SELECT r.* FROM mes_production_reports r
            LEFT JOIN work_orders w ON w.mo_id = r.mo_id
            WHERE (? = 'all' OR COALESCE(w.factory_code, '') = ?)
            ORDER BY r.created_at DESC, r.report_id DESC LIMIT 200
            """,
            (fac, fac),
        ).fetchall()
    ]
    batches = [
        dict(r)
        for r in conn.execute(
            """
            SELECT b.* FROM finished_goods_batches b
            LEFT JOIN skus s ON s.sku_id = b.sku_id
            WHERE (? = 'all' OR COALESCE(s.factory_code, '') = ?)
            ORDER BY CASE b.status WHEN '待检' THEN 0 WHEN '已冻结' THEN 1 WHEN '已放行' THEN 2 ELSE 3 END,
                     b.expiry_date ASC, b.batch_no DESC
            LIMIT 300
            """,
            (fac, fac),
        ).fetchall()
    ]
    shipments = [
        dict(r)
        for r in conn.execute(
            """
            SELECT sh.* FROM sales_shipments sh
            LEFT JOIN skus s ON s.sku_id = sh.sku_id
            WHERE (? = 'all' OR COALESCE(s.factory_code, '') = ?)
            ORDER BY sh.created_at DESC, sh.shipment_id DESC LIMIT 200
            """,
            (fac, fac),
        ).fetchall()
    ]
    raw_orders = [
        dict(r)
        for r in conn.execute(
            """
            SELECT o.* FROM sales_orders o
            LEFT JOIN skus s ON s.sku_id = o.sku_id
            WHERE (? = 'all' OR COALESCE(s.factory_code, '') = ?)
            ORDER BY o.due_date, o.order_id
            """,
            (fac, fac),
        ).fetchall()
    ]
    orders: list[dict[str, Any]] = []
    for o in raw_orders:
        sid = str(o["sku_id"])
        rem_order = max(0.0, round(float(o.get("qty") or 0.0) - float(o.get("shipped_qty") or 0.0), 2))
        o_unit = str(o.get("unit") or "箱").strip() or "箱"
        rem_base, factor, base_u = _convert_qty_to_base(conn, sid, rem_order, o_unit)
        if o_unit != base_u and factor > 0:
            per_base = round(1.0 / factor, 2) if factor < 1.0 else round(factor, 2)
            conv_hint = (
                f"{rem_order:,.0f} {o_unit} ≈ {rem_base:,.2f} {base_u}（{per_base:g} {o_unit}/{base_u}）"
                if factor < 1.0
                else f"{rem_order:,.0f} {o_unit} = {rem_base:,.2f} {base_u}（1 {o_unit}={per_base:g} {base_u}）"
            )
        else:
            conv_hint = ""
        orders.append(
            {
                **o,
                "base_unit": base_u,
                "conversion_factor": factor,
                "remaining_order_qty": rem_order,
                "remaining_base_qty": rem_base,
                "conversion_hint": conv_hint,
            }
        )
    warehouses = [
        dict(r)
        for r in conn.execute(
            "SELECT warehouse_code, warehouse_name, role, region FROM warehouses WHERE is_active = 1 ORDER BY role ASC, warehouse_code ASC"
        ).fetchall()
    ]
    return {
        "work_orders": wos,
        "reports": reports,
        "batches": batches,
        "shipments": shipments,
        "sales_orders": orders,
        "warehouses": warehouses,
        "policy": {k: _policy(conn).get(k) for k in ("fg_qa_hold_hours", "raw_qa_hold_hours", "shelf_life_acceptance_ratio")},
        "customer_rules": [dict(r) for r in conn.execute("SELECT * FROM customer_shelf_life_rules ORDER BY priority DESC, rule_id").fetchall()],
    }


def import_reports_bulk(conn: sqlite3.Connection, content: bytes, filename: str, actor: str = "车间班长") -> dict[str, Any]:
    """报工批量导入（CSV/XLSX 模板）：mo_id, good_qty, scrap_qty, actual_hours, report_date, notes。"""
    from backend.app.services.ingestion import _read_tabular_bytes

    _, rows, _, _ = _read_tabular_bytes(filename, content)
    if not rows:
        raise ValueError("导入文件为空")
    out: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []
    for idx, r in enumerate(rows, start=2):
        mo = str(r.get("mo_id") or r.get("工单号") or "").strip()
        try:
            gq = float(str(r.get("good_qty") or r.get("合格完工量") or r.get("完工量") or 0).replace(",", ""))
            sq = float(str(r.get("scrap_qty") or r.get("报废量") or 0).replace(",", "") or 0)
            ah = float(str(r.get("actual_hours") or r.get("实际工时") or 0).replace(",", "") or 0)
            rd = str(r.get("report_date") or r.get("报工日期") or "").strip() or None
            res = report_work_order(conn, mo_id=mo, good_qty=gq, scrap_qty=sq, actual_hours=ah, report_date=rd, operator=actor, notes=str(r.get("notes") or r.get("备注") or "批量模板导入"))
            out.append(res)
        except Exception as exc:
            errors.append({"row_no": idx, "mo_id": mo, "error": str(exc)})
    return {"filename": filename, "processed": len(out), "failed": len(errors), "results": out, "errors": errors}


def import_receipts_bulk(conn: sqlite3.Connection, content: bytes, filename: str, actor: str = "仓库管理员") -> dict[str, Any]:
    """完工入库批量模板导入：mo_id, qty, warehouse_code, production_date, auto_release。"""
    from backend.app.services.ingestion import _read_tabular_bytes

    _, rows, _, _ = _read_tabular_bytes(filename, content)
    if not rows:
        raise ValueError("导入文件为空")
    out: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []
    for idx, r in enumerate(rows, start=2):
        mo = str(r.get("mo_id") or r.get("工单号") or "").strip()
        try:
            qty = float(str(r.get("qty") or r.get("入库数量") or 0).replace(",", ""))
            wh = str(r.get("warehouse_code") or r.get("仓库") or "WH-DG").strip()
            pdate = str(r.get("production_date") or r.get("生产日期") or "").strip() or None
            auto_rel = str(r.get("auto_release") or r.get("自动放行") or "").strip().lower() in ("1", "true", "是", "yes")
            res = receipt_finished_goods(conn, mo_id=mo, qty=qty, warehouse_code=wh, production_date=pdate, auto_release=auto_rel, operator=actor)
            out.append(res)
        except Exception as exc:
            errors.append({"row_no": idx, "mo_id": mo, "error": str(exc)})
    return {"filename": filename, "processed": len(out), "failed": len(errors), "results": out, "errors": errors}


def import_shipments_bulk(
    conn: sqlite3.Connection,
    content: bytes,
    filename: str,
    actor: str = "仓库发货员",
    *,
    default_ship_date: str | None = None,
    refresh_forecast: bool = True,
) -> dict[str, Any]:
    """销售出货批量模板导入：order_id, qty, ship_date, warehouse_code, customer, channel。"""
    from backend.app.services.ingestion import _read_tabular_bytes

    _, rows, _, _ = _read_tabular_bytes(filename, content)
    if not rows:
        raise ValueError("导入文件为空")
    out: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []
    for idx, r in enumerate(rows, start=2):
        oid = str(r.get("order_id") or r.get("订单号") or "").strip()
        try:
            qty_s = r.get("qty") if r.get("qty") is not None else r.get("出货数量")
            qty = float(str(qty_s).replace(",", "")) if qty_s not in (None, "") else None
            sd = str(r.get("ship_date") or r.get("出货日期") or default_ship_date or "").strip() or None
            res = ship_sales_order(
                conn,
                order_id=oid or None,
                sku_id=(str(r.get("sku_id") or "").strip() or None),
                qty=qty,
                customer=str(r.get("customer") or r.get("客户") or ""),
                channel=str(r.get("channel") or r.get("渠道") or ""),
                ship_date=sd,
                warehouse_code=(str(r.get("warehouse_code") or r.get("仓库") or "").strip() or None),
                actor=actor,
                refresh_forecast=False,
            )
            out.append(res)
        except Exception as exc:
            errors.append({"row_no": idx, "order_id": oid, "error": str(exc)})
    f_info: dict[str, Any] = {"refreshed": False}
    if refresh_forecast and out:
        try:
            from backend.app.services import forecasting

            pipe = forecasting.run_demand_pipeline(conn, trigger_by=f"出货批量导入回流 {filename}", actor=actor)
            f_info = {"refreshed": True, "version": pipe.get("version")}
        except Exception as exc:
            f_info = {"refreshed": False, "error": str(exc)[:160]}
    return {"filename": filename, "processed": len(out), "failed": len(errors), "results": out, "errors": errors, "forecast_refresh": f_info}
