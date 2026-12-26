"""APS 核心博弈层闭环引擎（阶段二 & 阶段三）：
1. 实时红绿灯校验（green / red / yellow_override）与待补采提醒元数据；
2. 甘特图三向调节后端：检修窗平移/压缩、产线日产能与节拍调整（联动重算工时与产能日历）；
3. 4 大人工干预动作 + 黄色警告兜底放行（催采购改 ETA、挪用远期公用料并挂待补采、启用替代料、拆单/加班、带警告放行）；
4. 向下输出：车间生产派工单 + 仓库领料清单（按车间 → 产线 → 日期 → SKU 汇总）。
"""

from __future__ import annotations

import re
import sqlite3
from collections import defaultdict
from datetime import date, timedelta
from typing import Any

from backend.app.db.cache import bump_write_version
from backend.app.db.connection import append_audit, now_iso


def ensure_intervention_table(conn: sqlite3.Connection) -> None:
    from backend.app.db import migrations

    migrations.ensure_v4_schema_columns(conn)
    try:
        from backend.app.db.adapter import column_exists

        if not column_exists(conn, "work_orders", "supervisor_unfrozen"):
            conn.execute("ALTER TABLE work_orders ADD COLUMN supervisor_unfrozen INTEGER NOT NULL DEFAULT 0")
    except Exception:
        pass
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS aps_wo_interventions (
            mo_id TEXT PRIMARY KEY,
            check_status TEXT NOT NULL DEFAULT '',
            override_reason TEXT NOT NULL DEFAULT '',
            replenish_warning TEXT NOT NULL DEFAULT '',
            overtime_hours REAL NOT NULL DEFAULT 0,
            expedite_note TEXT NOT NULL DEFAULT '',
            updated_by TEXT NOT NULL DEFAULT '',
            updated_at TEXT NOT NULL DEFAULT ''
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS sku_line_rates (
            sku_id TEXT NOT NULL,
            line_code TEXT NOT NULL,
            net_rate REAL NOT NULL DEFAULT 60.0,
            eff_factor REAL NOT NULL DEFAULT 1.0,
            is_primary INTEGER NOT NULL DEFAULT 0,
            is_enabled INTEGER NOT NULL DEFAULT 1,
            updated_at TEXT NOT NULL DEFAULT '',
            PRIMARY KEY (sku_id, line_code)
        )
        """
    )
    try:
        from backend.app.db.adapter import column_exists

        if not column_exists(conn, "sku_line_rates", "is_enabled"):
            conn.execute("ALTER TABLE sku_line_rates ADD COLUMN is_enabled INTEGER NOT NULL DEFAULT 1")
    except Exception:
        pass
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS line_daily_calendar (
            line_code TEXT NOT NULL,
            plan_date TEXT NOT NULL,
            shift_mode TEXT NOT NULL DEFAULT 'standard',
            base_hours REAL NOT NULL DEFAULT 8.0,
            overtime_hours REAL NOT NULL DEFAULT 0.0,
            is_off INTEGER NOT NULL DEFAULT 0,
            overtime_cost_rate REAL NOT NULL DEFAULT 1240.0,
            notes TEXT NOT NULL DEFAULT '',
            updated_at TEXT NOT NULL DEFAULT '',
            PRIMARY KEY (line_code, plan_date)
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS shortage_allocations (
            sku_id TEXT NOT NULL,
            channel_name TEXT NOT NULL,
            priority_rank INTEGER NOT NULL DEFAULT 1,
            share_pct REAL NOT NULL DEFAULT 25.0,
            updated_at TEXT NOT NULL DEFAULT '',
            PRIMARY KEY (sku_id, channel_name)
        )
        """
    )


DEFAULT_ALLOCATION_CHANNELS: tuple[tuple[str, int, float], ...] = (
    ("华南商超直供", 1, 35.0),
    ("华东电商大促", 2, 30.0),
    ("华北KA连锁", 3, 20.0),
    ("特通团购礼盒", 4, 15.0),
)



def _refresh_aps_after_mutation(
    conn: sqlite3.Connection,
    factory: str = "all",
    *,
    plan_id: str = "方案C",
    horizon_days: int = 14,
) -> dict[str, Any]:
    """统一清理 APS 生效缓存、递增写版本号并重算最新总览。"""
    from backend.app.services import aps

    conn.execute("DELETE FROM active_aps_meta")
    conn.execute("DELETE FROM active_aps_schedule")
    bump_write_version(conn)
    return aps.get_aps_overview(conn, factory=factory, plan_id=plan_id, horizon_days=horizon_days)


def _snapshot_before_aps_mutation(conn: sqlite3.Connection, action_label: str, target_ref: str, actor: str) -> str:
    from backend.app.services import snapshots as snapshot_service

    return snapshot_service.create_snapshot(
        conn,
        domain="plan_bundle",
        action_label=action_label,
        target_ref=target_ref,
        actor=actor,
    )


from backend.app.services.aps_solver import _is_category_compatible, get_sku_line_rates as _solver_get_sku_line_rates


def get_sku_line_rates(conn: sqlite3.Connection) -> dict[str, dict[str, Any]]:
    """确保介入表已建后委托 aps_solver.get_sku_line_rates（消除 aps <-> aps_closed_loop 互引）。"""
    ensure_intervention_table(conn)
    return _solver_get_sku_line_rates(conn)


def build_sku_rows_by_line(
    conn: sqlite3.Connection,
    items: list[dict[str, Any]],
    sku_line_rates: dict[str, dict[str, Any]],
) -> dict[str, list[dict[str, Any]]]:
    """为 Y 轴「产线 ▸ 多 SKU」双层折叠甘特图构建每条产线下的独立 SKU 子行元数据。"""
    by_line: dict[str, dict[str, dict[str, Any]]] = defaultdict(dict)
    for it in items:
        lc = str(it.get("line_code") or "")
        sid = str(it.get("sku_id") or "")
        if not lc or not sid:
            continue
        rinfo = sku_line_rates.get(f"{sid}@{lc}") or {}
        entry = by_line[lc].get(sid)
        if entry is None:
            entry = {
                "sku_id": sid,
                "sku_name": str(it.get("sku_name") or sid),
                "line_code": lc,
                "net_rate": float(rinfo.get("net_rate") or it.get("net_rate") or 60.0),
                "eff_factor": float(rinfo.get("eff_factor") or 1.0),
                "is_primary": bool(rinfo.get("is_primary", True)),
                "job_count": 0,
                "total_qty": 0.0,
                "total_hours": 0.0,
            }
            by_line[lc][sid] = entry
        entry["job_count"] += 1
        entry["total_qty"] = round(entry["total_qty"] + float(it.get("plan_qty") or 0.0), 0)
        entry["total_hours"] = round(entry["total_hours"] + float(it.get("plan_hours") or 0.0), 1)

    return {
        lc: sorted(sku_map.values(), key=lambda x: (-x["total_hours"], x["sku_id"]))
        for lc, sku_map in by_line.items()
    }


def get_undo_history(conn: sqlite3.Connection, limit: int = 8) -> list[dict[str, Any]]:
    rows = conn.execute(
        """
        SELECT snapshot_id, action_label, target_ref, actor, created_at
        FROM operation_snapshots
        WHERE domain = 'plan_bundle' AND status = '可回滚'
        ORDER BY created_at DESC, snapshot_id DESC
        LIMIT ?
        """,
        (limit,),
    ).fetchall()
    return [dict(r) for r in rows]


def undo_last_aps_action(
    conn: sqlite3.Connection,
    *,
    snapshot_id: str | None = None,
    factory: str = "all",
    actor: str = "排程员",
) -> dict[str, Any]:
    """一键撤销最近一次 APS / 需求人工干预操作并刷新 14 天排程。"""
    from backend.app.services import aps, snapshots as snapshot_service

    target_snap = snapshot_id
    if not target_snap:
        hist = get_undo_history(conn, limit=1)
        if not hist:
            raise ValueError("当前没有可撤销的操作记录")
        target_snap = str(hist[0]["snapshot_id"])
    res = snapshot_service.rollback_snapshot(conn, snapshot_id=target_snap, actor=actor)
    bump_write_version(conn)
    ov = aps.get_aps_overview(conn, factory=factory, plan_id="方案C", horizon_days=14)
    return {
        "undone_snapshot_id": target_snap,
        "detail": res.get("detail") or "已撤销上一步操作",
        "overview": ov,
    }


def enrich_aps_items_with_traffic_light(
    conn: sqlite3.Connection,
    items: list[dict[str, Any]],
) -> dict[str, dict[str, Any]]:
    """为每笔排程工单注入实时红绿灯状态、缺口明细、待补采提醒及可借调远期单列表。"""
    ensure_intervention_table(conn)
    inv_map = {
        str(r["mo_id"]): dict(r)
        for r in conn.execute("SELECT * FROM aps_wo_interventions").fetchall()
    }
    # 可借调的远期弹性工单（第 2 周且非冻结且齐套）
    donor_candidates = [
        {
            "mo_id": str(it["mo_id"]),
            "sku_id": str(it["sku_id"]),
            "sku_name": str(it["sku_name"]),
            "line_name": str(it.get("line_name") or it.get("line_code") or ""),
            "due_date": str(it.get("due_date") or ""),
            "plan_qty": float(it.get("plan_qty") or 0.0),
        }
        for it in items
        if not bool(it.get("is_frozen") or it.get("locked"))
        and str(it.get("kitting_status") or "") == "齐套"
        and (it.get("start_day") is None or int(it.get("start_day") or 0) >= 5)
    ]

    meta_by_mo: dict[str, dict[str, Any]] = {}
    for it in items:
        mid = str(it.get("mo_id") or "")
        rec = inv_map.get(mid) or {}
        issues: list[str] = []
        is_shortage = str(it.get("status") or "") == "缺料待排" or str(it.get("kitting_status") or "") == "缺料"
        is_late = str(it.get("status") or "") == "排不下" or it.get("on_time") is False

        if is_shortage:
            detail = str(it.get("shortage_detail") or "关键原料/包材库存不足")
            issues.append(f"物料齐套红灯：{detail}")
        if is_late:
            rc_type = str(it.get("root_cause_type") or "")
            rc_detail = str(it.get("root_cause_detail") or "")
            if rc_type == "设备故障/检修顺延" and rc_detail:
                issues.append(f"设备故障顺延红灯：{rc_detail}")
            else:
                issues.append(f"交期/班次红灯：排产完工日超出承诺交期 {it.get('due_date') or ''}")

        saved_status = str(rec.get("check_status") or "")
        if saved_status == "yellow_override":
            check_status = "yellow_override"
        elif issues:
            check_status = "red"
        else:
            check_status = "green"

        replenish_warning = str(rec.get("replenish_warning") or "")
        override_reason = str(rec.get("override_reason") or "")
        overtime_hours = float(rec.get("overtime_hours") or 0.0)

        it["check_status"] = check_status
        it["check_issues"] = issues
        it["replenish_warning"] = replenish_warning
        it["override_reason"] = override_reason
        it["overtime_hours_added"] = overtime_hours
        meta_by_mo[mid] = {
            "check_status": check_status,
            "check_issues": issues,
            "replenish_warning": replenish_warning,
            "override_reason": override_reason,
            "donor_candidates": [d for d in donor_candidates if d["mo_id"] != mid][:6],
        }
    return meta_by_mo


def get_line_capacities(conn: sqlite3.Connection, factory: str = "all") -> list[dict[str, Any]]:
    from backend.app.services import aps

    rows = conn.execute(
        """
        SELECT line_code, line_name, factory_code, category, hours_per_day, workdays_per_wk, net_rate
        FROM production_lines
        WHERE (? = 'all' OR factory_code = ?)
        ORDER BY line_code
        """,
        (factory or "all", factory or "all"),
    ).fetchall()
    out: list[dict[str, Any]] = []
    for r in rows:
        lc = str(r["line_code"])
        hpd = float(r["hours_per_day"] or 8.0)
        rate = float(r["net_rate"] or 60.0)
        out.append(
            {
                "line_code": lc,
                "line_name": aps._format_line_display(lc, str(r["line_name"])),
                "factory_code": str(r["factory_code"]),
                "category": str(r["category"]),
                "hours_per_day": hpd,
                "workdays_per_wk": int(r["workdays_per_wk"] or 6),
                "net_rate": round(rate, 2),
                "daily_capacity_cases": round(rate * hpd, 0),
            }
        )
    out.sort(key=lambda x: aps._line_sort_key(x["line_code"]))
    return out


def update_line_capacity(
    conn: sqlite3.Connection,
    *,
    line_code: str,
    daily_capacity_cases: float | None = None,
    net_rate: float | None = None,
    hours_per_day: float | None = None,
    factory: str = "all",
    actor: str = "排程员",
) -> dict[str, Any]:
    """三向调节（长短）：调整产线日产能/工艺节拍，重算该线弹性工单所需工时与产能日历，甘特图条宽同步变窄/变宽。"""
    from backend.app.services import aps

    lc = line_code.strip().upper()
    row = conn.execute("SELECT * FROM production_lines WHERE line_code = ?", (lc,)).fetchone()
    if row is None:
        raise ValueError(f"未找到产线 {lc}")

    old_hpd = float(row["hours_per_day"] or 8.0)
    old_rate = float(row["net_rate"] or 60.0)
    old_daily = round(old_rate * old_hpd, 0)
    wk_days = int(row["workdays_per_wk"] or 6)

    _snapshot_before_aps_mutation(conn, f"调整产线日产能：{lc}", lc, actor)

    new_hpd = max(4.0, min(20.0, float(hours_per_day))) if hours_per_day is not None else old_hpd
    if daily_capacity_cases is not None and float(daily_capacity_cases) > 0:
        new_rate = round(max(10.0, float(daily_capacity_cases) / new_hpd), 2)
    elif net_rate is not None and float(net_rate) > 0:
        new_rate = round(max(10.0, float(net_rate)), 2)
    else:
        new_rate = old_rate

    new_daily = round(new_rate * new_hpd, 0)
    ratio = new_rate / max(old_rate, 1e-6)

    conn.execute(
        "UPDATE production_lines SET net_rate = ?, hours_per_day = ?, weekly_hours = ? WHERE line_code = ?",
        (new_rate, new_hpd, round(new_hpd * wk_days, 1), lc),
    )
    # 同步重算该产线工单所需工时（使甘特图工单条宽度真实变化）
    wo_rows = conn.execute("SELECT mo_id, plan_qty FROM work_orders WHERE line_code = ?", (lc,)).fetchall()
    for w in wo_rows:
        qty = float(w["plan_qty"] or 0.0)
        new_hours = round(max(0.25, qty / max(new_rate, 1.0)), 2)
        conn.execute(
            "UPDATE work_orders SET plan_hours = ?, net_rate = ? WHERE mo_id = ?",
            (new_hours, new_rate, str(w["mo_id"])),
        )
    # 同步更新周产能日历，驱动经营总览与销售预测向上回传联动
    conn.execute(
        "UPDATE line_weekly_calendar SET effective_cap = ROUND(effective_cap * ?, 1), theoretical_cap = ROUND(theoretical_cap * ?, 1) WHERE line_code = ?",
        (ratio, ratio, lc),
    )

    ov = _refresh_aps_after_mutation(conn, factory=factory, horizon_days=14)
    append_audit(
        conn,
        actor=actor,
        action_type="调整产线日产能与节拍",
        target_obj=f"{lc} ({row['line_name']})",
        before_val=f"日产能 {old_daily:,.0f} 箱/天（{old_rate:.1f} 箱/h）",
        after_val=f"日产能 {new_daily:,.0f} 箱/天（{new_rate:.1f} 箱/h）· 14天 OTD {ov['active_plan']['otd_pct']}%",
        approval_status="已生效",
        notes="三向调节（长短）：重算工单耗时与周产能日历",
    )
    return {
        "line_code": lc,
        "old_daily_capacity": old_daily,
        "new_daily_capacity": new_daily,
        "new_net_rate": new_rate,
        "overview": ov,
    }


def update_downtime_window(
    conn: sqlite3.Connection,
    *,
    downtime_id: int,
    start_date: str | None = None,
    impact_h: float | None = None,
    factory: str = "all",
    actor: str = "排程员",
) -> dict[str, Any]:
    """三向调节（左右）：平移设备检修日期或压缩检修时长，实时刷新产线可用工时与甘特图。"""
    from backend.app.services import aps

    row = conn.execute("SELECT * FROM downtime_events WHERE id = ?", (int(downtime_id),)).fetchone()
    if row is None:
        raise ValueError(f"未找到检修窗口 #{downtime_id}")

    old_sd = str(row["start_date"])
    old_h = float(row["impact_h"] or 4.0)
    new_sd = (start_date or old_sd).strip()[:10]
    new_h = round(max(1.0, min(16.0, float(impact_h))), 1) if impact_h is not None else old_h

    _snapshot_before_aps_mutation(conn, f"调整检修窗口：#{downtime_id} ({row['line_code']})", str(downtime_id), actor)

    conn.execute(
        "UPDATE downtime_events SET start_date = ?, end_date = ?, impact_h = ? WHERE id = ?",
        (new_sd, new_sd, new_h, int(downtime_id)),
    )
    ov = _refresh_aps_after_mutation(conn, factory=factory, horizon_days=14)
    append_audit(
        conn,
        actor=actor,
        action_type="调整设备检修窗口",
        target_obj=f"检修#{downtime_id} ({row['line_code']})",
        before_val=f"{old_sd} · {old_h:g}h",
        after_val=f"{new_sd} · {new_h:g}h · OTD {ov['active_plan']['otd_pct']}%",
        approval_status="已生效",
        notes="三向调节（左右）：平移/压缩检修窗口",
    )
    return {"downtime_id": int(downtime_id), "start_date": new_sd, "impact_h": new_h, "overview": ov}


_WO_PRIO_RANK: dict[str, int] = {"急": 0, "高": 1, "中": 2, "低": 3}


def _resolve_alt_supply(
    conn: sqlite3.Connection,
    applied_alt_rules: dict[str, Any] | None = None,
) -> dict[str, dict[str, Any]]:
    """解析可用于替代主料的已审批替代料库存（已启用 material_alternates + 显式替换规则）。"""
    supply: dict[str, dict[str, Any]] = {}
    try:
        alt_rows = conn.execute(
            "SELECT material_id, alt_material_id, alt_material_name, available_qty, conversion_ratio, is_enabled FROM material_alternates"
        ).fetchall()
    except Exception:
        alt_rows = []
    for r in alt_rows:
        if int(r["is_enabled"] or 0) != 1:
            continue
        ratio = max(0.0, float(r["conversion_ratio"] or 1.0))
        supply[str(r["material_id"])] = {
            "alt_material_id": str(r["alt_material_id"]),
            "alt_material_name": str(r["alt_material_name"] or r["alt_material_id"]),
            "available_qty": max(0.0, float(r["available_qty"] or 0.0) * ratio),
        }
    if applied_alt_rules:
        inv_map = {
            str(r["material_id"]): dict(r)
            for r in conn.execute("SELECT material_id, on_hand, in_transit FROM material_inventory").fetchall()
        }
        for raw_mid, spec in applied_alt_rules.items():
            mid = str(raw_mid)
            if spec is None:
                continue
            if isinstance(spec, str):
                alt_id = spec.strip()
                alt_name = alt_id
                avail: float | None = None
                for r in alt_rows:
                    if str(r["material_id"]) == mid and str(r["alt_material_id"]) == alt_id:
                        avail = float(r["available_qty"] or 0.0) * float(r["conversion_ratio"] or 1.0)
                        alt_name = str(r["alt_material_name"] or alt_id)
                        break
                if avail is None:
                    for r in alt_rows:
                        if str(r["material_id"]) == mid:
                            avail = float(r["available_qty"] or 0.0) * float(r["conversion_ratio"] or 1.0)
                            alt_name = str(r["alt_material_name"] or alt_id)
                            break
                if avail is None:
                    q = inv_map.get(alt_id)
                    avail = (float(q["on_hand"] or 0.0) + float(q["in_transit"] or 0.0)) if q else 0.0
                supply[mid] = {"alt_material_id": alt_id, "alt_material_name": alt_name, "available_qty": max(0.0, float(avail))}
            elif isinstance(spec, dict):
                alt_id = str(spec.get("alt_material_id") or "")
                alt_name = str(spec.get("alt_material_name") or alt_id or mid)
                raw_avail = spec.get("available_qty")
                if raw_avail is None:
                    q = inv_map.get(alt_id)
                    raw_avail = (float(q["on_hand"] or 0.0) + float(q["in_transit"] or 0.0)) if q else 0.0
                ratio = max(0.0, float(spec.get("conversion_ratio") or 1.0))
                supply[mid] = {
                    "alt_material_id": alt_id,
                    "alt_material_name": alt_name,
                    "available_qty": max(0.0, float(raw_avail) * ratio),
                }
    return supply


