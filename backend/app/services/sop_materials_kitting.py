"""S&OP 物料 BOM 展开、齐套判定、替代料切换与物控缺料处置引擎。"""

from __future__ import annotations

import logging
import math
import sqlite3
import uuid
from collections import defaultdict
from datetime import date, timedelta
from typing import Any

from backend.app.db.adapter import table_exists
from backend.app.db.cache import bump_write_version
from backend.app.db.connection import append_audit, now_iso
from backend.app.db.repositories import inventory_repo, master_repo
from backend.app.services import aps, forecasting, planning_clocks

_LOG = logging.getLogger(__name__)

def _explode_bom_recursive(
    bom_by_parent: dict[str, list[dict[str, Any]]],
    parent_code: str,
    qty: float,
    *,
    max_depth: int = 10,
    _visited: set[str] | None = None,
) -> list[dict[str, Any]]:
    """多级 BOM 递归展开（支持 成品 -> 半成品 -> 原料/包材，带环路检测、负用量过滤与最大深度保护）。"""
    if qty <= 0 or max_depth <= 0:
        return []
    visited = set(_visited or ())
    if parent_code in visited:
        return []
    visited.add(parent_code)
    leaves: list[dict[str, Any]] = []
    for edge in bom_by_parent.get(parent_code, []):
        usage = float(edge.get("usage_per_unit") or 0.0)
        if usage <= 0:
            continue
        mid = str(edge["material_id"])
        if mid in visited:
            # 检测到 BOM 循环引用，安全截断防止死循环
            continue
        scrap = max(0.0, min(0.5, float(edge.get("scrap_rate") or 0.0)))
        child_qty = qty * usage * (1.0 + scrap)
        child_type = str(edge.get("child_type") or "raw")
        sub_edges = bom_by_parent.get(mid, [])
        if (child_type == "semi_finished" or sub_edges) and max_depth > 1:
            leaves.extend(
                _explode_bom_recursive(
                    bom_by_parent, mid, child_qty, max_depth=max_depth - 1, _visited=visited
                )
            )
        else:
            leaves.append({
                "material_id": mid,
                "material_name": str(edge.get("material_name") or mid),
                "unit": str(edge.get("unit") or ""),
                "req_qty": child_qty,
                "level": 11 - max_depth,
            })
    return leaves


def _load_bom_graph(conn: sqlite3.Connection) -> dict[str, list[dict[str, Any]]]:
    rows = conn.execute("SELECT * FROM bom_items ORDER BY sku_id, material_id").fetchall()
    by_parent: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for b in rows:
        d = dict(b)
        parent = str(d.get("parent_code") or "").strip() or str(d["sku_id"])
        by_parent[parent].append(d)
    return by_parent