def evaluate_wo_kitting(
    conn: sqlite3.Connection,
    sku_id: str,
    qty: float,
    *,
    exclude_mo_id: str | None = None,
    applied_alt_rules: dict[str, Any] | None = None,
    due_date: str | None = None,
    extra_borrow_in: dict[str, float] | None = None,
    extra_borrow_out: dict[str, float] | None = None,
) -> dict[str, Any]:
    """KB-010 单一权威齐套评估：真实多级 BOM 展开 + 同窗口既有工单累计占用 + 在途 ETA 门控。

    规则（与既有齐套口径一致）：
    1. 按多级 BOM（含损耗率）展开本工单的全部物料需求；
    2. 交期不晚于本单的既有未完工工单优先占用现货与在途（交期顺序占用，缺料工单不重复占用）；
    3. 本单可用量 = 剩余现货 + ETA ≤ 本单交期的剩余在途（+ 借入 - 借出）+ 已审批替代料可用量；
    4. 任一物料仍存在缺口即判 `缺料` 并返回逐项 `missing_materials`，绝不硬编码 `齐套`。
    """
    from backend.app.services import sop

    qty_f = round(float(qty or 0.0), 2)
    due_s = str(due_date or "").strip()[:10]
    if not due_s and exclude_mo_id:
        row_d = conn.execute("SELECT due_date FROM work_orders WHERE mo_id = ?", (exclude_mo_id,)).fetchone()
        if row_d is not None and row_d["due_date"]:
            due_s = str(row_d["due_date"])[:10]

    empty_result = {
        "sku_id": sku_id,
        "qty": qty_f,
        "due_date": due_s,
        "kitting_status": "齐套",
        "missing_materials": [],
        "shortage_detail": "",
        "max_gap_ratio": 0.0,
        "mat_demand_total": 0.0,
        "mat_gap_total": 0.0,
    }
    if qty_f <= 0:
        return empty_result

    bom_graph = sop._load_bom_graph(conn)
    leaves = sop._explode_bom_recursive(bom_graph, sku_id, qty_f)
    if not leaves:
        return empty_result

    needs: dict[str, dict[str, Any]] = {}
    for leaf in leaves:
        mid = str(leaf["material_id"])
        rec = needs.setdefault(
            mid,
            {
                "material_id": mid,
                "material_name": str(leaf.get("material_name") or mid),
                "unit": str(leaf.get("unit") or ""),
                "need": 0.0,
            },
        )
        rec["need"] += float(leaf.get("req_qty") or 0.0)

    inv_map = {
        str(r["material_id"]): dict(r)
        for r in conn.execute(
            "SELECT material_id, material_name, on_hand, in_transit, eta_date, unit FROM material_inventory"
        ).fetchall()
    }
    oh_rem: dict[str, float] = {mid: max(0.0, float(m.get("on_hand") or 0.0)) for mid, m in inv_map.items()}
    tr_rem: dict[str, float] = {mid: max(0.0, float(m.get("in_transit") or 0.0)) for mid, m in inv_map.items()}

    # 同窗口既有工单按交期顺序优先占用物料（现货优先，其次在途；排除本工单自身）
    try:
        wo_rows = conn.execute(
            """
            SELECT mo_id, sku_id, plan_qty, due_date, priority, kitting_status, exec_status
            FROM work_orders
            """
        ).fetchall()
    except Exception:
        wo_rows = conn.execute(
            "SELECT mo_id, sku_id, plan_qty, due_date, priority, kitting_status FROM work_orders"
        ).fetchall()
    prior_wos: list[dict[str, Any]] = []
    for r in wo_rows:
        rd = dict(r)
        mid_mo = str(rd.get("mo_id") or "")
        if exclude_mo_id and mid_mo == exclude_mo_id:
            continue
        kst = str(rd.get("kitting_status") or "")
        exst = str(rd.get("exec_status") or "")
        if kst in ("已取消", "已完工") or exst in ("已取消", "已完工", "已完成"):
            continue
        mo_due = str(rd.get("due_date") or "")[:10]
        if due_s and mo_due and mo_due > due_s:
            continue
        prior_wos.append(rd)
    prior_wos.sort(
        key=lambda x: (
            str(x.get("due_date") or ""),
            _WO_PRIO_RANK.get(str(x.get("priority") or "中"), 2),
            str(x.get("mo_id") or ""),
        )
    )
    for pwo in prior_wos:
        p_qty = float(pwo.get("plan_qty") or 0.0)
        if p_qty <= 0:
            continue
        for leaf in sop._explode_bom_recursive(bom_graph, str(pwo.get("sku_id") or ""), p_qty):
            mid = str(leaf["material_id"])
            req = float(leaf.get("req_qty") or 0.0)
            if req <= 0:
                continue
            take_oh = min(oh_rem.get(mid, 0.0), req)
            oh_rem[mid] = max(0.0, oh_rem.get(mid, 0.0) - take_oh)
            left = req - take_oh
            if left > 1e-9:
                take_tr = min(tr_rem.get(mid, 0.0), left)
                tr_rem[mid] = max(0.0, tr_rem.get(mid, 0.0) - take_tr)

    alt_supply = _resolve_alt_supply(conn, applied_alt_rules)
    borrow_in = {str(k): float(v) for k, v in (extra_borrow_in or {}).items()}
    borrow_out = {str(k): float(v) for k, v in (extra_borrow_out or {}).items()}

    missing: list[dict[str, Any]] = []
    demand_total = 0.0
    gap_total = 0.0
    max_ratio = 0.0
    for mid in sorted(needs):
        meta = needs[mid]
        req = float(meta["need"])
        demand_total += req
        m = inv_map.get(mid)
        if m is None:
            avail = 0.0
        else:
            avail = oh_rem.get(mid, 0.0)
            eta_s = str(m.get("eta_date") or "").strip()[:10]
            if eta_s and due_s and eta_s <= due_s:
                avail += tr_rem.get(mid, 0.0)
        avail += borrow_in.get(mid, 0.0)
        avail -= borrow_out.get(mid, 0.0)
        avail = max(0.0, avail)
        if avail + 1e-6 >= req:
            continue
        gap = req - avail
        alt = alt_supply.get(mid)
        if alt:
            alt_left = max(0.0, float(alt.get("available_qty") or 0.0) - borrow_out.get(f"ALT::{mid}", 0.0))
            if alt_left > 0:
                gap = max(0.0, gap - alt_left)
                avail = min(req, avail + min(req - avail, alt_left))
        if gap <= 1e-6:
            continue
        ratio = gap / max(req, 1e-6)
        max_ratio = max(max_ratio, ratio)
        gap_total += gap
        missing.append(
            {
                "material_id": mid,
                "material_name": str(meta["material_name"] or (m or {}).get("material_name") or mid),
                "unit": str(meta.get("unit") or (m or {}).get("unit") or ""),
                "need": round(req, 2),
                "available": round(avail, 2),
                "gap": round(gap, 2),
            }
        )

    shortage_detail = "；".join(
        f"{x['material_name']}({x['material_id']}) 缺 {x['gap']:.1f}{x['unit']}" for x in missing
    )
    return {
        "sku_id": sku_id,
        "qty": qty_f,
        "due_date": due_s,
        "kitting_status": "缺料" if missing else "齐套",
        "missing_materials": missing,
        "shortage_detail": shortage_detail,
        "max_gap_ratio": round(max_ratio, 3),
        "mat_demand_total": round(demand_total, 2),
        "mat_gap_total": round(gap_total, 2),
    }


def sync_work_order_kitting(conn: sqlite3.Connection, mo_id: str, result: dict[str, Any]) -> None:
    """把权威齐套评估结果如实写回工单（供所有建单/改单/干预动作统一调用）。"""
    conn.execute(
        """
        UPDATE work_orders
        SET kitting_status = ?, shortage_detail = ?, mat_demand_total = ?, mat_gap_total = ?, max_gap_ratio = ?
        WHERE mo_id = ?
        """,
        (
            str(result.get("kitting_status") or "缺料"),
            str(result.get("shortage_detail") or ""),
            round(float(result.get("mat_demand_total") or 0.0), 2),
            round(float(result.get("mat_gap_total") or 0.0), 2),
            round(float(result.get("max_gap_ratio") or 0.0), 3),
            mo_id,
        ),
    )


def apply_wo_intervention(
    conn: sqlite3.Connection,
    *,
    mo_id: str,
    action: str,
    new_eta_date: str = "",
    donor_mo_id: str = "",
    material_id: str = "",
    split_qty: float = 0.0,
    overtime_hours: int = 0,
    reason: str = "",
    factory: str = "all",
    actor: str = "排程员",
) -> dict[str, Any]:
    """工单红灯 4 大人工干预动作 + 黄色警告兜底放行，全部落库并写入治理中心审计留痕。"""
    from backend.app.services import aps, sop

    ensure_intervention_table(conn)
    wo = conn.execute("SELECT * FROM work_orders WHERE mo_id = ?", (mo_id,)).fetchone()
    if wo is None:
        raise ValueError(f"未找到工单 {mo_id}")

    _snapshot_before_aps_mutation(conn, f"工单人工干预({action})：{mo_id}", mo_id, actor)

    ts = now_iso()
    act = action.strip().lower()
    receipt = ""

    if act == "expedite_po":
        eta = (new_eta_date or str(wo["due_date"])[:10]).strip()[:10]
        target_mid = material_id.strip()
        if not target_mid:
            # 从 shortage_detail 或缺料表定位首个缺料
            m_row = conn.execute(
                "SELECT material_id, material_name FROM material_inventory WHERE status = '缺料' ORDER BY plan_week_gap DESC LIMIT 1"
            ).fetchone()
            target_mid = str(m_row["material_id"]) if m_row else "M-003"
        conn.execute(
            "UPDATE material_inventory SET eta_date = ?, status = '齐套充足', plan_week_gap = 0 WHERE material_id = ?",
            (eta, target_mid),
        )
        exp_res = evaluate_wo_kitting(
            conn,
            str(wo["sku_id"]),
            float(wo["plan_qty"] or 0.0),
            exclude_mo_id=mo_id,
            due_date=str(wo["due_date"] or "")[:10],
        )
        sync_work_order_kitting(conn, mo_id, exp_res)
        conn.execute(
            """
            INSERT INTO aps_wo_interventions (mo_id, check_status, expedite_note, updated_by, updated_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(mo_id) DO UPDATE SET check_status=excluded.check_status, expedite_note=excluded.expedite_note, updated_by=excluded.updated_by, updated_at=excluded.updated_at
            """,
            (
                mo_id,
                "green" if exp_res["kitting_status"] == "齐套" else "red",
                f"采购加急：{target_mid} ETA 提前至 {eta}",
                actor,
                ts,
            ),
        )
        receipt = f"PO-EXP-{mo_id.replace('MO-', '')}"
        append_audit(
            conn,
            actor=actor,
            action_type="人工干预·催采购提前",
            target_obj=f"{mo_id} / {target_mid}",
            before_val=f"缺料拦截 ({wo['shortage_detail'] or '缺料'})",
            after_val=f"采购加急单 {receipt} · ETA 调整至 {eta} · 齐套校验 {exp_res['kitting_status']}"
            + (f"（{exp_res['shortage_detail']}）" if exp_res["shortage_detail"] else ""),
            approval_status="已生效",
            notes=reason or "催采购提前到货解锁齐套",
        )

    elif act == "borrow_shared_material":
        from backend.app.services import sop as sop_svc

        bom_graph = sop_svc._load_bom_graph(conn)
        tgt_sku = str(wo["sku_id"])
        tgt_qty = float(wo["plan_qty"] or 0.0)
        tgt_due = str(wo["due_date"] or "")[:10]
        pre_res = evaluate_wo_kitting(conn, tgt_sku, tgt_qty, exclude_mo_id=mo_id, due_date=tgt_due)
        missing_map: dict[str, float] = {
            str(x["material_id"]): float(x["gap"]) for x in pre_res["missing_materials"]
        }
        if not missing_map:
            raise ValueError(f"工单 {mo_id} 当前已齐套，无需借调物料")

        def _wo_material_needs(w_sku: str, w_qty: float) -> dict[str, float]:
            out: dict[str, float] = {}
            for leaf in sop_svc._explode_bom_recursive(bom_graph, w_sku, w_qty):
                mid_l = str(leaf["material_id"])
                out[mid_l] = out.get(mid_l, 0.0) + float(leaf.get("req_qty") or 0.0)
            return out

        tgt_need = _wo_material_needs(tgt_sku, tgt_qty)
        donor = donor_mo_id.strip()
        if not donor:
            cand_rows = conn.execute(
                "SELECT mo_id, sku_id, plan_qty, kitting_status FROM work_orders WHERE mo_id != ? AND is_frozen = 0 ORDER BY due_date DESC",
                (mo_id,),
            ).fetchall()
            picked = ""
            for c in cand_rows:
                if str(c["kitting_status"] or "") != "齐套":
                    continue
                if set(_wo_material_needs(str(c["sku_id"]), float(c["plan_qty"] or 0.0))).intersection(tgt_need):
                    picked = str(c["mo_id"])
                    break
            if not picked:
                for c in cand_rows:
                    if set(_wo_material_needs(str(c["sku_id"]), float(c["plan_qty"] or 0.0))).intersection(tgt_need):
                        picked = str(c["mo_id"])
                        break
            if not picked:
                raise ValueError("未找到与本单存在共同物料的远期可借调工单")
            donor = picked
        if donor == mo_id:
            raise ValueError("借出工单不能与缺料工单相同")
        d_wo = conn.execute("SELECT * FROM work_orders WHERE mo_id = ?", (donor,)).fetchone()
        if d_wo is None:
            raise ValueError(f"借出工单不存在：{donor}")
        if int(d_wo["is_frozen"] or 0) == 1:
            raise ValueError(f"借出工单 {donor} 处于冻结锁定区，禁止借调物料")
        donor_sku = str(d_wo["sku_id"])
        donor_qty = float(d_wo["plan_qty"] or 0.0)
        donor_due = str(d_wo["due_date"] or "")[:10]
        donor_need = _wo_material_needs(donor_sku, donor_qty)
        shared = [mid_b for mid_b in tgt_need if mid_b in donor_need]
        if not shared:
            raise ValueError(
                f"借出工单 {donor}（{donor_sku}）与缺料单 {mo_id}（{tgt_sku}）无共同物料，禁止借料"
            )
        borrow_qty: dict[str, float] = {}
        for mid_b in shared:
            base_claim = float(missing_map[mid_b]) if float(missing_map.get(mid_b, 0.0)) > 0 else float(tgt_need[mid_b])
            bq = min(base_claim, float(donor_need[mid_b]))
            if bq > 1e-6:
                borrow_qty[mid_b] = round(bq, 2)
        if not borrow_qty:
            raise ValueError(f"借出工单 {donor} 无可用物料配额可借给 {mo_id}")

        tgt_res = evaluate_wo_kitting(
            conn, tgt_sku, tgt_qty, exclude_mo_id=mo_id, due_date=tgt_due, extra_borrow_in=borrow_qty
        )
        sync_work_order_kitting(conn, mo_id, tgt_res)
        don_res = evaluate_wo_kitting(
            conn, donor_sku, donor_qty, exclude_mo_id=donor, due_date=donor_due, extra_borrow_out=borrow_qty
        )
        sync_work_order_kitting(conn, donor, don_res)
        borrow_desc = "、".join(f"{k}×{v:g}" for k, v in borrow_qty.items())

        conn.execute(
            """
            INSERT INTO aps_wo_interventions (mo_id, check_status, expedite_note, updated_by, updated_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(mo_id) DO UPDATE SET check_status=excluded.check_status, expedite_note=excluded.expedite_note, updated_by=excluded.updated_by, updated_at=excluded.updated_at
            """,
            (
                mo_id,
                "green" if tgt_res["kitting_status"] == "齐套" else "red",
                f"已向远期单 {donor} 借调公用原料 {borrow_desc}",
                actor,
                ts,
            ),
        )
        warn_txt = f"待补采提醒：公用料 {borrow_desc} 已借调给 {mo_id}（本单校验 {don_res['kitting_status']}）"
        if don_res["shortage_detail"]:
            warn_txt += f"；缺料：{don_res['shortage_detail']}"
        conn.execute(
            """
            INSERT INTO aps_wo_interventions (mo_id, check_status, replenish_warning, updated_by, updated_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(mo_id) DO UPDATE SET check_status=excluded.check_status, replenish_warning=excluded.replenish_warning, updated_by=excluded.updated_by, updated_at=excluded.updated_at
            """,
            (donor, "green" if don_res["kitting_status"] == "齐套" else "red", warn_txt, actor, ts),
        )
        receipt = f"BORROW-{mo_id}-FROM-{donor}"
        append_audit(
            conn,
            actor=actor,
            action_type="人工干预·挪用远期公用料",
            target_obj=f"{mo_id} ← {donor}",
            before_val="当前工单缺料红灯",
            after_val=(
                f"{mo_id} 校验 {tgt_res['kitting_status']}"
                + (f"（仍缺：{tgt_res['shortage_detail']}）" if tgt_res["shortage_detail"] else "")
                + f"；{donor} 校验 {don_res['kitting_status']}（借出 {borrow_desc}），挂载「待补采提醒」"
            ),
            approval_status="已生效",
            notes=reason or warn_txt,
        )

    elif act == "use_alternate":
        target_mid = material_id.strip()
        if not target_mid:
            pre_alt = evaluate_wo_kitting(
                conn,
                str(wo["sku_id"]),
                float(wo["plan_qty"] or 0.0),
                exclude_mo_id=mo_id,
                due_date=str(wo["due_date"] or "")[:10],
            )
            if pre_alt["missing_materials"]:
                target_mid = str(pre_alt["missing_materials"][0]["material_id"])
        if not target_mid:
            target_mid = "M-003"
        alt_enabled = True
        try:
            sop.toggle_material_alternate(conn, target_mid, enabled=True, actor=actor)
        except ValueError:
            alt_enabled = False
        alt_res = evaluate_wo_kitting(
            conn,
            str(wo["sku_id"]),
            float(wo["plan_qty"] or 0.0),
            exclude_mo_id=mo_id,
            due_date=str(wo["due_date"] or "")[:10],
        )
        sync_work_order_kitting(conn, mo_id, alt_res)
        conn.execute(
            """
            INSERT INTO aps_wo_interventions (mo_id, check_status, expedite_note, updated_by, updated_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(mo_id) DO UPDATE SET check_status=excluded.check_status, expedite_note=excluded.expedite_note, updated_by=excluded.updated_by, updated_at=excluded.updated_at
            """,
            (
                mo_id,
                "green" if alt_res["kitting_status"] == "齐套" else "red",
                f"已启用审批替代料（主料 {target_mid}{'' if alt_enabled else '，未找到已审批替代料台账'}）",
                actor,
                ts,
            ),
        )
        receipt = f"ALT-{target_mid}-{mo_id}"
        append_audit(
            conn,
            actor=actor,
            action_type="人工干预·启用替代料",
            target_obj=f"{mo_id} / {target_mid}",
            before_val="缺料拦截",
            after_val=(
                f"启用已审批替代料后齐套校验 {alt_res['kitting_status']}"
                + (f"（仍缺：{alt_res['shortage_detail']}）" if alt_res["shortage_detail"] else "")
            ),
            approval_status="已生效",
            notes=reason or "APS 抽屉一键启用替代料",
        )

    elif act == "split_or_overtime":
        cur_qty = float(wo["plan_qty"] or 0.0)
        cur_hours = float(wo["plan_hours"] or 4.0)
        details: list[str] = []
        if split_qty > 0 and split_qty < cur_qty:
            rem_qty = round(cur_qty - split_qty, 0)
            ratio = split_qty / max(cur_qty, 1.0)
            first_h = round(max(0.25, cur_hours * ratio), 2)
            rem_h = round(max(0.25, cur_hours - first_h), 2)
            conn.execute(
                "UPDATE work_orders SET plan_qty = ?, plan_hours = ? WHERE mo_id = ?",
                (round(split_qty, 0), first_h, mo_id),
            )
            wo_due = str(wo["due_date"] or "")[:10]
            first_res = evaluate_wo_kitting(
                conn, str(wo["sku_id"]), round(split_qty, 0), exclude_mo_id=mo_id, due_date=wo_due
            )
            sync_work_order_kitting(conn, mo_id, first_res)
            rem_mo = f"{mo_id}-B"
            try:
                rem_due = (date.fromisoformat(wo_due) + timedelta(days=4)).isoformat()
            except ValueError:
                rem_due = wo_due
            rem_res = evaluate_wo_kitting(
                conn, str(wo["sku_id"]), rem_qty, exclude_mo_id=rem_mo, due_date=rem_due
            )
            conn.execute(
                """
                INSERT INTO work_orders
                (mo_id, sku_id, sku_name, line_code, line_name, factory_code, plan_qty, plan_hours,
                 setup_hours, net_rate, due_date, priority, is_frozen, kitting_status, shortage_detail,
                 mat_demand_total, mat_gap_total, max_gap_ratio, freeze_note, notes)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?, 0, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(mo_id) DO UPDATE SET
                    sku_id=excluded.sku_id, sku_name=excluded.sku_name, line_code=excluded.line_code,
                    line_name=excluded.line_name, factory_code=excluded.factory_code, plan_qty=excluded.plan_qty,
                    plan_hours=excluded.plan_hours, setup_hours=excluded.setup_hours, net_rate=excluded.net_rate,
                    due_date=excluded.due_date, priority=excluded.priority, is_frozen=excluded.is_frozen,
                    kitting_status=excluded.kitting_status, shortage_detail=excluded.shortage_detail,
                    mat_demand_total=excluded.mat_demand_total, mat_gap_total=excluded.mat_gap_total,
                    max_gap_ratio=excluded.max_gap_ratio, freeze_note=excluded.freeze_note, notes=excluded.notes
                """,
                (
                    rem_mo,
                    str(wo["sku_id"]),
                    str(wo["sku_name"]),
                    str(wo["line_code"]),
                    str(wo["line_name"]),
                    str(wo["factory_code"]),
                    rem_qty,
                    rem_h,
                    float(wo["setup_hours"] or 0.25),
                    float(wo["net_rate"] or 60.0),
                    rem_due,
                    str(wo["priority"] or "中"),
                    str(rem_res["kitting_status"]),
                    str(rem_res["shortage_detail"]),
                    round(float(rem_res["mat_demand_total"]), 2),
                    round(float(rem_res["mat_gap_total"]), 2),
                    round(float(rem_res["max_gap_ratio"]), 3),
                    f"拆单剩余批次（源单 {mo_id}）",
                    f"由 {mo_id} 拆分出的尾单（齐套校验 {rem_res['kitting_status']}）",
                ),
            )
            details.append(
                f"拆单：批1 {split_qty:,.0f} 箱（校验 {first_res['kitting_status']}） + 尾单 {rem_mo} ({rem_qty:,.0f} 箱，校验 {rem_res['kitting_status']})"
            )
        if overtime_hours in (4, 8):
            lc = str(wo["line_code"])
            # 仅写入当日临时加班日历，严禁污染 production_lines.weekly_hours 主数据
            sched_row = conn.execute(
                "SELECT start_date FROM active_aps_schedule WHERE mo_id = ? LIMIT 1", (mo_id,)
            ).fetchone()
            ot_date = ""
            if sched_row is not None and sched_row["start_date"]:
                ot_date = str(sched_row["start_date"])[:10]
            if not ot_date and str(wo["pinned_start_date"] or "").strip():
                ot_date = str(wo["pinned_start_date"])[:10]
            if not ot_date and str(wo["due_date"] or "").strip():
                ot_date = str(wo["due_date"])[:10]
            if not ot_date:
                cfg_row = conn.execute("SELECT as_of_date FROM enterprise_config WHERE id = 1").fetchone()
                ot_date = str(cfg_row["as_of_date"])[:10] if cfg_row and cfg_row["as_of_date"] else date.today().isoformat()
            try:
                ot_d_obj = date.fromisoformat(ot_date)
            except ValueError:
                ot_d_obj = date.today()
                ot_date = ot_d_obj.isoformat()
            lrow = conn.execute("SELECT hours_per_day FROM production_lines WHERE line_code = ?", (lc,)).fetchone()
            base_default = 0.0 if ot_d_obj.weekday() == 6 else float((lrow["hours_per_day"] if lrow else 8.0) or 8.0)
            cal_row = conn.execute(
                "SELECT shift_mode, base_hours, overtime_hours, is_off, overtime_cost_rate, notes FROM line_daily_calendar WHERE line_code = ? AND plan_date = ?",
                (lc, ot_date),
            ).fetchone()
            if cal_row is not None:
                new_base = 0.0 if int(cal_row["is_off"] or 0) == 1 and float(cal_row["base_hours"] or 0.0) <= 0 else float(cal_row["base_hours"] or 0.0)
                new_ot = float(cal_row["overtime_hours"] or 0.0) + float(overtime_hours)
                new_mode = str(cal_row["shift_mode"] or "standard")
                new_rate = float(cal_row["overtime_cost_rate"] or 1240.0)
                new_notes = (str(cal_row["notes"] or "") + f"；工单 {mo_id} 临时加班 +{overtime_hours}h").strip("；")
            else:
                new_base = base_default
                new_ot = float(overtime_hours)
                new_mode = "weekend_open" if ot_d_obj.weekday() == 6 else "standard"
                new_rate = 1240.0
                new_notes = f"工单 {mo_id} 临时加班 +{overtime_hours}h"
            conn.execute(
                """
                INSERT INTO line_daily_calendar (line_code, plan_date, shift_mode, base_hours, overtime_hours, is_off, overtime_cost_rate, notes, updated_at)
                VALUES (?,?,?,?,?,0,?,?,?)
                ON CONFLICT(line_code, plan_date) DO UPDATE SET
                    shift_mode=excluded.shift_mode, base_hours=excluded.base_hours,
                    overtime_hours=excluded.overtime_hours, is_off=0,
                    overtime_cost_rate=excluded.overtime_cost_rate, notes=excluded.notes, updated_at=excluded.updated_at
                """,
                (lc, ot_date, new_mode, round(new_base, 2), round(new_ot, 2), new_rate, new_notes, ts),
            )
            conn.execute(
                """
                INSERT INTO aps_wo_interventions (mo_id, check_status, overtime_hours, expedite_note, updated_by, updated_at)
                VALUES (?, 'green', ?, ?, ?, ?)
                ON CONFLICT(mo_id) DO UPDATE SET check_status='green', overtime_hours=excluded.overtime_hours, expedite_note=excluded.expedite_note, updated_by=excluded.updated_by, updated_at=excluded.updated_at
                """,
                (mo_id, float(overtime_hours), f"当日临时加班 +{overtime_hours}h（{lc} @ {ot_date}）", actor, ts),
            )
            details.append(f"当日临时加班 +{overtime_hours}h（{lc} @ {ot_date}，仅写日日历，不改主数据周工时）")
        if not details:
            raise ValueError("请指定合理的拆单数量或加班小时数（4h / 8h）")
        receipt = f"SPLIT-OT-{mo_id}"
        append_audit(
            conn,
            actor=actor,
            action_type="人工干预·拆单与加班",
            target_obj=mo_id,
            before_val=f"原批量 {cur_qty:,.0f} 箱",
            after_val="；".join(details),
            approval_status="已生效",
            notes=reason or "拆单/加班保交付",
        )

    elif act == "yellow_override":
        note = reason.strip() or "计划主管确认风险后特批带警告放行"
        y_res = evaluate_wo_kitting(
            conn,
            str(wo["sku_id"]),
            float(wo["plan_qty"] or 0.0),
            exclude_mo_id=mo_id,
            due_date=str(wo["due_date"] or "")[:10],
        )
        sync_work_order_kitting(conn, mo_id, y_res)
        conn.execute(
            """
            INSERT INTO aps_wo_interventions (mo_id, check_status, override_reason, updated_by, updated_at)
            VALUES (?, 'yellow_override', ?, ?, ?)
            ON CONFLICT(mo_id) DO UPDATE SET check_status='yellow_override', override_reason=excluded.override_reason, updated_by=excluded.updated_by, updated_at=excluded.updated_at
            """,
            (mo_id, note, actor, ts),
        )
        receipt = f"OVR-{mo_id}"
        append_audit(
            conn,
            actor=actor,
            action_type="人工干预·黄色警告兜底放行",
            target_obj=mo_id,
            before_val="红灯阻断",
            after_val=(
                f"带黄色警告放行（原因：{note}）；齐套校验如实保持 {y_res['kitting_status']}"
                + (f"（{y_res['shortage_detail']}）" if y_res["shortage_detail"] else "")
            ),
            approval_status="特批放行",
            notes=note,
        )
    else:
        raise ValueError(f"不支持的干预动作：{action}")

    ov = _refresh_aps_after_mutation(conn, factory=factory, horizon_days=14)
    return {
        "mo_id": mo_id,
        "action": act,
        "receipt": receipt,
        "overview": ov,
    }


def unfreeze_work_order(
    conn: sqlite3.Connection,
    *,
    mo_id: str,
    reason: str,
    factory: str = "all",
    horizon_days: int = 14,
    actor: str = "排程主管",
) -> dict[str, Any]:
    """主管授权单笔工单临时解冻：允许该工单解除前 N 天冻结区限制并支持拖拽改排，完整落库并记审计。"""
    from backend.app.services import aps

    ensure_intervention_table(conn)
    reason_clean = str(reason or "").strip()
    if not reason_clean:
        raise ValueError("临时解冻必须填写非空授权原因")

    wo = conn.execute("SELECT * FROM work_orders WHERE mo_id = ?", (mo_id,)).fetchone()
    if wo is None:
        raise ValueError(f"未找到工单：{mo_id}")

    snap_id = _snapshot_before_aps_mutation(conn, f"主管授权临时解冻：{mo_id}", mo_id, actor)
    note_txt = f"主管授权临时解冻（{actor}）：{reason_clean}"
    conn.execute(
        """
        UPDATE work_orders
        SET is_frozen = 0,
            supervisor_unfrozen = 1,
            freeze_note = ?
        WHERE mo_id = ?
        """,
        (note_txt, mo_id),
    )
    ov = _refresh_aps_after_mutation(conn, factory=factory, horizon_days=horizon_days)
    append_audit(
        conn,
        actor=actor,
        action_type="主管授权临时解冻",
        target_obj=f"{mo_id} ({wo['sku_name']})",
        before_val=f"冻结保护（is_frozen={int(wo['is_frozen'] or 0)}）",
        after_val=f"已授权临时解冻（supervisor_unfrozen=1，可拖拽改排）· 快照 {snap_id}",
        approval_status="已授权",
        notes=reason_clean,
    )
    return {
        "mo_id": mo_id,
        "unfrozen": True,
        "supervisor_unfrozen": True,
        "reason": reason_clean,
        "actor": actor,
        "snapshot_id": snap_id,
        "overview": ov,
    }



def drag_move_work_order(
    conn: sqlite3.Connection,
    *,
    mo_id: str,
    target_line_code: str,
    target_start_date: str,
    target_due_date: str | None = None,
    target_start_hour: float | None = None,
    factory: str = "all",
    actor: str = "排程员",
) -> dict[str, Any]:
    """甘特图精细班次拖拽改期 / 跨产线换线：支持班次小时级吸附、冻结区/锁单拦截、目标线 SKU 独立节拍重算与瓶颈超载冲突实时告警。"""
    from backend.app.services import aps

    ensure_intervention_table(conn)
    wo = conn.execute("SELECT * FROM work_orders WHERE mo_id = ?", (mo_id,)).fetchone()
    if wo is None:
        raise ValueError(f"未找到工单：{mo_id}")

    week_start = aps._resolve_plan_week_start(conn)
    from backend.app.services import planning_policy as _pp_drag

    spol = _pp_drag.get_shared_policy(conn)["policy"]
    freeze_mode = str(spol.get("freeze_mode") or "hybrid")
    allow_gap_insert = bool(spol.get("allow_freeze_gap_insert", False))
    pol = conn.execute("SELECT value_num FROM gov_policies WHERE policy_key = 'aps_freeze_days'").fetchone()
    default_fd = int(spol["freeze_days"]) if spol.get("freeze_days") is not None else 3
    freeze_days = max(0, min(7, int(float(pol["value_num"])))) if (pol and pol["value_num"] is not None) else max(0, default_fd)

    if int(wo["is_locked"] or 0) == 1:
        raise ValueError(f"工单 {mo_id}（{wo['sku_name']}）已被排产员人工锁单，请先解锁后再移动")

    before_ov = aps.get_aps_overview(conn, factory=factory, plan_id="方案C", horizon_days=14)
    before_items = before_ov.get("active_plan", {}).get("items") or []
    cur_item = next((it for it in before_items if str(it.get("mo_id")) == mo_id), None)
    cur_start_day = cur_item.get("start_day") if cur_item else None
    wo_keys = set(wo.keys())
    sup_unfrozen = int(wo["supervisor_unfrozen"] or 0) if "supervisor_unfrozen" in wo_keys else 0
    if aps.is_mo_frozen(
        cur_start_day,
        freeze_days,
        wo["is_frozen"],
        supervisor_unfrozen=sup_unfrozen,
        freeze_mode=freeze_mode,
    ):
        raise ValueError(
            f"工单 {mo_id}（{wo['sku_name']}）处于前 {freeze_days} 天硬冻结区，禁止直接拖拽改排（需主管授权临时解冻）"
        )

    sd_clean = target_start_date.strip()[:10]
    try:
        sd_dt = date.fromisoformat(sd_clean)
    except ValueError as exc:
        raise ValueError(f"目标日期无效：{target_start_date}") from exc
    day_offset = (sd_dt - week_start).days
    block_freeze_drop = (
        day_offset < freeze_days
        and (freeze_mode == "fixed_days" or (freeze_mode == "hybrid" and not allow_gap_insert))
    )
    if block_freeze_drop:
        raise ValueError(
            f"目标日期 {sd_clean} 位于前 {freeze_days} 天硬冻结区（D1–D{freeze_days}），防误触已拦截（如需向冻结期空闲产能槽插单，可在策略中心开启「允许冻结期空闲槽插单」或切为「按工单状态冻结」）"
        )

    t_lc = target_line_code.strip().upper()
    lrow = conn.execute("SELECT * FROM production_lines WHERE line_code = ?", (t_lc,)).fetchone()
    if lrow is None:
        raise ValueError(f"目标产线不存在：{t_lc}")

    # 物料齐套硬约束：优先读取工单实体上已同步的物料 ETA（与 APS 白盒/甘特图同源），再按 BOM 余额复核
    try:
        keys_wo = set(wo.keys())
        eta_entity = str(wo["material_eta_date"] or "")[:10] if "material_eta_date" in keys_wo else ""
        kitting_wo = str(wo["kitting_status"] or "") if "kitting_status" in keys_wo else ""
        usable_entity = str(wo["material_usable_date"] or "")[:10] if "material_usable_date" in keys_wo else ""
        # 仅对「缺料」硬阻断工单执行 ETA 硬钉拦截；部分齐套（缺口≤20%）仍按原规则允许弹性排产
        if kitting_wo == "缺料" and eta_entity and sd_clean < eta_entity:
            raise ValueError(
                f"物料齐套硬约束拦截：工单 {mo_id} 物料最早到货 ETA 为 {eta_entity}，禁止早于到货日开工（目标 {sd_clean} 被拦截）"
            )
        if kitting_wo == "缺料" and usable_entity and sd_clean < usable_entity:
            raise ValueError(
                f"物料质检放行硬约束拦截：工单 {mo_id} 原料到货后须完成待检放行，最早可用日 {usable_entity}（目标 {sd_clean} 被拦截）"
            )
    except ValueError:
        raise
    except Exception:
        pass
    try:
        need_rows = conn.execute(
            """
            SELECT bi.material_id, bi.material_name, bi.usage_per_unit, COALESCE(bi.scrap_rate, 0) AS scrap_rate,
                   mi.on_hand, mi.eta_date, mi.material_name AS inv_name
            FROM bom_items bi
            LEFT JOIN material_inventory mi ON mi.material_id = bi.material_id
            WHERE bi.sku_id = ?
            """,
            (str(wo["sku_id"]),),
        ).fetchall()
        blocking_eta = ""
        blocking_names: list[str] = []
        plan_qty_chk = float(wo["plan_qty"] or 0.0)
        for nr in need_rows:
            if not nr["eta_date"]:
                continue
            required = float(nr["usage_per_unit"] or 0.0) * plan_qty_chk * (1.0 + float(nr["scrap_rate"] or 0.0))
            on_hand = float(nr["on_hand"] or 0.0)
            if required > on_hand:
                eta_s = str(nr["eta_date"])[:10]
                if eta_s > sd_clean:
                    if eta_s > blocking_eta:
                        blocking_eta = eta_s
                    blocking_names.append(f"{nr['inv_name'] or nr['material_name']}（缺 {required - on_hand:,.1f}，ETA {eta_s}）")
        if blocking_eta and sd_clean < blocking_eta:
            raise ValueError(
                f"物料齐套硬约束拦截：{'、'.join(blocking_names[:3])} 尚未到货，最早可开工日不得早于 ETA {blocking_eta}（禁止左移至 {sd_clean}）"
            )
    except ValueError:
        raise
    except Exception:
        pass

    before_by_mo = {
        str(it["mo_id"]): (str(it.get("start_date") or ""), str(it.get("end_date") or ""), bool(it.get("on_time", True)))
        for it in before_items
    }

    rates = get_sku_line_rates(conn)
    sid = str(wo["sku_id"])
    old_lc = str(wo["line_code"])
    old_hours = round(float(cur_item.get("plan_hours") if cur_item else (wo["plan_hours"] or 4.0)), 1)
    plan_qty = float(wo["plan_qty"] or 0.0)
    rate_info = rates.get(f"{sid}@{t_lc}")
    if t_lc == old_lc:
        new_rate = round(float(rate_info["net_rate"]) if rate_info else float(wo["net_rate"] or lrow["net_rate"] or 60.0), 1)
        new_hours = round(old_hours, 1)
    else:
        new_rate = round(float(rate_info["net_rate"]) if rate_info else float(lrow["net_rate"] or 60.0), 1)
        new_hours = round(max(0.25, plan_qty / max(new_rate, 1.0)), 2)
    new_due = (target_due_date.strip()[:10] if (target_due_date and target_due_date.strip()) else str(wo["due_date"]))
    snapped_h = round(max(0.0, min(16.0, float(target_start_hour))), 2) if target_start_hour is not None else None

    snap_id = _snapshot_before_aps_mutation(conn, f"拖拽调产：{mo_id} → {t_lc} ({sd_clean})", mo_id, actor)

    conn.execute(
        """
        UPDATE work_orders
        SET line_code = ?, line_name = ?, factory_code = ?, net_rate = ?, plan_hours = ?,
            pinned_start_date = ?, pinned_start_hour = ?, due_date = ?
        WHERE mo_id = ?
        """,
        (t_lc, str(lrow["line_name"]), str(lrow["factory_code"]), new_rate, new_hours, sd_clean, snapped_h, new_due, mo_id),
    )
    after_ov = _refresh_aps_after_mutation(conn, factory=factory, horizon_days=14)
    squeezed: list[dict[str, Any]] = []
    moved_item = None
    for it in (after_ov.get("active_plan", {}).get("items") or []):
        mid = str(it["mo_id"])
        if mid == mo_id:
            moved_item = it
            continue
        if mid not in before_by_mo:
            continue
        b_sd, b_ed, b_ot = before_by_mo[mid]
        a_sd, a_ed, a_ot = str(it.get("start_date") or ""), str(it.get("end_date") or ""), bool(it.get("on_time", True))
        if a_sd > b_sd or a_ed > b_ed or (b_ot and not a_ot):
            squeezed.append(
                {
                    "mo_id": mid,
                    "sku_name": str(it.get("sku_name") or ""),
                    "line_code": str(it.get("line_code") or ""),
                    "from_start": b_sd,
                    "to_start": a_sd,
                    "became_late": b_ot and not a_ot,
                }
            )

    conflict_warnings: list[str] = []
    t_ls = next((ls for ls in (after_ov.get("active_plan", {}).get("line_summary") or []) if ls["line_code"] == t_lc), None)
    if t_ls and float(t_ls.get("load_pct") or 0.0) >= 95.0:
        conflict_warnings.append(f"瓶颈超载告警：{t_lc} 负荷已升至 {t_ls['load_pct']}%，建议加班或改派备线")
    if moved_item and moved_item.get("status") == "排不下":
        conflict_warnings.append(f"排不下告警：{mo_id} 在 {t_lc} 产能不足已溢出排程窗口")
    elif moved_item and moved_item.get("on_time") is False:
        conflict_warnings.append(f"交期延期告警：{mo_id} 预计完工日 {moved_item.get('end_date')} 晚于交期 {moved_item.get('due_date')}")
    if moved_item and str(moved_item.get("kitting_status") or "") == "缺料":
        conflict_warnings.append(f"物料缺料拦截：{moved_item.get('shortage_detail') or '上游原料不足'}")

    append_audit(
        conn,
        actor=actor,
        action_type="甘特图拖拽调产",
        target_obj=f"{mo_id} ({wo['sku_name']})",
        before_val=f"{old_lc} · {old_hours}h",
        after_val=f"{t_lc} · 起始 {sd_clean}{f' {int(8 + snapped_h):02d}:{int(round((snapped_h % 1) * 60)):02d} (+{snapped_h:g}h)' if snapped_h is not None else ''} · 节拍 {new_rate:.1f}箱/h → {new_hours}h（快照 {snap_id}）",
        approval_status="已生效",
        notes=f"受影响顺延工单 {len(squeezed)} 笔" + (f"；{'；'.join(conflict_warnings)}" if conflict_warnings else ""),
    )
    return {
        "mo_id": mo_id,
        "from_line": old_lc,
        "to_line": t_lc,
        "target_start_date": sd_clean,
        "target_start_hour": snapped_h,
        "old_hours": old_hours,
        "new_hours": new_hours,
        "new_rate": new_rate,
        "squeezed_orders": squeezed,
        "conflict_warnings": conflict_warnings,
        "snapshot_id": snap_id,
        "overview": after_ov,
    }


def update_work_order_qty_or_lock(
    conn: sqlite3.Connection,
    *,
    mo_id: str,
    new_qty: float | None = None,
    is_locked: bool | None = None,
    factory: str = "all",
    actor: str = "排程员",
) -> dict[str, Any]:
    """微调单张工单计划产量（自动按 SKU×产线节拍重算工时）或人工锁单/解锁（支持完整撤销）。"""
    from backend.app.services import aps

    ensure_intervention_table(conn)
    wo = conn.execute("SELECT * FROM work_orders WHERE mo_id = ?", (mo_id,)).fetchone()
    if wo is None:
        raise ValueError(f"未找到工单：{mo_id}")
    if int(wo["is_frozen"] or 0) == 1 and new_qty is not None:
        raise ValueError(f"工单 {mo_id} 处于硬冻结区，禁止修改计划数量")

    snap_id = _snapshot_before_aps_mutation(conn, f"微调工单：{mo_id}", mo_id, actor)
    cur_qty = float(wo["plan_qty"] or 0.0)
    cur_locked = int(wo["is_locked"] or 0)
    eff_qty = round(max(20.0, float(new_qty)), 0) if (new_qty is not None and float(new_qty) > 0) else cur_qty
    eff_locked = (1 if is_locked else 0) if is_locked is not None else cur_locked

    rates = get_sku_line_rates(conn)
    rinfo = rates.get(f"{wo['sku_id']}@{wo['line_code']}")
    rate_val = float(rinfo["net_rate"]) if rinfo else float(wo["net_rate"] or 60.0)
    new_hours = round(max(0.25, eff_qty / max(rate_val, 1.0)), 2)

    conn.execute(
        "UPDATE work_orders SET plan_qty = ?, plan_hours = ?, net_rate = ?, is_locked = ? WHERE mo_id = ?",
        (eff_qty, new_hours, rate_val, eff_locked, mo_id),
    )
    ov = _refresh_aps_after_mutation(conn, factory=factory, horizon_days=14)
    append_audit(
        conn,
        actor=actor,
        action_type="工单数量与锁单微调",
        target_obj=mo_id,
        before_val=f"{cur_qty:,.0f} 箱 / 锁单={cur_locked}",
        after_val=f"{eff_qty:,.0f} 箱 ({new_hours}h) / 锁单={eff_locked}（快照 {snap_id}）",
        approval_status="已生效",
        notes="实时重算工时并联动排程",
    )
    return {
        "mo_id": mo_id,
        "plan_qty": eff_qty,
        "plan_hours": new_hours,
        "is_locked": bool(eff_locked),
        "snapshot_id": snap_id,
        "overview": ov,
    }