def get_materials_and_kitting(
    conn: sqlite3.Connection,
    *,
    version: str | None = None,
    factory: str | None = None,
) -> dict[str, Any]:
    """多级 BOM 递归展开 + 齐套分配 + 成品 FEFO 保质期临期预警。"""
    weekly_demand = forecasting.get_three_layer_weekly_rows(conn, version=version, factory=factory)
    dem_ms: dict[tuple[str, str], float] = defaultdict(float)
    for row in weekly_demand:
        dem_ms[(row["month_key"], row["sku_id"])] += float(row["current_qty"])

    bom_by_parent = _load_bom_graph(conn)

    # 月度物料毛需求（多级 BOM 递归展开）
    mat_month_req: dict[tuple[str, str], float] = defaultdict(float)
    for (m, sid), qty in dem_ms.items():
        for leaf in _explode_bom_recursive(bom_by_parent, sid, qty):
            mat_month_req[(m, leaf["material_id"])] += leaf["req_qty"]

    # 按工单交期先后执行真实齐套分配：
    # 1) 保留安全库存底线（常规仅分配 max(0, on_hand - safety_stock)）；
    # 2) 在途仅当 eta_date <= due_date 时可用；
    # 3) BOM 物料在库存表缺失时严格判缺料（严禁 continue 当齐套）；
    # 4) 记录分时实际缺口 allocated_shortage 供 pw_gap 真实汇总。
    inv_rows = conn.execute("SELECT * FROM material_inventory ORDER BY material_id").fetchall()
    inv_state: dict[str, dict[str, Any]] = {}
    for r in inv_rows:
        mid = str(r["material_id"])
        oh = float(r["on_hand"] or 0.0)
        ss = float(r["safety_stock"] or 0.0)
        inv_state[mid] = {
            "material_id": mid,
            "material_name": str(r["material_name"]),
            "material_type": str(r["material_type"]),
            "unit": str(r["unit"]),
            "on_hand": oh,
            "safety_stock": ss,
            "in_transit": float(r["in_transit"] or 0.0),
            "eta_date": str(r["eta_date"] or ""),
            "lead_time_days": int(r["lead_time_days"] or 7),
            "supplier": str(r["supplier"]),
            "min_shelf_life_days": int(r["min_shelf_life_days"] or 90),
            "seed_plan_demand": float(r["plan_week_demand"] or 0.0),
            "rem_on_hand": max(0.0, oh - ss),
            "alloc_on_hand": oh,
            "bom_demand": 0.0,
            "safety_buffer": min(oh, ss),
            "rem_in_transit": float(r["in_transit"] or 0.0),
            "plan_week_demand": 0.0,
            "allocated_shortage": 0.0,
            "safety_stock_touched": False,
            "affected_mos": set(),
        }

    prio_rank = {"急": 0, "高": 1, "中": 2, "低": 3}
    wo_rows = conn.execute(
        "SELECT * FROM work_orders WHERE (? = 'all' OR factory_code = ?) ORDER BY due_date, mo_id",
        (factory or "all", factory or "all"),
    ).fetchall()
    wo_sorted = sorted(wo_rows, key=lambda r: (str(r["due_date"]), prio_rank.get(str(r["priority"]), 2), str(r["mo_id"])))

    work_order_kitting: list[dict[str, Any]] = []
    missing_ledger_materials: dict[str, dict[str, Any]] = {}
    for wo in wo_sorted:
        sid = str(wo["sku_id"])
        qty = float(wo["plan_qty"] or 0.0)
        due = str(wo["due_date"])
        shortages: list[str] = []
        total_req = 0.0
        total_gap = 0.0
        max_ratio = 0.0

        for leaf in _explode_bom_recursive(bom_by_parent, sid, qty):
            mid = leaf["material_id"]
            req = round(float(leaf["req_qty"]), 2)
            total_req += req
            st = inv_state.get(mid)
            if not st:
                # 缺失库存台账绝不静默当齐套，严格按 100% 缺料拦截并暴露缺口
                max_ratio = 1.0
                total_gap += req
                shortages.append(f"{leaf['material_name']}({mid}) 缺少库存台账，缺 {req:.0f}{leaf['unit']}")
                ml = missing_ledger_materials.setdefault(
                    mid,
                    {
                        "material_id": mid,
                        "material_name": str(leaf["material_name"]),
                        "unit": str(leaf["unit"]),
                        "plan_week_demand": 0.0,
                        "affected_mos": set(),
                    },
                )
                ml["plan_week_demand"] += req
                ml["affected_mos"].add(str(wo["mo_id"]))
                continue
            st["plan_week_demand"] += req
            st["bom_demand"] += req
            # 当前排产需求对应的受影响工单：按交期先后用现货 on_hand 真实冲抵（不预扣安全库存，安全库存只用于状态判定）
            take_alloc = min(st["alloc_on_hand"], req)
            st["alloc_on_hand"] -= take_alloc
            if req - take_alloc > 1e-6:
                st["affected_mos"].add(str(wo["mo_id"]))
            # 齐套判定仍保留安全库存红线（不动用安全库存）
            take_oh = min(st["rem_on_hand"], req)
            st["rem_on_hand"] -= take_oh
            rem = req - take_oh
            # 若在途到货日 <= 交期，可继续使用在途
            if rem > 0 and st["rem_in_transit"] > 0 and st["eta_date"] and st["eta_date"] <= due:
                take_tr = min(st["rem_in_transit"], rem)
                st["rem_in_transit"] -= take_tr
                rem -= take_tr
            if rem > 1e-6:
                st["allocated_shortage"] += rem
                st["affected_mos"].add(str(wo["mo_id"]))
                if st["safety_buffer"] > 0:
                    st["safety_stock_touched"] = True
                ratio = rem / max(req, 1e-6)
                max_ratio = max(max_ratio, ratio)
                total_gap += rem
                eta_hint = f"（在途 {st['eta_date']} 到货）" if st["eta_date"] else ""
                ss_hint = "（不动用安全库存红线）" if st["safety_stock"] > 0 else ""
                shortages.append(f"{st['material_name']} 缺 {rem:.0f}{st['unit']}{eta_hint}{ss_hint}")

        computed_status = "缺料" if max_ratio > 0.20 else ("部分齐套" if total_gap > 0 else "齐套")
        work_order_kitting.append({
            "mo_id": str(wo["mo_id"]),
            "sku_id": sid,
            "sku_name": str(wo["sku_name"]),
            "line_code": str(wo["line_code"]),
            "due_date": due,
            "plan_qty": qty,
            "kitting_status": str(wo["kitting_status"]),
            "computed_kitting_status": computed_status,
            "max_gap_ratio_pct": round(max_ratio * 100.0, 1),
            "shortage_detail": "；".join(shortages) if shortages else str(wo["shortage_detail"] or "—"),
        })

    # 动态聚焦峰值需求月（替代写死 2027-01）
    month_totals: dict[str, float] = defaultdict(float)
    for (m_k, _), req_v in mat_month_req.items():
        month_totals[m_k] += req_v
    peak_month = max(month_totals.items(), key=lambda x: x[1])[0] if month_totals else ""

    materials_summary: list[dict[str, Any]] = []
    for mid, st in inv_state.items():
        # 排产需求以 ERP 计划周需求快照为准（与 /aps 工单口径同源）；缺失时退回 BOM 展开值
        pw_dem = round(st["seed_plan_demand"] if st["seed_plan_demand"] > 0 else st["bom_demand"], 1)
        # 硬缺口严格 = max(0, 排产需求 - 现货)，绝不把「未扣 on_hand 的需求」直接当缺口，也不预扣安全库存
        pw_gap = round(max(0.0, pw_dem - st["on_hand"]), 1)
        usable_total = max(0.0, st["on_hand"] - st["safety_stock"]) + st["in_transit"]
        jan_dem = round(mat_month_req.get((peak_month, mid), 0.0), 1) if peak_month else 0.0
        jan_gap = max(0.0, round(jan_dem - usable_total, 1))
        if pw_gap > 0:
            # 红标：现货已不够本周排产，真缺料
            status = "缺料"
        elif st["on_hand"] < st["safety_stock"] or (st["on_hand"] - pw_dem) < st["safety_stock"]:
            # 橙标：能排上，但吃掉后水位已贴近/低于安全库存红线
            status = "触及安全库存"
        else:
            status = "充足"
        materials_summary.append({
            "material_id": mid,
            "material_name": st["material_name"],
            "material_type": st["material_type"],
            "unit": st["unit"],
            "supplier": st["supplier"],
            "lead_time_days": st["lead_time_days"],
            "min_shelf_life_days": st["min_shelf_life_days"],
            "on_hand": st["on_hand"],
            "safety_stock": st["safety_stock"],
            "usable_on_hand": round(max(0.0, st["on_hand"] - st["safety_stock"]), 1),
            "in_transit": st["in_transit"],
            "eta_date": st["eta_date"] or "—",
            "focus_month": peak_month,
            "plan_week_demand": pw_dem,
            "bom_demand": round(st["bom_demand"], 1),
            "plan_week_gap": pw_gap,
            "affected_mo": sorted(st["affected_mos"]),
            "jan_demand": jan_dem,
            "jan_gap": jan_gap,
            "status": status,
        })

    fg_rows = conn.execute(
        """
        SELECT fg.*, s.category, s.main_line, s.factory_code, s.unit, s.shelf_life_days
        FROM finished_goods_inventory fg
        JOIN skus s ON s.sku_id = fg.sku_id
        WHERE (? = 'all' OR s.factory_code = ?)
        ORDER BY fg.coverage_weeks ASC
        """,
        (factory or "all", factory or "all"),
    ).fetchall()
    fg_list = []
    fefo_warning_cnt = 0
    for r in fg_rows:
        cov_wk = float(r["coverage_weeks"] or 0.0)
        cov_days = round(cov_wk * 7.0, 1)
        shelf_life = int(r["shelf_life_days"] or 180)
        life_usage_pct = round((cov_days / max(shelf_life, 1)) * 100.0, 1)
        if life_usage_pct >= 60.0:
            fefo_status = "临期风险"
            fefo_warning_cnt += 1
        elif life_usage_pct >= 40.0:
            fefo_status = "效期关注"
        else:
            fefo_status = "效期安全"
        on_hand = float(r["on_hand"] or 0.0)
        safety = float(r["safety_stock"] or 0.0)
        if on_hand < safety:
            alert_type = "shortage"
            suggestion = f"低于安全库存 {safety - on_hand:,.0f}，建议补排或紧急采购"
        elif life_usage_pct >= 60.0:
            alert_type = "expiry"
            suggestion = f"库存已吃掉保质期 {life_usage_pct:.0f}%，建议优先出货或促销"
        else:
            alert_type = "ok"
            suggestion = "水位正常，按计划生产"
        fg_list.append({
            "sku_id": str(r["sku_id"]),
            "sku_name": str(r["sku_name"]),
            "category": str(r["category"]),
            "main_line": str(r["main_line"]),
            "unit": str(r["unit"]),
            "on_hand": on_hand,
            "in_transit": float(r["in_transit"]),
            "safety_stock": safety,
            "avg_wk_demand": float(r["avg_wk_demand"]),
            "coverage_weeks": cov_wk,
            "coverage_days": cov_days,
            "shelf_life_days": shelf_life,
            "life_usage_pct": life_usage_pct,
            "fefo_status": fefo_status,
            "status": str(r["status"]),
            "alert_type": alert_type,
            "suggestion": suggestion,
        })

    return {
        "materials": materials_summary,
        "work_order_kitting": work_order_kitting,
        "finished_goods": fg_list,
        "fefo_warning_count": fefo_warning_cnt,
    }