def update_sku_line_rate(
    conn: sqlite3.Connection,
    *,
    sku_id: str,
    line_code: str,
    net_rate: float | None = None,
    eff_factor: float | None = None,
    is_enabled: bool | None = None,
    factory: str = "all",
    actor: str = "排程员",
) -> dict[str, Any]:
    """调整 SKU × 产线生产节拍/效率系数及启用开关：实时重算该产线下该 SKU 全部工单工时（调大条变窄，调小条变宽）。"""
    from backend.app.services import aps

    ensure_intervention_table(conn)
    sid = sku_id.strip()
    lc = line_code.strip().upper()
    lrow = conn.execute("SELECT * FROM production_lines WHERE line_code = ?", (lc,)).fetchone()
    if lrow is None:
        raise ValueError(f"未找到产线 {lc}")
    srow = conn.execute("SELECT * FROM skus WHERE sku_id = ?", (sid,)).fetchone()
    if srow is None:
        raise ValueError(f"未找到 SKU {sid}")

    existing_slr = conn.execute(
        "SELECT net_rate, eff_factor, is_enabled FROM sku_line_rates WHERE sku_id = ? AND line_code = ?",
        (sid, lc),
    ).fetchone()
    line_base_rate = float(lrow["net_rate"] or 60.0)
    if net_rate is not None and float(net_rate) > 0:
        new_rate = round(max(5.0, min(1000.0, float(net_rate))), 2)
        new_eff = round(new_rate / max(line_base_rate, 1.0), 3)
    elif eff_factor is not None and float(eff_factor) > 0:
        new_eff = round(max(0.3, min(2.5, float(eff_factor))), 3)
        new_rate = round(max(5.0, line_base_rate * new_eff), 2)
    elif is_enabled is not None:
        new_rate = round(float(existing_slr["net_rate"]) if existing_slr else line_base_rate, 2)
        new_eff = round(float(existing_slr["eff_factor"]) if existing_slr else 1.0, 3)
    else:
        raise ValueError("请指定有效的节拍（箱/h）或效率系数")

    eff_enabled = (
        (1 if is_enabled else 0)
        if is_enabled is not None
        else (int(existing_slr["is_enabled"]) if (existing_slr is not None and existing_slr["is_enabled"] is not None) else 1)
    )

    snap_id = _snapshot_before_aps_mutation(conn, f"调整SKU工艺节拍：{sid}@{lc} → {new_rate}箱/h", f"{sid}@{lc}", actor)
    ts = now_iso()
    conn.execute(
        """
        INSERT INTO sku_line_rates (sku_id, line_code, net_rate, eff_factor, is_primary, is_enabled, updated_at)
        VALUES (?,?,?,?,?,?,?)
        ON CONFLICT(sku_id, line_code) DO UPDATE SET
            net_rate=excluded.net_rate, eff_factor=excluded.eff_factor, is_enabled=excluded.is_enabled, updated_at=excluded.updated_at
        """,
        (sid, lc, new_rate, new_eff, 1 if str(srow["main_line"]) == lc else 0, eff_enabled, ts),
    )

    wo_rows = conn.execute("SELECT mo_id, plan_qty, plan_hours FROM work_orders WHERE sku_id = ? AND line_code = ?", (sid, lc)).fetchall()
    updated_mos: list[str] = []
    for w in wo_rows:
        qty = float(w["plan_qty"] or 0.0)
        new_h = round(max(0.25, qty / max(new_rate, 1.0)), 2)
        conn.execute("UPDATE work_orders SET plan_hours = ?, net_rate = ? WHERE mo_id = ?", (new_h, new_rate, str(w["mo_id"])))
        updated_mos.append(str(w["mo_id"]))

    # 联动刷新该产线未来周历加权有效产能（使需求页与经营总览的 8 周负荷与产能缺口立即按新节拍重算）
    primary_rates = [
        float(r["net_rate"])
        for r in conn.execute(
            "SELECT net_rate FROM sku_line_rates WHERE line_code = ? AND is_primary = 1 AND net_rate > 0",
            (lc,),
        ).fetchall()
    ]
    if primary_rates:
        avg_line_rate = round(sum(primary_rates) / len(primary_rates), 2)
        wk_start_iso = aps._resolve_plan_week_start(conn).isoformat()
        conn.execute(
            """
            UPDATE line_weekly_calendar
            SET net_rate = ?,
                effective_cap = ROUND(available_hours * ?, 1),
                theoretical_cap = MAX(COALESCE(theoretical_cap, 0), ROUND(available_hours * ? * 1.15, 1))
            WHERE line_code = ? AND week_start >= ?
            """,
            (avg_line_rate, avg_line_rate, avg_line_rate, lc, wk_start_iso),
        )

    ov = _refresh_aps_after_mutation(conn, factory=factory, horizon_days=14)
    append_audit(
        conn,
        actor=actor,
        action_type="调整SKU工艺节拍",
        target_obj=f"{sid} ({srow['sku_name']}) @ {lc}",
        before_val=f"基准 {line_base_rate:.1f} 箱/h",
        after_val=f"新节拍 {new_rate:.1f} 箱/h (效率 {new_eff:.0%}) · 重算 {len(updated_mos)} 张工单",
        approval_status="已生效",
        notes=f"快照 {snap_id}",
    )
    return {
        "sku_id": sid,
        "line_code": lc,
        "net_rate": new_rate,
        "eff_factor": new_eff,
        "updated_mos": updated_mos,
        "snapshot_id": snap_id,
        "overview": ov,
    }



def update_line_daily_calendar(
    conn: sqlite3.Connection,
    *,
    line_code: str,
    plan_date: str,
    shift_mode: str = "standard",
    base_hours: float | None = None,
    overtime_hours: float | None = None,
    is_off: bool = False,
    notes: str = "",
    factory: str = "all",
    actor: str = "排程员",
) -> dict[str, Any]:
    """按产线 × 日期精细调节班次与加班（常规/加班+2h/+4h/双班16h/三班22h/周末开班/停线），实时更新容量、负荷与加班成本。"""
    from backend.app.services import aps

    ensure_intervention_table(conn)
    lc = line_code.strip().upper()
    lrow = conn.execute("SELECT * FROM production_lines WHERE line_code = ?", (lc,)).fetchone()
    if lrow is None:
        raise ValueError(f"未找到产线 {lc}")
    p_date = plan_date.strip()[:10]
    try:
        d_obj = date.fromisoformat(p_date)
    except ValueError as exc:
        raise ValueError(f"无效日期：{plan_date}") from exc

    preset_map: dict[str, tuple[float, float, bool]] = {
        "standard": (8.0, 0.0, False),
        "overtime_2h": (8.0, 2.0, False),
        "overtime_4h": (8.0, 4.0, False),
        "double_shift": (16.0, 0.0, False),
        "triple_shift": (22.0, 0.0, False),
        "weekend_open": (8.0, 2.0, False),
        "shutdown": (0.0, 0.0, True),
    }
    def_base, def_ot, def_off = preset_map.get(shift_mode, (8.0, 0.0, is_off))
    eff_off = bool(is_off or def_off or shift_mode == "shutdown")
    eff_base = 0.0 if eff_off else max(0.0, min(24.0, float(base_hours if base_hours is not None else def_base)))
    eff_ot = 0.0 if eff_off else max(0.0, min(12.0, float(overtime_hours if overtime_hours is not None else def_ot)))

    snap_id = _snapshot_before_aps_mutation(conn, f"调整班次加班：{lc} {p_date} ({shift_mode})", f"{lc}@{p_date}", actor)

    cost_params = aps.load_planning_cost_params(conn)
    ot_rate = float(cost_params.get("overtime_cost_per_hour") or 1240.0)
    ts = now_iso()

    # 计算与旧日历的工时差值以同步 line_weekly_calendar
    prev_rec = conn.execute(
        "SELECT base_hours, overtime_hours, is_off FROM line_daily_calendar WHERE line_code = ? AND plan_date = ?",
        (lc, p_date),
    ).fetchone()
    default_day_h = 0.0 if d_obj.weekday() == 6 else float(lrow["hours_per_day"] or 8.0)
    old_day_h = (0.0 if int(prev_rec["is_off"] or 0) == 1 else float(prev_rec["base_hours"] or 0.0) + float(prev_rec["overtime_hours"] or 0.0)) if prev_rec else default_day_h
    new_day_h = 0.0 if eff_off else (eff_base + eff_ot)
    delta_h = round(new_day_h - old_day_h, 2)

    conn.execute(
        """
        INSERT INTO line_daily_calendar (line_code, plan_date, shift_mode, base_hours, overtime_hours, is_off, overtime_cost_rate, notes, updated_at)
        VALUES (?,?,?,?,?,?,?,?,?)
        ON CONFLICT(line_code, plan_date) DO UPDATE SET
            shift_mode=excluded.shift_mode, base_hours=excluded.base_hours,
            overtime_hours=excluded.overtime_hours, is_off=excluded.is_off,
            overtime_cost_rate=excluded.overtime_cost_rate, notes=excluded.notes, updated_at=excluded.updated_at
        """,
        (lc, p_date, shift_mode, eff_base, eff_ot, 1 if eff_off else 0, ot_rate, notes, ts),
    )

    if abs(delta_h) > 1e-4:
        wk_start = (d_obj - timedelta(days=d_obj.weekday())).isoformat()
        rate = float(lrow["net_rate"] or 60.0)
        conn.execute(
            """
            UPDATE line_weekly_calendar
            SET available_hours = MAX(0.0, ROUND(available_hours + ?, 1)),
                effective_cap = MAX(0.0, ROUND(effective_cap + ?, 1)),
                theoretical_cap = MAX(COALESCE(theoretical_cap, 0), ROUND(MAX(0.0, effective_cap + ?) * 1.15, 1))
            WHERE line_code = ? AND week_start = ?
            """,
            (delta_h, round(delta_h * rate, 1), round(delta_h * rate, 1), lc, wk_start),
        )

    ov = _refresh_aps_after_mutation(conn, factory=factory, horizon_days=14)
    append_audit(
        conn,
        actor=actor,
        action_type="调整产线日班次与加班",
        target_obj=f"{lc} · {p_date}",
        before_val=f"{old_day_h:.1f}h",
        after_val=f"{shift_mode} · {new_day_h:.1f}h (正班 {eff_base}h + 加班 {eff_ot}h) · OTD {ov['active_plan']['otd_pct']}%",
        approval_status="已生效",
        notes=notes or f"快照 {snap_id}",
    )
    return {
        "line_code": lc,
        "plan_date": p_date,
        "shift_mode": shift_mode,
        "base_hours": eff_base,
        "overtime_hours": eff_ot,
        "is_off": eff_off,
        "delta_hours": delta_h,
        "snapshot_id": snap_id,
        "overview": ov,
    }



def update_line_daily_calendar_batch(
    conn: sqlite3.Connection,
    *,
    line_code: str,
    plan_dates: list[str],
    shift_mode: str = "standard",
    base_hours: float | None = None,
    overtime_hours: float | None = None,
    is_off: bool = False,
    notes: str = "",
    factory: str = "all",
    actor: str = "排程员",
) -> dict[str, Any]:
    """按产线 × 多日期批量调节班次与加班（仅生成 1 条 Undo 快照，支持一键整周/多日排班）。"""
    from backend.app.services import aps

    ensure_intervention_table(conn)
    lc = line_code.strip().upper()
    lrow = conn.execute("SELECT * FROM production_lines WHERE line_code = ?", (lc,)).fetchone()
    if lrow is None:
        raise ValueError(f"未找到产线 {lc}")
    clean_dates = sorted({str(d).strip()[:10] for d in (plan_dates or []) if str(d).strip()})
    if not clean_dates:
        raise ValueError("请至少选择 1 个需要调班的日期")

    preset_map: dict[str, tuple[float, float, bool]] = {
        "standard": (8.0, 0.0, False),
        "overtime_2h": (8.0, 2.0, False),
        "overtime_4h": (8.0, 4.0, False),
        "double_shift": (16.0, 0.0, False),
        "triple_shift": (22.0, 0.0, False),
        "weekend_open": (8.0, 2.0, False),
        "shutdown": (0.0, 0.0, True),
    }
    def_base, def_ot, def_off = preset_map.get(shift_mode, (8.0, 0.0, is_off))
    eff_off = bool(is_off or def_off or shift_mode == "shutdown")
    eff_base = 0.0 if eff_off else max(0.0, min(24.0, float(base_hours if base_hours is not None else def_base)))
    eff_ot = 0.0 if eff_off else max(0.0, min(12.0, float(overtime_hours if overtime_hours is not None else def_ot)))

    snap_id = _snapshot_before_aps_mutation(conn, f"批量调班：{lc} ({len(clean_dates)}天 · {shift_mode})", f"{lc}@batch", actor)
    cost_params = aps.load_planning_cost_params(conn)
    ot_rate = float(cost_params.get("overtime_cost_per_hour") or 1240.0)
    ts = now_iso()
    rate = float(lrow["net_rate"] or 60.0)
    total_delta = 0.0

    for p_date in clean_dates:
        try:
            d_obj = date.fromisoformat(p_date)
        except ValueError as exc:
            raise ValueError(f"无效日期：{p_date}") from exc
        prev_rec = conn.execute(
            "SELECT base_hours, overtime_hours, is_off FROM line_daily_calendar WHERE line_code = ? AND plan_date = ?",
            (lc, p_date),
        ).fetchone()
        default_day_h = 0.0 if d_obj.weekday() == 6 else float(lrow["hours_per_day"] or 8.0)
        old_day_h = (0.0 if int(prev_rec["is_off"] or 0) == 1 else float(prev_rec["base_hours"] or 0.0) + float(prev_rec["overtime_hours"] or 0.0)) if prev_rec else default_day_h
        new_day_h = 0.0 if eff_off else (eff_base + eff_ot)
        delta_h = round(new_day_h - old_day_h, 2)
        total_delta += delta_h
        conn.execute(
            """
            INSERT INTO line_daily_calendar (line_code, plan_date, shift_mode, base_hours, overtime_hours, is_off, overtime_cost_rate, notes, updated_at)
            VALUES (?,?,?,?,?,?,?,?,?)
            ON CONFLICT(line_code, plan_date) DO UPDATE SET
                shift_mode=excluded.shift_mode, base_hours=excluded.base_hours,
                overtime_hours=excluded.overtime_hours, is_off=excluded.is_off,
                overtime_cost_rate=excluded.overtime_cost_rate, notes=excluded.notes, updated_at=excluded.updated_at
            """,
            (lc, p_date, shift_mode, eff_base, eff_ot, 1 if eff_off else 0, ot_rate, notes or "批量排班", ts),
        )
        if abs(delta_h) > 1e-4:
            wk_start = (d_obj - timedelta(days=d_obj.weekday())).isoformat()
            conn.execute(
                """
                UPDATE line_weekly_calendar
                SET available_hours = MAX(0.0, ROUND(available_hours + ?, 1)),
                    effective_cap = MAX(0.0, ROUND(effective_cap + ?, 1)),
                    theoretical_cap = MAX(COALESCE(theoretical_cap, 0), ROUND(MAX(0.0, effective_cap + ?) * 1.15, 1))
                WHERE line_code = ? AND week_start = ?
                """,
                (delta_h, round(delta_h * rate, 1), round(delta_h * rate, 1), lc, wk_start),
            )

    ov = _refresh_aps_after_mutation(conn, factory=factory, horizon_days=14)
    append_audit(
        conn,
        actor=actor,
        action_type="批量调整产线班次与加班",
        target_obj=f"{lc} · {len(clean_dates)} 天",
        before_val="原排班",
        after_val=f"{shift_mode} · 净增 {total_delta:+.1f}h · OTD {ov['active_plan']['otd_pct']}%",
        approval_status="已生效",
        notes=f"日期：{','.join(clean_dates[:5])}（快照 {snap_id}）",
    )
    return {
        "line_code": lc,
        "plan_dates": clean_dates,
        "updated_days": len(clean_dates),
        "shift_mode": shift_mode,
        "delta_hours": round(total_delta, 1),
        "snapshot_id": snap_id,
        "overview": ov,
    }