def generate_procurement_requisitions(
    conn: sqlite3.Connection,
    *,
    version: str | None = None,
    factory: str | None = None,
) -> dict[str, Any]:
    """根据多级 BOM 净需求、现有+在途、安全库存、供应商交期(Lead Time)与起订量(MOQ)自动生成采购紧急请购单。"""
    mat_data = get_materials_and_kitting(conn, version=version, factory=factory)
    week_start = aps._resolve_plan_week_start(conn)
    ent = conn.execute("SELECT as_of_date FROM enterprise_config WHERE id = 1").fetchone()
    try:
        today_d = date.fromisoformat(str(ent["as_of_date"])[:10]) if (ent and ent["as_of_date"]) else week_start
    except ValueError:
        today_d = week_start

    moq_map = {
        str(r["material_id"]): float(r["moq"] or 100.0)
        for r in conn.execute("SELECT material_id, moq FROM material_inventory").fetchall()
    }
    requisitions: list[dict[str, Any]] = []
    for m in mat_data["materials"]:
        mid = m["material_id"]
        target_need = float(m["plan_week_demand"]) + float(m["safety_stock"])
        supply = float(m["on_hand"]) + float(m["in_transit"])
        net_shortage = round(max(0.0, target_need - supply), 1)
        jan_gap = float(m.get("jan_gap") or 0.0)
        if net_shortage <= 0 and jan_gap <= 0:
            continue
        base_qty = net_shortage if net_shortage > 0 else round(jan_gap * 0.4, 1)
        moq = max(1.0, moq_map.get(mid, 100.0))
        order_qty = float(math.ceil(base_qty / moq) * moq) if base_qty > 0 else 0.0
        lead_days = int(m.get("lead_time_days") or 7)
        need_date = week_start if net_shortage > 0 else (week_start + timedelta(days=14))
        raw_latest_order_dt = need_date - timedelta(days=lead_days)
        days_left = (raw_latest_order_dt - today_d).days
        latest_order_dt = max(today_d, raw_latest_order_dt)
        if days_left < 0 or float(m["plan_week_gap"]) > 0:
            urgency = "立即加急下单（已超前置期）" if days_left < 0 else "紧急催料"
            advice = (
                f"原定最晚下单日 {raw_latest_order_dt.isoformat()} 已超期 {abs(days_left)} 天，须立刻联系 {m['supplier']} 加急插单或走加急物流"
                if days_left < 0
                else f"本周存在直接缺口，须立刻联系 {m['supplier']} 紧急催料或走加急物流"
            )
        elif days_left <= 3:
            urgency = "本周必下"
            advice = f"距最晚下单日仅剩 {days_left} 天，建议今日下发采购单"
        else:
            urgency = "常规请购"
            advice = f"按交期 {lead_days} 天提前锁料，保障下月旺季齐套"
        requisitions.append({
            "req_id": f"PR-{mid}",
            "material_id": mid,
            "material_name": m["material_name"],
            "material_type": m["material_type"],
            "unit": m["unit"],
            "supplier": m["supplier"],
            "lead_time_days": lead_days,
            "moq": moq,
            "on_hand": m["on_hand"],
            "in_transit": m["in_transit"],
            "safety_stock": m["safety_stock"],
            "plan_week_demand": m["plan_week_demand"],
            "net_shortage": net_shortage,
            "suggested_order_qty": order_qty,
            "need_by_date": need_date.isoformat(),
            "latest_order_date": latest_order_dt.isoformat(),
            "urgency": urgency,
            "advice": advice,
        })

    urgency_rank = {"立即加急下单（已超前置期）": 0, "紧急催料": 0, "本周必下": 1, "常规请购": 2}
    requisitions.sort(key=lambda x: (urgency_rank.get(x["urgency"], 9), -x["net_shortage"], x["material_id"]))
    return {
        "as_of_date": today_d.isoformat(),
        "total_requisitions": len(requisitions),
        "urgent_count": sum(1 for x in requisitions if x["urgency"] in ("紧急催料", "立即加急下单（已超前置期）")),
        "this_week_count": sum(1 for x in requisitions if x["urgency"] == "本周必下"),
        "items": requisitions,
    }