def create_downtime_event(
    conn: sqlite3.Connection,
    *,
    line_code: str,
    down_type: str = "计划检修",
    start_date: str,
    impact_h: float = 4.0,
    reason: str = "",
    event_category: str = "",
    source: str = "",
    degraded_speed_pct: int = 100,
    factory: str = "all",
    actor: str = "排程员",
) -> dict[str, Any]:
    """新增停机事件（严格区分三态：PM 计划检修 / BD 今日现场突发报修 / PdM 预测隐患预警）。"""
    from backend.app.db import migrations
    from backend.app.services import aps

    migrations.ensure_v4_schema_columns(conn)
    lc = line_code.strip().upper()
    lrow = conn.execute("SELECT * FROM production_lines WHERE line_code = ?", (lc,)).fetchone()
    if lrow is None:
        raise ValueError(f"未找到产线 {lc}")
    sd = start_date.strip()[:10]
    try:
        sd_obj = date.fromisoformat(sd)
    except ValueError as exc:
        raise ValueError(f"无效停机日期：{start_date}") from exc

    week_start = aps._resolve_plan_week_start(conn)
    explicit_cat = event_category.strip()
    if explicit_cat in ("PM", "BD", "PdM"):
        cat = explicit_cat
    elif "预警" in down_type or "PdM" in down_type:
        cat = "PdM"
    elif "故障" in down_type:
        cat = "BD"
    else:
        cat = "PM"

    # 真实工厂业务边界：显式登记「现场突发故障(BD)」只允许登记今日(D1)已发生故障，未来日期必须走计划检修(PM)或设备预测预警(PdM)
    if explicit_cat == "BD" and sd_obj > week_start:
        raise ValueError(
            f"实时突发故障（BD）仅限登记今日（{week_start.isoformat()} / D1）现场已发生的停机；"
            f"{sd} 为未来日期，请改选「计划检修（PM）」或「设备预测预警（PdM）」"
        )

    hrs = round(max(0.5, min(24.0, float(impact_h))), 1)
    sp_pct = max(40, min(100, int(degraded_speed_pct or 100)))
    if cat == "BD":
        dtype = down_type.strip() or "突发故障"
        eff_src = source.strip() or "MES/Andon 实时报修"
    elif cat == "PdM":
        dtype = down_type.strip() or "设备预测预警"
        eff_src = source.strip() or "IoT 传感器预测预警"
    else:
        dtype = down_type.strip() or "计划检修"
        eff_src = source.strip() or "CMMS/设备维保计划"

    rsn = reason.strip() or (
        f"{lc} 现场突发设备故障抢修（ETTR {hrs}h）"
        if cat == "BD"
        else (f"{lc} 传感器监测到设备隐患预警" if cat == "PdM" else f"{lc} 计划设备预防性检修")
    )

    before_ov = aps.get_aps_overview(conn, factory=factory, plan_id="方案C", horizon_days=14)
    before_start = {
        str(it["mo_id"]): str(it.get("start_date") or "")
        for it in (before_ov.get("active_plan", {}).get("items") or [])
        if str(it.get("line_code")) == lc
    }

    snap_id = _snapshot_before_aps_mutation(conn, f"新增{dtype}({cat})：{lc} {sd} ({hrs}h)", lc, actor)
    from backend.app.db.adapter import table_columns

    cols = set(table_columns(conn, "downtime_events"))
    if {"is_planned", "event_category", "status", "degraded_speed_pct", "source"}.issubset(cols):
        cur = conn.execute(
            """
            INSERT INTO downtime_events
            (line_code, down_type, start_date, end_date, impact_h, reason, is_planned, approver, notes,
             event_category, status, degraded_speed_pct, source)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (lc, dtype, sd, sd, hrs, rsn, "否" if cat == "BD" else "是", actor, f"由 {actor} 登记（快照 {snap_id}）", cat, "active", sp_pct, eff_src),
        )
    elif "is_planned" in cols:
        cur = conn.execute(
            """
            INSERT INTO downtime_events (line_code, down_type, start_date, end_date, impact_h, reason, is_planned, approver, notes)
            VALUES (?,?,?,?,?,?,?,?,?)
            """,
            (lc, dtype, sd, sd, hrs, rsn, "否" if cat == "BD" else "是", actor, f"由 {actor} 登记（快照 {snap_id}）"),
        )
    else:
        cur = conn.execute(
            "INSERT INTO downtime_events (line_code, down_type, start_date, end_date, impact_h, reason) VALUES (?,?,?,?,?,?)",
            (lc, dtype, sd, sd, hrs, rsn),
        )
    new_id = int(cur.lastrowid or 0)

    after_ov = _refresh_aps_after_mutation(conn, factory=factory, horizon_days=14)
    pushed: list[dict[str, Any]] = []
    for it in (after_ov.get("active_plan", {}).get("items") or []):
        mid = str(it["mo_id"])
        if mid in before_start:
            a_sd = str(it.get("start_date") or "")
            if a_sd > before_start[mid] or it.get("status") == "排不下":
                pushed.append({"mo_id": mid, "sku_name": str(it.get("sku_name") or ""), "from": before_start[mid], "to": a_sd or "排不下"})

    append_audit(
        conn,
        actor=actor,
        action_type=f"新增{dtype}({cat})",
        target_obj=f"停机#{new_id} ({lc})",
        before_val="正常排产",
        after_val=f"{sd} · {hrs}h · 来源 {eff_src} ({rsn}) · 顺延 {len(pushed)} 笔工单",
        approval_status="已生效",
        notes=f"快照 {snap_id}",
    )
    return {
        "downtime_id": new_id,
        "line_code": lc,
        "start_date": sd,
        "impact_h": hrs,
        "down_type": dtype,
        "event_category": cat,
        "status": "active",
        "source": eff_src,
        "pushed_orders": pushed,
        "snapshot_id": snap_id,
        "overview": after_ov,
    }


def update_downtime_lifecycle(
    conn: sqlite3.Connection,
    *,
    downtime_id: int,
    action: str,
    delta_hours: float = 2.0,
    actual_hours: float | None = None,
    degraded_speed_pct: int = 70,
    target_date: str | None = None,
    impact_h: float | None = None,
    reason: str = "",
    factory: str = "all",
    actor: str = "排程员",
) -> dict[str, Any]:
    """设备故障/预测预警生命周期处置：提前修好恢复开机(early_recovery) / 延长预计修复(extend_ettr) / 带病降速运行(degrade_speed) / 预警转计划检修(convert_pdm_to_pm)。"""
    from backend.app.db import migrations
    from backend.app.services import aps

    migrations.ensure_v4_schema_columns(conn)
    row = conn.execute("SELECT * FROM downtime_events WHERE id = ?", (int(downtime_id),)).fetchone()
    if row is None:
        raise ValueError(f"未找到设备停机/预警记录 #{downtime_id}")
    ev = dict(row)
    lc = str(ev["line_code"])
    act = action.strip().lower()
    old_h = float(ev.get("impact_h") or 4.0)
    old_st = str(ev.get("status") or "active")

    snap_id = _snapshot_before_aps_mutation(conn, f"设备处置({act})：#{downtime_id} ({lc})", str(downtime_id), actor)

    if act == "early_recovery":
        eff_actual = round(max(0.0, float(actual_hours if actual_hours is not None else 0.0)), 1)
        note_txt = f"提前修好恢复开机（实际停机 {eff_actual}h，原预计 {old_h}h）"
        conn.execute(
            "UPDATE downtime_events SET status = 'recovered', impact_h = ?, reason = ? WHERE id = ?",
            (eff_actual, f"{ev.get('reason') or ''} · {note_txt}".strip(" ·"), int(downtime_id)),
        )
        new_status = "recovered"
        summary = f"已标记提前修好恢复开机，立即释放 {lc} 剩余产能并拉回延误工单"
    elif act == "extend_ettr":
        new_h = round(max(1.0, min(24.0, float(impact_h) if impact_h is not None else (old_h + max(0.5, float(delta_hours))))), 1)
        conn.execute(
            "UPDATE downtime_events SET status = 'active', impact_h = ?, reason = ? WHERE id = ?",
            (new_h, reason.strip() or f"{ev.get('reason') or '故障抢修'}（预计修复延长至 {new_h}h）", int(downtime_id)),
        )
        new_status = "active"
        summary = f"预计修复时长已由 {old_h}h 延长至 {new_h}h，后续工单已按最新 ETTR 自动顺延"
    elif act == "degrade_speed":
        sp = max(40, min(95, int(degraded_speed_pct or 70)))
        conn.execute(
            "UPDATE downtime_events SET status = 'degraded', degraded_speed_pct = ?, reason = ? WHERE id = ?",
            (sp, reason.strip() or f"{ev.get('reason') or '设备异常'}（已转带病降速 {sp}% 运行保急单）", int(downtime_id)),
        )
        new_status = "degraded"
        summary = f"已转为带病降速运行（{sp}% 有效节拍），产线恢复连续产出并按降速后产能重排"
    elif act == "convert_pdm_to_pm":
        new_d = (target_date or str(ev.get("start_date") or "")).strip()[:10]
        new_h = round(max(1.0, min(16.0, float(impact_h if impact_h is not None else max(2.0, old_h)))), 1)
        conn.execute(
            """
            UPDATE downtime_events
            SET event_category = 'PM', down_type = '计划检修', status = 'active',
                start_date = ?, end_date = ?, impact_h = ?, degraded_speed_pct = 100,
                source = 'PdM预警转计划检修', reason = ?
            WHERE id = ?
            """,
            (new_d, new_d, new_h, reason.strip() or f"由预测预警转为计划检修：{ev.get('reason') or ''}", int(downtime_id)),
        )
        new_status = "active"
        summary = f"已将预测预警转为 {new_d} 计划检修（{new_h}h），防突发趴窝"
    else:
        raise ValueError(f"不支持的设备处置动作：{action}")

    ov = _refresh_aps_after_mutation(conn, factory=factory, horizon_days=14)
    append_audit(
        conn,
        actor=actor,
        action_type=f"设备状态处置({act})",
        target_obj=f"停机#{downtime_id} ({lc})",
        before_val=f"状态 {old_st} · {old_h}h",
        after_val=f"{summary} · OTD {ov['active_plan']['otd_pct']}%",
        approval_status="已生效",
        notes=f"快照 {snap_id}",
    )
    return {
        "downtime_id": int(downtime_id),
        "line_code": lc,
        "action": act,
        "status": new_status,
        "summary": summary,
        "snapshot_id": snap_id,
        "overview": ov,
    }



def delete_downtime_event(
    conn: sqlite3.Connection,
    *,
    downtime_id: int,
    factory: str = "all",
    actor: str = "排程员",
) -> dict[str, Any]:
    """删除/取消已有设备检修窗口（为急单让路），释放产能并实时刷新甘特图。"""
    from backend.app.services import aps

    row = conn.execute("SELECT * FROM downtime_events WHERE id = ?", (int(downtime_id),)).fetchone()
    if row is None:
        raise ValueError(f"未找到检修窗口 #{downtime_id}")

    snap_id = _snapshot_before_aps_mutation(conn, f"取消检修窗口：#{downtime_id} ({row['line_code']})", str(downtime_id), actor)
    conn.execute("DELETE FROM downtime_events WHERE id = ?", (int(downtime_id),))
    ov = _refresh_aps_after_mutation(conn, factory=factory, horizon_days=14)
    append_audit(
        conn,
        actor=actor,
        action_type="取消设备检修窗口",
        target_obj=f"检修#{downtime_id} ({row['line_code']})",
        before_val=f"{row['start_date']} · {row['impact_h']}h ({row['reason']})",
        after_val=f"已取消并释放 {row['impact_h']}h 产能 · OTD {ov['active_plan']['otd_pct']}%",
        approval_status="已生效",
        notes=f"快照 {snap_id}",
    )
    return {"deleted_id": int(downtime_id), "line_code": str(row["line_code"]), "snapshot_id": snap_id, "overview": ov}


def create_work_order_managed(
    conn: sqlite3.Connection,
    *,
    sku_id: str,
    line_code: str = "",
    qty: float = 500.0,
    due_date: str = "",
    priority: str = "高",
    is_urgent_insert: bool = False,
    pinned_start_date: str = "",
    factory: str = "all",
    actor: str = "排程员",
) -> dict[str, Any]:
    """新增工单 / 急单插队：按 SKU×产线节拍建单、自动重排并明确提示被挤占的工单及影响。"""
    from backend.app.services import aps

    ensure_intervention_table(conn)
    before_ov = aps.get_aps_overview(conn, factory=factory, plan_id="方案C", horizon_days=14)
    before_map = {
        str(it["mo_id"]): (str(it.get("start_date") or ""), str(it.get("end_date") or ""), bool(it.get("on_time", True)))
        for it in (before_ov.get("active_plan", {}).get("items") or [])
    }

    eff_prio = "急" if is_urgent_insert else (priority if priority in ("急", "高", "中", "低") else "高")
    created = aps.create_work_order_or_new_sku(
        conn,
        is_new_sku=False,
        sku_id=sku_id,
        line_code=line_code,
        qty=qty,
        due_date=due_date,
        priority=eff_prio,
        actor=actor,
    )
    new_mo_id = str(created["mo_id"])
    # 按 SKU×产线独立节拍修正工时；齐套状态一律交由权威评估如实给出（急单插队缺料也绝不硬标齐套）
    rates = get_sku_line_rates(conn)
    rinfo = rates.get(f"{created['sku_id']}@{created['line_code']}")
    if rinfo:
        r_val = float(rinfo["net_rate"])
        new_h = round(max(0.25, float(qty) / max(r_val, 1.0)), 2)
        conn.execute("UPDATE work_orders SET net_rate = ?, plan_hours = ? WHERE mo_id = ?", (r_val, new_h, new_mo_id))
        created["net_rate"] = r_val
        created["plan_hours"] = new_h
    if pinned_start_date.strip():
        conn.execute("UPDATE work_orders SET pinned_start_date = ? WHERE mo_id = ?", (pinned_start_date.strip()[:10], new_mo_id))
    due_s = due_date.strip()[:10] if due_date else str(created.get("due_date") or "")[:10]
    kit_res = evaluate_wo_kitting(conn, str(created["sku_id"]), float(qty), exclude_mo_id=new_mo_id, due_date=due_s)
    sync_work_order_kitting(conn, new_mo_id, kit_res)
    if kit_res["kitting_status"] != "齐套":
        miss_ids = ",".join(str(x["material_id"]) for x in kit_res["missing_materials"])
        queue_note = f"催料/替代料队列：缺 {kit_res['shortage_detail']}（缺料物料 {miss_ids}）"
        conn.execute(
            """
            INSERT INTO aps_wo_interventions (mo_id, check_status, replenish_warning, updated_by, updated_at)
            VALUES (?, 'red', ?, ?, ?)
            ON CONFLICT(mo_id) DO UPDATE SET replenish_warning=excluded.replenish_warning, updated_by=excluded.updated_by, updated_at=excluded.updated_at
            """,
            (new_mo_id, queue_note, actor, now_iso()),
        )

    after_ov = _refresh_aps_after_mutation(conn, factory=factory, horizon_days=14)
    squeezed: list[dict[str, Any]] = []
    for it in (after_ov.get("active_plan", {}).get("items") or []):
        mid = str(it["mo_id"])
        if mid == new_mo_id or mid not in before_map:
            continue
        b_sd, b_ed, b_ot = before_map[mid]
        a_sd, a_ed, a_ot = str(it.get("start_date") or ""), str(it.get("end_date") or ""), bool(it.get("on_time", True))
        if a_sd > b_sd or a_ed > b_ed or (b_ot and not a_ot) or it.get("status") == "排不下":
            squeezed.append(
                {
                    "mo_id": mid,
                    "sku_name": str(it.get("sku_name") or ""),
                    "line_code": str(it.get("line_code") or ""),
                    "from_date": b_sd,
                    "to_date": a_sd or "排不下",
                    "became_late": b_ot and not a_ot,
                }
            )
    return {
        **created,
        "is_urgent_insert": is_urgent_insert,
        "kitting_status": kit_res["kitting_status"],
        "shortage_detail": kit_res["shortage_detail"],
        "missing_materials": kit_res["missing_materials"],
        "squeezed_orders": squeezed,
        "overview": after_ov,
    }


def cancel_work_order(
    conn: sqlite3.Connection,
    *,
    mo_id: str,
    reason: str = "",
    factory: str = "all",
    actor: str = "排程员",
) -> dict[str, Any]:
    """取消非冻结工单并释放产线产能（支持一键 Undo）。"""
    from backend.app.services import aps

    wo = conn.execute("SELECT * FROM work_orders WHERE mo_id = ?", (mo_id,)).fetchone()
    if wo is None:
        raise ValueError(f"未找到工单：{mo_id}")
    if int(wo["is_frozen"] or 0) == 1:
        raise ValueError(f"工单 {mo_id}（{wo['sku_name']}）处于冻结锁定区，禁止直接取消")

    snap_id = _snapshot_before_aps_mutation(conn, f"取消工单：{mo_id} ({wo['sku_name']})", mo_id, actor)
    conn.execute("DELETE FROM work_orders WHERE mo_id = ?", (mo_id,))
    conn.execute("DELETE FROM aps_wo_interventions WHERE mo_id = ?", (mo_id,))
    ov = _refresh_aps_after_mutation(conn, factory=factory, horizon_days=14)
    append_audit(
        conn,
        actor=actor,
        action_type="取消生产工单",
        target_obj=f"{mo_id} ({wo['sku_name']})",
        before_val=f"{wo['line_code']} · {wo['plan_qty']:,.0f} 箱 · {wo['plan_hours']}h",
        after_val=f"已取消释放产能 · 剩余 {ov['active_plan']['total_jobs']} 单 · OTD {ov['active_plan']['otd_pct']}%",
        approval_status="已生效",
        notes=reason or f"快照 {snap_id}",
    )
    return {"cancelled_mo_id": mo_id, "snapshot_id": snap_id, "overview": ov}


def split_work_order(
    conn: sqlite3.Connection,
    *,
    mo_id: str,
    split_qty: float,
    target_line_code: str = "",
    target_due_date: str = "",
    factory: str = "all",
    actor: str = "排程员",
) -> dict[str, Any]:
    """将弹性工单拆分为 2 笔独立工单（支持尾单换至备用产线或延后交期分批交付）。"""
    from backend.app.services import aps

    ensure_intervention_table(conn)
    wo = conn.execute("SELECT * FROM work_orders WHERE mo_id = ?", (mo_id,)).fetchone()
    if wo is None:
        raise ValueError(f"未找到工单：{mo_id}")
    if int(wo["is_frozen"] or 0) == 1:
        raise ValueError(f"工单 {mo_id} 处于冻结锁定区，不可拆分")

    cur_qty = float(wo["plan_qty"] or 0.0)
    q1 = round(float(split_qty), 0)
    if q1 <= 0 or q1 >= cur_qty:
        raise ValueError(f"拆分首批量必须在 1 ~ {int(cur_qty - 1)} 箱之间")
    q2 = round(cur_qty - q1, 0)

    lc1 = str(wo["line_code"])
    lc2 = target_line_code.strip().upper() or lc1
    l2 = conn.execute("SELECT * FROM production_lines WHERE line_code = ?", (lc2,)).fetchone()
    if l2 is None:
        raise ValueError(f"目标产线不存在：{lc2}")

    rates = get_sku_line_rates(conn)
    sid = str(wo["sku_id"])
    r1 = float((rates.get(f"{sid}@{lc1}") or {}).get("net_rate") or wo["net_rate"] or 60.0)
    r2 = float((rates.get(f"{sid}@{lc2}") or {}).get("net_rate") or l2["net_rate"] or 60.0)
    h1 = round(max(0.25, q1 / max(r1, 1.0)), 2)
    h2 = round(max(0.25, q2 / max(r2, 1.0)), 2)

    due2 = target_due_date.strip()[:10] if target_due_date.strip() else str(wo["due_date"])
    suffix = "B"
    new_mo_id = f"{mo_id}-{suffix}"
    idx = 2
    while conn.execute("SELECT 1 FROM work_orders WHERE mo_id = ?", (new_mo_id,)).fetchone():
        new_mo_id = f"{mo_id}-S{idx}"
        idx += 1

    snap_id = _snapshot_before_aps_mutation(conn, f"拆单：{mo_id} → {q1:.0f}+{q2:.0f}箱", mo_id, actor)
    conn.execute("UPDATE work_orders SET plan_qty = ?, plan_hours = ? WHERE mo_id = ?", (q1, h1, mo_id))
    due1 = str(wo["due_date"] or "")[:10]
    kit1 = evaluate_wo_kitting(conn, sid, q1, exclude_mo_id=mo_id, due_date=due1)
    sync_work_order_kitting(conn, mo_id, kit1)
    kit2 = evaluate_wo_kitting(conn, sid, q2, exclude_mo_id=new_mo_id, due_date=due2[:10])
    conn.execute(
        """
        INSERT INTO work_orders
        (mo_id, sku_id, sku_name, line_code, line_name, factory_code, plan_qty, plan_hours,
         setup_hours, net_rate, due_date, priority, is_frozen, kitting_status, shortage_detail,
         mat_demand_total, mat_gap_total, max_gap_ratio, freeze_note, notes, pinned_start_date)
        VALUES (?,?,?,?,?,?,?,?,?,?,?,?, 0, ?, ?, ?, ?, ?, '', ?, '')
        """,
        (
            new_mo_id,
            sid,
            str(wo["sku_name"]),
            lc2,
            str(l2["line_name"]),
            str(l2["factory_code"]),
            q2,
            h2,
            float(wo["setup_hours"] or 0.25),
            r2,
            due2,
            str(wo["priority"] or "中"),
            str(kit2["kitting_status"]),
            str(kit2["shortage_detail"]),
            round(float(kit2["mat_demand_total"]), 2),
            round(float(kit2["mat_gap_total"]), 2),
            round(float(kit2["max_gap_ratio"]), 3),
            f"由 {mo_id} 拆分出批次（{q2:,.0f}箱，齐套校验 {kit2['kitting_status']}）",
        ),
    )
    ov = _refresh_aps_after_mutation(conn, factory=factory, horizon_days=14)
    append_audit(
        conn,
        actor=actor,
        action_type="工单拆单",
        target_obj=f"{mo_id} → {mo_id} + {new_mo_id}",
        before_val=f"{cur_qty:,.0f} 箱 ({lc1})",
        after_val=f"批1 {q1:,.0f} 箱({lc1}, {h1}h, 齐套 {kit1['kitting_status']}) + 批2 {q2:,.0f} 箱({lc2}, {h2}h, 交期 {due2}, 齐套 {kit2['kitting_status']})",
        approval_status="已生效",
        notes=f"快照 {snap_id}",
    )
    return {
        "mo_id": mo_id,
        "new_mo_id": new_mo_id,
        "qty_1": q1,
        "qty_2": q2,
        "kitting_status_1": kit1["kitting_status"],
        "kitting_status_2": kit2["kitting_status"],
        "snapshot_id": snap_id,
        "overview": ov,
    }



def merge_work_orders(
    conn: sqlite3.Connection,
    *,
    mo_ids: list[str],
    target_due_date: str = "",
    factory: str = "all",
    actor: str = "排程员",
) -> dict[str, Any]:
    """合并 2 笔及以上同 SKU 非冻结工单，减少换线/CIP 清洗次数并重算工时。"""
    from backend.app.services import aps

    clean_ids = [str(m).strip() for m in mo_ids if str(m).strip()]
    if len(clean_ids) < 2:
        raise ValueError("合单至少需要选择 2 笔工单")
    placeholders = ",".join("?" for _ in clean_ids)
    rows = [dict(r) for r in conn.execute(f"SELECT * FROM work_orders WHERE mo_id IN ({placeholders})", clean_ids).fetchall()]
    if len(rows) < 2:
        raise ValueError("未找到足够的可合并工单")
    if any(int(r.get("is_frozen") or 0) == 1 for r in rows):
        raise ValueError("包含已冻结工单，禁止合单")
    skus = {str(r["sku_id"]) for r in rows}
    if len(skus) > 1:
        raise ValueError("合单仅支持相同 SKU 的工单合并（避免混料与过敏原风险）")

    # 严格防呆：禁止跨工厂或跨不兼容产线合单
    factories = {str(r.get("factory_code") or "") for r in rows}
    if len(factories) > 1:
        raise ValueError("合单失败：所选工单分属不同工厂，禁止跨厂合并")
    lines_by_code = {
        str(r["line_code"]): dict(r)
        for r in conn.execute("SELECT * FROM production_lines").fetchall()
    }
    allowed_map = aps._load_sku_allowed_lines(conn, lines_by_code)
    sid_only = next(iter(skus))
    allowed_for_sku = set(allowed_map.get(sid_only) or [])
    wo_lines = {str(r["line_code"]) for r in rows}
    if len(wo_lines) > 1:
        # 校验每条涉及产线均在允许的兼容路线中，且品类工艺兼容（或其中之一为通用/备用线）
        cats = {str((lines_by_code.get(lc) or {}).get("category") or "") for lc in wo_lines}
        non_generic_cats = {c for c in cats if c and c not in ("通用", "备用")}
        if len(non_generic_cats) > 1 or (allowed_for_sku and not wo_lines.issubset(allowed_for_sku)):
            raise ValueError(
                f"合单已拦截：工单分属工艺不兼容的产线（{' / '.join(sorted(wo_lines))}），请先跨线调整至同一兼容产线后再合单"
            )

    rows.sort(key=lambda x: (str(x["due_date"]), str(x["mo_id"])))
    primary = rows[0]
    keep_mo = str(primary["mo_id"])
    drop_mos = [str(r["mo_id"]) for r in rows[1:]]
    tot_qty = round(sum(float(r["plan_qty"] or 0.0) for r in rows), 0)
    rate = float(primary.get("net_rate") or 60.0)
    new_h = round(max(0.25, tot_qty / max(rate, 1.0)), 2)
    eff_due = target_due_date.strip()[:10] if target_due_date.strip() else str(primary["due_date"])

    snap_id = _snapshot_before_aps_mutation(conn, f"合单：{','.join(clean_ids[:3])} → {keep_mo}", keep_mo, actor)
    conn.execute(
        "UPDATE work_orders SET plan_qty = ?, plan_hours = ?, due_date = ?, notes = ? WHERE mo_id = ?",
        (tot_qty, new_h, eff_due, f"合并工单 {', '.join(drop_mos)}（减少换线/CIP损耗）", keep_mo),
    )
    for dmo in drop_mos:
        conn.execute("DELETE FROM work_orders WHERE mo_id = ?", (dmo,))
        conn.execute("DELETE FROM aps_wo_interventions WHERE mo_id = ?", (dmo,))

    ov = _refresh_aps_after_mutation(conn, factory=factory, horizon_days=14)
    append_audit(
        conn,
        actor=actor,
        action_type="工单合单",
        target_obj=f"{keep_mo} ← {', '.join(drop_mos)}",
        before_val=f"{len(rows)} 笔独立工单",
        after_val=f"合并为 {keep_mo}（{tot_qty:,.0f} 箱 · {new_h}h · 交期 {eff_due}）",
        approval_status="已生效",
        notes=f"快照 {snap_id}",
    )
    return {"kept_mo_id": keep_mo, "merged_mo_ids": drop_mos, "total_qty": tot_qty, "snapshot_id": snap_id, "overview": ov}


def get_shortage_allocations(conn: sqlite3.Connection, *, factory: str = "all") -> dict[str, Any]:
    """计算产能不足导致缺货时的区域/渠道优先分货方案（明确保谁、欠谁）。"""
    from backend.app.db.cache import cached_read

    return cached_read(
        conn,
        "aps:shortage_allocations",
        (str(factory or "all"),),
        lambda: _get_shortage_allocations_uncached(conn, factory=factory),
        ttl_sec=120.0,
    )


def _get_shortage_allocations_uncached(conn: sqlite3.Connection, *, factory: str = "all") -> dict[str, Any]:
    from backend.app.core import hooks

    ensure_intervention_table(conn)
    board = hooks.call_hook("consensus.get_consensus_board", conn, version=None, factory=factory, horizon_weeks=4)
    weeks_2 = (board.get("weeks") or [])[:2]
    aps_by_sku = board.get("aps_feedback_by_sku") or {}

    from backend.app.services import forecasting

    weekly = forecasting.get_three_layer_weekly_rows(conn, version=board["version"], factory=factory)
    dem_by_sku: dict[str, float] = defaultdict(float)
    sku_info: dict[str, dict[str, Any]] = {}
    for r in weekly:
        ws = str(r["week_start"])
        if ws in weeks_2:
            sid = str(r["sku_id"])
            dem_by_sku[sid] += float(r.get("current_qty") or 0.0)
            sku_info[sid] = {"sku_id": sid, "sku_name": str(r["sku_name"]), "category": str(r["category"]), "main_line": str(r["main_line"])}

    stored: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in conn.execute("SELECT * FROM shortage_allocations ORDER BY sku_id, priority_rank").fetchall():
        stored[str(r["sku_id"])].append(dict(r))

    items: list[dict[str, Any]] = []
    for sid, dem_q in sorted(dem_by_sku.items(), key=lambda kv: -kv[1]):
        if dem_q <= 0:
            continue
        sched_q = sum(float((aps_by_sku.get(sid) or {}).get(wk, 0.0)) for wk in weeks_2)
        gap_q = round(max(0.0, dem_q - sched_q), 0)
        channels_cfg = stored.get(sid) or [
            {"channel_name": ch, "priority_rank": rk, "share_pct": sh}
            for ch, rk, sh in DEFAULT_ALLOCATION_CHANNELS
        ]
        channels_cfg = sorted(channels_cfg, key=lambda x: int(x["priority_rank"]))
        tot_sh = sum(float(c["share_pct"]) for c in channels_cfg) or 100.0
        rem_supply = round(sched_q, 0)
        ch_rows: list[dict[str, Any]] = []
        for ch in channels_cfg:
            sh = float(ch["share_pct"])
            ch_dem = round(dem_q * (sh / tot_sh), 0)
            alloc = min(ch_dem, rem_supply)
            rem_supply = max(0.0, rem_supply - alloc)
            short = round(max(0.0, ch_dem - alloc), 0)
            ch_rows.append(
                {
                    "channel_name": str(ch["channel_name"]),
                    "priority_rank": int(ch["priority_rank"]),
                    "share_pct": round(sh, 1),
                    "demand_qty": ch_dem,
                    "allocated_qty": round(alloc, 0),
                    "shortage_qty": short,
                    "fill_rate_pct": round((alloc / ch_dem) * 100.0, 1) if ch_dem > 0 else 100.0,
                    "status": "足额保障" if short <= 0 else ("部分欠货" if alloc > 0 else "全额欠货"),
                }
            )
        items.append(
            {
                **sku_info[sid],
                "demand_qty": round(dem_q, 0),
                "supply_qty": round(sched_q, 0),
                "shortage_qty": gap_q,
                "fill_rate_pct": round(min(100.0, (sched_q / dem_q) * 100.0), 1) if dem_q > 0 else 100.0,
                "channels": ch_rows,
            }
        )

    shortage_items = [x for x in items if x["shortage_qty"] > 0]
    shortage_items.sort(key=lambda x: -x["shortage_qty"])
    return {
        "factory": factory,
        "weeks": weeks_2,
        "shortage_sku_count": len(shortage_items),
        "total_shortage_qty": round(sum(x["shortage_qty"] for x in shortage_items), 0),
        "items": shortage_items or items[:5],
    }


def update_shortage_allocations(
    conn: sqlite3.Connection,
    *,
    sku_id: str,
    allocations: list[dict[str, Any]],
    factory: str = "all",
    actor: str = "排程员",
) -> dict[str, Any]:
    """保存指定 SKU 的区域/渠道优先分货顺序与比例（支持一键 Undo）。"""
    ensure_intervention_table(conn)
    sid = sku_id.strip()
    if not allocations:
        raise ValueError("请提供有效的渠道分货配置")
    total_pct = sum(float(a.get("share_pct") or 0.0) for a in allocations)
    if total_pct <= 0:
        raise ValueError("分货比例总和必须大于 0")

    snap_id = _snapshot_before_aps_mutation(conn, f"调整缺货优先分货：{sid}", sid, actor)
    ts = now_iso()
    conn.execute("DELETE FROM shortage_allocations WHERE sku_id = ?", (sid,))
    for idx, a in enumerate(allocations, start=1):
        cname = str(a.get("channel_name") or "").strip()
        if not cname:
            continue
        rk = int(a.get("priority_rank") or idx)
        sh = round(max(0.0, float(a.get("share_pct") or 0.0)) / total_pct * 100.0, 1)
        conn.execute(
            "INSERT INTO shortage_allocations (sku_id, channel_name, priority_rank, share_pct, updated_at) VALUES (?,?,?,?,?)",
            (sid, cname, rk, sh, ts),
        )
    bump_write_version(conn)
    append_audit(
        conn,
        actor=actor,
        action_type="调整缺货渠道优先分货",
        target_obj=sid,
        before_val="默认均衡分货",
        after_val=" > ".join(f"{a['channel_name']}({a['share_pct']}%)" for a in sorted(allocations, key=lambda x: int(x.get("priority_rank") or 9))),
        approval_status="已生效",
        notes=f"快照 {snap_id}",
    )
    return {"sku_id": sid, "snapshot_id": snap_id, "allocation_board": get_shortage_allocations(conn, factory=factory)}


def get_dispatch_sheet(
    conn: sqlite3.Connection,
    *,
    factory: str = "all",
    target_date: str = "all",
    line_code: str = "all",
) -> dict[str, Any]:
    """阶段三向下输出：按「日期 × 产线 × SKU」生成车间可执行生产计划指令单 + 仓库领料清单。"""
    from backend.app.db.cache import cached_read

    return cached_read(
        conn,
        "aps:dispatch_sheet",
        (str(factory or "all"), str(target_date or "all"), str(line_code or "all")),
        lambda: _get_dispatch_sheet_uncached(conn, factory=factory, target_date=target_date, line_code=line_code),
        ttl_sec=120.0,
    )


def _get_dispatch_sheet_uncached(
    conn: sqlite3.Connection,
    *,
    factory: str = "all",
    target_date: str = "all",
    line_code: str = "all",
) -> dict[str, Any]:
    from backend.app.services import aps

    ov = aps.get_aps_overview(conn, factory=factory, plan_id="方案C", horizon_days=14, include_alternatives=False)
    freeze_days = int(ov["freeze_days"]) if ov.get("freeze_days") is not None else 3
    freeze_mode = str((ov.get("policy_ui") or {}).get("freeze_mode") or "hybrid")
    items = [it for it in (ov.get("active_plan", {}).get("items") or []) if str(it.get("status") or "") == "已排产"]
    abnormal_items = [
        {
            "mo_id": str(it["mo_id"]),
            "sku_id": str(it["sku_id"]),
            "sku_name": str(it.get("sku_name") or ""),
            "line_code": str(it.get("line_code") or ""),
            "line_name": str(it.get("line_name") or ""),
            "status": str(it.get("status") or ""),
            "due_date": str(it.get("due_date") or ""),
            "root_cause_type": str(it.get("root_cause_type") or ""),
            "root_cause_detail": str(it.get("root_cause_detail") or ""),
        }
        for it in (ov.get("active_plan", {}).get("items") or [])
        if str(it.get("status") or "") in ("缺料待排", "排不下") or it.get("on_time") is False
    ]
    daily_cal = ov.get("daily_calendar_matrix") or {}
    sku_rates = ov.get("sku_line_rates") or {}
    fac_names = {
        str(r["factory_code"]): str(r["factory_name"])
        for r in conn.execute("SELECT factory_code, factory_name FROM factories").fetchall()
    }
    bom_by_sku: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for b in conn.execute(
        "SELECT sku_id, material_id, material_name, unit, usage_per_unit, COALESCE(scrap_rate, 0.0) AS scrap_rate, COALESCE(stage_name, '后道包装') AS stage_name FROM bom_items"
    ).fetchall():
        bom_by_sku[str(b["sku_id"])].append(dict(b))
    mat_inv = {
        str(r["material_id"]): dict(r)
        for r in conn.execute("SELECT material_id, on_hand, in_transit, eta_date, unit, status FROM material_inventory").fetchall()
    }
    mat_master = {
        str(r["material_id"]): dict(r)
        for r in conn.execute("SELECT material_id, material_name, supplier, lead_time_days FROM materials").fetchall()
    }
    alt_by_mat = {
        str(r["material_id"]): dict(r)
        for r in conn.execute("SELECT * FROM material_alternates").fetchall()
    }

    week_start = date.fromisoformat(str(ov.get("start_date") or aps._resolve_plan_week_start(conn).isoformat())[:10])
    horizon_days = int(ov.get("horizon_days") or 14)

    # 按日 × 产线 × SKU 展开每日可执行计划明细（严格采用求解器精确逐日工时 day_usage_map，确保单班工时与排产工时 100% 自洽，冻结状态严格对齐 D1-D3）
    shift_label_map = {
        "standard": "常规单班(8h)",
        "overtime_2h": "平日加班(8+2h)",
        "overtime_4h": "平日加班(8+4h)",
        "double_shift": "双班(16h)",
        "triple_shift": "三班(22h)",
        "weekend_open": "周末开班(8+2h)",
        "weekend_ot": "周末弹性加班",
        "shutdown": "计划停线",
        "weekend_off": "周日休息",
    }
    daily_plan_rows: list[dict[str, Any]] = []
    lc_filter = (line_code or "all").strip()
    td = (target_date or "all").strip()

    for it in items:
        lc_it = str(it.get("line_code") or "")
        if lc_filter != "all" and lc_it != lc_filter:
            continue
        sd_idx = it.get("start_day")
        ed_idx = it.get("end_day")
        if sd_idx is None or ed_idx is None:
            continue
        tot_q = float(it.get("plan_qty") or 0.0)
        tot_h = float(it.get("plan_hours") or 0.0)
        setup_h = float(it.get("setup_hours") or 0.0)
        sid = str(it.get("sku_id") or "")
        fcode = str(it.get("factory_code") or "DG")
        fname = fac_names.get(fcode, fcode)
        rate_val = float((sku_rates.get(f"{sid}@{lc_it}") or {}).get("net_rate") or it.get("net_rate") or 60.0)
        cal_days = {int(c["day_idx"]): c for c in (daily_cal.get(lc_it) or [])}

        usage_map: dict[str, float] = dict(it.get("day_usage_map") or {})
        day_entries: list[tuple[int, str, float]] = []
        if usage_map:
            for d_str, hrs in sorted(usage_map.items()):
                try:
                    d_i = (date.fromisoformat(d_str[:10]) - week_start).days
                except ValueError:
                    continue
                if 0 <= d_i < horizon_days and float(hrs) > 1e-4:
                    day_entries.append((d_i, d_str[:10], float(hrs)))
        if not day_entries:
            span_days = [d for d in range(max(0, int(sd_idx)), min(horizon_days - 1, int(ed_idx)) + 1)]
            valid_span = [d for d in span_days if float((cal_days.get(d) or {}).get("cap_hours") or 0.0) > 0.1] or span_days
            for d_i in valid_span:
                p_date = (week_start + timedelta(days=d_i)).isoformat()
                day_entries.append((d_i, p_date, (tot_h + setup_h) / max(1, len(valid_span))))

        sum_h_entries = sum(x[2] for x in day_entries) or 1.0
        mo_is_frozen = aps.is_mo_frozen(
            sd_idx,
            freeze_days,
            it.get("is_frozen"),
            supervisor_unfrozen=it.get("supervisor_unfrozen"),
            freeze_mode=freeze_mode,
        )
        line_display = aps._format_line_display(lc_it, it.get("line_name") or lc_it)
        for pos, (d_idx, p_date, raw_day_h) in enumerate(day_entries):
            if td != "all" and p_date != td:
                continue
            cinfo = cal_days.get(d_idx) or {}
            smode = str(cinfo.get("shift_mode") or "standard")
            cap_h = float(cinfo.get("cap_hours") or 8.0)
            # 当日工时严格不超过当日班次上限，且产量按精确工时占比拆分
            eff_day_h = round(min(raw_day_h, cap_h) if cap_h > 0 else raw_day_h, 1)
            eff_day_q = round(tot_q * (raw_day_h / sum_h_entries), 0)
            daily_plan_rows.append(
                {
                    "plan_date": p_date,
                    "day_label": f"D{d_idx + 1}",
                    "workshop_name": f"{fname}·生产车间",
                    "line_code": lc_it,
                    "line_name": line_display,
                    "shift_label": shift_label_map.get(smode, smode),
                    "day_cap_hours": cap_h,
                    "day_load_pct": float(cinfo.get("load_pct") or 0.0),
                    "mo_id": str(it["mo_id"]),
                    "sku_id": sid,
                    "sku_name": str(it.get("sku_name") or ""),
                    "daily_qty": eff_day_q,
                    "daily_hours": eff_day_h,
                    "net_rate": round(rate_val, 1),
                    "setup_note": (str(it.get("setup_type") or "换线") + f" {setup_h:g}h") if (pos == 0 and setup_h > 0) else "连产免换线",
                    "due_date": str(it.get("due_date") or ""),
                    "is_frozen": mo_is_frozen,
                    "freeze_status_label": (f"冻结执行 (D1–D{freeze_days})" if freeze_days > 0 else "冻结执行") if mo_is_frozen else "弹性计划",
                    "check_status": str(it.get("check_status") or "green"),
                    "on_time": bool(it.get("on_time", True)),
                    "root_cause_type": str(it.get("root_cause_type") or "正常"),
                    "root_cause_detail": str(it.get("root_cause_detail") or ""),
                }
            )
    daily_plan_rows.sort(key=lambda x: (x["plan_date"], aps._line_sort_key(x["line_code"]), x["sku_id"], x["mo_id"]))

    available_dates = sorted({str(it.get("start_date") or "")[:10] for it in items if it.get("start_date")} | {r["plan_date"] for r in daily_plan_rows})
    available_lines = sorted(
        {
            (str(it.get("line_code") or ""), aps._format_line_display(it.get("line_code"), it.get("line_name")))
            for it in items
        },
        key=lambda x: aps._line_sort_key(x[0]),
    )
    scoped = [
        it for it in items
        if (td == "all" or str(it.get("start_date") or "")[:10] == td)
        and (lc_filter == "all" or str(it.get("line_code") or "") == lc_filter)
    ]
    scoped.sort(
        key=lambda x: (
            str(x.get("factory_code") or ""),
            aps._line_sort_key(x.get("line_code") or ""),
            str(x.get("start_date") or ""),
            str(x.get("sku_id") or ""),
        )
    )

    dispatch_rows: list[dict[str, Any]] = []
    picking_rows: list[dict[str, Any]] = []
    picking_agg: dict[str, dict[str, Any]] = {}

    for it in scoped:
        fcode = str(it.get("factory_code") or "DG")
        fname = fac_names.get(fcode, fcode)
        qty = float(it.get("plan_qty") or 0.0)
        sid = str(it.get("sku_id") or "")
        lc_it = str(it.get("line_code") or "")
        line_display = aps._format_line_display(lc_it, it.get("line_name") or lc_it)
        mo_is_frozen = aps.is_mo_frozen(
            it.get("start_day"),
            freeze_days,
            it.get("is_frozen"),
            supervisor_unfrozen=it.get("supervisor_unfrozen"),
            freeze_mode=freeze_mode,
        )
        dispatch_rows.append(
            {
                "mo_id": str(it["mo_id"]),
                "factory_code": fcode,
                "workshop_name": f"{fname}·包装生产车间",
                "line_code": lc_it,
                "line_name": line_display,
                "start_date": str(it.get("start_date") or ""),
                "due_date": str(it.get("due_date") or ""),
                "sku_id": sid,
                "sku_name": str(it.get("sku_name") or ""),
                "plan_qty": round(qty, 0),
                "plan_hours": float(it.get("plan_hours") or 0.0),
                "is_frozen": mo_is_frozen,
                "check_status": str(it.get("check_status") or "green"),
            }
        )

    # 严格按 (start_date, 自然产线序, mo_id) 顺序累加扣减在库余额，杜绝同一物料超卖虚标「库存充足」
    remaining_on_hand: dict[str, float] = {
        mid: round(max(0.0, float(minfo.get("on_hand") or 0.0)), 4)
        for mid, minfo in mat_inv.items()
    }
    remaining_alt_on_hand: dict[str, float] = {}
    for _mid_k, _alt_rec in alt_by_mat.items():
        if int(_alt_rec.get("is_enabled") or 0) == 1:
            _amid = str(_alt_rec.get("alt_material_id") or "")
            if _amid and _amid not in remaining_alt_on_hand:
                _a_oh = float((mat_inv.get(_amid) or {}).get("on_hand") or _alt_rec.get("alt_on_hand") or 0.0)
                remaining_alt_on_hand[_amid] = round(max(0.0, _a_oh), 4)

    picking_scoped = sorted(
        scoped,
        key=lambda x: (
            str(x.get("start_date") or ""),
            aps._line_sort_key(x.get("line_code") or ""),
            str(x.get("mo_id") or ""),
        ),
    )
    for it in picking_scoped:
        qty = float(it.get("plan_qty") or 0.0)
        sid = str(it.get("sku_id") or "")
        lc_it = str(it.get("line_code") or "")
        line_display = aps._format_line_display(lc_it, it.get("line_name") or lc_it)
        boms = bom_by_sku.get(sid) or [
            {"material_id": "M-001", "material_name": "食品级主辅原料包", "unit": "kg", "usage_per_unit": 0.45, "scrap_rate": 0.02}
        ]
        for b in boms:
            mid = str(b["material_id"])
            req_qty = round(qty * float(b["usage_per_unit"] or 0.5) * (1.0 + float(b.get("scrap_rate") or 0.0)), 1)
            minfo = mat_inv.get(mid) or {}
            unit = str(b.get("unit") or minfo.get("unit") or "kg")
            orig_oh = round(float(minfo.get("on_hand") or 0.0), 1)
            rem_before = round(float(remaining_on_hand.get(mid, 0.0)), 4)

            shortage_gap = 0.0
            if rem_before + 1e-6 >= req_qty:
                remaining_on_hand[mid] = round(max(0.0, rem_before - req_qty), 4)
                row_status = "库存充足"
            else:
                primary_gap = round(max(0.0, req_qty - rem_before), 1)
                alt = alt_by_mat.get(mid)
                if alt and int(alt.get("is_enabled") or 0) == 1:
                    alt_mid = str(alt.get("alt_material_id") or "")
                    conv = max(1e-6, float(alt.get("conversion_ratio") or 1.0))
                    alt_rem = round(float(remaining_alt_on_hand.get(alt_mid, 0.0)), 4)
                    alt_equiv = alt_rem / conv
                    if alt_equiv + 1e-6 >= primary_gap:
                        remaining_on_hand[mid] = 0.0
                        remaining_alt_on_hand[alt_mid] = round(max(0.0, alt_rem - primary_gap * conv), 4)
                        row_status = f"替代料补足({alt.get('alt_material_name') or alt_mid})"
                        shortage_gap = 0.0
                    else:
                        remaining_on_hand[mid] = 0.0
                        remaining_alt_on_hand[alt_mid] = 0.0
                        shortage_gap = round(max(0.0, primary_gap - alt_equiv), 1)
                        row_status = f"缺料(缺口 {shortage_gap:g}{unit})"
                else:
                    remaining_on_hand[mid] = 0.0
                    shortage_gap = primary_gap
                    row_status = f"缺料(缺口 {shortage_gap:g}{unit})"

            picking_rows.append(
                {
                    "mo_id": str(it["mo_id"]),
                    "line_code": lc_it,
                    "line_name": line_display,
                    "start_date": str(it.get("start_date") or ""),
                    "stage_name": str(b.get("stage_name") or ("前道配料" if unit in ("kg", "L") else "后道包装")),
                    "sku_id": sid,
                    "sku_name": str(it.get("sku_name") or ""),
                    "material_id": mid,
                    "material_name": str(b["material_name"]),
                    "required_qty": req_qty,
                    "unit": unit,
                    "on_hand": orig_oh,
                    "remaining_before": round(rem_before, 1),
                    "remaining_after": round(float(remaining_on_hand.get(mid, 0.0)), 1),
                    "shortage_gap": shortage_gap,
                    "status": row_status,
                }
            )
            agg = picking_agg.get(mid)
            if agg is None:
                picking_agg[mid] = {
                    "material_id": mid,
                    "material_name": str(b["material_name"]),
                    "total_required_qty": req_qty,
                    "unit": unit,
                    "on_hand": orig_oh,
                    "mo_count": 1,
                }
            else:
                agg["total_required_qty"] = round(agg["total_required_qty"] + req_qty, 1)
                agg["mo_count"] += 1

    # 3. 缺料加急催料 / 替代料确认单（闭环 BOM 缺口到采购催料与替代料确认执行）
    expedite_and_alternate_rows: list[dict[str, Any]] = []
    shortage_mos_by_mat: dict[str, list[str]] = defaultdict(list)
    for pr in picking_rows:
        if pr["status"] != "库存充足":
            shortage_mos_by_mat[pr["material_id"]].append(pr["mo_id"])
    for it_ab in abnormal_items:
        if "缺料" in it_ab.get("root_cause_type", ""):
            for b in bom_by_sku.get(it_ab["sku_id"], []):
                shortage_mos_by_mat[str(b["material_id"])].append(it_ab["mo_id"])

    for mid, agg in sorted(picking_agg.items()):
        minfo = mat_inv.get(mid) or {}
        oh = float(minfo.get("on_hand") or 0.0)
        it_qty = float(minfo.get("in_transit") or 0.0)
        tot_req = float(agg["total_required_qty"] or 0.0)
        gap_qty = round(max(0.0, tot_req - oh), 1)
        alt = alt_by_mat.get(mid)
        if gap_qty <= 0 and not shortage_mos_by_mat.get(mid) and not alt:
            continue
        mm = mat_master.get(mid) or {}
        impacted = sorted(set(shortage_mos_by_mat.get(mid) or []))
        expedite_and_alternate_rows.append(
            {
                "material_id": mid,
                "material_name": agg["material_name"],
                "supplier": str(mm.get("supplier") or "主供应商"),
                "required_qty": tot_req,
                "on_hand": round(oh, 1),
                "in_transit": round(it_qty, 1),
                "shortage_gap": gap_qty,
                "unit": agg["unit"],
                "current_eta": str(minfo.get("eta_date") or "待确认"),
                "impacted_mos": impacted,
                "has_alternate": alt is not None,
                "alt_material_id": str(alt["alt_material_id"]) if alt else "",
                "alt_material_name": str(alt["alt_material_name"]) if alt else "无替代料",
                "alt_enabled": bool(int(alt.get("is_enabled") or 0)) if alt else False,
                "recommended_action": (
                    f"已启用替代料 {alt['alt_material_name']}" if (alt and int(alt.get("is_enabled") or 0))
                    else f"可一键启用替代料 {alt['alt_material_name']} 或催采提前到货" if alt
                    else "加急催采提前到货 ETA"
                ),
            }
        )

    return {
        "factory": factory,
        "target_date": td,
        "line_code": lc_filter,
        "freeze_days": freeze_days,
        "available_dates": available_dates,
        "available_lines": [{"line_code": c, "line_name": n} for c, n in available_lines],
        "summary": {
            "total_orders": len(dispatch_rows),
            "total_daily_rows": len(daily_plan_rows),
            "total_qty": round(sum(r["plan_qty"] for r in dispatch_rows), 0),
            "total_hours": round(sum(r["plan_hours"] for r in dispatch_rows), 1),
            "total_materials": len(picking_agg),
            "abnormal_count": len(abnormal_items),
            "expedite_count": len(expedite_and_alternate_rows),
        },
        "abnormal_items": abnormal_items,
        "daily_plan_rows": daily_plan_rows,
        "dispatch_rows": dispatch_rows,
        "picking_rows": picking_rows,
        "expedite_and_alternate_rows": expedite_and_alternate_rows,
        "picking_summary": sorted(picking_agg.values(), key=lambda x: -x["total_required_qty"]),
    }


def export_dispatch_sheet_xlsx(
    conn: sqlite3.Connection,
    *,
    factory: str = "all",
    target_date: str = "all",
    line_code: str = "all",
) -> tuple[bytes, str]:
    """将车间生产计划指令单导出为带样式的多工作表真实 Excel (.xlsx) 文件。"""
    import io
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill

    sheet = get_dispatch_sheet(conn, factory=factory, target_date=target_date, line_code=line_code)
    wb = Workbook()
    header_fill = PatternFill(start_color="1E3A8A", end_color="1E3A8A", fill_type="solid")
    header_font = Font(bold=True, color="FFFFFF", size=10)
    zebra_fill = PatternFill(start_color="F8FAFC", end_color="F8FAFC", fill_type="solid")

    def _populate(ws: Any, headers: list[str], rows: list[list[Any]]) -> None:
        ws.append(headers)
        for col_idx in range(1, len(headers) + 1):
            cell = ws.cell(row=1, column=col_idx)
            cell.fill = header_fill
            cell.font = header_font
            cell.alignment = Alignment(horizontal="center", vertical="center")
        for r_idx, row in enumerate(rows, start=2):
            ws.append(row)
            if r_idx % 2 == 1:
                for col_idx in range(1, len(headers) + 1):
                    ws.cell(row=r_idx, column=col_idx).fill = zebra_fill
        ws.freeze_panes = "A2"
        for col in ws.columns:
            max_len = max(len(str(c.value or "")) for c in col)
            ws.column_dimensions[col[0].column_letter].width = min(38, max(11, int(max_len * 1.45) + 3))

    ws_daily = wb.active
    ws_daily.title = "按日生产计划指令单"
    _populate(
        ws_daily,
        ["计划日期", "日序", "车间", "产线", "当日班次", "班次上限(h)", "工单号", "SKU编码", "商品名称", "当日计划(箱)", "当日工时(h)", "节拍(箱/h)", "换线/CIP说明", "承诺交期", "区域状态", "异常根因"],
        [
            [
                r["plan_date"], r["day_label"], r["workshop_name"], r["line_name"], r["shift_label"], r["day_cap_hours"],
                r["mo_id"], r["sku_id"], r["sku_name"], r["daily_qty"], r["daily_hours"], r["net_rate"], r["setup_note"],
                r["due_date"], r["freeze_status_label"], r["root_cause_type"],
            ]
            for r in sheet["daily_plan_rows"]
        ],
    )

    ws_wo = wb.create_sheet("工单派工汇总")
    _populate(
        ws_wo,
        ["车间", "产线", "排产开工日", "承诺交期", "工单号", "SKU编码", "商品名称", "计划产量(箱)", "工时(h)", "冻结区", "校验状态"],
        [
            [
                r["workshop_name"], r["line_name"], r["start_date"], r["due_date"], r["mo_id"], r["sku_id"],
                r["sku_name"], r["plan_qty"], r["plan_hours"], "是" if r["is_frozen"] else "否",
                "绿灯" if r["check_status"] == "green" else ("黄灯特批" if r["check_status"] == "yellow_override" else "红灯预警"),
            ]
            for r in sheet["dispatch_rows"]
        ],
    )

    ws_pick = wb.create_sheet("仓库按工单工序领料单")
    _populate(
        ws_pick,
        ["排产日期", "产线", "工单号", "工序段", "SKU编码", "商品名称", "物料编码", "物料名称", "需领用量", "单位", "当前在库", "库存状态"],
        [
            [
                r["start_date"], r["line_name"], r["mo_id"], r.get("stage_name", "后道包装"), r["sku_id"], r["sku_name"],
                r["material_id"], r["material_name"], r["required_qty"], r["unit"], r["on_hand"], r["status"],
            ]
            for r in sheet["picking_rows"]
        ],
    )

    ws_exp = wb.create_sheet("缺料催料与替代料确认单")
    _populate(
        ws_exp,
        ["物料编码", "物料名称", "供应商", "总需用量", "在库", "在途", "缺口", "单位", "当前ETA", "受影响工单", "替代料方案", "处置建议"],
        [
            [
                r["material_id"], r["material_name"], r["supplier"], r["required_qty"], r["on_hand"], r["in_transit"],
                r["shortage_gap"], r["unit"], r["current_eta"], ", ".join(r["impacted_mos"]), r["alt_material_name"], r["recommended_action"],
            ]
            for r in (sheet.get("expedite_and_alternate_rows") or [])
        ],
    )

    buf = io.BytesIO()
    wb.save(buf)
    stamp = (sheet["available_dates"][0] if sheet["available_dates"] else "plan")
    filename = f"车间生产计划指令单-{line_code}-{target_date}-{stamp}.xlsx"
    return buf.getvalue(), filename


# ============================================================================
# V5.0 人机共驾 · 真实工厂活排产（单线不停机班制 + 同线多SKU/多工序并发 + 安全库存蓄水池借用回补 + 分批交付）
# ============================================================================


def update_line_calendar_policy(
    conn: sqlite3.Connection,
    *,
    line_code: str,
    continuous_ops: bool = False,
    rest_weekday: int = 6,
    parallel_stations: int | None = None,
    factory: str = "all",
    actor: str = "排程员",
) -> dict[str, Any]:
    """设置单条产线的独立轮休/不停机班制（人休机不停 7 天连轴，或指定周几单线错峰轮休），绝不联动其他产线。"""
    from backend.app.services import aps

    ensure_intervention_table(conn)
    lc = line_code.strip().upper()
    lrow = conn.execute("SELECT * FROM production_lines WHERE line_code = ?", (lc,)).fetchone()
    if lrow is None:
        raise ValueError(f"未找到产线 {lc}")

    eff_cont = 1 if (continuous_ops or int(rest_weekday) < 0) else 0
    eff_rest = -1 if eff_cont else max(0, min(6, int(rest_weekday)))
    new_wk_days = 7 if eff_cont else 6
    old_wk_days = int(lrow["workdays_per_wk"] or 6)
    hpd = float(lrow["hours_per_day"] or 8.0)
    rate = float(lrow["net_rate"] or 60.0)
    new_stations = max(1, min(6, int(parallel_stations))) if parallel_stations is not None else max(1, int(lrow["parallel_stations"] or 1))

    wd_names = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"]
    mode_cn = "人休机不停（7天连轴倒班）" if eff_cont else f"单线错峰轮休（{wd_names[eff_rest]}休）"
    snap_id = _snapshot_before_aps_mutation(conn, f"单线班制策略：{lc} → {mode_cn}", lc, actor)

    conn.execute(
        """
        UPDATE production_lines
        SET continuous_ops = ?, rest_weekday = ?, workdays_per_wk = ?, weekly_hours = ?, parallel_stations = ?
        WHERE line_code = ?
        """,
        (eff_cont, eff_rest, new_wk_days, round(new_wk_days * hpd, 1), new_stations, lc),
    )

    if new_wk_days != old_wk_days:
        cur_wk = aps._resolve_plan_week_start(conn).isoformat()
        delta_wk_h = round((new_wk_days - old_wk_days) * hpd, 1)
        conn.execute(
            """
            UPDATE line_weekly_calendar
            SET available_hours = MAX(8.0, ROUND(available_hours + ?, 1)),
                effective_cap = MAX(100.0, ROUND(effective_cap + ?, 1))
            WHERE line_code = ? AND week_start >= ?
            """,
            (delta_wk_h, round(delta_wk_h * rate, 1), lc, cur_wk),
        )

    ov = _refresh_aps_after_mutation(conn, factory=factory, horizon_days=14)
    append_audit(
        conn,
        actor=actor,
        action_type="设置单线独立班制与并发工位",
        target_obj=lc,
        before_val=f"周排班 {old_wk_days} 天",
        after_val=f"{mode_cn} · 并发工位 {new_stations} · OTD {ov['active_plan']['otd_pct']}%",
        approval_status="已生效",
        notes=f"仅作用于 {lc}（快照 {snap_id}）",
    )
    return {
        "line_code": lc,
        "continuous_ops": bool(eff_cont),
        "rest_weekday": eff_rest,
        "workdays_per_wk": new_wk_days,
        "parallel_stations": new_stations,
        "mode_label": mode_cn,
        "snapshot_id": snap_id,
        "overview": ov,
    }



def resolve_sku_line_rate(conn: sqlite3.Connection, sku_id: str, line_code: str) -> float:
    """解析指定 SKU 在指定产线上的有效净节拍（箱/小时），优先取 SKU×产线独立节拍矩阵，其次回退产线标准节拍。"""
    rates = get_sku_line_rates(conn)
    rec = rates.get(f"{sku_id}@{line_code}")
    if rec and float(rec.get("net_rate") or 0.0) > 0:
        return float(rec["net_rate"])
    lrow = conn.execute("SELECT net_rate FROM production_lines WHERE line_code = ?", (line_code,)).fetchone()
    if lrow and float(lrow["net_rate"] or 0.0) > 0:
        return float(lrow["net_rate"])
    return 60.0


def parallel_add_sku_to_line(
    conn: sqlite3.Connection,
    *,
    line_code: str,
    sku_id: str,
    plan_date: str,
    qty: float,
    station_slot: int = 2,
    overlap_ratio: float = 0.35,
    ss_borrow_qty: float = 0.0,
    replenish_date: str = "",
    due_date: str = "",
    note: str = "",
    factory: str = "all",
    actor: str = "排程员",
) -> dict[str, Any]:
    """在同一产线同一天直接添加并发 SKU 工单（支持多工位并排 + 流水重叠 + 可选动用安全库存平衡并自动建回补单）。"""
    from backend.app.services import aps

    ensure_intervention_table(conn)
    lc = line_code.strip().upper()
    sid = sku_id.strip().upper()
    lrow = conn.execute("SELECT * FROM production_lines WHERE line_code = ?", (lc,)).fetchone()
    if lrow is None:
        raise ValueError(f"未找到产线 {lc}")
    srow = conn.execute("SELECT * FROM skus WHERE sku_id = ?", (sid,)).fetchone()
    if srow is None:
        raise ValueError(f"未找到商品 {sid}")

    req_qty = max(10.0, float(qty))
    borrow = max(0.0, min(req_qty - 10.0, float(ss_borrow_qty or 0.0)))
    prod_qty = round(req_qty - borrow, 0)
    p_date = str(plan_date or "")[:10]
    try:
        d_obj = date.fromisoformat(p_date)
    except ValueError as exc:
        raise ValueError(f"无效排产日期：{plan_date}") from exc

    from backend.app.services import planning_policy

    week_start = aps._resolve_plan_week_start(conn)
    _pp_pol = planning_policy.get_shared_policy(conn)["policy"]
    freeze_days = max(0, int(_pp_pol["freeze_days"]) if _pp_pol.get("freeze_days") is not None else 3)
    if freeze_days > 0 and (d_obj - week_start).days < freeze_days:
        raise ValueError(f"目标日期 {p_date} 位于前 {freeze_days} 天硬冻结区，禁止直接加单")

    eff_due = str(due_date or "")[:10] or (d_obj + timedelta(days=1)).isoformat()
    eff_slot = max(1, min(6, int(station_slot or 2)))
    eff_ov = max(0.0, min(0.8, float(overlap_ratio if overlap_ratio is not None else 0.35)))

    snap_id = _snapshot_before_aps_mutation(conn, f"同线并排添加SKU：{sid} {prod_qty:.0f}箱 → {lc} ({p_date} 工位{eff_slot})", f"{lc}@{sid}", actor)

    rate = resolve_sku_line_rate(conn, sid, lc)
    plan_h = round(max(1.0, prod_qty / max(rate, 1.0)), 2)
    # 物理产能校验：读取当前生效排程目标日的真实已排工时（含自动排程工单，不只看 pinned 手工单），禁止并排加单造成单日超载红格
    cur_stations = max(1, int(lrow["parallel_stations"] or 1))
    next_stations = max(cur_stations, eff_slot)
    hpd_line = float(lrow["hours_per_day"] or 8.0)
    target_day = None
    try:
        ov_before = aps.get_aps_overview(conn, factory="all", plan_id="方案C", horizon_days=14)
        line_days = ((ov_before.get("active_plan") or {}).get("daily_calendar_matrix") or {}).get(lc) or []
        target_day = next((d for d in line_days if str(d.get("plan_date") or "")[:10] == p_date), None)
    except Exception:
        target_day = None
    if target_day is not None:
        if bool(target_day.get("is_off")) and float(target_day.get("cap_hours") or 0.0) <= 0.0:
            raise ValueError(f"{lc} 在 {p_date} 为轮休/停线日，不可并排加单；请改选工作日或先调整当日班次")
        existing_day_h = float(target_day.get("used_hours") or 0.0)
        cap_day_total = float(target_day.get("cap_hours") or 0.0)
        per_station_cap = max(1.0, cap_day_total / cur_stations) if cap_day_total > 0 else hpd_line
    else:
        existing_day_h = sum(
            float(x["plan_hours"] or 0.0) + float(x["setup_hours"] or 0.0)
            for x in conn.execute(
                "SELECT plan_hours, setup_hours FROM work_orders WHERE line_code = ? AND pinned_start_date = ?",
                (lc, p_date),
            ).fetchall()
        )
        per_station_cap = hpd_line
    day_cap_h = per_station_cap * next_stations
    first_day_h = min(plan_h, per_station_cap)
    if existing_day_h + first_day_h > day_cap_h + 0.5:
        raise ValueError(
            f"{lc} 在 {p_date} 已排 {existing_day_h:.1f}h，新增首日占用 {first_day_h:.1f}h 后合计 {existing_day_h + first_day_h:.1f}h，超出 {next_stations} 个工位当日产能 {day_cap_h:.0f}h；请改选其他日期或减少批量"
        )
    # 工位数确需增加时同步开放对应工位，容量台账按工位数同比例扩展
    if next_stations > cur_stations:
        conn.execute("UPDATE production_lines SET parallel_stations = ? WHERE line_code = ?", (next_stations, lc))
    existing_ids = [str(r["mo_id"]) for r in conn.execute("SELECT mo_id FROM work_orders").fetchall()]
    nums = [int(m.group(1)) for mid in existing_ids if (m := re.search(r"MO-2612-(\d+)", mid))]
    next_n = max(nums, default=200) + 1
    new_mo_id = f"MO-2612-{next_n:03d}"

    eff_repl_date = str(replenish_date or "")[:10] or (d_obj + timedelta(days=4)).isoformat()
    # KB-010 单一权威齐套评估：人工显式并排入排仍如实落库 kitting_status / 缺料明细，绝不硬编码齐套
    kit_res = evaluate_wo_kitting(conn, sid, prod_qty, exclude_mo_id=new_mo_id, due_date=eff_due)
    kit_st = str(kit_res["kitting_status"])
    kit_det = str(kit_res["shortage_detail"])
    base_note = note or f"同线工位{eff_slot}并排添加（重叠{int(eff_ov*100)}%）"
    eff_note = f"{base_note}（物料提醒：{kit_det}）" if kit_st != "齐套" and kit_det else base_note

    conn.execute(
        """
        INSERT INTO work_orders
        (mo_id, sku_id, sku_name, line_code, line_name, factory_code, plan_qty, plan_hours,
         setup_hours, net_rate, due_date, priority, is_frozen, kitting_status, shortage_detail,
         mat_demand_total, mat_gap_total, max_gap_ratio, freeze_note, notes,
         pinned_start_date, station_slot, overlap_ratio,
         ss_borrow_qty, ss_replenish_date, manual_override_note)
        VALUES (?,?,?,?,?,?,?,?, 0.25,?,?,?,0, ?,?, ?,?,?, '',?, ?,?,?, ?,?,?)
        """,
        (
            new_mo_id, sid, str(srow["sku_name"]), lc, str(lrow["line_name"]), str(lrow["factory_code"]), prod_qty, plan_h,
            rate, eff_due, "高",
            kit_st, kit_det,
            round(float(kit_res["mat_demand_total"]), 2),
            round(float(kit_res["mat_gap_total"]), 2),
            round(float(kit_res["max_gap_ratio"]), 3),
            eff_note,
            p_date, eff_slot, eff_ov,
            borrow, eff_repl_date if borrow > 0 else "",
            eff_note,
        ),
    )

    replenish_mo_id = ""
    if borrow > 0:
        replenish_mo_id = f"MO-REPL-{next_n:03d}"
        repl_h = round(max(0.8, borrow / max(rate, 1.0)), 2)
        repl_kit = evaluate_wo_kitting(conn, sid, borrow, exclude_mo_id=replenish_mo_id, due_date=eff_repl_date)
        conn.execute(
            """
            INSERT INTO work_orders
            (mo_id, sku_id, sku_name, line_code, line_name, factory_code, plan_qty, plan_hours,
             setup_hours, net_rate, due_date, priority, is_frozen, kitting_status, shortage_detail,
             mat_demand_total, mat_gap_total, max_gap_ratio, freeze_note, notes,
             pinned_start_date, station_slot, overlap_ratio, manual_override_note)
            VALUES (?,?,?,?,?,?,?,?, 0.25,?,?,?,0, ?,?, ?,?,?, '',?, ?,1,?, ?)
            """,
            (
                replenish_mo_id, sid, str(srow["sku_name"]), lc, str(lrow["line_name"]), str(lrow["factory_code"]), borrow, repl_h,
                rate, eff_repl_date, "中",
                str(repl_kit["kitting_status"]), str(repl_kit["shortage_detail"]),
                round(float(repl_kit["mat_demand_total"]), 2),
                round(float(repl_kit["mat_gap_total"]), 2),
                round(float(repl_kit["max_gap_ratio"]), 3),
                f"自动回补 {new_mo_id} 借用的安全库存 {borrow:.0f} 箱",
                eff_repl_date, eff_ov, f"自动回补 {new_mo_id} 借用的安全库存 {borrow:.0f} 箱",
            ),
        )
        bid = f"SSB-{next_n:03d}"
        conn.execute(
            """
            INSERT INTO safety_stock_borrows
            (borrow_id, mo_id, sku_id, sku_name, line_code, plan_date, demand_qty, scheduled_prod_qty,
             borrowed_ss_qty, remaining_ss_qty, remaining_dos_days, replenish_date, replenish_mo_id, actor, reason, status, created_at)
            VALUES (?,?,?,?,?,?,?,?, ?,0,0, ?,?,?,?,'已生效',?)
            ON CONFLICT(borrow_id) DO UPDATE SET
                mo_id=excluded.mo_id, sku_id=excluded.sku_id, sku_name=excluded.sku_name, line_code=excluded.line_code,
                plan_date=excluded.plan_date, demand_qty=excluded.demand_qty, scheduled_prod_qty=excluded.scheduled_prod_qty,
                borrowed_ss_qty=excluded.borrowed_ss_qty, remaining_ss_qty=excluded.remaining_ss_qty,
                remaining_dos_days=excluded.remaining_dos_days, replenish_date=excluded.replenish_date,
                replenish_mo_id=excluded.replenish_mo_id, actor=excluded.actor, reason=excluded.reason,
                status=excluded.status, created_at=excluded.created_at
            """,
            (
                bid, new_mo_id, sid, str(srow["sku_name"]), lc, p_date, req_qty, prod_qty,
                borrow, eff_repl_date, replenish_mo_id, actor, note or "同线并排借用安全库存平衡", now_iso(),
            ),
        )

    ov = _refresh_aps_after_mutation(conn, factory=factory, horizon_days=14)
    append_audit(
        conn,
        actor=actor,
        action_type="同线并排添加多SKU工单",
        target_obj=f"{new_mo_id} ({sid} → {lc})",
        before_val=f"日期 {p_date}",
        after_val=f"工位{eff_slot} 排产 {prod_qty:.0f}箱（借安全库存 {borrow:.0f}箱 · 回补单 {replenish_mo_id or '无'}）",
        approval_status="已生效",
        notes=note or f"多工序重叠 {int(eff_ov*100)}%（快照 {snap_id}）",
    )
    return {
        "mo_id": new_mo_id,
        "sku_id": sid,
        "sku_name": str(srow["sku_name"]),
        "line_code": lc,
        "station_slot": eff_slot,
        "overlap_ratio": eff_ov,
        "scheduled_prod_qty": prod_qty,
        "ss_borrow_qty": borrow,
        "replenish_mo_id": replenish_mo_id,
        "replenish_date": eff_repl_date if borrow > 0 else "",
        "snapshot_id": snap_id,
        "overview": ov,
    }



def update_wo_overlap_and_station(
    conn: sqlite3.Connection,
    *,
    mo_id: str,
    overlap_ratio: float | None = None,
    station_slot: int | None = None,
    manual_override_note: str | None = None,
    factory: str = "all",
    actor: str = "排程员",
) -> dict[str, Any]:
    """人工微调工单的前后道流水重叠比例（0%~80%）、并发工位及经验备注，实时刷新多工序分段与并发占用。"""
    from backend.app.services import aps

    ensure_intervention_table(conn)
    row = conn.execute("SELECT * FROM work_orders WHERE mo_id = ?", (mo_id,)).fetchone()
    if row is None:
        raise ValueError(f"未找到工单 {mo_id}")

    cur_ov = float(row["overlap_ratio"] if row["overlap_ratio"] is not None else 0.35)
    cur_slot = max(1, int(row["station_slot"] or 1))
    cur_note = str(row["manual_override_note"] or "")

    new_ov = round(max(0.0, min(0.8, float(overlap_ratio))), 2) if overlap_ratio is not None else cur_ov
    new_slot = max(1, min(6, int(station_slot))) if station_slot is not None else cur_slot
    new_note = str(manual_override_note) if manual_override_note is not None else cur_note

    snap_id = _snapshot_before_aps_mutation(conn, f"微调多工序重叠/工位：{mo_id} (重叠{int(new_ov*100)}% · 工位{new_slot})", mo_id, actor)
    conn.execute(
        "UPDATE work_orders SET overlap_ratio = ?, station_slot = ?, manual_override_note = ? WHERE mo_id = ?",
        (new_ov, new_slot, new_note, mo_id),
    )
    if new_slot >= 2:
        lc = str(row["line_code"])
        conn.execute(
            "UPDATE production_lines SET parallel_stations = MAX(COALESCE(parallel_stations, 1), ?) WHERE line_code = ?",
            (new_slot, lc),
        )
    ov = _refresh_aps_after_mutation(conn, factory=factory, horizon_days=14)
    append_audit(
        conn,
        actor=actor,
        action_type="微调多工序重叠与工位",
        target_obj=mo_id,
        before_val=f"重叠 {int(cur_ov*100)}% · 工位{cur_slot}",
        after_val=f"重叠 {int(new_ov*100)}% · 工位{new_slot}",
        approval_status="已生效",
        notes=new_note or f"快照 {snap_id}",
    )
    return {
        "mo_id": mo_id,
        "overlap_ratio": new_ov,
        "station_slot": new_slot,
        "manual_override_note": new_note,
        "snapshot_id": snap_id,
        "overview": ov,
    }



def get_safety_stock_balance_board(conn: sqlite3.Connection, *, factory: str = "all") -> dict[str, Any]:
    """安全库存蓄水池平衡测算板：自动识别高负荷/超载工单并给出借用安全库存+淡日回补初稿，支持人工逐 SKU 改写。"""
    from backend.app.services import aps, planning_policy

    ensure_intervention_table(conn)
    pol = planning_policy.get_shared_policy(conn)["policy"]
    ss_days_default = float(pol.get("safety_stock_days") or 7.0)
    ov = aps.get_aps_overview(conn, factory=factory, plan_id="方案C", horizon_days=14, include_alternatives=False)
    ap = ov["active_plan"]
    day_labels = ov.get("day_labels") or []
    daily_mat = ov.get("daily_calendar_matrix") or {}
    items = ap.get("items") or []

    # 从全站 SSOT finished_goods_inventory 读取在库现货、安全库存与周均需求
    inv_rows = conn.execute(
        "SELECT sku_id, on_hand, safety_stock, avg_wk_demand FROM finished_goods_inventory"
    ).fetchall()
    inv_map = {str(r["sku_id"]): dict(r) for r in inv_rows}
    oh_map = {sid: float(r.get("on_hand") or 0.0) for sid, r in inv_map.items()}
    ss_map = {sid: float(r.get("safety_stock") or 0.0) for sid, r in inv_map.items()}
    daily_dem_map = {sid: max(15.0, float(r.get("avg_wk_demand") or 420.0) / 7.0) for sid, r in inv_map.items()}

    # 为每条产线找一个未来低负荷回补日期
    slack_date_by_line: dict[str, str] = {}
    fallback_repl = day_labels[-2]["date"] if len(day_labels) >= 2 else "2026-12-18"
    for lc, cells in daily_mat.items():
        slack = [c for c in cells[3:] if not c.get("is_off") and float(c.get("load_pct") or 0.0) < 75.0]
        slack_date_by_line[lc] = slack[0]["plan_date"] if slack else fallback_repl

    line_load_map = {str(l["line_code"]): float(l.get("load_pct") or 0.0) for l in (ap.get("line_summary") or [])}

    candidates: list[dict[str, Any]] = []
    for it in items:
        if it.get("is_frozen") or it.get("status") == "缺料待排":
            continue
        sid = str(it["sku_id"])
        lc = str(it["line_code"])
        plan_q = float(it.get("plan_qty") or 0.0)
        if plan_q <= 100.0:
            continue
        on_hand = round(oh_map.get(sid, 1200.0), 0)
        daily_dem = daily_dem_map.get(sid, 60.0)
        ss_qty = round(ss_map.get(sid) or (daily_dem * ss_days_default), 0)
        redline_qty = round(ss_qty * 0.35, 0)
        max_borrow = round(max(0.0, min(plan_q * 0.5, on_hand - redline_qty, ss_qty * 0.65)), 0)
        line_load = line_load_map.get(lc, 70.0)
        is_tight = (not it.get("on_time", True)) or line_load >= 80.0 or it.get("status") == "排不下"
        # 系统初稿建议：高负荷/延期工单建议借用 15%~25%（不超过可借上限），正常单默认 0（人可随时手动调）
        sugg = round(min(max_borrow, max(50.0, round(plan_q * 0.2 / 50.0) * 50.0)), 0) if (is_tight and max_borrow >= 50.0) else 0.0
        rate = resolve_sku_line_rate(conn, sid, lc)
        candidates.append({
            "mo_id": str(it["mo_id"]),
            "sku_id": sid,
            "sku_name": str(it["sku_name"]),
            "line_code": lc,
            "line_name": str(it["line_name"]),
            "line_load_pct": line_load,
            "start_date": str(it.get("start_date") or ""),
            "due_date": str(it.get("due_date") or ""),
            "on_time": bool(it.get("on_time", True)),
            "plan_qty": plan_q,
            "net_rate": rate,
            "on_hand_qty": on_hand,
            "daily_demand": round(daily_dem, 1),
            "safety_stock_qty": ss_qty,
            "redline_qty": redline_qty,
            "max_borrowable_qty": max_borrow,
            "suggested_borrow_qty": sugg,
            "current_ss_borrow_qty": float(it.get("ss_borrow_qty") or 0.0),
            "suggested_replenish_date": slack_date_by_line.get(lc, fallback_repl),
            "is_tight": is_tight,
        })

    candidates.sort(key=lambda x: (0 if x["is_tight"] else 1, -x["line_load_pct"], x["due_date"]))
    active_borrows = [
        dict(r)
        for r in conn.execute("SELECT * FROM safety_stock_borrows ORDER BY created_at DESC LIMIT 30").fetchall()
    ]
    return {
        "safety_stock_days": ss_days_default,
        "available_replenish_dates": [d["date"] for d in day_labels[3:]],
        "candidates": candidates[:20],
        "active_borrows": active_borrows,
    }


def apply_safety_stock_balance(
    conn: sqlite3.Connection,
    *,
    adjustments: list[dict[str, Any]],
    factory: str = "all",
    actor: str = "排程员",
) -> dict[str, Any]:
    """执行人工确认后的安全库存蓄水池借用平衡：缩减当期产能占用 + 自动生成未来淡日回补工单（支持全量 Undo）。"""
    from backend.app.services import aps

    ensure_intervention_table(conn)
    clean_adj = [a for a in (adjustments or []) if float(a.get("borrow_qty") or 0.0) > 0]
    if not clean_adj:
        raise ValueError("请至少为 1 笔工单设置大于 0 的安全库存借用箱数")

    snap_id = _snapshot_before_aps_mutation(conn, f"安全库存蓄水池平衡（{len(clean_adj)} 笔工单借库+自动回补）", "SS-BALANCE", actor)

    existing_ids = [str(r["mo_id"]) for r in conn.execute("SELECT mo_id FROM work_orders").fetchall()]
    nums = [int(m.group(1)) for mid in existing_ids if (m := re.search(r"(\d+)$", mid))]
    next_n = max(nums, default=300) + 1

    created_repl_mos: list[str] = []
    total_borrowed = 0.0
    total_hours_freed = 0.0
    ts = now_iso()

    for adj in clean_adj:
        mid = str(adj.get("mo_id") or "").strip()
        wrow = conn.execute("SELECT * FROM work_orders WHERE mo_id = ?", (mid,)).fetchone()
        if wrow is None:
            raise ValueError(f"未找到工单 {mid}")
        if int(wrow["is_frozen"] or 0) == 1:
            raise ValueError(f"冻结区工单 {mid} 禁止修改")
        old_qty = float(wrow["plan_qty"] or 0.0)
        borrow_q = round(min(old_qty - 20.0, float(adj.get("borrow_qty") or 0.0)), 0)
        if borrow_q <= 0:
            continue
        new_qty = round(old_qty - borrow_q, 0)
        sid = str(wrow["sku_id"])
        lc = str(wrow["line_code"])
        rate = resolve_sku_line_rate(conn, sid, lc)
        old_h = float(wrow["plan_hours"] or 1.0)
        new_h = round(max(0.25, new_qty / max(rate, 1.0)), 2)
        repl_date = str(adj.get("replenish_date") or "").strip()[:10] or "2026-12-18"
        reason = str(adj.get("reason") or "人工确认动用安全库存削峰填谷，淡日自动回补").strip()

        conn.execute(
            """
            UPDATE work_orders
            SET plan_qty = ?, plan_hours = ?, ss_borrow_qty = COALESCE(ss_borrow_qty, 0) + ?,
                ss_replenish_date = ?, manual_override_note = ?
            WHERE mo_id = ?
            """,
            (new_qty, new_h, borrow_q, repl_date, reason, mid),
        )

        # 自动生成淡日安全库存回补工单（按权威齐套评估如实落库，绝不硬编码齐套）
        repl_mo = f"MO-REPL-{next_n:03d}"
        next_n += 1
        repl_h = round(max(0.25, borrow_q / max(rate, 1.0)), 2)
        repl_kit = evaluate_wo_kitting(conn, sid, borrow_q, exclude_mo_id=repl_mo, due_date=repl_date)
        conn.execute(
            """
            INSERT INTO work_orders
            (mo_id, sku_id, sku_name, line_code, line_name, factory_code, plan_qty, plan_hours,
             setup_hours, net_rate, due_date, priority, is_frozen, kitting_status, shortage_detail,
             mat_demand_total, mat_gap_total, max_gap_ratio, freeze_note, notes,
             pinned_start_date, manual_override_note)
            VALUES (?,?,?,?,?,?,?,?, 0.25,?,?,?,0, ?,?, ?,?,?, '',?, ?,?)
            """,
            (
                repl_mo, sid, str(wrow["sku_name"]), lc, str(wrow["line_name"]), str(wrow["factory_code"]), borrow_q, repl_h,
                rate, repl_date, "中",
                str(repl_kit["kitting_status"]), str(repl_kit["shortage_detail"]),
                round(float(repl_kit["mat_demand_total"]), 2),
                round(float(repl_kit["mat_gap_total"]), 2),
                round(float(repl_kit["max_gap_ratio"]), 3),
                f"自动回补 {mid} 借用的安全库存 {borrow_q:.0f} 箱（{reason}）",
                repl_date, f"自动回补 {mid} 借用的安全库存 {borrow_q:.0f} 箱（{reason}）",
            ),
        )
        created_repl_mos.append(repl_mo)

        oh_row = conn.execute("SELECT on_hand, avg_wk_demand FROM finished_goods_inventory WHERE sku_id = ?", (sid,)).fetchone()
        oh_now = float(oh_row["on_hand"] or 1000.0) if oh_row and oh_row["on_hand"] is not None else 1000.0
        daily_d = max(15.0, (float(oh_row["avg_wk_demand"] or 420.0) / 7.0)) if oh_row else 60.0
        rem_ss = max(0.0, round(oh_now - borrow_q, 0))
        bid = f"SSB-{next_n:03d}"
        conn.execute(
            """
            INSERT INTO safety_stock_borrows
            (borrow_id, mo_id, sku_id, sku_name, line_code, plan_date, demand_qty, scheduled_prod_qty,
             borrowed_ss_qty, remaining_ss_qty, remaining_dos_days, replenish_date, replenish_mo_id, actor, reason, status, created_at)
            VALUES (?,?,?,?,?,?,?,?, ?,?,?, ?,?,?,?,'已生效',?)
            ON CONFLICT(borrow_id) DO UPDATE SET
                mo_id=excluded.mo_id, sku_id=excluded.sku_id, sku_name=excluded.sku_name, line_code=excluded.line_code,
                plan_date=excluded.plan_date, demand_qty=excluded.demand_qty, scheduled_prod_qty=excluded.scheduled_prod_qty,
                borrowed_ss_qty=excluded.borrowed_ss_qty, remaining_ss_qty=excluded.remaining_ss_qty,
                remaining_dos_days=excluded.remaining_dos_days, replenish_date=excluded.replenish_date,
                replenish_mo_id=excluded.replenish_mo_id, actor=excluded.actor, reason=excluded.reason,
                status=excluded.status, created_at=excluded.created_at
            """,
            (
                bid, mid, sid, str(wrow["sku_name"]), lc, str(wrow["due_date"]), old_qty, new_qty,
                borrow_q, rem_ss, round(rem_ss / daily_d, 1), repl_date, repl_mo, actor, reason, ts,
            ),
        )
        total_borrowed += borrow_q
        total_hours_freed += max(0.0, old_h - new_h)

    ov = _refresh_aps_after_mutation(conn, factory=factory, horizon_days=14)
    append_audit(
        conn,
        actor=actor,
        action_type="安全库存蓄水池借用平衡",
        target_obj=f"{len(created_repl_mos)} 笔工单",
        before_val="产能超载/紧张",
        after_val=f"借用安全库存 {total_borrowed:.0f} 箱 · 释放工时 {total_hours_freed:.1f}h · 生成回补单 {','.join(created_repl_mos[:3])} · OTD {ov['active_plan']['otd_pct']}%",
        approval_status="已生效",
        notes=f"快照 {snap_id}",
    )
    return {
        "applied_count": len(created_repl_mos),
        "total_borrowed_qty": round(total_borrowed, 0),
        "total_hours_freed": round(total_hours_freed, 1),
        "created_replenish_mos": created_repl_mos,
        "snapshot_id": snap_id,
        "overview": ov,
    }



def apply_partial_delivery(
    conn: sqlite3.Connection,
    *,
    mo_id: str,
    first_batch_qty: float,
    backorder_due_date: str,
    reason: str = "",
    factory: str = "all",
    actor: str = "排程员",
) -> dict[str, Any]:
    """人工分批交付：首批先发保不断货，余量自动生成尾批欠单（-BO）滚结至指定补发日期（支持 Undo）。"""
    from backend.app.services import aps

    ensure_intervention_table(conn)
    row = conn.execute("SELECT * FROM work_orders WHERE mo_id = ?", (mo_id,)).fetchone()
    if row is None:
        raise ValueError(f"未找到工单 {mo_id}")
    if int(row["is_frozen"] or 0) == 1:
        raise ValueError(f"冻结区工单 {mo_id} 不可直接分批")

    old_qty = float(row["plan_qty"] or 0.0)
    first_q = round(float(first_batch_qty or 0.0), 0)
    if first_q <= 0 or first_q >= old_qty:
        raise ValueError(f"首批先发箱数必须在 1 ~ {int(old_qty - 1)} 箱之间")
    back_q = round(old_qty - first_q, 0)
    bo_due = str(backorder_due_date or "")[:10]
    if not bo_due:
        raise ValueError("请指定尾批补发交期")

    snap_id = _snapshot_before_aps_mutation(conn, f"分批交付保发：{mo_id} 首批 {first_q:.0f}箱 + 尾批 {back_q:.0f}箱", mo_id, actor)
    sid = str(row["sku_id"])
    lc = str(row["line_code"])
    rate = resolve_sku_line_rate(conn, sid, lc)
    h1 = round(max(0.25, first_q / max(rate, 1.0)), 2)
    h2 = round(max(0.25, back_q / max(rate, 1.0)), 2)

    bo_mo_id = f"{mo_id}-BO"
    idx = 2
    while conn.execute("SELECT 1 FROM work_orders WHERE mo_id = ?", (bo_mo_id,)).fetchone():
        bo_mo_id = f"{mo_id}-BO{idx}"
        idx += 1

    note_txt = reason or f"人工确认首批先发 {first_q:.0f} 箱保不断货，尾批 {back_q:.0f} 箱滚结至 {bo_due}"
    due_orig = str(row["due_date"] or "")[:10]
    first_kit = evaluate_wo_kitting(conn, sid, first_q, exclude_mo_id=mo_id, due_date=due_orig)
    conn.execute(
        """
        UPDATE work_orders
        SET plan_qty = ?, plan_hours = ?, partial_deliver_qty = ?, backorder_qty = ?,
            kitting_status = ?, shortage_detail = ?, mat_demand_total = ?, mat_gap_total = ?, max_gap_ratio = ?,
            manual_override_note = ?
        WHERE mo_id = ?
        """,
        (
            first_q, h1, first_q, back_q,
            str(first_kit["kitting_status"]), str(first_kit["shortage_detail"]),
            round(float(first_kit["mat_demand_total"]), 2),
            round(float(first_kit["mat_gap_total"]), 2),
            round(float(first_kit["max_gap_ratio"]), 3),
            note_txt, mo_id,
        ),
    )
    bo_kit = evaluate_wo_kitting(conn, sid, back_q, exclude_mo_id=bo_mo_id, due_date=bo_due)
    conn.execute(
        """
        INSERT INTO work_orders
        (mo_id, sku_id, sku_name, line_code, line_name, factory_code, plan_qty, plan_hours,
         setup_hours, net_rate, due_date, priority, is_frozen, kitting_status, shortage_detail,
         mat_demand_total, mat_gap_total, max_gap_ratio, freeze_note, notes,
         pinned_start_date, parent_mo_id, manual_override_note)
        VALUES (?,?,?,?,?,?,?,?, 0.25,?,?,?,0, ?,?, ?,?,?, '',?, ?,?,?)
        """,
        (
            bo_mo_id, sid, str(row["sku_name"]), lc, str(row["line_name"]), str(row["factory_code"]), back_q, h2,
            rate, bo_due, "高",
            str(bo_kit["kitting_status"]), str(bo_kit["shortage_detail"]),
            round(float(bo_kit["mat_demand_total"]), 2),
            round(float(bo_kit["mat_gap_total"]), 2),
            round(float(bo_kit["max_gap_ratio"]), 3),
            f"来自 {mo_id} 的尾批补发欠单（{back_q:.0f} 箱）",
            bo_due, mo_id, f"来自 {mo_id} 的尾批补发欠单（{back_q:.0f} 箱）",
        ),
    )

    ov = _refresh_aps_after_mutation(conn, factory=factory, horizon_days=14)
    append_audit(
        conn,
        actor=actor,
        action_type="人工分批交付与尾批滚结",
        target_obj=f"{mo_id} → {bo_mo_id}",
        before_val=f"整单 {old_qty:.0f} 箱",
        after_val=f"首批保发 {first_q:.0f} 箱 + 尾批 {bo_mo_id} ({back_q:.0f} 箱 · {bo_due})",
        approval_status="已生效",
        notes=note_txt,
    )
    return {
        "mo_id": mo_id,
        "first_batch_qty": first_q,
        "backorder_mo_id": bo_mo_id,
        "backorder_qty": back_q,
        "backorder_due_date": bo_due,
        "snapshot_id": snap_id,
        "overview": ov,
    }

def _build_closed_loop_meta(conn: sqlite3.Connection, items: list[dict[str, Any]]) -> dict[str, Any]:
    """为 aps_kpis._build_aps_v3_meta 提供红绿灯、产能、独立节拍、SKU子行与撤销栈聚合（零反向导入）。"""
    traffic_meta = enrich_aps_items_with_traffic_light(conn, items)
    line_capacities = get_line_capacities(conn, factory="all")
    sku_line_rates = get_sku_line_rates(conn)
    sku_rows_by_line = build_sku_rows_by_line(conn, items, sku_line_rates)
    undo_stack = get_undo_history(conn, limit=8)
    return {
        "traffic_meta": traffic_meta,
        "line_capacities": line_capacities,
        "sku_line_rates": sku_line_rates,
        "sku_rows_by_line": sku_rows_by_line,
        "undo_stack": undo_stack,
    }


from backend.app.core import hooks as _hooks

_hooks.register_hook("aps.evaluate_wo_kitting", evaluate_wo_kitting)
_hooks.register_hook("aps.build_closed_loop_meta", _build_closed_loop_meta)