def _ensure_material_override_table(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS material_safety_overrides (
            material_id TEXT PRIMARY KEY,
            orig_safety_stock REAL NOT NULL DEFAULT 0.0,
            relax_pct REAL NOT NULL DEFAULT 0.0,
            expedited_eta_date TEXT NOT NULL DEFAULT '',
            reason TEXT NOT NULL DEFAULT '',
            actor TEXT NOT NULL DEFAULT '',
            updated_at TEXT NOT NULL DEFAULT ''
        )
        """
    )


def get_materials_v3(
    conn: sqlite3.Connection,
    *,
    version: str | None = None,
    factory: str | None = None,
) -> dict[str, Any]:
    """V3.0 原材料与包材齐套视图（带写版本号感知缓存）。"""
    from backend.app.db.cache import cached_read

    fac = (factory or "all").strip() or "all"
    return cached_read(
        conn,
        "sop:materials_v3",
        (str(version or ""), fac),
        lambda: _get_materials_v3_uncached(conn, version=version, factory=factory),
        ttl_sec=180.0,
    )


def _get_materials_v3_uncached(
    conn: sqlite3.Connection,
    *,
    version: str | None = None,
    factory: str | None = None,
) -> dict[str, Any]:
    """V3.0 原材料与包材齐套视图：含在途 PO ETA、已审批替代料实时重算与 WP-05 真相层叠加。"""
    from backend.app.services import inventory_truth

    # WP-D3: 读路径禁止偷写演示种子
    _ensure_material_override_table(conn)
    fac = (factory or "all").strip() or "all"
    base = get_materials_and_kitting(conn, version=version, factory=fac)
    raw_materials = base.get("materials", [])
    work_orders = base.get("work_order_kitting", [])

    truth = inventory_truth.evaluate_wo_kitting(conn, factory=fac)
    truth_by_mid = {str(m["material_id"]): m for m in (truth.get("materials") or [])}
    truth_summary_raw = dict(truth.get("summary") or {})
    qms_mos_by_mid: dict[str, set[str]] = defaultdict(set)
    for two in (truth.get("work_orders") or []):
        if two.get("qms_blocked"):
            tmo = str(two.get("mo_id") or "")
            for hit in (two.get("qms_hits") or []):
                hit_mid = str(hit).split(" ", 1)[0].strip()
                if hit_mid and tmo:
                    qms_mos_by_mid[hit_mid].add(tmo)

    if fac != "all":
        raw_materials = [
            m for m in raw_materials
            if float(m.get("bom_demand") or 0.0) > 0.0
            or bool(m.get("affected_mo"))
            or bool(qms_mos_by_mid.get(str(m["material_id"])))
        ]

    alt_rows = conn.execute("SELECT * FROM material_alternates").fetchall()
    alt_by_mid = {str(r["material_id"]): dict(r) for r in alt_rows}
    ov_rows = conn.execute("SELECT * FROM material_safety_overrides").fetchall()
    ov_by_mid = {str(r["material_id"]): dict(r) for r in ov_rows}

    # v14.19 SSOT: 统一全站齐套率按「100% 完全齐套」计算，部分齐套与缺料均不计入完全齐套（与库存页/总览 100% 同源）
    real_blocked_mos = {
        str(w["mo_id"])
        for w in work_orders
        if str(w.get("kitting_status") or "") in ("缺料", "部分齐套")
    }
    all_wo_ids = {str(w["mo_id"]) for w in work_orders}
    wo_detail_by_id = {str(w["mo_id"]): str(w.get("shortage_detail") or "") for w in work_orders}
    wo_due_by_id = {str(w["mo_id"]): str(w.get("due_date") or "") for w in work_orders}

    total_wo = max(1, len(work_orders))
    blocked_mos_raw: set[str] = set(real_blocked_mos)
    released_mos_all: set[str] = set()
    active_alt_count = 0
    total_alt_avail = 0.0

    enriched: list[dict[str, Any]] = []
    for m in raw_materials:
        mid = str(m["material_id"])
        mname = str(m.get("material_name") or mid)
        on_hand = float(m.get("on_hand") or 0.0)
        in_transit = float(m.get("in_transit") or 0.0)
        if fac != "all":
            demand = float(m.get("bom_demand") or 0.0)
            raw_gap = round(max(0.0, demand - on_hand), 1)
        else:
            # 数学单调性保证：全厂需求 ≥ 各分厂 BOM 需求之和，杜绝单厂缺料物料数反超全厂
            demand = max(float(m.get("plan_week_demand") or 0.0), float(m.get("bom_demand") or 0.0))
            raw_gap = round(max(0.0, demand - on_hand), 1)
        affected_all = [str(x) for x in (m.get("affected_mo") or [])]
        # 该物料相关的受阻工单全集（按缺料明细点名，不限当前状态，确保启用替代料后释放数真实可追溯）
        candidates_for_mat = [
            mo for mo in all_wo_ids
            if mo in affected_all
            or (mname and mname in wo_detail_by_id.get(mo, ""))
            or (mid and mid in wo_detail_by_id.get(mo, ""))
        ]
        blocked_for_mat = [mo for mo in candidates_for_mat if mo in real_blocked_mos]
        affected_mo = blocked_for_mat if blocked_for_mat else candidates_for_mat[:3]

        alt = alt_by_mid.get(mid)
        alt_obj: dict[str, Any] | None = None
        effective_gap = raw_gap
        if alt:
            alt_avail = float(alt["available_qty"] or 0.0)
            ratio = max(0.1, float(alt["conversion_ratio"] or 1.0))
            is_enabled = bool(int(alt["is_enabled"] or 0))
            total_alt_avail += alt_avail
            coverable = round(alt_avail * ratio, 1)
            gap_need = max(0.0, raw_gap)
            can_cover = coverable > 0 and (gap_need == 0 or coverable >= gap_need)
            releasable_mos = candidates_for_mat if can_cover else []
            can_release = len(releasable_mos)
            if is_enabled:
                active_alt_count += 1
                effective_gap = round(max(0.0, raw_gap - coverable), 1) if raw_gap > 0 else 0.0
                if can_cover and releasable_mos:
                    released_mos_all.update(releasable_mos)
            alt_obj = {
                "alt_material_id": str(alt["alt_material_id"]),
                "alt_material_name": str(alt["alt_material_name"]),
                "supplier": str(alt["supplier"]),
                "available_qty": alt_avail,
                "unit": str(alt["unit"]),
                "cost_delta_pct": float(alt["cost_delta_pct"] or 0.0),
                "is_enabled": is_enabled,
                "approved_by": str(alt["approved_by"]),
                "can_release_count": can_release,
            }

        # 物控人工处置（放宽安全垫 / 催料提前 ETA）真实纳入 effective_gap 抵扣
        ov = ov_by_mid.get(mid)
        override_credit = 0.0
        if ov is not None:
            relaxed_credit = max(0.0, float(ov.get("orig_safety_stock") or 0.0) - float(m.get("safety_stock") or 0.0))
            exp_eta = str(ov.get("expedited_eta_date") or "").strip()
            target_dues = [wo_due_by_id[mo] for mo in candidates_for_mat if wo_due_by_id.get(mo)]
            earliest_due = min(target_dues) if target_dues else ""
            eta_credit = in_transit if (exp_eta and in_transit > 0 and (not earliest_due or exp_eta <= earliest_due)) else 0.0
            override_credit = round(relaxed_credit + eta_credit, 1)
            if override_credit > 0:
                effective_gap = round(max(0.0, effective_gap - override_credit), 1)
                if effective_gap <= 1e-6 and candidates_for_mat and (raw_gap > 0 or blocked_for_mat):
                    released_mos_all.update(candidates_for_mat)

        kitting_pct = 100.0 if demand <= 0 else round(max(0.0, min(100.0, (demand - effective_gap) / demand * 100.0)), 1)
        if effective_gap > 0:
            eff_status = "缺料"
        elif alt_obj and alt_obj["is_enabled"] and (raw_gap > 0 or blocked_for_mat):
            eff_status = "替代料已齐套"
        elif ov is not None and override_credit > 0 and (raw_gap > 0 or blocked_for_mat):
            eff_status = "物控已处置"
        elif on_hand < float(m.get("safety_stock") or 0.0):
            eff_status = "低于安全库存"
        else:
            eff_status = "齐套充足"

        # WP-05 真相层字段（增量字段，不破坏 legacy blocked_wo_count / kitting_rate_pct 黄金口径）
        tm = truth_by_mid.get(mid) or {}
        usable_onhand = round(float(tm.get("usable_onhand", on_hand)), 1)
        qms_quarantined_qty = round(float(tm.get("quarantined_qty") or 0.0), 1)
        valid_in_transit = round(float(tm.get("valid_in_transit") or 0.0), 1)
        qms_blocked_mos = sorted(qms_mos_by_mid.get(mid, set()))

        tm_raw_gap, base_true_gap = round(max(0.0, demand - usable_onhand), 1), round(max(0.0, demand - usable_onhand - valid_in_transit), 1)
        ss_val, projected_ending_stock = float(m.get("safety_stock") or 0.0), round(usable_onhand + valid_in_transit - demand, 1)
        in_transit_covers_week_demand = bool(tm_raw_gap > 0 and base_true_gap == 0.0 and valid_in_transit > 0)

        alt_credit = 0.0
        if alt_obj and alt_obj["is_enabled"]:
            alt_rec = alt_by_mid.get(mid)
            if alt_rec:
                alt_credit = float(alt_rec["available_qty"] or 0.0) * max(0.1, float(alt_rec["conversion_ratio"] or 1.0))
        true_effective_gap = round(max(0.0, base_true_gap - alt_credit - override_credit), 1)

        if qms_quarantined_qty > 0 and (true_effective_gap > 0 or qms_blocked_mos):
            truth_status = "质检隔离拦截"
        elif true_effective_gap > 0:
            truth_status = "真缺料"
        elif alt_obj and alt_obj["is_enabled"] and (raw_gap > 0 or blocked_for_mat):
            truth_status = "替代料已齐套"
        elif ov is not None and override_credit > 0 and (raw_gap > 0 or blocked_for_mat):
            truth_status = "物控已处置"
        elif projected_ending_stock < ss_val:
            truth_status = "低于安全库存"
        elif (usable_onhand - demand) < ss_val and projected_ending_stock >= ss_val and valid_in_transit > 0:
            truth_status = "在途已覆盖"
        else:
            truth_status = "齐套充足"
        in_transit_covered = truth_status == "在途已覆盖"

        enriched.append(
            {
                "material_id": mid,
                "material_name": mname,
                "material_type": str(m.get("material_type") or "原料"),
                "unit": str(m.get("unit") or "kg"),
                "supplier": str(m.get("supplier") or "—"),
                "lead_time_days": int(m.get("lead_time_days") or 7),
                "on_hand": on_hand,
                "usable_onhand": usable_onhand,
                "qms_quarantined_qty": qms_quarantined_qty,
                "safety_stock": float(m.get("safety_stock") or 0.0),
                "in_transit": in_transit,
                "in_transit_covered": in_transit_covered,
                "in_transit_covers_week_demand": in_transit_covers_week_demand,
                "projected_ending_stock": projected_ending_stock,
                "eta_date": str(m.get("eta_date") or ""),
                "plan_week_demand": demand,
                "raw_gap": raw_gap,
                "effective_gap": effective_gap,
                "true_effective_gap": true_effective_gap,
                "override_credit": override_credit,
                "override_active": bool(ov is not None and override_credit > 0),
                "kitting_pct": kitting_pct,
                "status": eff_status,
                "truth_status": truth_status,
                "affected_mo": affected_mo,
                "qms_blocked_mos": qms_blocked_mos,
                "alternate": alt_obj,
            }
        )

    blocked_mos_raw = set(real_blocked_mos) | set(released_mos_all)
    blocked_mos_eff = blocked_mos_raw - released_mos_all
    _truth_rank = {
        "质检隔离拦截": 0,
        "真缺料": 1,
        "在途已覆盖": 2,
        "替代料已齐套": 3,
        "物控已处置": 4,
        "低于安全库存": 5,
        "齐套充足": 6,
    }
    enriched.sort(
        key=lambda x: (
            _truth_rank.get(str(x["truth_status"]), 6),
            -float(x["true_effective_gap"]),
            -float(x["effective_gap"]),
            -float(x["raw_gap"]),
        )
    )
    shortage_cnt = sum(1 for x in enriched if x["status"] == "缺料")
    true_shortage_cnt = sum(
        1 for x in enriched
        if x["truth_status"] in ("真缺料", "质检隔离拦截") and float(x["true_effective_gap"]) > 0
    )
    in_transit_cov_cnt = sum(1 for x in enriched if x["truth_status"] == "在途已覆盖")
    kitting_rate = round(max(0.0, (total_wo - len(blocked_mos_eff)) / total_wo * 100.0), 1)
    base_kitting_rate = round(max(0.0, (total_wo - len(blocked_mos_raw)) / total_wo * 100.0), 1)

    return {
        "kpis": {
            "kitting_rate_pct": kitting_rate,
            "base_kitting_rate_pct": base_kitting_rate,
            "kitting_delta_pct": round(kitting_rate - base_kitting_rate, 1),
            "shortage_material_count": shortage_cnt,
            "blocked_wo_count": len(blocked_mos_eff),
            "released_wo_count": len(released_mos_all),
            "active_alternate_count": active_alt_count,
            "total_alt_available_qty": round(total_alt_avail, 0),
            "total_work_orders": total_wo,
            "kitting_reconciliation": {
                "gross_shortage_materials": shortage_cnt,
                "in_transit_covered_materials": in_transit_cov_cnt,
                "net_true_shortage_materials": true_shortage_cnt,
                "qms_hold_blocked_mos": int(truth_summary_raw.get("qms_blocked_mo_count") or 0),
                "bom_blocked_mos": len(blocked_mos_eff),
                "one_line_summary": (
                    f"毛缺口 {shortage_cnt} 项（{in_transit_cov_cnt} 项在途覆盖，净真缺料 {true_shortage_cnt} 项）；"
                    f"质检待放行 {int(truth_summary_raw.get('qms_blocked_mo_count') or 0)} 单，BOM 阻塞 {len(blocked_mos_eff)} 单"
                ),
            },
            "truth_summary": {
                "true_shortage_count": true_shortage_cnt,
                "in_transit_covered_count": in_transit_cov_cnt,
                "qms_blocked_mo_count": int(truth_summary_raw.get("qms_blocked_mo_count") or 0),
                "qms_blocked_mos": list(truth_summary_raw.get("qms_blocked_mos") or []),
                "fefo_enabled": bool(truth_summary_raw.get("fefo_enabled", True)),
            },
        },
        "materials": enriched,
        "updated_at": now_iso(),
    }


def _refresh_work_orders_kitting(
    conn: sqlite3.Connection,
    mo_ids: list[str],
    *,
    note_tag: str = "",
) -> dict[str, str]:
    """按 KB-010 单一权威评估逐单重算齐套态并写回，禁止直接 SET kitting_status='齐套' 绕过 BOM/库存校验。"""
    from backend.app.core import hooks

    status_by_mo: dict[str, str] = {}
    for mid in dict.fromkeys(str(x) for x in mo_ids if x):
        wr = conn.execute(
            "SELECT mo_id, sku_id, plan_qty, due_date, notes FROM work_orders WHERE mo_id = ?",
            (mid,),
        ).fetchone()
        if wr is None:
            continue
        kit = hooks.call_hook(
            "aps.evaluate_wo_kitting",
            conn,
            str(wr["sku_id"]),
            float(wr["plan_qty"] or 0.0),
            exclude_mo_id=mid,
            due_date=str(wr["due_date"] or "")[:10],
        )
        notes = str(wr["notes"] or "")
        if note_tag and note_tag not in notes:
            notes = (notes + " " + note_tag).strip()
        from backend.app.db.repositories import work_order_repo
        work_order_repo.update_work_order_fields(
            conn,
            mid,
            {
                "kitting_status": str(kit["kitting_status"]),
                "shortage_detail": str(kit["shortage_detail"]),
                "mat_demand_total": round(float(kit["mat_demand_total"]), 2),
                "mat_gap_total": round(float(kit["mat_gap_total"]), 2),
                "max_gap_ratio": round(float(kit["max_gap_ratio"]), 3),
                "notes": notes,
            },
        )
        status_by_mo[mid] = str(kit["kitting_status"])
    return status_by_mo


def toggle_material_alternate(
    conn: sqlite3.Connection,
    material_id: str,
    *,
    enabled: bool,
    actor: str = "计划员",
) -> dict[str, Any]:
    """一键启用/撤销已审批替代料，记录审计日志并返回实时重算后的齐套状态。"""
    # WP-D3: 读路径禁止偷写演示种子
    row = conn.execute("SELECT * FROM material_alternates WHERE material_id = ?", (material_id,)).fetchone()
    if row is None:
        raise ValueError(f"物料 {material_id} 暂无已审批替代料方案")
    ts = now_iso()
    from backend.app.db.repositories import mfg_engineering_repo
    mfg_engineering_repo.set_material_alternate_enabled(conn, material_id, enabled=enabled, updated_at=ts)
    # 联动重算受该原料阻塞工单的齐套状态（权威 BOM/库存评估，绝不硬编码齐套），并清除 APS 缓存
    try:
        m_row = conn.execute("SELECT material_name FROM material_inventory WHERE material_id = ?", (material_id,)).fetchone()
        m_name = str(m_row["material_name"]) if m_row else ""
        alt_tag = f"[已启用替代料:{material_id}]"
        if enabled:
            affected = [
                str(r["mo_id"])
                for r in conn.execute(
                    """
                    SELECT w.mo_id FROM work_orders w
                    WHERE w.kitting_status IN ('缺料', '部分齐套')
                      AND (
                        w.shortage_detail LIKE ? OR w.shortage_detail LIKE ? OR w.shortage_detail LIKE ?
                        OR EXISTS (SELECT 1 FROM bom_items b WHERE b.sku_id = w.sku_id AND b.material_id = ?)
                      )
                    """,
                    (f"%{m_name}%", f"%{material_id}%", f"%{row['alt_material_name']}%", material_id),
                ).fetchall()
            ]
            _refresh_work_orders_kitting(conn, affected, note_tag=f"[已启用替代料] {alt_tag}")
        else:
            affected = [
                str(r["mo_id"])
                for r in conn.execute(
                    """
                    SELECT w.mo_id FROM work_orders w
                    WHERE (w.notes LIKE ? OR w.notes LIKE '%[已启用替代料]%')
                      AND (
                        w.shortage_detail LIKE ? OR w.shortage_detail LIKE ?
                        OR EXISTS (SELECT 1 FROM bom_items b WHERE b.sku_id = w.sku_id AND b.material_id = ?)
                      )
                    """,
                    (f"%{alt_tag}%", f"%{m_name}%", f"%{material_id}%", material_id),
                ).fetchall()
            ]
            for mid in affected:
                cur_n = str((conn.execute("SELECT notes FROM work_orders WHERE mo_id = ?", (mid,)).fetchone() or {"notes": ""})["notes"] or "")
                cleaned = cur_n.replace(alt_tag, "").replace("[已启用替代料]", "").strip()
                from backend.app.db.repositories import work_order_repo
                work_order_repo.update_work_order_fields(conn, mid, {"notes": cleaned})
            _refresh_work_orders_kitting(conn, affected)
        from backend.app.db.repositories.aps_schedule_repo import invalidate_active_schedule
        invalidate_active_schedule(conn, reason="sop.py")
        from backend.app.db.cache import bump_write_version
        bump_write_version(conn)
    except Exception as exc:
        _LOG.warning("toggle_material_alternate cache/kitting refresh failed: %s", exc)
    append_audit(
        conn,
        actor=actor,
        action_type="替代料启用切换",
        target_obj=f"{material_id} -> {row['alt_material_id']}",
        before_val="已启用" if int(row["is_enabled"]) else "未启用",
        after_val="已启用" if enabled else "未启用",
        approval_status="已生效",
        notes=f"{'启用' if enabled else '撤销'}替代料 {row['alt_material_name']}",
    )
    return get_materials_v3(conn)


def override_material_safety_or_eta(
    conn: sqlite3.Connection, *, material_id: str, relax_safety_pct: float = 0.0,
    new_eta_date: str = "", reason: str = "", factory: str = "all", actor: str = "物控专员",
) -> dict[str, Any]:
    """人工处置缺料：支持临时放宽原料安全库存缓冲或催料更新到货 ETA，并同步重算工单齐套与 APS 排程。"""
    from backend.app.services import aps, snapshots

    mid = material_id.strip().upper()
    mrow = conn.execute("SELECT * FROM material_inventory WHERE material_id = ?", (mid,)).fetchone()
    if mrow is None:
        raise ValueError(f"未找到物料 {mid}")

    if relax_safety_pct < 0.0 or relax_safety_pct > 80.0:
        raise ValueError("临时放宽安全垫比例须在 0% ~ 80% 之间")
    _ensure_material_override_table(conn)
    old_ss = float(mrow["safety_stock"] or 0.0)
    old_eta = str(mrow["eta_date"] or "")
    m_name = str(mrow["material_name"] or mid)
    prev_ov = conn.execute("SELECT * FROM material_safety_overrides WHERE material_id = ?", (mid,)).fetchone()
    orig_ss = float(prev_ov["orig_safety_stock"]) if prev_ov is not None else old_ss
    prev_exp_eta = str(prev_ov["expedited_eta_date"] or "") if prev_ov is not None else ""

    snap_id = snapshots.create_snapshot(
        conn,
        domain="aps",
        action_label=f"物控人工处置缺料：{mid}",
        target_ref=mid,
        actor=actor,
    )
    relax_clamped = max(0.0, min(80.0, float(relax_safety_pct or 0.0)))
    new_ss = round(old_ss * max(0.0, 1.0 - relax_clamped / 100.0), 1) if relax_clamped > 0 else old_ss
    eff_eta = new_eta_date.strip()[:10] if new_eta_date.strip() else old_eta
    exp_eta_record = new_eta_date.strip()[:10] if new_eta_date.strip() else prev_exp_eta
    ts = now_iso()
    inventory_repo.update_material_fields(conn, mid, {"safety_stock": new_ss, "eta_date": eff_eta})
    conn.execute(
        """
        INSERT INTO material_safety_overrides
        (material_id, orig_safety_stock, relax_pct, expedited_eta_date, reason, actor, updated_at)
        VALUES (?,?,?,?,?,?,?)
        ON CONFLICT(material_id) DO UPDATE SET
            relax_pct=excluded.relax_pct,
            expedited_eta_date=excluded.expedited_eta_date,
            reason=excluded.reason,
            actor=excluded.actor,
            updated_at=excluded.updated_at
        """,
        (mid, orig_ss, relax_clamped, exp_eta_record, reason or "物控催料/放宽安全垫", actor, ts),
    )
    # 真实重算该物料 effective_gap；若缺口归零则按权威齐套评估重算对应工单，如实释放或保留缺料
    pre_mat = get_materials_v3(conn, factory=factory)
    m_after = next((x for x in pre_mat.get("materials", []) if str(x["material_id"]) == mid), None)
    released_wos: list[str] = []
    if m_after is not None and float(m_after.get("effective_gap") or 0.0) <= 1e-6:
        aff_mos = [str(mo) for mo in (m_after.get("affected_mo") or []) if mo]
        if aff_mos:
            ph = ",".join("?" for _ in aff_mos)
            for wr in conn.execute(
                f"SELECT mo_id FROM work_orders WHERE mo_id IN ({ph}) AND kitting_status IN ('缺料', '部分齐套')",
                aff_mos,
            ).fetchall():
                if str(wr["mo_id"]) not in aff_mos:
                    aff_mos.append(str(wr["mo_id"]))
        for wr in conn.execute(
            "SELECT mo_id FROM work_orders WHERE kitting_status IN ('缺料', '部分齐套') "
            "AND (shortage_detail LIKE ? OR shortage_detail LIKE ?)",
            (f"%{m_name}%", f"%{mid}%"),
        ).fetchall():
            if str(wr["mo_id"]) not in aff_mos:
                aff_mos.append(str(wr["mo_id"]))
        if aff_mos:
            status_map = _refresh_work_orders_kitting(conn, aff_mos, note_tag="[物控处置齐套]")
            released_wos = [mo for mo, st in status_map.items() if st == "齐套"]
    from backend.app.db.repositories.aps_schedule_repo import invalidate_active_schedule
    invalidate_active_schedule(conn, reason="sop.py")
    bump_write_version(conn)
    try:
        aps.recompute_aps_v3(conn, factory=factory, horizon_days=14, actor=actor, mode="keep_locked", take_snapshot=False)
    except Exception:
        aps.get_aps_overview(conn, factory=factory, plan_id="方案C", horizon_days=14)
    append_audit(
        conn,
        actor=actor,
        action_type="物控人工处置原料安全库存/ETA",
        target_obj=mid,
        before_val=f"安全库存 {old_ss:g} · ETA {old_eta or '无'}",
        after_val=f"安全库存 {new_ss:g} · ETA {eff_eta or '无'}" + (f" · 释放工单 {len(released_wos)} 笔" if released_wos else ""),
        approval_status="已生效",
        notes=reason or f"快照 {snap_id}",
    )
    return {
        "material_id": mid,
        "new_safety_stock": new_ss,
        "new_eta_date": eff_eta,
        "released_work_orders": released_wos,
        "snapshot_id": snap_id,
        "materials": get_materials_v3(conn, factory=factory),
    }
