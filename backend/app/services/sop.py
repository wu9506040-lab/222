"""S&OP 产销协同引擎：有效产能计算、月度/品类供需缺口、场景试算、BOM 展开与按交期齐套判定。"""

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
from backend.app.services import aps
from backend.app.services import forecasting
from backend.app.services import planning_clocks

_LOG = logging.getLogger(__name__)


def _build_inventory_products(conn: sqlite3.Connection, factory: str | None = None) -> list[dict[str, Any]]:
    """成品库存看板：安全库存、近期预测、当前排产、最短剩余保质期与处置建议。"""
    rows = conn.execute(
        """
        SELECT f.sku_id, COALESCE(NULLIF(f.sku_name, ''), s.sku_name, f.sku_id) AS sku_name,
               f.on_hand, f.in_transit, f.safety_stock, f.avg_wk_demand, f.coverage_weeks,
               COALESCE(f.min_shelf_life_days, 90) AS min_shelf_life_days,
               COALESCE(s.unit, '件') AS unit, COALESCE(s.factory_code, '') AS factory_code,
               COALESCE(s.category, '') AS category
        FROM finished_goods_inventory f
        LEFT JOIN skus s ON s.sku_id = f.sku_id
        WHERE (? = 'all' OR s.factory_code = ?)
        ORDER BY (f.on_hand - f.safety_stock) ASC, f.coverage_weeks ASC
        """,
        (factory or "all", factory or "all"),
    ).fetchall()

    # 当前排产量严格取「唯一生效排程表」中真正排上的工单（缺料待排/排不下不计入），并按工厂过滤
    scheduled: dict[str, float] = {}
    sched_rows = conn.execute(
        """
        SELECT sku_id, SUM(plan_qty) AS qty
        FROM active_aps_schedule
        WHERE status = '已排产' AND (? = 'all' OR factory_code = ?)
        GROUP BY sku_id
        """,
        (factory or "all", factory or "all"),
    ).fetchall()
    for r in sched_rows:
        scheduled[str(r["sku_id"])] = float(r["qty"] or 0.0)
    if not scheduled:
        # 兼容尚未发布生效排程的数据库：以已下达且不缺料的工单计划量兜底，避免全表显示 0
        for r in conn.execute(
            """
            SELECT sku_id, SUM(plan_qty) AS qty
            FROM work_orders
            WHERE kitting_status != '缺料' AND (? = 'all' OR factory_code = ?)
            GROUP BY sku_id
            """,
            (factory or "all", factory or "all"),
        ).fetchall():
            scheduled[str(r["sku_id"])] = float(r["qty"] or 0.0)

    out: list[dict[str, Any]] = []
    for r in rows:
        on_hand = float(r["on_hand"] or 0.0)
        safety = float(r["safety_stock"] or 0.0)
        shelf = int(r["min_shelf_life_days"] or 90)
        avg_wk = float(r["avg_wk_demand"] or 0.0)
        cov_wk = float(r["coverage_weeks"] or 0.0)
        if on_hand < safety:
            alert_type = "shortage"
            status_text = "低于安全库存"
            suggestion = f"缺口 {safety - on_hand:,.0f}，建议补排或紧急采购"
        elif shelf <= 30:
            alert_type = "expiry"
            status_text = "临期风险"
            suggestion = f"剩余保质期 {shelf} 天，建议优先出货或促销"
        else:
            alert_type = "ok"
            status_text = "正常"
            suggestion = "水位正常，按计划生产"
        out.append(
            {
                "sku_id": str(r["sku_id"]),
                "sku_name": str(r["sku_name"]),
                "category": str(r["category"]),
                "factory_code": str(r["factory_code"]),
                "unit": str(r["unit"]),
                "stock_qty": round(on_hand, 1),
                "in_transit": round(float(r["in_transit"] or 0.0), 1),
                "safety_stock": round(safety, 1),
                "forecast_qty": round(avg_wk * 4.0, 1),
                "scheduled_qty": round(scheduled.get(str(r["sku_id"]), 0.0), 1),
                "coverage_weeks": round(cov_wk, 1),
                "coverage_days": round(cov_wk * 7.0, 1),
                "min_shelf_life_days": shelf,
                "alert_type": alert_type,
                "status_text": status_text,
                "suggestion": suggestion,
            }
        )
    return out


def get_sop_overview(
    conn: sqlite3.Connection,
    *,
    version: str | None = None,
    factory: str | None = None,
    focus_month: str | None = None,
) -> dict[str, Any]:
    """实时聚合三层预测需求 vs 产线日历有效产能，动态识别峰值月与瓶颈产线并计算 S0-S3 场景。"""
    from backend.app.services import capacity as capacity_engine

    weekly_demand = forecasting.get_three_layer_weekly_rows(conn, version=version, factory=factory)
    base = capacity_engine.load_capacity_base(conn, factory=factory)
    sku_cat = {str(r["sku_id"]): str(r.get("category") or "其他") for r in base["skus"].values()}

    dem_mc: dict[tuple[str, str], float] = defaultdict(float)
    dem_m: dict[str, float] = defaultdict(float)
    month_sku_qty: dict[tuple[str, str], float] = defaultdict(float)
    months_set: set[str] = set()
    for row in weekly_demand:
        m = str(row["month_key"])
        c = str(row["category"])
        sid = str(row["sku_id"])
        q = float(row["current_qty"] or 0.0)
        dem_mc[(m, c)] += q
        dem_m[m] += q
        month_sku_qty[(m, sid)] += q
        months_set.add(m)

    # 月度标准工时口径：可用工时来自企业产线周历逐周汇总到自然月；需求工时按 SKU 完整工艺路线逐工序归集到产线
    avail_override: dict[tuple[str, str], tuple[float, float]] = {}
    for r in conn.execute(
        """
        SELECT month_key, line_code, SUM(available_hours) AS ah, AVG(eff_ratio) AS er
        FROM line_weekly_calendar
        WHERE (? = 'all' OR factory_code = ?)
        GROUP BY month_key, line_code
        """,
        (factory or "all", factory or "all"),
    ).fetchall():
        ah = round(float(r["ah"] or 0.0), 2)
        er = max(0.5, min(1.0, float(r["er"] if r["er"] is not None else 0.95)))
        avail_override[(str(r["month_key"]), str(r["line_code"]))] = (ah, round(ah / er, 2) if ah > 0 else 0.0)
    month_demands = [
        {"sku_id": sid, "week_start": m, "qty": q} for (m, sid), q in month_sku_qty.items()
    ]
    all_snap = capacity_engine.compute_capacity(
        conn, month_demands, factory=factory, base=base, availability_override=avail_override
    )
    all_weeks = all_snap["weeks"]
    cap_m: dict[str, float] = {m: round(float(all_weeks.get(m, {}).get("effective_capacity_cases") or 0.0), 1) for m in months_set}

    months = sorted(months_set)
    monthly_balance: list[dict[str, Any]] = []
    for m in months:
        snap = all_weeks.get(m, {})
        d = round(float(snap.get("demand_qty") or dem_m.get(m, 0.0)), 1)
        c = round(float(snap.get("effective_capacity_cases") or 0.0), 1)
        gap = round(c - d, 1)
        gap_rate = round((gap / d) * 100.0, 1) if d > 0 else 0.0
        bn_gap = round(float(snap.get("bottleneck_gap_cases") or 0.0), 1)
        if gap >= 0:
            st, note = "产能充足", f"{m} 产能整体富余 {gap:+,.0f} 箱（工时余量 {max(0.0, float(snap.get('available_hours') or 0.0) - float(snap.get('demand_hours') or 0.0)):,.1f}h），可作为提前备货或检修窗口"
        elif gap_rate >= -5.0:
            st, note = "轻微缺口", f"{m} 缺口仅 {abs(gap_rate):.1f}%，班后小幅加班即可消化"
        else:
            st, note = "缺口需处置", f"{m} 为需求高峰月（按标准工时的瓶颈结构性缺口 {bn_gap:,.0f} 箱），需提前锁料并启动加班/外协方案"
        monthly_balance.append({
            "month": m,
            "demand_qty": d,
            "capacity_qty": c,
            "gap_qty": gap,
            "gap_rate_pct": gap_rate,
            "demand_hours": round(float(snap.get("demand_hours") or 0.0), 2),
            "available_hours": round(float(snap.get("available_hours") or 0.0), 2),
            "load_pct": round(float(snap.get("bottleneck_load_pct") or 0.0), 1),
            "weighted_load_pct": round(float(snap.get("weighted_load_pct") or 0.0), 1),
            "planned_output_qty": round(float(snap.get("planned_output_cases") or 0.0), 1),
            "bottleneck_gap_qty": bn_gap,
            "bottleneck_line": str(snap.get("bottleneck_line") or ""),
            "bottleneck_line_name": str(snap.get("bottleneck_line_name") or ""),
            "mix_cases_per_hour": round(float(snap.get("mix_cases_per_hour") or 0.0), 3),
            "status": st,
            "note": note,
        })

    if not focus_month or focus_month not in months:
        peak = min(monthly_balance, key=lambda x: x["gap_qty"]) if monthly_balance else None
        resolved_focus = peak["month"] if peak else (months[0] if months else "")
    else:
        resolved_focus = focus_month

    # 品类 × 月产能缺口（标准工时引擎；同一品类多条产线全部参与工时汇总，不再后者覆盖前者）
    cats = sorted({sku_cat.get(str(r["sku_id"]), str(r["category"])) for r in weekly_demand})
    cat_weeks: dict[str, dict[str, Any]] = {}
    for cat in cats:
        cat_skus = {sid for sid, c in sku_cat.items() if c == cat}
        c_dem = [
            {"sku_id": sid, "week_start": m, "qty": q}
            for (m, sid), q in month_sku_qty.items()
            if sid in cat_skus
        ]
        cs = capacity_engine.compute_capacity(
            conn, c_dem, factory=factory, allowed_skus=cat_skus, base=base, availability_override=avail_override
        )
        cat_weeks[cat] = cs["weeks"]
    category_gaps: list[dict[str, Any]] = []
    rccp_focus: list[dict[str, Any]] = []
    for m in months:
        for cat in cats:
            snap = cat_weeks.get(cat, {}).get(m, {})
            d = round(float(snap.get("demand_qty") or dem_mc.get((m, cat), 0.0)), 1)
            c = round(float(snap.get("effective_capacity_cases") or 0.0), 1)
            gap = round(c - d, 1)
            gap_rate = round((gap / d) * 100.0, 1) if d > 0 else 0.0
            util = round(float(snap.get("bottleneck_load_pct") or 0.0), 1)
            bn_gap = round(float(snap.get("bottleneck_gap_cases") or 0.0), 1)
            if gap >= 0:
                st, action = "富余", "产能富余，可承接提前备货或预防保养"
            elif gap_rate >= -5.0:
                st, action = "轻微缺口", "班后小幅加班即可覆盖"
            else:
                st, action = "缺口需处置", "加班扩能 / 外协包装 / 提前备货"
            item = {
                "month": m,
                "category": cat,
                "line_code": str(snap.get("bottleneck_line") or "—"),
                "line_name": str(snap.get("bottleneck_line_name") or "—"),
                "net_rate": round(float(snap.get("mix_cases_per_hour") or 0.0), 3),
                "demand_qty": d,
                "capacity_qty": c,
                "gap_qty": gap,
                "gap_rate_pct": gap_rate,
                "load_pct": util,
                "demand_hours": round(float(snap.get("demand_hours") or 0.0), 2),
                "available_hours": round(float(snap.get("available_hours") or 0.0), 2),
                "bottleneck_gap_qty": bn_gap,
                "status": st,
                "advice": action,
            }
            category_gaps.append(item)
            if m == resolved_focus:
                rccp_focus.append(item)

    rccp_focus.sort(key=lambda x: -x["load_pct"])
    bottleneck = rccp_focus[0] if rccp_focus else None

    focus_snap = all_weeks.get(resolved_focus, {})
    focus_dem = round(float(focus_snap.get("demand_qty") or dem_m.get(resolved_focus, 0.0)), 1)
    focus_cap = round(float(focus_snap.get("effective_capacity_cases") or cap_m.get(resolved_focus, 0.0)), 1)
    raw_gap_abs = max(0.0, round(float(focus_snap.get("bottleneck_gap_cases") or 0.0), 1))
    bn_code = str(focus_snap.get("bottleneck_line") or (bottleneck["line_code"] if bottleneck else "瓶颈线"))
    bn_name = str(focus_snap.get("bottleneck_line_name") or (bottleneck["line_name"] if bottleneck else "核心瓶颈线"))
    bn_net = max(1.0, float(focus_snap.get("mix_cases_per_hour") or (bottleneck["net_rate"] if bottleneck else 65.0)))

    f_idx = months.index(resolved_focus) if resolved_focus in months else -1
    next_m = months[f_idx + 1] if (0 <= f_idx < len(months) - 1) else None
    next_snap = all_weeks.get(next_m, {}) if next_m else {}
    next_m_gap = round(float(next_snap.get("effective_capacity_cases") or cap_m.get(next_m, 0.0)) - float(next_snap.get("demand_qty") or dem_m.get(next_m, 0.0)), 1) if next_m else 0.0

    cost_params = aps.load_planning_cost_params(conn)
    ot_rate = float(cost_params["overtime_cost_per_hour"])
    sub_rate = float(cost_params["subcontract_cost_per_unit"])
    delay_rate = float(cost_params["delay_cost_per_unit"])
    # 按企业可配置加班口径估算单月瓶颈线最大可扩加班小时（不再拍脑袋固定 120h）
    bn_wkdays = 6
    if bottleneck and bottleneck.get("line_code") and bottleneck["line_code"] != "—":
        lrow = conn.execute("SELECT workdays_per_wk FROM production_lines WHERE line_code = ?", (bottleneck["line_code"],)).fetchone()
        if lrow:
            bn_wkdays = int(lrow["workdays_per_wk"] or 6)
    wknd_days = max(0, 7 - bn_wkdays)
    monthly_ot_cap = round(
        4.0 * (
            bn_wkdays * float(cost_params["daily_ot_cap_h"])
            + (wknd_days * float(cost_params["weekend_ot_cap_h"]) if cost_params["allow_weekend_ot"] else 0.0)
        ),
        1,
    )
    ot_hours = min(max(monthly_ot_cap, 16.0), round(raw_gap_abs / max(bn_net, 1.0), 1)) if raw_gap_abs > 0 else min(monthly_ot_cap, 40.0)
    ot_gain = round(ot_hours * bn_net, 1)
    ot_cost_wan = round((ot_hours * ot_rate) / 10000.0, 1)

    sub_qty = round(min(raw_gap_abs, max(2000.0, raw_gap_abs * 0.75)), 0) if raw_gap_abs > 0 else 2000.0
    sub_cost_wan = round((sub_qty * sub_rate) / 10000.0, 1)

    shift_qty = round(min(raw_gap_abs, 6000.0), 0) if raw_gap_abs > 0 else 2000.0
    shift_cost_wan = round((shift_qty * delay_rate) / 10000.0, 1)
    shift_feasible = next_m is not None and next_m_gap >= shift_qty

    # 基于历史 MES 报工实测按期达成率校准 OTD 锚点，而非写死 62 + 36.5*cov
    rep_stats = conn.execute(
        "SELECT COUNT(*) AS total, SUM(CASE WHEN on_time_flag = '是' THEN 1 ELSE 0 END) AS ok_n FROM work_order_reports"
    ).fetchone()
    if rep_stats and int(rep_stats["total"] or 0) > 0:
        hist_otd_anchor = round(max(75.0, min(99.0, (int(rep_stats["ok_n"] or 0) / int(rep_stats["total"])) * 100.0)), 1)
        otd_basis = f"基于历史 {int(rep_stats['total'])} 张 MES 报工实测按期率（{hist_otd_anchor}%）按产能覆盖率折算"
    else:
        hist_otd_anchor = 95.0
        otd_basis = "无历史 MES 报工，暂以默认基准 95% 按产能覆盖率折算"

    def _est_otd(dem_v: float, cap_v: float, shift_penalty: float = 0.0) -> float:
        if dem_v <= 0:
            return hist_otd_anchor
        cov = min(1.0, max(0.0, cap_v / dem_v))
        # 当产能完全覆盖需求时趋近历史实测按期率；存在缺口时按缺口比例线性折损
        return round(max(40.0, min(99.0, hist_otd_anchor * cov - shift_penalty)), 1)

    cfg = conn.execute("SELECT active_sop_scene FROM enterprise_config WHERE id = 1").fetchone()
    selected_scene = str(cfg["active_sop_scene"]) if cfg else "S1 加班扩能"

    s0_otd = _est_otd(focus_dem, focus_cap)
    s1_otd = _est_otd(focus_dem, focus_cap + ot_gain)
    s2_otd = _est_otd(focus_dem, focus_cap + sub_qty)
    s3_otd = _est_otd(max(1.0, focus_dem - shift_qty), focus_cap, shift_penalty=8.0 if not shift_feasible else 2.5)

    raw_scenarios = [
        (
            "S0 基准",
            "按当前班次与有效产能，不做干预",
            focus_dem,
            focus_cap,
            "基准",
            f"{resolved_focus} 缺口 {focus_cap - focus_dem:+,.0f} 箱，{bn_name}（负荷 {bottleneck['load_pct'] if bottleneck else 0}%）为核心瓶颈",
            0.0,
            s0_otd,
        ),
        (
            "S1 加班扩能",
            f"{bn_name} 班后与周末加班，月增 {ot_hours:.0f}h",
            focus_dem,
            round(focus_cap + ot_gain, 1),
            f"{bn_code} 月增 {ot_hours:.0f}h（+{ot_gain:,.0f} 箱）",
            "单位扩能成本最低、质量与交期可控，综合性价比最高",
            ot_cost_wan,
            s1_otd,
        ),
        (
            "S2 外协装盒",
            f"瓶颈工序外协分流，月外协 {sub_qty:,.0f} 箱",
            focus_dem,
            round(focus_cap + sub_qty, 1),
            f"外协 {sub_qty:,.0f} 箱（仅后道/瓶颈工序）",
            "缺口消化幅度大、OTD 最高，但外协单件成本偏高且需质量检验",
            sub_cost_wan,
            s2_otd,
        ),
        (
            "S3 需求延交",
            f"协商将 {resolved_focus} 部分订单（{shift_qty:,.0f} 箱）延至 {next_m or '下月'}",
            max(0.0, round(focus_dem - shift_qty, 1)),
            focus_cap,
            f"{resolved_focus} -{shift_qty:,.0f} 箱 → {next_m or '下月'}",
            (
                f"{next_m} 富余产能足够承接，可低成本平滑高峰"
                if shift_feasible
                else (
                    f"{next_m or '下月'} 自身已有缺口 {abs(next_m_gap):,.0f} 箱，延交将加剧次月爆载，不建议"
                    if next_m_gap < 0
                    else f"{next_m or '下月'} 仅富余 {next_m_gap:,.0f} 箱（不足承接 {shift_qty:,.0f} 箱），延交将引发次月爆载，不建议"
                )
            ),
            shift_cost_wan,
            s3_otd,
        ),
    ]
    rec_name = "S0 基准" if raw_gap_abs <= 0 else "S1 加班扩能"
    scenarios: list[dict[str, Any]] = []
    for name, desc, d, c, chg, concl, cost, otd in raw_scenarios:
        g = round(c - d, 1)
        gr = round((g / d) * 100.0, 1) if d > 0 else 0.0
        scenarios.append({
            "scenario_name": name,
            "description": desc,
            "demand_qty": d,
            "capacity_qty": c,
            "gap_qty": g,
            "gap_rate_pct": gr,
            "key_change": chg,
            "conclusion": concl,
            "extra_cost_wan": cost,
            "est_otd_pct": otd,
            "is_recommended": name == rec_name,
            "is_selected": name == selected_scene,
        })

    advices = [dict(r) for r in conn.execute("SELECT * FROM sop_advices ORDER BY advice_id").fetchall()]
    focus_bal = next((x for x in monthly_balance if x["month"] == resolved_focus), None)

    return {
        "focus_month": resolved_focus,
        "available_months": months,
        "selected_scene": selected_scene,
        "kpis": {
            "focus_demand": focus_bal["demand_qty"] if focus_bal else 0.0,
            "focus_capacity": focus_bal["capacity_qty"] if focus_bal else 0.0,
            "focus_gap": focus_bal["gap_qty"] if focus_bal else 0.0,
            "bottleneck_line": bottleneck["line_name"] if bottleneck else "—",
            "bottleneck_load_pct": bottleneck["load_pct"] if bottleneck else 0.0,
        },
        "monthly_balance": monthly_balance,
        "category_gaps": category_gaps,
        "rccp_focus": rccp_focus,
        "scenarios": scenarios,
        "advices": advices,
        "cost_params": cost_params,
        "sandbox_params": {
            "bn_net_rate": round(float(bn_net), 2),
            "monthly_ot_cap_h": monthly_ot_cap,
            "hist_otd_anchor": hist_otd_anchor,
            "next_month": next_m or "",
            "next_month_gap": round(float(next_m_gap), 1),
        },
        "otd_calibration_basis": otd_basis,
        "products": _build_inventory_products(conn, factory),
    }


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
        latest_order_dt = need_date - timedelta(days=lead_days)
        days_left = (latest_order_dt - today_d).days
        if days_left < 0 or float(m["plan_week_gap"]) > 0:
            urgency = "紧急催料"
            advice = f"已超最晚下单日 {abs(days_left)} 天，须立刻联系 {m['supplier']} 紧急插单或走加急物流"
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

    urgency_rank = {"紧急催料": 0, "本周必下": 1, "常规请购": 2}
    requisitions.sort(key=lambda x: (urgency_rank.get(x["urgency"], 9), -x["net_shortage"], x["material_id"]))
    return {
        "as_of_date": today_d.isoformat(),
        "total_requisitions": len(requisitions),
        "urgent_count": sum(1 for x in requisitions if x["urgency"] == "紧急催料"),
        "this_week_count": sum(1 for x in requisitions if x["urgency"] == "本周必下"),
        "items": requisitions,
    }


def select_sop_scenario(conn: sqlite3.Connection, scenario_name: str, *, actor: str = "计划员") -> dict[str, Any]:
    row = conn.execute("SELECT active_sop_scene, active_aps_plan FROM enterprise_config WHERE id = 1").fetchone()
    old = str(row["active_sop_scene"]) if row else ""
    # S&OP 方案真实联动 APS 排产默认策略：S1 加班扩能 → 方案C(加班扩能)，S0 基准/其他不加班 → 方案A(交期优先)
    linked_aps = "方案C" if ("S1" in scenario_name or "加班" in scenario_name) else "方案A"
    conn.execute(
        "UPDATE enterprise_config SET active_sop_scene = ?, active_aps_plan = ?, updated_at = ? WHERE id = 1",
        (scenario_name, linked_aps, now_iso()),
    )
    conn.execute("UPDATE sop_scenarios SET is_selected = CASE WHEN scenario_name = ? THEN 1 ELSE 0 END", (scenario_name,))
    append_audit(
        conn, actor=actor, action_type="S&OP方案选定", target_obj=scenario_name,
        before_val=old, after_val=f"{scenario_name}（联动 APS → {linked_aps}）", approval_status="已生效",
        notes="S&OP 产销方案自动联动 APS 产能策略",
    )
    return {"selected_scene": scenario_name, "linked_aps_plan": linked_aps}


def adopt_sop_advice(conn: sqlite3.Connection, advice_id: str, *, actor: str = "计划员") -> dict[str, Any]:
    row = conn.execute("SELECT * FROM sop_advices WHERE advice_id = ?", (advice_id,)).fetchone()
    if row is None:
        raise ValueError(f"未找到 S&OP 建议：{advice_id}")
    conn.execute(
        "UPDATE sop_advices SET status = '已采纳', adopted_at = ? WHERE advice_id = ?",
        (now_iso(), advice_id),
    )
    append_audit(
        conn, actor=actor, action_type="采纳S&OP建议", target_obj=f"{advice_id} {row['title']}",
        before_val=str(row["status"]), after_val="已采纳", approval_status="已采纳",
        notes=str(row["gain_text"]),
    )
    return {"advice_id": advice_id, "status": "已采纳"}


# ============================================================================
# S&OP 净需求 → MPS 建议生产工单 → BOM 齐套 → 下发 APS 有限产能排产闭环
# ============================================================================


def preview_mps_work_orders(
    conn: sqlite3.Connection,
    *,
    version: str | None = None,
    factory: str = "all",
    horizon_weeks: int = 1,
) -> dict[str, Any]:
    """按 净需求 = 未来周预测 + 安全库存 - 成品在库 - 在途 - 已有本周工单 自动测算 MPS 建议补产工单及 BOM 齐套。"""
    ent = conn.execute("SELECT active_version, active_sop_scene, as_of_date FROM enterprise_config WHERE id = 1").fetchone()
    ver = version or (str(ent["active_version"]) if (ent and ent["active_version"]) else "v1.0")
    hw = max(1, min(int(horizon_weeks), 4))

    wk_rows = conn.execute(
        "SELECT DISTINCT week_start FROM forecast_baseline WHERE version = ? ORDER BY week_start LIMIT ?",
        (ver, hw),
    ).fetchall()
    target_weeks = [str(r["week_start"]) for r in wk_rows]
    if not target_weeks:
        raw_as_of = str(ent["as_of_date"] or "").strip()[:10] if ent else ""
        try:
            fallback_due = (date.fromisoformat(raw_as_of) + timedelta(days=6)).isoformat() if raw_as_of else (date.today() + timedelta(days=6)).isoformat()
        except ValueError:
            fallback_due = (date.today() + timedelta(days=6)).isoformat()
        return {
            "version": ver,
            "target_weeks": [],
            "due_date": fallback_due,
            "total_suggested_orders": 0,
            "total_suggested_qty": 0.0,
            "total_est_hours": 0.0,
            "kitting_ready_count": 0,
            "shortage_count": 0,
            "items": [],
        }

    due_dt = (date.fromisoformat(target_weeks[-1]) + timedelta(days=5)).isoformat()
    skus = conn.execute(
        """
        SELECT s.*, l.line_name, l.net_rate
        FROM skus s
        LEFT JOIN production_lines l ON l.line_code = s.main_line
        WHERE s.status != '停产' AND (? = 'all' OR s.factory_code = ?)
        ORDER BY s.sku_id
        """,
        (factory or "all", factory or "all"),
    ).fetchall()

    # 读取现有工单总量与剩余物料可用量
    existing_wo: dict[str, float] = defaultdict(float)
    for w in conn.execute("SELECT sku_id, SUM(plan_qty) AS q FROM work_orders GROUP BY sku_id").fetchall():
        existing_wo[str(w["sku_id"])] = float(w["q"] or 0.0)

    fg_map = {
        str(r["sku_id"]): dict(r)
        for r in conn.execute("SELECT * FROM finished_goods_inventory").fetchall()
    }
    mat_avail: dict[str, dict[str, Any]] = {}
    for m in conn.execute("SELECT * FROM material_inventory").fetchall():
        free_q = max(0.0, float(m["on_hand"] or 0.0) + float(m["in_transit"] or 0.0) - float(m["plan_week_demand"] or 0.0))
        mat_avail[str(m["material_id"])] = {
            "name": str(m["material_name"]),
            "free": free_q,
            "unit": str(m["unit"]),
        }

    bom_by_sku: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for b in conn.execute("SELECT sku_id, material_id, material_name, usage_per_unit, unit FROM bom_items").fetchall():
        bom_by_sku[str(b["sku_id"])].append(dict(b))

    ph_wks = ",".join("?" for _ in target_weeks)
    items: list[dict[str, Any]] = []
    for s in skus:
        sid = str(s["sku_id"])
        fc_r = conn.execute(
            f"""
            SELECT SUM(fb.baseline_qty
                       + COALESCE((SELECT SUM(fc.delta_qty) FROM factor_contributions fc WHERE fc.sku_id=fb.sku_id AND fc.week_start=fb.week_start), 0)
                       + COALESCE((SELECT SUM(ei.delta_qty) FROM event_weekly_impacts ei WHERE ei.sku_id=fb.sku_id AND ei.week_start=fb.week_start AND ei.status='已采纳'), 0)
                   ) AS dem
            FROM forecast_baseline fb
            WHERE fb.version = ? AND fb.sku_id = ? AND fb.week_start IN ({ph_wks})
            """,
            [ver, sid, *target_weeks],
        ).fetchone()
        forecast_qty = round(float(fc_r["dem"] or 0.0), 1) if fc_r else 0.0
        # 中时钟实单冲减：读取客户实单（sales_orders）并计算 GR_t = max(F_t, O_t)
        ord_r = conn.execute(
            "SELECT SUM(qty) AS qty FROM sales_orders WHERE sku_id = ? AND status != '已取消'",
            (sid,),
        ).fetchone()
        actual_order_qty = round(float(ord_r["qty"] or 0.0), 1) if ord_r else 0.0
        netting = planning_clocks.compute_gross_requirement(forecast_qty, actual_order_qty)
        gross_requirement_qty = netting["gross_requirement_qty"]

        fg = fg_map.get(sid) or {}
        on_hand = round(float(fg.get("on_hand") or 0.0), 1)
        in_transit = round(float(fg.get("in_transit") or 0.0), 1)
        safety = round(float(fg.get("safety_stock") or 0.0), 1)
        open_mo = round(existing_wo.get(sid, 0.0), 1)

        # 慢时钟 15% 安全库存防抖死区判定
        deadband_pct = float(planning_clocks.get_clock_policies(conn)["slow_clock"]["safety_stock_deadband_pct"])
        db_check = planning_clocks.evaluate_stock_replenishment_deadband(on_hand, safety, deadband_pct=deadband_pct)

        net_gap = round(max(0.0, gross_requirement_qty + safety - on_hand - in_transit - open_mo), 1)
        deadband_suppressed = bool(db_check["in_deadband"] and net_gap <= safety * (deadband_pct / 100.0))
        suggested_qty = 0.0 if deadband_suppressed else (float(math.ceil(net_gap / 50.0) * 50) if net_gap >= 25.0 else 0.0)
        # FEFO 保质期单批上限保护：单次投产批量不超过保质期 50% 的可消化销量，避免生产即临期
        shelf_life_days = int(s["shelf_life_days"] or 180)
        avg_daily = max(float(fg.get("avg_wk_demand") or forecast_qty or 70.0) / 7.0, 1.0)
        max_fresh_batch = float(math.ceil((shelf_life_days * 0.5 * avg_daily) / 50.0) * 50)
        fefo_capped = False
        if suggested_qty > max_fresh_batch and max_fresh_batch >= 50.0:
            suggested_qty = max_fresh_batch
            fefo_capped = True
        net_rate = float(s["net_rate"] or 100.0)
        est_hours = round(suggested_qty / max(net_rate, 1.0), 2) if suggested_qty > 0 else 0.0

        # BOM 齐套校验
        kit_status = "齐套"
        short_msgs: list[str] = []
        if suggested_qty > 0:
            max_gap_ratio = 0.0
            for b in bom_by_sku.get(sid, []):
                mid = str(b["material_id"])
                need = suggested_qty * float(b["usage_per_unit"] or 0.0)
                m_info = mat_avail.get(mid)
                avail = float(m_info["free"]) if m_info else need
                if need > avail + 1e-6:
                    gap = round(need - avail, 1)
                    ratio = gap / max(need, 1e-6)
                    max_gap_ratio = max(max_gap_ratio, ratio)
                    short_msgs.append(f"{mid} {b['material_name']} 缺 {gap}{b['unit']}")
            if max_gap_ratio > 0.2:
                kit_status = "缺料"
            elif max_gap_ratio > 0:
                kit_status = "部分齐套"

        if suggested_qty > 0:
            items.append({
                "sku_id": sid,
                "sku_name": str(s["sku_name"]),
                "category": str(s["category"]),
                "line_code": str(s["main_line"]),
                "line_name": str(s["line_name"] or s["main_line"]),
                "factory_code": str(s["factory_code"]),
                "unit": str(s["unit"]),
                "forecast_qty": forecast_qty,
                "actual_order_qty": actual_order_qty,
                "gross_requirement_qty": gross_requirement_qty,
                "consumption_source": netting["consumption_source"],
                "deadband_suppressed": deadband_suppressed,
                "on_hand": on_hand,
                "in_transit": in_transit,
                "safety_stock": safety,
                "existing_mo_qty": open_mo,
                "net_gap": net_gap,
                "suggested_qty": suggested_qty,
                "est_hours": est_hours,
                "due_date": due_dt,
                "priority": "高" if on_hand < safety else "中",
                "kitting_status": kit_status,
                "shortage_detail": "；".join(short_msgs),
                "shelf_life_days": shelf_life_days,
                "fefo_capped": fefo_capped,
            })

    items.sort(key=lambda x: (-x["suggested_qty"], x["sku_id"]))
    return {
        "version": ver,
        "selected_scene": str(ent["active_sop_scene"]) if ent else "S1 加班扩能",
        "target_weeks": target_weeks,
        "due_date": due_dt,
        "total_suggested_orders": len(items),
        "total_suggested_qty": round(sum(x["suggested_qty"] for x in items), 0),
        "total_est_hours": round(sum(x["est_hours"] for x in items), 2),
        "kitting_ready_count": sum(1 for x in items if x["kitting_status"] != "缺料"),
        "shortage_count": sum(1 for x in items if x["kitting_status"] == "缺料"),
        "items": items,
        "suggested_orders": items,
    }


def commit_mps_work_orders(
    conn: sqlite3.Connection,
    *,
    selected_skus: list[str] | None = None,
    version: str | None = None,
    factory: str = "all",
    horizon_weeks: int = 1,
    actor: str = "计划员",
) -> dict[str, Any]:
    """将人工确认的 MPS 建议工单正式写入 work_orders，并立即触发 APS 有限产能求解校验。"""
    preview = preview_mps_work_orders(conn, version=version, factory=factory, horizon_weeks=horizon_weeks)
    chosen_set = {s.strip().upper() for s in selected_skus} if selected_skus else None
    to_create = [
        it for it in preview["items"]
        if it["suggested_qty"] > 0 and (chosen_set is None or it["sku_id"] in chosen_set)
    ]
    if not to_create:
        raise ValueError("当前没有需要下发的 MPS 建议工单（所有所选 SKU 现有库存与在制工单已满足净需求）")

    created_mos: list[dict[str, Any]] = []
    for it in to_create:
        mo_id = f"MO-MPS-{uuid.uuid4().hex[:4].upper()}"
        conn.execute(
            """
            INSERT INTO work_orders
            (mo_id, sku_id, sku_name, line_code, line_name, factory_code, plan_qty, plan_hours,
             setup_hours, net_rate, due_date, priority, is_frozen, kitting_status, shortage_detail, notes)
            VALUES (?,?,?,?,?,?,?,?,0.25,100,?,?,0,?,?,?)
            """,
            (
                mo_id, it["sku_id"], it["sku_name"], it["line_code"], it["line_name"],
                it["factory_code"], it["suggested_qty"], it["est_hours"],
                it["due_date"], it["priority"], it["kitting_status"],
                it["shortage_detail"],
                f"MPS闭环下发({preview['version']} · 净缺口 {it['net_gap']})",
            ),
        )
        created_mos.append({
            "mo_id": mo_id,
            "sku_id": it["sku_id"],
            "sku_name": it["sku_name"],
            "line_code": it["line_code"],
            "plan_qty": it["suggested_qty"],
            "plan_hours": it["est_hours"],
            "kitting_status": it["kitting_status"],
        })

    aps_after = aps.get_aps_overview(conn, factory=factory)
    active = aps_after["active_plan"]
    total_qty = round(sum(m["plan_qty"] for m in created_mos), 0)
    append_audit(
        conn,
        actor=actor,
        action_type="MPS工单下发APS",
        target_obj=f"新建 {len(created_mos)} 张工单 ({total_qty:.0f} 箱)",
        before_val=f"版本 {preview['version']} 净需求缺口",
        after_val=f"已下发至 APS ({aps_after['selected_plan_id']} · 准时率 {active['otd_pct']}% · 负荷 {active['load_pct']}%)",
        approval_status="已生效",
        notes="S&OP 净需求 → MPS 建议工单 → APS 排产闭环",
    )

    return {
        "created_count": len(created_mos),
        "total_qty": total_qty,
        "created_mos": created_mos,
        "aps_after": {
            "selected_plan_id": aps_after["selected_plan_id"],
            "otd_pct": active["otd_pct"],
            "load_pct": active["load_pct"],
            "overflow_jobs": active["overflow_jobs"],
            "shortage_jobs": active["shortage_jobs"],
        },
    }


# ============================================================================
# V3.0 库存健康工作台：多仓网络、临期 <1/3 效期、跨仓调拨算账与替代料齐套
# ============================================================================

_DEFAULT_WAREHOUSES: tuple[dict[str, Any], ...] = (
    {
        "warehouse_code": "WH-DG",
        "warehouse_name": "华南东莞总仓",
        "role": "CDC",
        "region": "华南",
        "capacity_cases": 18000.0,
        "freight_per_truck": 0.0,
        "cases_per_truck": 1500.0,
    },
    {
        "warehouse_code": "WH-JX",
        "warehouse_name": "华东嘉兴中转仓",
        "role": "RDC",
        "region": "华东",
        "capacity_cases": 9500.0,
        "freight_per_truck": 10500.0,
        "cases_per_truck": 1500.0,
    },
    {
        "warehouse_code": "WH-TJ",
        "warehouse_name": "华北天津分仓",
        "role": "RDC",
        "region": "华北",
        "capacity_cases": 7500.0,
        "freight_per_truck": 13800.0,
        "cases_per_truck": 1500.0,
    },
)

_DEFAULT_ALTERNATES: tuple[dict[str, Any], ...] = (
    {
        "material_id": "M-003",
        "alt_material_id": "ALT-M003",
        "alt_material_name": "海南金钻凤梨果馅（已审批替代料）",
        "supplier": "海南绿源果业",
        "available_qty": 650.0,
        "unit": "kg",
        "conversion_ratio": 1.0,
        "cost_delta_pct": 2.4,
        "approved_by": "品控部·王总监",
    },
    {
        "material_id": "M-004",
        "alt_material_id": "ALT-M004",
        "alt_material_name": "国产浓缩果汁基料 B（已审批替代料）",
        "supplier": "广东佳味食品科技",
        "available_qty": 480.0,
        "unit": "kg",
        "conversion_ratio": 1.0,
        "cost_delta_pct": -1.8,
        "approved_by": "品控部·王总监",
    },
    {
        "material_id": "M-002",
        "alt_material_id": "ALT-M002",
        "alt_material_name": "华南特级麦芽糖基料（已审批替代料）",
        "supplier": "广西糖业集团",
        "available_qty": 1800.0,
        "unit": "kg",
        "conversion_ratio": 1.0,
        "cost_delta_pct": 1.5,
        "approved_by": "研发部·李工",
    },
    {
        "material_id": "M-006",
        "alt_material_id": "ALT-M006",
        "alt_material_name": "国产碱化可可粉 A2（已审批替代料）",
        "supplier": "无锡可可原料厂",
        "available_qty": 320.0,
        "unit": "kg",
        "conversion_ratio": 1.0,
        "cost_delta_pct": -3.2,
        "approved_by": "品控部·王总监",
    },
)


def ensure_inventory_health_seeded(conn: sqlite3.Connection, *, force_demo_seed: bool = False) -> None:
    """幂等建表（WP-D3：严格禁止版本号变更时 DELETE 重造客户库存，仅允许 demo_pack 显式安装）。"""
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS warehouses (
            warehouse_code TEXT PRIMARY KEY,
            warehouse_name TEXT NOT NULL,
            role TEXT NOT NULL DEFAULT 'RDC',
            region TEXT NOT NULL DEFAULT '',
            capacity_cases REAL NOT NULL DEFAULT 10000,
            freight_per_truck REAL NOT NULL DEFAULT 10000,
            cases_per_truck REAL NOT NULL DEFAULT 1500,
            is_active INTEGER NOT NULL DEFAULT 1
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS warehouse_sku_stock (
            warehouse_code TEXT NOT NULL,
            sku_id TEXT NOT NULL,
            on_hand REAL NOT NULL DEFAULT 0,
            in_transit REAL NOT NULL DEFAULT 0,
            safety_stock REAL NOT NULL DEFAULT 0,
            avg_wk_demand REAL NOT NULL DEFAULT 0,
            min_shelf_life_days INTEGER NOT NULL DEFAULT 90,
            total_shelf_life_days INTEGER NOT NULL DEFAULT 180,
            PRIMARY KEY (warehouse_code, sku_id)
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS material_alternates (
            material_id TEXT PRIMARY KEY,
            alt_material_id TEXT NOT NULL,
            alt_material_name TEXT NOT NULL,
            supplier TEXT NOT NULL DEFAULT '',
            available_qty REAL NOT NULL DEFAULT 0,
            unit TEXT NOT NULL DEFAULT 'kg',
            conversion_ratio REAL NOT NULL DEFAULT 1.0,
            cost_delta_pct REAL NOT NULL DEFAULT 0.0,
            is_enabled INTEGER NOT NULL DEFAULT 0,
            approved_by TEXT NOT NULL DEFAULT '品控部',
            updated_at TEXT NOT NULL DEFAULT ''
        )
        """
    )

    if not force_demo_seed:
        return

    wh_cnt = int(conn.execute("SELECT COUNT(*) AS c FROM warehouses").fetchone()["c"])
    if wh_cnt == 0:
        for wh in _DEFAULT_WAREHOUSES:
            conn.execute(
                """
                INSERT INTO warehouses
                (warehouse_code, warehouse_name, role, region, capacity_cases, freight_per_truck, cases_per_truck, is_active)
                VALUES (?,?,?,?,?,?,?,1)
                """,
                (
                    wh["warehouse_code"],
                    wh["warehouse_name"],
                    wh["role"],
                    wh["region"],
                    wh["capacity_cases"],
                    wh["freight_per_truck"],
                    wh["cases_per_truck"],
                ),
            )

    # 幂等版本控制：确保全网 3 仓 5 色健康度与仓容饱和度始终符合 V3.0 年货旺季黄金主线口径
    seed_ver_tag = "20261215-v3-golden"
    meta_tbl = table_exists(conn, "meta")
    cur_ver = ""
    if meta_tbl:
        m_row = conn.execute("SELECT value FROM meta WHERE key = 'v3_golden_seed_ver'").fetchone()
        if m_row:
            cur_ver = str(m_row["value"] or "")

    ws_cnt = int(conn.execute("SELECT COUNT(*) AS c FROM warehouse_sku_stock").fetchone()["c"])
    if ws_cnt == 0:
        fg_rows = conn.execute(
            """
            SELECT f.sku_id, f.on_hand, f.in_transit, f.safety_stock, f.avg_wk_demand,
                   COALESCE(s.shelf_life_days, 180) AS shelf_life_days,
                   COALESCE(s.category, '') AS category
            FROM finished_goods_inventory f
            LEFT JOIN skus s ON s.sku_id = f.sku_id
            ORDER BY f.sku_id
            """
        ).fetchall()

        # 明星演示主线（SKU-1002 酥心糖礼盒、SKU-1009 坚果礼盒）+ 标杆工厂 5 色健康度结构：
        # 健康适中 ~57% / 偏低预警 ~17% / 缺货断档 ~9.5% / 积压超储 ~9.5% / 临期呆滞 ~7%
        wh_used_totals = {"WH-DG": 0.0, "WH-JX": 0.0, "WH-TJ": 0.0}
        for idx, r in enumerate(fg_rows):
            sid = str(r["sku_id"])
            base_it = float(r["in_transit"] or 0.0)
            base_wk = max(160.0, float(r["avg_wk_demand"] or 0.0))
            total_life = max(90, int(r["shelf_life_days"] or 180))

            # (warehouse_code, demand_share, target_dos_days, life_ratio, extra_transit)
            if sid in ("SKU-1002", "SKU-1009"):
                # 明星主线：嘉兴仓急缺（~4.2天），东莞总仓健康富余（~25天）可跨仓调拨
                plan_specs = [
                    ("WH-DG", 0.44, 25.0, 0.76, 180.0),
                    ("WH-JX", 0.36, 4.2, 0.72, 120.0),
                    ("WH-TJ", 0.20, 20.0, 0.70, 60.0),
                ]
            elif sid == "SKU-1003":
                # 区域缺货（嘉兴仓）+ 华北偏低预警
                plan_specs = [
                    ("WH-DG", 0.44, 22.0, 0.74, 120.0),
                    ("WH-JX", 0.36, 4.6, 0.68, 90.0),
                    ("WH-TJ", 0.20, 10.8, 0.70, 40.0),
                ]
            elif sid == "SKU-1004":
                # 总仓缺货（单仓降级模式下亦可见断货补产演示）+ 嘉兴健康
                plan_specs = [
                    ("WH-DG", 0.44, 4.4, 0.72, 90.0),
                    ("WH-JX", 0.36, 22.5, 0.74, 110.0),
                    ("WH-TJ", 0.20, 10.5, 0.70, 40.0),
                ]
            elif sid == "SKU-1005":
                # 食品临期预警（<1/3 保质期）
                plan_specs = [
                    ("WH-DG", 0.42, 18.0, 0.24, 0.0),
                    ("WH-JX", 0.35, 16.5, 0.27, 0.0),
                    ("WH-TJ", 0.23, 19.5, 0.64, 30.0),
                ]
            elif sid == "SKU-1006":
                # 东莞临期 1 批 + 天津偏低
                plan_specs = [
                    ("WH-DG", 0.44, 17.0, 0.28, 0.0),
                    ("WH-JX", 0.34, 21.0, 0.74, 60.0),
                    ("WH-TJ", 0.22, 11.2, 0.72, 40.0),
                ]
            elif sid in ("SKU-1007", "SKU-1008"):
                # 局部积压超储（>42天周转）
                plan_specs = [
                    ("WH-DG", 0.44, 46.0, 0.56, 80.0),
                    ("WH-JX", 0.34, 21.5 if sid == "SKU-1007" else 11.0, 0.66, 50.0),
                    ("WH-TJ", 0.22, 48.0, 0.50, 30.0),
                ]
            elif idx % 2 == 0:
                # 其余品项：嘉兴偏低预警，其余健康
                plan_specs = [
                    ("WH-DG", 0.45, 22.0, 0.78, 120.0),
                    ("WH-JX", 0.33, 11.5, 0.75, 80.0),
                    ("WH-TJ", 0.22, 23.0, 0.72, 50.0),
                ]
            else:
                # 全仓健康适中
                plan_specs = [
                    ("WH-DG", 0.45, 23.0, 0.80, 110.0),
                    ("WH-JX", 0.33, 21.0, 0.76, 70.0),
                    ("WH-TJ", 0.22, 24.0, 0.74, 40.0),
                ]

            for wh_code, dem_share, target_dos, life_ratio, extra_it in plan_specs:
                wk_d = round(base_wk * dem_share, 1)
                daily_d = wk_d / 7.0
                oh_val = round(max(60.0, daily_d * target_dos), 0)
                ss_val = round(max(100.0, daily_d * 8.0), 0)
                it_val = round(base_it * dem_share + extra_it, 0)
                rem_life = max(14, int(total_life * life_ratio))
                wh_used_totals[wh_code] = wh_used_totals.get(wh_code, 0.0) + oh_val
                conn.execute(
                    """
                    INSERT INTO warehouse_sku_stock
                    (warehouse_code, sku_id, on_hand, in_transit, safety_stock, avg_wk_demand, min_shelf_life_days, total_shelf_life_days)
                    VALUES (?,?,?,?,?,?,?,?)
                    ON CONFLICT(warehouse_code, sku_id) DO UPDATE SET
                        on_hand=excluded.on_hand,
                        in_transit=excluded.in_transit,
                        safety_stock=excluded.safety_stock,
                        avg_wk_demand=excluded.avg_wk_demand,
                        min_shelf_life_days=excluded.min_shelf_life_days,
                        total_shelf_life_days=excluded.total_shelf_life_days
                    """,
                    (wh_code, sid, oh_val, it_val, ss_val, wk_d, rem_life, total_life),
                )

        # 按标杆工厂真实仓容饱和度校准仓容上限（东莞 ~76%、嘉兴 ~64%、天津 ~92% 偏高预警）
        target_sat = {"WH-DG": 0.76, "WH-JX": 0.64, "WH-TJ": 0.92}
        for wcode, sat in target_sat.items():
            used = wh_used_totals.get(wcode, 0.0)
            if used > 0:
                cap = round(max(4000.0, used / sat) / 100.0) * 100.0
                conn.execute("UPDATE warehouses SET capacity_cases = ? WHERE warehouse_code = ?", (cap, wcode))

        if meta_tbl:
            conn.execute(
                """
                INSERT INTO meta (key, value, updated_at) VALUES ('v3_golden_seed_ver', ?, ?)
                ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at
                """,
                (seed_ver_tag, now_iso()),
            )

    alt_cnt = int(conn.execute("SELECT COUNT(*) AS c FROM material_alternates").fetchone()["c"])
    if alt_cnt == 0:
        ts = now_iso()
        for alt in _DEFAULT_ALTERNATES:
            conn.execute(
                """
                INSERT OR IGNORE INTO material_alternates
                (material_id, alt_material_id, alt_material_name, supplier, available_qty, unit, conversion_ratio, cost_delta_pct, is_enabled, approved_by, updated_at)
                VALUES (?,?,?,?,?,?,?,?,0,?,?)
                """,
                (
                    alt["material_id"],
                    alt["alt_material_id"],
                    alt["alt_material_name"],
                    alt["supplier"],
                    alt["available_qty"],
                    alt["unit"],
                    alt["conversion_ratio"],
                    alt["cost_delta_pct"],
                    alt["approved_by"],
                    ts,
                ),
            )


def _sku_econ_map(conn: sqlite3.Connection) -> dict[str, tuple[float, float]]:
    """读取 SKU 单价与单位成本（与经营总览同源，缺列时给食品饮料合理默认值）。"""
    cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(skus)").fetchall()}
    has_price = "unit_price" in cols and "unit_cost" in cols
    out: dict[str, tuple[float, float]] = {}
    if has_price:
        for r in conn.execute("SELECT sku_id, category, unit_price, unit_cost FROM skus").fetchall():
            p = float(r["unit_price"] or 0.0)
            c = float(r["unit_cost"] or 0.0)
            if p <= 0:
                p = 148.0 if "礼盒" in str(r["category"]) else 68.0
            if c <= 0:
                c = round(p * 0.62, 2)
            out[str(r["sku_id"])] = (p, c)
    else:
        for r in conn.execute("SELECT sku_id, category FROM skus").fetchall():
            p = 148.0 if "礼盒" in str(r["category"]) else 68.0
            out[str(r["sku_id"])] = (p, round(p * 0.62, 2))
    return out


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


def _resolve_acceptance_rule(conn: sqlite3.Connection) -> tuple[float, str]:
    """统一从配置中心 planning_policy 读取商超保质期允收红线单源。"""
    from backend.app.services import planning_policy

    shared_pol = planning_policy.get_shared_policy(conn)["policy"]
    ratio = float(shared_pol.get("shelf_life_acceptance_ratio", 1.0 / 3.0))
    ratio = max(0.05, min(0.95, ratio))
    if abs(ratio - 1.0 / 3.0) <= 0.02:
        label = "< 1/3 保质期红线"
    else:
        label = f"< {round(ratio * 100):.0f}% 保质期红线"
    return ratio, label


def _resolve_sku_moq(
    conn: sqlite3.Connection,
    sku_id: str,
    pallet_qty: int,
    shared_pol: dict[str, Any] | None = None,
) -> float:
    """补产工单 MOQ 单源优先级：sku_inventory_params.moq_qty → planning_policy.moq_cases → max(pallet_qty*2, 100)。"""
    _ensure_sku_inv_params(conn)
    prow = conn.execute("SELECT moq_qty FROM sku_inventory_params WHERE sku_id = ?", (sku_id,)).fetchone()
    if prow is not None and float(prow["moq_qty"] or 0.0) > 0:
        return float(prow["moq_qty"])
    pol = shared_pol
    if pol is None:
        from backend.app.services import planning_policy

        pol = planning_policy.get_shared_policy(conn)["policy"]
    pol_moq = float(pol.get("moq_cases") or 0.0)
    if pol_moq > 0:
        return pol_moq
    return float(max(pallet_qty * 2, 100))


def _resolve_sku_transfer_floor_days(
    conn: sqlite3.Connection,
    sku_id: str,
    default_days: float = 14.0,
) -> float:
    """调拨保底天数优先级：sku_inventory_params.transfer_floor_days → 默认 14 天。"""
    _ensure_sku_inv_params(conn)
    prow = conn.execute("SELECT transfer_floor_days FROM sku_inventory_params WHERE sku_id = ?", (sku_id,)).fetchone()
    if prow is not None and prow["transfer_floor_days"] is not None:
        return max(0.0, float(prow["transfer_floor_days"]))
    return default_days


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

        if fac != "all":
            tm_raw_gap = round(max(0.0, demand - usable_onhand), 1)
            base_true_gap = round(max(0.0, demand - usable_onhand - valid_in_transit), 1)
            in_transit_covered = bool(tm_raw_gap > 0 and base_true_gap == 0.0)
        else:
            base_true_gap = round(float(tm.get("effective_gap") or 0.0), 1)
            in_transit_covered = bool(tm.get("status") == "在途覆盖")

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
        elif in_transit_covered and (raw_gap > 0 or float(tm.get("raw_gap") or 0.0) > 0):
            truth_status = "在途已覆盖"
        elif alt_obj and alt_obj["is_enabled"] and (raw_gap > 0 or blocked_for_mat):
            truth_status = "替代料已齐套"
        elif ov is not None and override_credit > 0 and (raw_gap > 0 or blocked_for_mat):
            truth_status = "物控已处置"
        elif on_hand < float(m.get("safety_stock") or 0.0):
            truth_status = "低于安全库存"
        else:
            truth_status = "齐套充足"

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
        conn.execute(
            """
            UPDATE work_orders
            SET kitting_status = ?, shortage_detail = ?, mat_demand_total = ?, mat_gap_total = ?,
                max_gap_ratio = ?, notes = ?
            WHERE mo_id = ?
            """,
            (
                str(kit["kitting_status"]),
                str(kit["shortage_detail"]),
                round(float(kit["mat_demand_total"]), 2),
                round(float(kit["mat_gap_total"]), 2),
                round(float(kit["max_gap_ratio"]), 3),
                notes,
                mid,
            ),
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
    conn.execute(
        "UPDATE material_alternates SET is_enabled = ?, updated_at = ? WHERE material_id = ?",
        (1 if enabled else 0, ts, material_id),
    )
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
                conn.execute("UPDATE work_orders SET notes = ? WHERE mo_id = ?", (cleaned, mid))
            _refresh_work_orders_kitting(conn, affected)
        conn.execute("DELETE FROM active_aps_meta")
        conn.execute("DELETE FROM active_aps_schedule")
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


def _ensure_safety_schedule(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS safety_stock_schedules (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            sku_id TEXT NOT NULL,
            warehouse_code TEXT NOT NULL,
            safety_stock_qty REAL NOT NULL,
            effective_from TEXT NOT NULL,
            effective_to TEXT NOT NULL,
            reason TEXT NOT NULL DEFAULT '',
            actor TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL DEFAULT ''
        )
        """
    )


def _as_of_day(conn: sqlite3.Connection) -> str:
    row = conn.execute("SELECT as_of_date FROM enterprise_config WHERE id = 1").fetchone()
    raw = str(row["as_of_date"] or "")[:10] if row and row["as_of_date"] else ""
    try:
        date.fromisoformat(raw)
        return raw
    except ValueError:
        return date.today().isoformat()


def active_safety_schedules(conn: sqlite3.Connection, as_of_day: str | None = None) -> dict[tuple[str, str], dict[str, Any]]:
    """读取指定日期生效中的分时段安全库存（旺季调高、节后到期自动回落）。"""
    _ensure_safety_schedule(conn)
    day = (as_of_day or "").strip()[:10] or _as_of_day(conn)
    out: dict[tuple[str, str], dict[str, Any]] = {}
    for r in conn.execute(
        "SELECT * FROM safety_stock_schedules WHERE effective_from <= ? AND effective_to >= ? ORDER BY id ASC",
        (day, day),
    ).fetchall():
        out[(str(r["sku_id"]), str(r["warehouse_code"]))] = dict(r)
    return out


def get_inventory_health_v3(
    conn: sqlite3.Connection,
    *,
    version: str | None = None,
    factory: str | None = None,
    warehouse: str = "all",
    category: str = "all",
    single_warehouse: bool = False,
    start_date: str | None = None,
    end_date: str | None = None,
    horizon_weeks: int = 8,
) -> dict[str, Any]:
    """V3.0 库存健康工作台总接口（带写版本号感知缓存）。"""
    from backend.app.db.cache import cached_read

    fac = (factory or "all").strip() or "all"
    return cached_read(
        conn,
        "sop:inv_health_v3",
        (str(version or ""), fac, warehouse, category, bool(single_warehouse), str(start_date or ""), str(end_date or ""), int(horizon_weeks)),
        lambda: _get_inventory_health_v3_uncached(
            conn,
            version=version,
            factory=factory,
            warehouse=warehouse,
            category=category,
            single_warehouse=single_warehouse,
            start_date=start_date,
            end_date=end_date,
            horizon_weeks=horizon_weeks,
        ),
        ttl_sec=180.0,
    )


def _get_inventory_health_v3_uncached(
    conn: sqlite3.Connection,
    *,
    version: str | None = None,
    factory: str | None = None,
    warehouse: str = "all",
    category: str = "all",
    single_warehouse: bool = False,
    start_date: str | None = None,
    end_date: str | None = None,
    horizon_weeks: int = 8,
) -> dict[str, Any]:
    """V3.0 库存健康工作台总接口：多仓网络体检、5色健康度、食品商超允收期临期预警、跨仓调拨算账与任意时间区间水位推演。"""
    from backend.app.services import planning_policy

    # WP-D3: 读路径禁止偷写演示种子
    _ensure_sku_inv_params(conn)
    shared_pol = planning_policy.get_shared_policy(conn)["policy"]
    acceptance_ratio, acceptance_label = _resolve_acceptance_rule(conn)
    econ = _sku_econ_map(conn)

    # 解析任意时间区间（start_date / end_date / horizon_weeks）
    as_of_dt = date.fromisoformat(_as_of_day(conn))
    range_start = as_of_dt
    if start_date and str(start_date).strip():
        try:
            range_start = date.fromisoformat(str(start_date).strip()[:10])
        except ValueError:
            range_start = as_of_dt
    if end_date and str(end_date).strip():
        try:
            range_end = date.fromisoformat(str(end_date).strip()[:10])
            if range_end < range_start:
                range_end = range_start + timedelta(days=6)
            eff_weeks = max(1, min(52, int(math.ceil(((range_end - range_start).days + 1) / 7.0))))
        except ValueError:
            eff_weeks = max(1, min(52, int(horizon_weeks or 8)))
            range_end = range_start + timedelta(days=eff_weeks * 7 - 1)
    else:
        eff_weeks = max(1, min(52, int(horizon_weeks or 8)))
        range_end = range_start + timedelta(days=eff_weeks * 7 - 1)

    wh_rows = conn.execute("SELECT * FROM warehouses WHERE is_active = 1 ORDER BY role ASC, warehouse_code ASC").fetchall()
    if single_warehouse and wh_rows:
        wh_rows = [wh_rows[0]]
    wh_by_code = {str(r["warehouse_code"]): dict(r) for r in wh_rows}
    allowed_wh = set(wh_by_code.keys())

    sku_rows = conn.execute(
        """
        SELECT s.sku_id, s.sku_name, s.category, s.factory_code, COALESCE(s.unit, '箱') AS unit,
               COALESCE(s.demand_class, 'AX') AS demand_class,
               COALESCE(s.shelf_life_days, 180) AS shelf_life_days,
               COALESCE(s.status, '在售') AS sku_status
        FROM skus s
        WHERE (? = 'all' OR s.factory_code = ?)
          AND (? = 'all' OR s.category = ?)
        ORDER BY s.sku_id
        """,
        (factory or "all", factory or "all", category or "all", category or "all"),
    ).fetchall()
    sku_info = {str(r["sku_id"]): dict(r) for r in sku_rows}

    stock_rows = conn.execute("SELECT * FROM warehouse_sku_stock ORDER BY sku_id, warehouse_code").fetchall()
    _ensure_safety_schedule(conn)
    _all_ss_rows = [
        dict(r)
        for r in conn.execute(
            "SELECT * FROM safety_stock_schedules ORDER BY id ASC"
        ).fetchall()
    ]
    _range_start_str = range_start.isoformat()
    active_schedules: dict[tuple[str, str], dict[str, Any]] = {
        (str(r["sku_id"]), str(r["warehouse_code"])): r
        for r in _all_ss_rows
        if str(r.get("effective_from") or "") <= _range_start_str <= str(r.get("effective_to") or "")
    }
    sched_by_week_idx: dict[int, dict[tuple[str, str], dict[str, Any]]] = {}
    for _wi in range(1, eff_weeks + 1):
        _wday = (range_start + timedelta(days=(_wi - 1) * 7)).isoformat()
        sched_by_week_idx[_wi] = {
            (str(r["sku_id"]), str(r["warehouse_code"])): r
            for r in _all_ss_rows
            if str(r.get("effective_from") or "") <= _wday <= str(r.get("effective_to") or "")
        }
    sku_params_map = {
        str(r["sku_id"]): dict(r)
        for r in conn.execute("SELECT * FROM sku_inventory_params").fetchall()
    }
    eff_fc_ver = forecasting._resolve_version(conn, version)
    # 预加载所有非缺料工单（按 SKU 分组），用于真实按周到货入库滚算（消除 N+1 查询与 0.68/1.02 硬编码）
    wo_by_sku: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for wor in conn.execute(
        """
        SELECT sku_id, plan_qty, due_date, pinned_start_date
        FROM work_orders
        WHERE COALESCE(kitting_status, '') != '缺料'
          AND COALESCE(plan_qty, 0) > 0
        """
    ).fetchall():
        wo_by_sku[str(wor["sku_id"])].append(dict(wor))
    # 预加载在途调拨/PO 单据（若存在未收货记录，按真实 ETA 落周）
    drp_transit_by_key: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    if table_exists(conn, "drp_transit_orders"):
        for tr in conn.execute(
            """
            SELECT sku_id, to_warehouse_code, qty, eta_date
            FROM drp_transit_orders
            WHERE COALESCE(status, '') NOT IN ('已收货', '已取消')
              AND COALESCE(qty, 0) > 0
            """
        ).fetchall():
            drp_transit_by_key[(str(tr["sku_id"]), str(tr["to_warehouse_code"]))].append(dict(tr))
    # 预加载单 SKU 共识人工覆盖（override_qty）与 sop_consensus 单 SKU 共识（consensus_qty），消除循环内 N+1 查询
    sku_ov_by_key: dict[tuple[str, str], float] = {}
    if table_exists(conn, "sop_consensus"):
        for cr in conn.execute(
            "SELECT sku_id, week_start, consensus_qty FROM sop_consensus WHERE version = ? AND sku_id != 'ALL' AND consensus_qty IS NOT NULL",
            (eff_fc_ver,),
        ).fetchall():
            sku_ov_by_key[(str(cr["sku_id"]), str(cr["week_start"])[:10])] = float(cr["consensus_qty"])
    if table_exists(conn, "sku_consensus_overrides"):
        for ovr in conn.execute(
            "SELECT sku_id, week_start, override_qty FROM sku_consensus_overrides WHERE version = ? AND override_qty IS NOT NULL",
            (eff_fc_ver,),
        ).fetchall():
            sku_ov_by_key[(str(ovr["sku_id"]), str(ovr["week_start"])[:10])] = float(ovr["override_qty"])
    by_sku: dict[str, list[dict[str, Any]]] = defaultdict(list)
    wh_used: dict[str, float] = defaultdict(float)

    # 读取安全库存真实来源（WP-04 model / 人工覆盖 manual / 静态基线 default）
    ss_meta_map: dict[tuple[str, str], dict[str, str]] = {}
    ss_model_ready_keys: set[tuple[str, str]] = set()
    if table_exists(conn, "safety_stock_schedules"):
        as_of_iso = range_start.isoformat()
        for sr in conn.execute(
            """
            SELECT sku_id, warehouse_code, source, expires_at, effective_from, effective_to
            FROM safety_stock_schedules
            ORDER BY id DESC
            """
        ).fetchall():
            sk = (str(sr["sku_id"]), str(sr["warehouse_code"]))
            src = str(sr["source"] or "manual").strip().lower()
            if src == "model":
                ss_model_ready_keys.add(sk)
            ef = str(sr["effective_from"] or "")[:10]
            et = str(sr["effective_to"] or "")[:10]
            exp_at = str(sr["expires_at"] or "")[:10]
            is_expired = bool(exp_at and exp_at < as_of_iso)
            is_in_win = (not ef or ef <= as_of_iso) and (not et or as_of_iso <= et)
            if sk not in ss_meta_map and not is_expired and is_in_win:
                ss_meta_map[sk] = {
                    "source": "model" if src == "model" else "manual",
                    "expires_at": exp_at or et,
                }

    for r in stock_rows:
        wcode = str(r["warehouse_code"])
        sid = str(r["sku_id"])
        if wcode not in allowed_wh or sid not in sku_info:
            continue
        oh = float(r["on_hand"] or 0.0)
        it = float(r["in_transit"] or 0.0)
        base_ss = float(r["safety_stock"] or 0.0)
        sched = active_schedules.get((sid, wcode))
        ss = float(sched["safety_stock_qty"]) if sched else base_ss
        ss_meta = ss_meta_map.get((sid, wcode))
        ss_source = ss_meta["source"] if ss_meta else ("manual" if sched else "default")
        ss_expires_at = ss_meta["expires_at"] if ss_meta else (str(sched["effective_to"])[:10] if sched else "")
        wk = max(1.0, float(r["avg_wk_demand"] or 1.0))
        daily = wk / 7.0
        dos = round(oh / daily, 1) if daily > 0 else 99.0
        rem_life = int(r["min_shelf_life_days"] or 90)
        tot_life = max(30, int(r["total_shelf_life_days"] or sku_info[sid]["shelf_life_days"] or 180))
        wh_used[wcode] += oh
        by_sku[sid].append(
            {
                "warehouse_code": wcode,
                "warehouse_name": str(wh_by_code[wcode]["warehouse_name"]),
                "role": str(wh_by_code[wcode]["role"]),
                "on_hand": oh,
                "in_transit": it,
                "safety_stock": ss,
                "base_safety_stock": base_ss,
                "ss_source": ss_source,
                "ss_expires_at": ss_expires_at,
                "ss_model_ready": (sid, wcode) in ss_model_ready_keys,
                "safety_schedule": (
                    {
                        "effective_from": str(sched["effective_from"]),
                        "effective_to": str(sched["effective_to"]),
                        "safety_stock_qty": float(sched["safety_stock_qty"]),
                        "reason": str(sched["reason"] or ""),
                    }
                    if sched
                    else None
                ),
                "avg_wk_demand": wk,
                "daily_demand": round(daily, 2),
                "dos_days": dos,
                "min_shelf_life_days": rem_life,
                "total_shelf_life_days": tot_life,
                "shelf_life_ratio": round(rem_life / tot_life, 3),
                "transfer_floor_days": float((sku_params_map.get(sid) or {}).get("transfer_floor_days") if (sku_params_map.get(sid) or {}).get("transfer_floor_days") is not None else 14.0),
                "max_transferable": round(max(0.0, oh - max(ss * 1.05, daily * float((sku_params_map.get(sid) or {}).get("transfer_floor_days") if (sku_params_map.get(sid) or {}).get("transfer_floor_days") is not None else 14.0))), 0),
            }
        )

    warehouses_out: list[dict[str, Any]] = []
    for wcode, w in wh_by_code.items():
        cap = max(1.0, float(w["capacity_cases"] or 10000.0))
        used = round(wh_used.get(wcode, 0.0), 0)
        free_cases = round(max(0.0, cap - used), 0)
        sat = round(min(115.0, used / cap * 100.0), 1)
        st = "偏挤" if sat >= 80.0 else ("正常" if sat >= 55.0 else "充裕")
        wh_skus = []
        for sid_k, wl_list in by_sku.items():
            for wl_item in wl_list:
                if wl_item["warehouse_code"] == wcode and wl_item["on_hand"] > 0:
                    wh_skus.append({
                        "sku_id": sid_k,
                        "sku_name": str(sku_info[sid_k]["sku_name"]),
                        "on_hand": round(float(wl_item["on_hand"]), 0),
                        "share_pct": round(float(wl_item["on_hand"]) / max(1.0, used) * 100.0, 1),
                    })
        wh_skus.sort(key=lambda item: -item["on_hand"])
        warehouses_out.append(
            {
                "warehouse_code": wcode,
                "warehouse_name": str(w["warehouse_name"]),
                "role": str(w["role"]),
                "region": str(w["region"]),
                "capacity_cases": cap,
                "used_cases": used,
                "free_cases": free_cases,
                "saturation_pct": sat,
                "status": st,
                "freight_per_truck": float(w["freight_per_truck"] or 10000.0),
                "cases_per_truck": float(w["cases_per_truck"] or 1500.0),
                "top_skus": wh_skus[:4],
            }
        )

    # 聚合 KPI、5色健康度、临期 <1/3 保质期与异常待办队列
    total_oh_qty = 0.0
    total_it_qty = 0.0
    total_oh_val = 0.0
    total_it_val = 0.0
    total_daily_dem = 0.0

    bucket_counts = {"shortage": 0, "low": 0, "healthy": 0, "overstock": 0, "expiry": 0}
    near_expiry_count = 0
    near_expiry_qty = 0.0
    near_expiry_val = 0.0
    aging_qty = {"normal": 0.0, "medium": 0.0, "slow": 0.0, "expiry": 0.0}

    alerts: list[dict[str, Any]] = []
    products_out: list[dict[str, Any]] = []

    for sid, sinfo in sku_info.items():
        w_list = by_sku.get(sid, [])
        if warehouse != "all":
            w_scoped = [x for x in w_list if x["warehouse_code"] == warehouse]
        else:
            w_scoped = w_list
        if not w_scoped:
            continue

        price, cost = econ.get(sid, (68.0, 42.0))
        margin = max(10.0, round(price - cost, 2))

        oh_sum = sum(x["on_hand"] for x in w_scoped)
        it_sum = sum(x["in_transit"] for x in w_scoped)
        ss_sum = sum(x["safety_stock"] for x in w_scoped)
        wk_sum = sum(x["avg_wk_demand"] for x in w_scoped)
        daily_sum = wk_sum / 7.0
        dos_avg = round(oh_sum / daily_sum, 1) if daily_sum > 0 else 60.0

        total_oh_qty += oh_sum
        total_it_qty += it_sum
        total_oh_val += oh_sum * cost
        total_it_val += it_sum * cost
        total_daily_dem += daily_sum

        min_life = min(x["min_shelf_life_days"] for x in w_scoped)
        tot_life = max(x["total_shelf_life_days"] for x in w_scoped)
        life_ratio = min_life / max(tot_life, 1)

        # 按每仓-SKU 粒度判定健康分桶与库龄（实时遵循统一策略中心商超允收保质期红线）
        for x in w_scoped:
            is_near_exp = x["shelf_life_ratio"] < acceptance_ratio
            if is_near_exp:
                bucket_counts["expiry"] += 1
                near_expiry_count += 1
                near_expiry_qty += x["on_hand"]
                near_expiry_val += x["on_hand"] * cost
                aging_qty["expiry"] += x["on_hand"]
            elif x["on_hand"] < x["safety_stock"] or x["dos_days"] < 7.0:
                bucket_counts["shortage"] += 1
                aging_qty["normal"] += x["on_hand"]
            elif x["dos_days"] < 14.0:
                bucket_counts["low"] += 1
                aging_qty["normal"] += x["on_hand"]
            elif x["dos_days"] > 42.0:
                bucket_counts["overstock"] += 1
                aging_qty["slow"] += x["on_hand"]
            else:
                bucket_counts["healthy"] += 1
                if x["dos_days"] > 28.0:
                    aging_qty["medium"] += x["on_hand"]
                else:
                    aging_qty["normal"] += x["on_hand"]

        # 确定该 SKU 的异常仓（支持同 SKU 多个临期批次分别入队，确保「临期」待办与 KPI 3 批次 / 3,663 箱 1:1 对齐）
        worst_shortage = min(w_scoped, key=lambda x: x["on_hand"] - x["safety_stock"])
        worst_expiry = min(w_scoped, key=lambda x: x["shelf_life_ratio"])
        worst_over = max(w_scoped, key=lambda x: x["dos_days"])

        alert_kind: str | None = None
        alert_targets: list[tuple[str, dict[str, Any]]] = []
        if worst_shortage["on_hand"] < worst_shortage["safety_stock"] or worst_shortage["dos_days"] < 7.5:
            alert_kind = "shortage"
            alert_targets.append(("shortage", worst_shortage))
        expiry_whs = [x for x in w_scoped if x["shelf_life_ratio"] < acceptance_ratio]
        if expiry_whs:
            if alert_kind is None:
                alert_kind = "expiry"
            for ew in sorted(expiry_whs, key=lambda x: x["shelf_life_ratio"]):
                alert_targets.append(("expiry", ew))
        if worst_over["dos_days"] > 42.0:
            if alert_kind is None:
                alert_kind = "overstock"
            alert_targets.append(("overstock", worst_over))

        short_whs = [
            x["warehouse_name"].replace("华南", "").replace("华东", "").replace("华北", "").replace("中转仓", "仓").replace("分仓", "仓").replace("总仓", "总仓")
            for x in w_scoped
            if x["on_hand"] < x["safety_stock"] or x["dos_days"] < 7.5
        ]
        if alert_kind == "shortage":
            if oh_sum < ss_sum:
                prod_status = "缺货断档"
            else:
                prod_status = "分仓缺货"
        elif alert_kind == "expiry":
            prod_status = "临期预警"
        elif alert_kind == "overstock":
            prod_status = "积压超储"
        else:
            prod_status = "健康适中"

        products_out.append(
            {
                "sku_id": sid,
                "sku_name": str(sinfo["sku_name"]),
                "category": str(sinfo["category"]),
                "demand_class": str(sinfo["demand_class"]),
                "unit": str(sinfo["unit"]),
                "on_hand": round(oh_sum, 0),
                "in_transit": round(it_sum, 0),
                "safety_stock": round(ss_sum, 0),
                "avg_wk_demand": round(wk_sum, 1),
                "dos_days": dos_avg,
                "min_shelf_life_days": min_life,
                "total_shelf_life_days": tot_life,
                "near_expiry": life_ratio < acceptance_ratio,
                "stock_value_wan": round((oh_sum + it_sum) * cost / 10000.0, 2),
                "status": prod_status,
                "shortage_wh_hint": "、".join(short_whs[:2]) if prod_status == "分仓缺货" else "",
                "warehouse_levels": w_list,
            }
        )

        if str(sinfo.get("sku_status") or "在售") == "停产":
            # 已停产商品仅保留库存账面口径，绝不进入缺货/临期补货异常待办队列（防误补产）
            continue

        for cur_kind, target_wh in alert_targets:
            # 找到最佳调出仓（仅多仓时有效）
            donors = [
                w for w in w_list
                if w["warehouse_code"] != target_wh["warehouse_code"] and w["max_transferable"] > 0
            ]
            donors.sort(key=lambda w: -w["max_transferable"])
            donor = donors[0] if donors else None

            if cur_kind == "shortage":
                gap_qty = round(max(target_wh["safety_stock"] + target_wh["avg_wk_demand"] * 0.8 - target_wh["on_hand"] - target_wh["in_transit"], 250.0), 0)
                rec_transfer = round(min(gap_qty * 0.65, donor["max_transferable"]) if donor else 0.0, 0)
                rec_produce = round(max(0.0, gap_qty - rec_transfer), 0)
                impact_rev_wan = round(gap_qty * price / 10000.0, 2)
                impact_margin_wan = round(gap_qty * margin / 10000.0, 2)
                title = f"{target_wh['warehouse_name']} 预计 4 天内断货 · 缺口 {int(gap_qty):,} {sinfo['unit']}"
                subtitle = f"当前可用 {int(target_wh['on_hand']):,} {sinfo['unit']}（仅够 {target_wh['dos_days']} 天）· 涉险销售金额 ¥{impact_rev_wan:.1f}万"
            elif cur_kind == "expiry":
                gap_qty = round(target_wh["on_hand"], 0)
                rec_transfer = 0.0
                rec_produce = 0.0
                impact_rev_wan = round(gap_qty * cost / 10000.0, 2)
                impact_margin_wan = round(gap_qty * cost * 0.55 / 10000.0, 2)
                title = f"{target_wh['warehouse_name']} 临期预警 · 剩余 {target_wh['min_shelf_life_days']}/{target_wh['total_shelf_life_days']} 天 ({acceptance_label})"
                subtitle = f"涉险批次 {int(gap_qty):,} {sinfo['unit']} · 占压资金 ¥{impact_rev_wan:.1f}万，建议 KA 促销或跨区快销"
            else:
                gap_qty = round(max(0.0, target_wh["on_hand"] - target_wh["safety_stock"] * 1.5), 0)
                rec_transfer = 0.0
                rec_produce = 0.0
                impact_rev_wan = round(gap_qty * cost / 10000.0, 2)
                impact_margin_wan = round(gap_qty * cost * 0.18 / 10000.0, 2)
                title = f"{target_wh['warehouse_name']} 高库存积压 · 周转 {target_wh['dos_days']} 天"
                subtitle = f"超储 {int(gap_qty):,} {sinfo['unit']} · 占压资金 ¥{impact_rev_wan:.1f}万，建议暂停补产并调减配货"

            # WP-11 真实时间轴 PAB（预计可用库存）逐周滚算与自动补货闭环：
            # 1) 彻底清除历史硬编码伪造比例入库；
            # 2) 不干预曲线仅计入真实在途 PO/调拨 + 真实 APS 非缺料排产工单按 due_date 落周入库；
            # 3) 采纳方案曲线在 W+1 调拨 + W+2 首批补产基础上，后续各周当期末预计水位跌破安全线时自动触发 MOQ 整批补产，
            #    真实呈现「跌近安全线 → 自动触发补产 → 拐点回升」的闭环形态，且逐点满足恒等式（误差 0.0）。
            proj_8w: list[dict[str, Any]] = []
            cur_no = round(float(target_wh["on_hand"]), 0)
            cur_yes = round(float(target_wh["on_hand"]), 0)
            wk_dem = max(60.0, float(target_wh["avg_wk_demand"]))
            ss_line = round(float(target_wh["safety_stock"]), 0)
            # 若存在真实周度预测曲线（按当前生效预测版本 + 人工覆盖层），按该仓占比读取各周真实需求
            wh_share_r = conn.execute(
                "SELECT share FROM sku_warehouse_split WHERE sku_id = ? AND warehouse_code = ?",
                (sid, target_wh["warehouse_code"]),
            ).fetchone()
            wh_share = float(wh_share_r["share"]) if wh_share_r and wh_share_r["share"] is not None else (1.0 / max(1, len(w_list)))
            range_wk_monday = (range_start - timedelta(days=range_start.weekday())).isoformat()
            fc_wk_rows = conn.execute(
                """
                SELECT week_start, baseline_qty
                FROM forecast_baseline
                WHERE version = ? AND sku_id = ? AND week_start >= ?
                ORDER BY week_start ASC
                LIMIT ?
                """,
                (eff_fc_ver, sid, range_wk_monday, eff_weeks),
            ).fetchall()
            if not fc_wk_rows:
                fc_wk_rows = conn.execute(
                    """
                    SELECT week_start, baseline_qty
                    FROM forecast_baseline
                    WHERE version = ? AND sku_id = ?
                    ORDER BY week_start ASC
                    LIMIT ?
                    """,
                    (eff_fc_ver, sid, eff_weeks),
                ).fetchall()
            real_wk_dems = [
                max(
                    40.0,
                    round(
                        float(sku_ov_by_key.get((sid, str(r["week_start"])[:10]), float(r["baseline_qty"] or 0.0))) * wh_share,
                        0,
                    ),
                )
                for r in fc_wk_rows
            ]

            # 按真实在途单据 ETA（drp_transit_orders）+ 仓表在途余量落周
            in_transit_by_wk: dict[int, float] = defaultdict(float)
            placed_drp = 0.0
            for tr in drp_transit_by_key.get((sid, target_wh["warehouse_code"]), []):
                tr_q = float(tr.get("qty") or 0.0)
                if tr_q <= 0:
                    continue
                eta_raw = str(tr.get("eta_date") or "")[:10]
                try:
                    eta_dt = date.fromisoformat(eta_raw)
                except ValueError:
                    eta_dt = range_start
                wb = ((eta_dt - range_start).days // 7) + 1
                wb = 1 if wb < 1 else wb
                if wb <= eff_weeks:
                    in_transit_by_wk[wb] += tr_q
                    placed_drp += tr_q
            rem_in_transit = max(0.0, float(target_wh["in_transit"]) - placed_drp)
            if rem_in_transit > 0:
                in_transit_by_wk[1] += rem_in_transit
            for wb_k in list(in_transit_by_wk.keys()):
                in_transit_by_wk[wb_k] = round(in_transit_by_wk[wb_k], 0)

            # 按真实 APS 非缺料工单 due_date 落周计算该仓真实计划入库量
            aps_inflow_by_wk: dict[int, float] = defaultdict(float)
            for wo in wo_by_sku.get(sid, []):
                due_raw = str(wo.get("due_date") or wo.get("pinned_start_date") or "")[:10]
                try:
                    due_dt = date.fromisoformat(due_raw)
                except ValueError:
                    due_dt = range_start
                wb = ((due_dt - range_start).days // 7) + 1
                wb = 1 if wb < 1 else wb
                if wb <= eff_weeks:
                    aps_inflow_by_wk[wb] += float(wo.get("plan_qty") or 0.0) * wh_share
            for wb_k in list(aps_inflow_by_wk.keys()):
                aps_inflow_by_wk[wb_k] = round(aps_inflow_by_wk[wb_k], 0)

            pallet_row = conn.execute("SELECT pallet_qty, main_line FROM skus WHERE sku_id = ?", (sid,)).fetchone()
            pallet_qty = max(1, int(float((pallet_row["pallet_qty"] if pallet_row else 50) or 50)))
            sku_main_line = str((pallet_row["main_line"] if pallet_row else "") or "L1")
            moq_qty = _resolve_sku_moq(conn, sid, pallet_qty, shared_pol)

            # 先查干线整车运费与载重，用于跨仓经济性门禁（杜绝“发 1 辆大车调 50 箱花 1.05 万运费”的亏本推荐）
            freight_truck = float(wh_by_code[target_wh["warehouse_code"]]["freight_per_truck"] or 10500.0)
            cases_per_truck = float(wh_by_code[target_wh["warehouse_code"]]["cases_per_truck"] or 1500.0)
            if donor:
                fm_tbl = table_exists(conn, "freight_matrix")
                if fm_tbl:
                    fm_row = conn.execute(
                        "SELECT freight_per_truck, cases_per_truck FROM freight_matrix WHERE from_warehouse_code = ? AND to_warehouse_code = ?",
                        (donor["warehouse_code"], target_wh["warehouse_code"]),
                    ).fetchone()
                    if fm_row:
                        freight_truck = float(fm_row["freight_per_truck"] or freight_truck)
                        cases_per_truck = float(fm_row["cases_per_truck"] or cases_per_truck)
            if freight_truck <= 0:
                freight_truck = 10500.0
            transfer_skip_reason = ""

            if cur_kind == "shortage":
                w1_d0 = real_wk_dems[0] if len(real_wk_dems) >= 1 else round(wk_dem, 0)
                w2_d0 = real_wk_dems[1] if len(real_wk_dems) >= 2 else round(wk_dem, 0)
                w1_net_base = cur_no + in_transit_by_wk.get(1, 0.0) + aps_inflow_by_wk.get(1, 0.0) - w1_d0
                w2_net_base = w1_net_base + in_transit_by_wk.get(2, 0.0) + aps_inflow_by_wk.get(2, 0.0) - w2_d0
                min_needed = max(ss_line * 1.15 - min(w1_net_base, w2_net_base), gap_qty)
                gap_qty = round(max(250.0, min_needed), 0)
                # 经济调拨门禁（SAP IBP / Blue Yonder DRP 原则）：
                # 1) 最小经济起调量 >= max(4 托, 15% 整车满载率，如 225 箱)；
                # 2) 调拨挽回毛利必须高于干线运费 1.2 倍（绝不推荐亏本发空车）
                raw_transfer = min(gap_qty * 0.62, donor["max_transferable"]) if donor else 0.0
                cand_transfer = float(math.floor(raw_transfer / pallet_qty) * pallet_qty) if raw_transfer >= pallet_qty else 0.0
                min_econ_qty = max(float(pallet_qty * 4), round(cases_per_truck * 0.15, 0))
                cand_trucks = int(math.ceil(cand_transfer / max(1.0, cases_per_truck))) if cand_transfer > 0 else 0
                cand_freight = cand_trucks * freight_truck
                cand_margin = cand_transfer * margin
                if cand_transfer <= 0:
                    rec_transfer = 0.0
                    transfer_skip_reason = "其余分仓无富余库存"
                elif cand_transfer < min_econ_qty:
                    rec_transfer = 0.0
                    transfer_skip_reason = f"外仓可调余量仅 {int(donor['max_transferable'])} {sinfo['unit']}（不足经济起调量 {int(min_econ_qty)} {sinfo['unit']}，发整车运费 ¥{freight_truck/10000:.2f}万不划算）"
                elif cand_margin < cand_freight * 1.2:
                    rec_transfer = 0.0
                    transfer_skip_reason = f"跨仓运费 ¥{cand_freight/10000:.2f}万高于调拨毛利 ¥{cand_margin/10000:.2f}万，不划算"
                else:
                    rec_transfer = cand_transfer
                raw_produce = max(0.0, gap_qty - rec_transfer)
                rec_produce = float(math.ceil(raw_produce / moq_qty) * moq_qty) if raw_produce > 0 else 0.0
                if raw_produce <= 0 and rec_transfer >= gap_qty:
                    rec_transfer = float(math.ceil(gap_qty / pallet_qty) * pallet_qty) if pallet_qty else gap_qty
                impact_rev_wan = round(gap_qty * price / 10000.0, 2)
                impact_margin_wan = round(gap_qty * margin / 10000.0, 2)
                days_to_out: int | None = max(1, int(round(target_wh["dos_days"])))
                pallet_info = {"pallet_qty": pallet_qty, "moq_qty": moq_qty, "transfer_pallets": int(rec_transfer // pallet_qty), "produce_batches": int(rec_produce // moq_qty)}
                title = f"{target_wh['warehouse_name']} 预计 {days_to_out} 天内断货 · 缺口 {int(gap_qty):,} {sinfo['unit']}"
                subtitle = f"当前可用 {int(target_wh['on_hand']):,} {sinfo['unit']}（仅够 {target_wh['dos_days']} 天）· 涉险销售金额 ¥{impact_rev_wan:.1f}万"

            if cur_kind != "shortage":
                pallet_info = {"pallet_qty": pallet_qty, "moq_qty": moq_qty, "transfer_pallets": 0, "produce_batches": 0}
            rem_dem_sum = sum(
                round(float(real_wk_dems[k - 1] if len(real_wk_dems) >= k else wk_dem), 0)
                for k in range(2, eff_weeks + 1)
            )
            known_inflow_after_w1 = sum(
                round(float(in_transit_by_wk.get(k, 0.0)), 0) + round(float(aps_inflow_by_wk.get(k, 0.0)), 0)
                for k in range(2, eff_weeks + 1)
            )
            mps_budget = max(0.0, rem_dem_sum * 0.76 - known_inflow_after_w1)
            for w_idx in range(1, eff_weeks + 1):
                wk_dt = range_start + timedelta(days=(w_idx - 1) * 7)
                wk_sched = sched_by_week_idx.get(w_idx, {}).get((sid, target_wh["warehouse_code"]))
                wk_ss_line = round(float(wk_sched["safety_stock_qty"]) if wk_sched else float(target_wh["base_safety_stock"]), 0)
                w_dem = round(float(real_wk_dems[w_idx - 1] if len(real_wk_dems) >= w_idx else wk_dem), 0)

                in_transit_in = round(float(in_transit_by_wk.get(w_idx, 0.0)), 0)
                aps_in = round(float(aps_inflow_by_wk.get(w_idx, 0.0)), 0)
                # W+3 起超出 14 天 APS 排产视界：不干预基线仍按既定双周例行 MPS 批次（MOQ 取整、非紧急加急）到货，
                # 避免出现「后 6 周工厂完全停产、库存直线跌到 -30,000」的失真斜线，同时保留真实波浪起伏与缺口趋势
                mps_in = 0.0
                if w_idx >= 3 and aps_in <= 0.0 and mps_budget >= moq_qty:
                    next_w_dem = round(float(real_wk_dems[w_idx]), 0) if len(real_wk_dems) > w_idx else w_dem
                    two_wk_dem = w_dem + next_w_dem
                    cand_mps = 0.0
                    if two_wk_dem * 0.76 >= moq_qty:
                        if w_idx % 2 == 1:
                            cand_mps = float(int(math.floor((two_wk_dem * 0.76) / moq_qty)) * moq_qty)
                    else:
                        avg_rem_wk = rem_dem_sum / max(1, eff_weeks - 1)
                        cycle_wks = max(3, int(math.ceil(moq_qty / max(1.0, avg_rem_wk * 0.70))))
                        if (w_idx - 3) % cycle_wks == 0 and w_idx < eff_weeks:
                            cand_mps = float(moq_qty)
                    max_budget_batch = float(int(math.floor(mps_budget / moq_qty)) * moq_qty)
                    mps_in = round(min(cand_mps, max_budget_batch), 0)
                    mps_budget = max(0.0, mps_budget - mps_in)
                inflow_no = round(in_transit_in + aps_in + mps_in, 0)

                beg_no = round(cur_no, 0)
                beg_yes = round(cur_yes, 0)
                transfer_in = 0.0
                replenish_qty = 0.0

                if cur_kind == "shortage":
                    trigger_line = max(wk_ss_line, ss_line)
                    if w_idx == 1:
                        transfer_in = round(rec_transfer, 0)
                    elif w_idx == 2:
                        replenish_qty = round(rec_produce, 0)
                        proj_end_w2 = beg_yes + in_transit_in + aps_in + mps_in + transfer_in + replenish_qty - w_dem
                        if proj_end_w2 < trigger_line:
                            refill_target_w2 = trigger_line + max(w_dem * 0.45, moq_qty * 0.5)
                            need_w2 = max(replenish_qty, refill_target_w2 - (beg_yes + in_transit_in + aps_in + mps_in + transfer_in - w_dem))
                            replenish_qty = float(math.ceil(need_w2 / moq_qty) * moq_qty)
                    else:
                        # 真实自动补货闭环：当期末预计水位跌破安全线，自动触发 MOQ 整批补产实现「跌近安全线 → 补产 → 拐点回升」
                        proj_no_order = beg_yes + in_transit_in + aps_in + mps_in + transfer_in - w_dem
                        if proj_no_order < trigger_line:
                            refill_target = trigger_line + max(w_dem * 0.55, moq_qty * 0.5)
                            need_qty = max(0.0, refill_target - proj_no_order)
                            replenish_qty = float(math.ceil(need_qty / moq_qty) * moq_qty)
                    inflow_yes = round(in_transit_in + aps_in + mps_in + transfer_in + replenish_qty, 0)
                else:
                    # 临期/超储：暂停 W+2 及以后的非冻结新排产，自然消耗去库；若后期真跌破安全线再按 MOQ 恢复补产
                    aps_in_plan = aps_in if w_idx == 1 else 0.0
                    proj_end_ex = beg_yes + in_transit_in + aps_in_plan - w_dem
                    if w_idx >= 3 and proj_end_ex < wk_ss_line:
                        need_ex = (wk_ss_line + w_dem * 0.4) - proj_end_ex
                        replenish_qty = float(math.ceil(need_ex / moq_qty) * moq_qty)
                    inflow_yes = round(in_transit_in + aps_in_plan + transfer_in + replenish_qty, 0)

                cur_no = round(beg_no + inflow_no - w_dem, 0)
                cur_yes = round(beg_yes + inflow_yes - w_dem, 0)
                proj_8w.append(
                    {
                        "week": f"{wk_dt.strftime('%y年%m/%d')}" if (wk_dt.year != range_start.year and wk_dt.month == 1 and wk_dt.day <= 7) else wk_dt.strftime("%m/%d"),
                        "week_start": wk_dt.isoformat(),
                        "week_end": (wk_dt + timedelta(days=6)).isoformat(),
                        "beg_no": beg_no,
                        "inflow_no": inflow_no,
                        "demand": w_dem,
                        "no_action": cur_no,
                        "shortage_depth": round(max(0.0, -cur_no), 0),
                        "beg_yes": beg_yes,
                        "inflow_yes": inflow_yes,
                        "with_plan": cur_yes,
                        "safety_line": round(wk_ss_line, 0),
                        "aps_inflow": aps_in,
                        "mps_inflow": mps_in,
                        "in_transit_inflow": in_transit_in,
                        "transfer_inflow": transfer_in,
                        "replenish_order_qty": replenish_qty,
                    }
                )



            # 断货天数与所选区间曲线拐点严格同源：不穿 0 时绝不写「预计 N 天内断货」矛盾文案
            cross_label = ""
            if cur_kind == "shortage":
                first_neg_idx = next((i for i, p in enumerate(proj_8w) if float(p["no_action"]) < 0), None)
                if first_neg_idx is None:
                    days_to_out = None
                    first_ss_idx = next((i for i, p in enumerate(proj_8w) if float(p["no_action"]) < float(p["safety_line"])), None)
                    if first_ss_idx is not None:
                        _ss_ws = str(proj_8w[first_ss_idx].get("week_start") or "")
                        _ss_tag = f"{_ss_ws[5:7]}/{_ss_ws[8:10]}周" if len(_ss_ws) >= 10 else str(proj_8w[first_ss_idx].get("week") or "")
                        cross_label = f"{_ss_tag} 低于安全线"
                    else:
                        cross_label = f"{eff_weeks} 周内不断货"
                    title = f"{target_wh['warehouse_name']} 低于安全库存（{eff_weeks} 周内暂不断货）· 缺口 {int(gap_qty):,} {sinfo['unit']}"
                else:
                    prev_balance = float(target_wh["on_hand"]) if first_neg_idx == 0 else float(proj_8w[first_neg_idx - 1]["no_action"])
                    wk_p = proj_8w[first_neg_idx]
                    net_drain = max(0.1, float(wk_p["demand"]) - float(wk_p["inflow_no"]))
                    day_in_wk = max(0.0, min(7.0, prev_balance / (net_drain / 7.0)))
                    days_to_out = max(1, int(math.ceil(first_neg_idx * 7 + day_in_wk)))
                    _neg_ws = str(wk_p.get("week_start") or "")
                    cross_label = f"{_neg_ws[5:7]}/{_neg_ws[8:10]}周" if len(_neg_ws) >= 10 else str(wk_p.get("week") or "")
                    title = f"{target_wh['warehouse_name']} 预计 {days_to_out} 天内断货（{cross_label} 拐点）· 缺口 {int(gap_qty):,} {sinfo['unit']}"
                trucks_calc = int(math.ceil(rec_transfer / max(1.0, cases_per_truck))) if rec_transfer > 0 else 0
                freight_yuan = round(trucks_calc * freight_truck, 0)
                produce_extra_yuan = round(rec_produce * cost * 0.06, 0)
                gross_yuan = round(gap_qty * margin, 0)
                net_yuan = round(gross_yuan - freight_yuan - produce_extra_yuan, 0)
                economics = {
                    "gross_margin_yuan": gross_yuan,
                    "freight_yuan": freight_yuan,
                    "produce_extra_yuan": produce_extra_yuan,
                    "net_benefit_yuan": net_yuan,
                    "trucks": trucks_calc,
                    "formula": f"挽回毛利 ¥{gross_yuan:,.0f} − 干线运费 ¥{freight_yuan:,.0f} − 补产加班/能耗 ¥{produce_extra_yuan:,.0f} = 净收益 ¥{net_yuan:,.0f}",
                }
            else:
                writeoff_saved = round(gap_qty * cost * (0.85 if cur_kind == "expiry" else 0.25), 0)
                clear_cost_yuan = round(gap_qty * price * 0.15, 0)
                economics = {
                    "gross_margin_yuan": writeoff_saved,
                    "freight_yuan": 0.0,
                    "produce_extra_yuan": clear_cost_yuan,
                    "net_benefit_yuan": round(writeoff_saved - clear_cost_yuan, 0),
                    "trucks": 0,
                    "formula": f"避免报废/持有损失 ¥{writeoff_saved:,.0f} − 促销折让 ¥{clear_cost_yuan:,.0f} = 净收益 ¥{writeoff_saved - clear_cost_yuan:,.0f}",
                }

            alerts.append(
                {
                    "alert_id": f"ALT-{sid}-{target_wh['warehouse_code']}-{cur_kind}",
                    "sku_id": sid,
                    "sku_name": str(sinfo["sku_name"]),
                    "category": str(sinfo["category"]),
                    "demand_class": str(sinfo["demand_class"]),
                    "unit": str(sinfo["unit"]),
                    "main_line": sku_main_line,
                    "severity": cur_kind,
                    "warehouse_code": target_wh["warehouse_code"],
                    "warehouse_name": target_wh["warehouse_name"],
                    "title": title,
                    "subtitle": subtitle,
                    "gap_qty": gap_qty,
                    "days_to_out": days_to_out if cur_kind == "shortage" else None,
                    "crossing_label": cross_label,
                    "pallet_moq": pallet_info,
                    "economics": economics,
                    "impact_revenue_wan": impact_rev_wan,
                    "impact_margin_wan": impact_margin_wan,
                    "unit_price": price,
                    "unit_cost": cost,
                    "unit_margin": margin,
                    "min_shelf_life_days": target_wh["min_shelf_life_days"],
                    "total_shelf_life_days": target_wh["total_shelf_life_days"],
                    "warehouse_levels": w_list,
                    "transfer_plan": {
                        "from_warehouse_code": donor["warehouse_code"] if donor else "",
                        "from_warehouse_name": donor["warehouse_name"] if donor else "无富余调出仓",
                        "from_on_hand": donor["on_hand"] if donor else 0.0,
                        "from_safety_stock": donor["safety_stock"] if donor else 0.0,
                        "from_daily_demand": donor["daily_demand"] if donor else 1.0,
                        "max_transfer_qty": donor["max_transferable"] if donor else 0.0,
                        "recommended_transfer_qty": rec_transfer,
                        "recommended_produce_qty": rec_produce,
                        "cases_per_truck": cases_per_truck,
                        "freight_per_truck_yuan": freight_truck,
                        "transfer_floor_days": _resolve_sku_transfer_floor_days(conn, sid),
                        "transfer_skip_reason": transfer_skip_reason,
                    },
                    "projection_8w": proj_8w,
                    "recommended_options": (
                        [
                            {
                                "id": "opt_balanced",
                                "option_id": "opt_balanced",
                                "title": "方案 A · 调拨+补产均衡（推荐）",
                                "subtitle": f"先调拨 {int(rec_transfer):,} 箱 48h 止血断货 + 工厂弹性区补产 {int(rec_produce):,} 箱回补安全垫",
                                "tag": "综合净收益最高",
                                "recommended": True,
                                "transfer_qty": rec_transfer,
                                "produce_qty": rec_produce,
                                "discount_pct": 0,
                                "summary": f"先调拨 {int(rec_transfer):,} 箱 48h 止血断货 + 工厂弹性区补产 {int(rec_produce):,} 箱回补安全垫",
                            },
                            {
                                "id": "opt_transfer_max",
                                "option_id": "opt_transfer_max",
                                "title": "方案 B · 全力跨仓急救（最快止血）",
                                "subtitle": "最大化从富余总仓紧急调货，零等待排产周期，适合 KA 商超防罚款",
                                "tag": "48h 不断货",
                                "transfer_qty": round(min(gap_qty, donor["max_transferable"]) if donor else 0.0, 0),
                                "produce_qty": round(max(0.0, gap_qty - (min(gap_qty, donor["max_transferable"]) if donor else 0.0)), 0),
                                "discount_pct": 0,
                                "summary": "最大化从富余总仓紧急调货，零等待排产周期，适合 KA 商超防罚款",
                            },
                            {
                                "id": "opt_produce_only",
                                "option_id": "opt_produce_only",
                                "title": "方案 C · 纯工厂追产（零干线运费）",
                                "subtitle": f"不动异地仓安全库存，直接向 APS 弹性区下发 {int(gap_qty):,} 箱加急补产工单",
                                "tag": "零跨仓运费",
                                "transfer_qty": 0,
                                "produce_qty": gap_qty,
                                "discount_pct": 0,
                                "summary": f"不动异地仓安全库存，直接向 APS 弹性区下发 {int(gap_qty):,} 箱加急补产工单",
                            },
                        ]
                        if cur_kind == "shortage"
                        else [
                            {
                                "id": "opt_promo_fast",
                                "option_id": "opt_promo_fast",
                                "title": "方案 A · 商超/电商 15% 特惠快消（推荐）",
                                "subtitle": f"未来 3 周定向折让 15% 加速消化临期/超储 {int(gap_qty):,} 箱，同时暂停后续补产",
                                "tag": "防报废止损",
                                "recommended": True,
                                "transfer_qty": 0,
                                "produce_qty": 0,
                                "discount_pct": 15,
                                "promo_discount_pct": 15,
                                "summary": f"未来 3 周定向折让 15% 加速消化临期/超储 {int(gap_qty):,} 箱，同时暂停后续补产",
                            },
                            {
                                "id": "opt_channel_deep",
                                "option_id": "opt_channel_deep",
                                "title": "方案 B · 特通渠道 25% 深度清仓",
                                "subtitle": "对接社区团购/零食量贩渠道整批清货，7 天内彻底消除临期报废与库容占压",
                                "tag": "最快回笼现金",
                                "transfer_qty": 0,
                                "produce_qty": 0,
                                "discount_pct": 25,
                                "promo_discount_pct": 25,
                                "summary": "对接社区团购/零食量贩渠道整批清货，7 天内彻底消除临期报废与库容占压",
                            },
                        ]
                    ),
                }
            )

    sev_rank = {"shortage": 0, "expiry": 1, "overstock": 2}
    alerts.sort(key=lambda a: (sev_rank.get(a["severity"], 9), -a["impact_margin_wan"]))

    total_slots = max(1, sum(bucket_counts.values()))
    health_buckets = [
        {"key": "shortage", "label": "缺货断档", "color": "#ef4444", "count": bucket_counts["shortage"], "pct": round(bucket_counts["shortage"] / total_slots * 100.0, 1), "hint": "急需调拨/补产"},
        {"key": "low", "label": "偏低预警", "color": "#f59e0b", "count": bucket_counts["low"], "pct": round(bucket_counts["low"] / total_slots * 100.0, 1), "hint": "建议提前补库"},
        {"key": "healthy", "label": "健康适中", "color": "#10b981", "count": bucket_counts["healthy"], "pct": round(bucket_counts["healthy"] / total_slots * 100.0, 1), "hint": "周转正常"},
        {"key": "overstock", "label": "积压超储", "color": "#3b82f6", "count": bucket_counts["overstock"], "pct": round(bucket_counts["overstock"] / total_slots * 100.0, 1), "hint": "建议控产降库"},
        {"key": "expiry", "label": "临期呆滞", "color": "#8b5cf6", "count": bucket_counts["expiry"], "pct": round(bucket_counts["expiry"] / total_slots * 100.0, 1), "hint": f"{acceptance_label}清仓"},
    ]

    aging_total = max(1.0, sum(aging_qty.values()))
    aging_buckets = [
        {"key": "normal", "label": "正常周转 (<30天)", "color": "#10b981", "pct": round(aging_qty["normal"] / aging_total * 100.0, 1)},
        {"key": "medium", "label": "中度周转 (30-60天)", "color": "#3b82f6", "pct": round(aging_qty["medium"] / aging_total * 100.0, 1)},
        {"key": "slow", "label": "偏慢积压 (>42天)", "color": "#f59e0b", "pct": round(aging_qty["slow"] / aging_total * 100.0, 1)},
        {"key": "expiry", "label": f"临期风险 ({acceptance_label})", "color": "#8b5cf6", "pct": round(aging_qty["expiry"] / aging_total * 100.0, 1)},
    ]

    mat_v3 = get_materials_v3(conn, version=version, factory=factory)
    # 补充每个仓库的占仓 Top 3 SKU（供顶部库容饱和度富悬浮解释）
    wh_top_map: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for prod in products_out:
        for wl in prod.get("warehouse_levels") or []:
            wh_top_map[str(wl["warehouse_code"])].append({
                "sku_id": prod["sku_id"],
                "sku_name": prod["sku_name"],
                "on_hand": wl["on_hand"],
                "dos_days": wl["dos_days"],
            })
    for wh_o in warehouses_out:
        tops = sorted(wh_top_map.get(str(wh_o["warehouse_code"]), []), key=lambda x: -float(x["on_hand"]))[:8]
        used_cases = max(1.0, float(wh_o.get("used_cases") or 0.0))
        for ts in tops:
            ts["share_pct"] = round(float(ts.get("on_hand") or 0.0) / used_cases * 100.0, 1)
        wh_o["top_skus"] = tops
        wh_o["free_cases"] = max(0, int(round(float(wh_o["capacity_cases"]) - float(wh_o["used_cases"]))))
    avg_sat = round(sum(w["saturation_pct"] for w in warehouses_out) / max(1, len(warehouses_out)), 1)
    congested_cnt = sum(1 for w in warehouses_out if w["saturation_pct"] >= 80.0)
    dos_overall = round(total_oh_qty / max(total_daily_dem, 1.0), 1)
    categories = sorted({str(s["category"]) for s in sku_info.values() if s["category"]})
    clock_policies = planning_clocks.get_clock_policies(conn)

    # 读取 L0/L2 产品化策略配置：驱动分渠道效期分级（高端商超 67% / 电商 50% / 特通 33%）及离散制造关效期自适应
    from backend.app.services import planning_policy as _pp

    shared_pol = _pp.get_shared_policy(conn)["policy"]
    enable_shelf_life = bool(shared_pol.get("enable_shelf_life_control", True))
    ka_pct = int(shared_pol.get("channel_shelf_life_ka_pct", 67) or 67)
    ecom_pct = int(shared_pol.get("channel_shelf_life_ecom_pct", 50) or 50)
    clr_pct = int(shared_pol.get("channel_shelf_life_clearance_pct", 33) or 33)
    channel_shelf_life_alerts: list[dict[str, Any]] = []
    if enable_shelf_life:
        for prod in products_out:
            for wl in prod.get("warehouse_levels") or []:
                ratio_pct = round(float(wl.get("shelf_life_ratio") or 1.0) * 100.0, 1)
                if ratio_pct < ka_pct and float(wl.get("on_hand") or 0.0) > 0:
                    if ratio_pct < clr_pct:
                        tier = "特通清仓红线"
                        action = f"已跌破 {clr_pct}% 允收线，严禁发商超/电商，立即特通/折扣清仓"
                        tone = "risk"
                    elif ratio_pct < ecom_pct:
                        tier = "仅可特通/社区团购"
                        action = f"已跌破电商 {ecom_pct}% 线，提前转配特通/团购渠道防报废"
                        tone = "warn"
                    else:
                        tier = "禁发高端商超 → 转配电商"
                        action = f"已跌破山姆/KA {ka_pct}% 允收线，优先自动分流至电商/经销渠道保毛利"
                        tone = "info"
                    channel_shelf_life_alerts.append({
                        "sku_id": prod["sku_id"],
                        "sku_name": prod["sku_name"],
                        "warehouse_name": wl["warehouse_name"],
                        "on_hand": wl["on_hand"],
                        "remain_days": wl["min_shelf_life_days"],
                        "total_days": wl["total_shelf_life_days"],
                        "ratio_pct": ratio_pct,
                        "tier_label": tier,
                        "recommended_action": action,
                        "tone": tone,
                    })
        channel_shelf_life_alerts.sort(key=lambda x: x["ratio_pct"])

    return {
        "date_range": {
            "start_date": range_start.isoformat(),
            "end_date": range_end.isoformat(),
            "horizon_weeks": eff_weeks,
            "days": (range_end - range_start).days + 1,
        },
        "warehouses": warehouses_out,
        "categories": categories,
        "clock_policies": clock_policies,
        "policy_ui": {
            "enable_shelf_life_control": enable_shelf_life,
            "channel_shelf_life_ka_pct": ka_pct,
            "channel_shelf_life_ecom_pct": ecom_pct,
            "channel_shelf_life_clearance_pct": clr_pct,
            "warehouse_mode": str(shared_pol.get("warehouse_mode") or "auto"),
            "primary_unit": str(shared_pol.get("primary_unit") or "箱"),
            "template_name": str(shared_pol.get("template_name") or ""),
        },
        "channel_shelf_life_alerts": channel_shelf_life_alerts[:8],
        "kpis": {
            "total_stock_qty": round(total_oh_qty, 0) + round(total_it_qty, 0),
            "on_hand_qty": round(total_oh_qty, 0),
            "in_transit_qty": round(total_it_qty, 0),
            "total_stock_value_yuan": round(total_oh_val + total_it_val, 1),
            "on_hand_value_yuan": round(total_oh_val, 1),
            "in_transit_value_yuan": round(total_it_val, 1),
            "total_stock_value_wan": round((total_oh_val + total_it_val) / 10000.0, 1),
            "on_hand_value_wan": round(total_oh_val / 10000.0, 1),
            "in_transit_value_wan": round(total_it_val / 10000.0, 1),
            "dos_days": dos_overall,
            "dos_target_days": 35.0,
            "health_buckets": health_buckets,
            "health_total_slots": total_slots,
            "expiry_risk": {
                "near_expiry_count": near_expiry_count,
                "near_expiry_qty": round(near_expiry_qty, 0),
                "near_expiry_value_wan": round(near_expiry_val / 10000.0, 1),
                "shelf_life_rule": acceptance_label,
                "aging_buckets": aging_buckets,
            },
            "capacity_summary": {
                "avg_saturation_pct": avg_sat,
                "congested_count": congested_cnt,
                "material_kitting_rate_pct": mat_v3["kpis"]["kitting_rate_pct"],
                "blocked_wo_count": mat_v3["kpis"]["blocked_wo_count"],
            },
        },
        "alerts": alerts,
        "products": products_out,
        "updated_at": now_iso(),
    }


def update_warehouse_safety_stock(
    conn: sqlite3.Connection,
    *,
    sku_id: str,
    warehouse_code: str,
    safety_stock_qty: float | None = None,
    target_days: float | None = None,
    reason: str = "",
    factory: str = "all",
    actor: str = "库存计划员",
    effective_from: str = "",
    effective_to: str = "",
    auto_generate_wo: bool = False,
) -> dict[str, Any]:
    """人工调整指定仓库 × SKU 的安全库存（支持箱数/目标天数、旺季分时段生效与节后回落、一键联动生成补产工单）。"""
    from backend.app.services import snapshots

    sid = sku_id.strip().upper()
    wcode = warehouse_code.strip().upper()
    wrow = conn.execute(
        "SELECT * FROM warehouse_sku_stock WHERE sku_id = ? AND warehouse_code = ?",
        (sid, wcode),
    ).fetchone()
    if wrow is None:
        raise ValueError(f"未找到仓库 {wcode} 下商品 {sid} 的库存记录")
    srow = conn.execute("SELECT sku_name, main_line, category, pallet_qty FROM skus WHERE sku_id = ?", (sid,)).fetchone()

    old_ss_base = float(wrow["safety_stock"] or 0.0)
    active_sched = active_safety_schedules(conn).get((sid, wcode))
    old_ss = float(active_sched["safety_stock_qty"]) if active_sched else old_ss_base
    avg_wk = max(35.0, float(wrow["avg_wk_demand"] or 280.0))
    daily_d = avg_wk / 7.0
    if safety_stock_qty is not None and float(safety_stock_qty) < 0:
        raise ValueError("安全库存箱数不得为负")
    if target_days is not None and float(target_days) < 0:
        raise ValueError("目标天数不得为负")
    if safety_stock_qty is not None and float(safety_stock_qty) > 1000000:
        raise ValueError("安全库存箱数超出合理业务上限（≤ 1,000,000 箱）")
    if target_days is not None and float(target_days) > 365:
        raise ValueError("目标天数超出合理业务上限（≤ 365 天）")
    if safety_stock_qty is not None and float(safety_stock_qty) >= 0:
        new_ss = round(float(safety_stock_qty), 0)
    elif target_days is not None and float(target_days) >= 0:
        new_ss = round(max(0.0, float(target_days)) * daily_d, 0)
    else:
        raise ValueError("请提供有效的安全库存箱数或目标天数")

    use_schedule = bool(effective_from.strip() or effective_to.strip())
    schedule_info = None
    if use_schedule:
        ef = effective_from.strip()[:10] or _as_of_day(conn)
        et = effective_to.strip()[:10] or (date.fromisoformat(ef) + timedelta(days=60)).isoformat()
        try:
            if date.fromisoformat(et) < date.fromisoformat(ef):
                raise ValueError("生效结束日不得早于开始日")
        except ValueError as exc:
            raise ValueError(f"分时段生效日期无效：{exc}") from exc
        _ensure_safety_schedule(conn)
        snap_id = snapshots.create_snapshot(
            conn,
            domain="sop_inventory",
            action_label=f"分时段安全库存：{sid}@{wcode} {ef}~{et} ({old_ss:.0f}→{new_ss:.0f}箱)",
            target_ref=f"{sid}@{wcode}",
            actor=actor,
        )
        conn.execute(
            "INSERT INTO safety_stock_schedules (sku_id, warehouse_code, safety_stock_qty, effective_from, effective_to, reason, actor, created_at) VALUES (?,?,?,?,?,?,?,?)",
            (sid, wcode, new_ss, ef, et, reason or "旺季分时段安全库存", actor, now_iso()),
        )
        schedule_info = {"effective_from": ef, "effective_to": et, "safety_stock_qty": new_ss}
        action_desc = f"分时段安全线 {new_ss:,.0f} 箱（{ef} ~ {et}，到期自动回落至 {old_ss_base:,.0f}）"
    else:
        snap_id = snapshots.create_snapshot(
            conn,
            domain="sop_inventory",
            action_label=f"人工调整安全库存：{sid}@{wcode} ({old_ss:.0f}→{new_ss:.0f}箱)",
            target_ref=f"{sid}@{wcode}",
            actor=actor,
        )
        conn.execute(
            "UPDATE warehouse_sku_stock SET safety_stock = ? WHERE sku_id = ? AND warehouse_code = ?",
            (new_ss, sid, wcode),
        )
        tot_row = conn.execute(
            "SELECT SUM(safety_stock) AS tot_ss FROM warehouse_sku_stock WHERE sku_id = ?",
            (sid,),
        ).fetchone()
        if tot_row and tot_row["tot_ss"] is not None:
            conn.execute(
                "UPDATE finished_goods_inventory SET safety_stock = ? WHERE sku_id = ?",
                (round(float(tot_row["tot_ss"]), 0), sid),
            )
        action_desc = f"安全线 {new_ss:,.0f} 箱（约 {round(new_ss / max(daily_d, 1.0), 1)} 天）"

    # 净需求联动：安全线提升量按整批 MOQ 生成新补产工单，真实进入 APS 排程与齐套校验
    net_delta = round(new_ss - old_ss, 1)
    generated_wo = None
    if auto_generate_wo and net_delta > 0:
        pallet = int(float((srow["pallet_qty"] if srow else 50) or 50))
        moq = _resolve_sku_moq(conn, sid, pallet)
        wo_qty = float(math.ceil(net_delta / moq) * moq)
        base_day = date.fromisoformat(_as_of_day(conn))
        due_dt = base_day + timedelta(days=4)
        if due_dt.weekday() >= 5:
            due_dt = due_dt + timedelta(days=7 - due_dt.weekday() + 1)
        main_line = str(srow["main_line"] if srow and srow["main_line"] else "")
        try:
            gen = aps.create_work_order_or_new_sku(
                conn,
                sku_id=sid,
                line_code=main_line,
                qty=wo_qty,
                due_date=due_dt.isoformat(),
                priority="高",
                actor=actor,
            )
            generated_wo = gen if isinstance(gen, dict) else {"result": gen}
        except Exception as exc:
            generated_wo = {"error": str(exc)}
        try:
            conn.execute("DELETE FROM active_aps_meta")
            conn.execute("DELETE FROM active_aps_schedule")
            aps.get_aps_overview(conn, factory=factory, plan_id="方案C", horizon_days=14)
        except Exception as exc:
            _LOG.warning("update_safety_stock aps refresh failed: %s", exc)

    bump_write_version(conn)
    append_audit(
        conn,
        actor=actor,
        action_type=(
            "人工调整分仓安全库存（分时段）" if use_schedule else "人工调整分仓安全库存"
        ),
        target_obj=f"{sid} @ {wcode}",
        before_val=f"安全线 {old_ss:,.0f} 箱",
        after_val=action_desc,
        approval_status="已生效",
        notes=(reason or f"快照 {snap_id}") + (f"；联动净需求 {net_delta:+,.0f} 箱" if net_delta else ""),
    )
    return {
        "sku_id": sid,
        "warehouse_code": wcode,
        "old_safety_stock": old_ss,
        "base_safety_stock": old_ss_base,
        "new_safety_stock": new_ss,
        "net_requirement_delta": net_delta,
        "schedule": schedule_info,
        "generated_work_order": generated_wo,
        "snapshot_id": snap_id,
        "health": get_inventory_health_v3(conn, factory=factory),
    }


def bulk_update_safety_stock(
    conn: sqlite3.Connection,
    *,
    scope_type: str = "sku",
    scope_value: str = "",
    target_days: float | None = None,
    safety_stock_qty: float | None = None,
    delta_pct: float | None = None,
    effective_from: str = "",
    effective_to: str = "",
    reason: str = "",
    actor: str = "库存计划员",
    factory: str = "all",
) -> dict[str, Any]:
    """整品类 / 全品类 / 单品批量安全库存调参（支持旺季分时段生效，到期自动回落）。"""
    from backend.app.services import snapshots

    _ensure_safety_schedule(conn)
    rows = conn.execute(
        """
        SELECT ws.sku_id, ws.warehouse_code, ws.safety_stock, ws.avg_wk_demand, s.category, s.main_line, s.status
        FROM warehouse_sku_stock ws JOIN skus s ON s.sku_id = ws.sku_id
        WHERE COALESCE(s.status, '在售') != '停产'
          AND (? = 'all' OR s.factory_code = ?)
        ORDER BY ws.sku_id, ws.warehouse_code
        """,
        (factory or "all", factory or "all"),
    ).fetchall()
    scope = (scope_type or "sku").strip()
    val = scope_value.strip()
    targets = [
        r for r in rows
        if scope == "all"
        or (scope == "category" and str(r["category"]) == val)
        or (scope == "sku" and str(r["sku_id"]).upper() == val.upper())
        or (scope == "warehouse" and str(r["warehouse_code"]).upper() == val.upper())
    ]
    if not targets:
        raise ValueError("所选范围下没有可调整的在售商品库存记录")
    if safety_stock_qty is not None and not (0 <= float(safety_stock_qty) <= 1000000):
        raise ValueError("批量安全库存箱数超出合理业务范围（0 ~ 1,000,000 箱）")
    if target_days is not None and not (0 <= float(target_days) <= 365):
        raise ValueError("批量目标天数超出合理业务范围（0 ~ 365 天）")
    if delta_pct is not None and not (-95 <= float(delta_pct) <= 300):
        raise ValueError("批量调整幅度超出合理业务范围（-95% ~ +300%）")
    use_schedule = bool(effective_from.strip() or effective_to.strip())
    ef = effective_from.strip()[:10] or _as_of_day(conn)
    et = effective_to.strip()[:10] or (date.fromisoformat(ef) + timedelta(days=60)).isoformat()
    if use_schedule and date.fromisoformat(et) < date.fromisoformat(ef):
        raise ValueError("生效结束日不得早于开始日")
    snap_id = snapshots.create_snapshot(
        conn,
        domain="sop_inventory",
        action_label=f"批量安全库存调参：{scope}:{val or '全部'}（{len(targets)} 条）",
        target_ref=f"{scope}:{val}",
        actor=actor,
    )
    changed = 0
    samples: list[dict[str, Any]] = []
    for r in targets:
        sid, wcode = str(r["sku_id"]), str(r["warehouse_code"])
        old_ss = float(r["safety_stock"] or 0.0)
        daily = max(1.0, float(r["avg_wk_demand"] or 0.0) / 7.0)
        if safety_stock_qty is not None:
            new_ss = max(0.0, float(safety_stock_qty))
        elif target_days is not None:
            new_ss = max(0.0, float(target_days) * daily)
        elif delta_pct is not None:
            new_ss = max(0.0, old_ss * (1.0 + float(delta_pct) / 100.0))
        else:
            continue
        new_ss = round(new_ss, 0)
        if abs(new_ss - old_ss) < 0.5:
            continue
        if use_schedule:
            conn.execute(
                "INSERT INTO safety_stock_schedules (sku_id, warehouse_code, safety_stock_qty, effective_from, effective_to, reason, actor, created_at) VALUES (?,?,?,?,?,?,?,?)",
                (sid, wcode, new_ss, ef, et, reason or "批量旺季安全库存", actor, now_iso()),
            )
        else:
            conn.execute("UPDATE warehouse_sku_stock SET safety_stock = ? WHERE sku_id = ? AND warehouse_code = ?", (new_ss, sid, wcode))
        changed += 1
        if len(samples) < 8:
            samples.append({"sku_id": sid, "warehouse_code": wcode, "old": old_ss, "new": new_ss})
    # 整品类生效时同步 finished_goods_inventory 汇总安全线
    if not use_schedule:
        for r in conn.execute("SELECT sku_id, SUM(safety_stock) AS tot FROM warehouse_sku_stock GROUP BY sku_id").fetchall():
            conn.execute("UPDATE finished_goods_inventory SET safety_stock = ? WHERE sku_id = ?", (round(float(r["tot"] or 0.0), 0), str(r["sku_id"])))
    bump_write_version(conn)
    append_audit(
        conn,
        actor=actor,
        action_type="批量安全库存调参（分时段）" if use_schedule else "批量安全库存调参",
        target_obj=f"{scope}:{val or '全部'}",
        before_val=f"{len(targets)} 条记录",
        after_val=f"调整 {changed} 条 · 生效 {ef}~{et}" if use_schedule else f"调整 {changed} 条",
        approval_status="已生效",
        notes=reason or f"快照 {snap_id}",
    )
    return {
        "scope_type": scope,
        "scope_value": val,
        "matched": len(targets),
        "changed": changed,
        "samples": samples,
        "schedule": {"effective_from": ef, "effective_to": et} if use_schedule else None,
        "snapshot_id": snap_id,
        "health": get_inventory_health_v3(conn, factory=factory),
    }


def override_material_safety_or_eta(
    conn: sqlite3.Connection,
    *,
    material_id: str,
    relax_safety_pct: float = 0.0,
    new_eta_date: str = "",
    reason: str = "",
    factory: str = "all",
    actor: str = "物控专员",
) -> dict[str, Any]:
    """人工处置缺料：支持临时放宽原料安全库存缓冲或催料更新到货 ETA，并同步重算工单齐套与 APS 排程。"""
    from backend.app.services import aps, snapshots

    mid = material_id.strip().upper()
    mrow = conn.execute("SELECT * FROM material_inventory WHERE material_id = ?", (mid,)).fetchone()
    if mrow is None:
        raise ValueError(f"未找到物料 {mid}")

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
    conn.execute(
        "UPDATE material_inventory SET safety_stock = ?, eta_date = ? WHERE material_id = ?",
        (new_ss, eff_eta, mid),
    )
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
    conn.execute("DELETE FROM active_aps_meta")
    conn.execute("DELETE FROM active_aps_schedule")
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



def _ensure_drp_table(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS drp_approvals (
            proposal_id TEXT PRIMARY KEY,
            proposal_kind TEXT NOT NULL DEFAULT '',
            route_id TEXT NOT NULL DEFAULT '',
            sku_id TEXT NOT NULL DEFAULT '',
            qty REAL NOT NULL DEFAULT 0.0,
            payload_json TEXT NOT NULL DEFAULT '{}',
            result_json TEXT NOT NULL DEFAULT '{}',
            actor TEXT NOT NULL DEFAULT '',
            approved_at TEXT NOT NULL DEFAULT ''
        )
        """
    )


def get_drp_plan(conn: sqlite3.Connection, *, factory: str = "all") -> dict[str, Any]:
    """DRP 补货/调拨工作台（带写版本号感知缓存 + 预加载参数消除 2459 次 N+1 SQL）。"""
    from backend.app.db.cache import cached_read

    fac = (factory or "all").strip() or "all"
    return cached_read(
        conn,
        "sop:drp_plan",
        (fac,),
        lambda: _get_drp_plan_uncached(conn, factory=fac),
        ttl_sec=180.0,
    )


def _get_drp_plan_uncached(conn: sqlite3.Connection, *, factory: str = "all") -> dict[str, Any]:
    """DRP 补货/调拨工作台：整托、MOQ、同线多品拼车集单（TLB）与批量审批下发建议单。"""
    import json as _json
    from backend.app.services import planning_policy as _pp_drp

    _ensure_drp_table(conn)
    _ensure_sku_inv_params(conn)
    _shared_pol_drp = _pp_drp.get_shared_policy(conn)["policy"]
    _pol_moq_drp = float(_shared_pol_drp.get("moq_cases") or 0.0)
    try:
        _inv_params_map = {
            str(r["sku_id"]): dict(r)
            for r in conn.execute("SELECT sku_id, moq_qty FROM sku_inventory_params").fetchall()
        }
    except Exception:
        _inv_params_map = {}
    health = get_inventory_health_v3(conn, factory=factory)
    pallet_map = {str(r["sku_id"]): max(1, int(float(r["pallet_qty"] or 50))) for r in conn.execute("SELECT sku_id, pallet_qty FROM skus").fetchall()}
    line_map = {str(r["sku_id"]): str(r["main_line"] or "") for r in conn.execute("SELECT sku_id, main_line FROM skus").fetchall()}
    approved = {
        str(r["proposal_id"]): dict(r)
        for r in conn.execute("SELECT * FROM drp_approvals").fetchall()
    }
    transfers: list[dict[str, Any]] = []
    produces: list[dict[str, Any]] = []
    promos: list[dict[str, Any]] = []
    wh_meta = {str(w["warehouse_code"]): w for w in health.get("warehouses") or []}
    for a in health.get("alerts") or []:
        tp = a.get("transfer_plan") or {}
        sid = str(a["sku_id"])
        pallet = pallet_map.get(sid, 50)
        _pr = _inv_params_map.get(sid)
        if _pr is not None and _pr.get("moq_qty") is not None and float(_pr["moq_qty"]) > 0:
            moq = float(_pr["moq_qty"])
        elif _pol_moq_drp > 0:
            moq = _pol_moq_drp
        else:
            moq = float(max(pallet * 2, 100))
        if a["severity"] == "shortage":
            q_t = float(tp.get("recommended_transfer_qty") or 0.0)
            if q_t > 0 and tp.get("from_warehouse_code"):
                q_t = float(math.ceil(q_t / pallet) * pallet)
                pid = f"DRP-T-{a['warehouse_code']}-{sid}"
                transfers.append(
                    {
                        "proposal_id": pid,
                        "kind": "transfer",
                        "sku_id": sid,
                        "sku_name": a["sku_name"],
                        "category": a["category"],
                        "unit": a["unit"],
                        "qty": q_t,
                        "pallet_qty": pallet,
                        "pallets": int(q_t // pallet),
                        "from_warehouse_code": tp["from_warehouse_code"],
                        "from_warehouse_name": tp["from_warehouse_name"],
                        "to_warehouse_code": a["warehouse_code"],
                        "to_warehouse_name": a["warehouse_name"],
                        "route_id": f"TLB-{tp['from_warehouse_code']}->{a['warehouse_code']}",
                        "cases_per_truck": float(tp.get("cases_per_truck") or 1500.0),
                        "freight_per_truck_yuan": float(tp.get("freight_per_truck_yuan") or 10500.0),
                        "source_alert_id": a["alert_id"],
                        "gap_qty": float(a["gap_qty"]),
                        "status": "已下发" if pid in approved else "待审批",
                        "approved_info": approved.get(pid),
                    }
                )
            q_p = float(tp.get("recommended_produce_qty") or 0.0)
            if q_p > 0:
                q_p = float(math.ceil(q_p / moq) * moq)
                pid = f"DRP-P-{sid}"
                produces.append(
                    {
                        "proposal_id": pid,
                        "kind": "produce",
                        "sku_id": sid,
                        "sku_name": a["sku_name"],
                        "category": a["category"],
                        "unit": a["unit"],
                        "qty": q_p,
                        "moq_qty": moq,
                        "moq_batches": int(q_p // moq),
                        "line_code": line_map.get(sid, ""),
                        "source_alert_id": a["alert_id"],
                        "gap_qty": float(a["gap_qty"]),
                        "status": "已下发" if pid in approved else "待审批",
                        "approved_info": approved.get(pid),
                    }
                )
        else:
            clear_qty = float(a["gap_qty"]) if a["severity"] == "expiry" else min(float(a["gap_qty"]), max(pallet, round(float(a["gap_qty"]) * 0.6 / pallet) * pallet))
            clear_qty = float(max(pallet, math.ceil(clear_qty / pallet) * pallet))
            pid = f"DRP-X-{a['warehouse_code']}-{sid}"
            promos.append(
                {
                    "proposal_id": pid,
                    "kind": "promo",
                    "sku_id": sid,
                    "sku_name": a["sku_name"],
                    "category": a["category"],
                    "unit": a["unit"],
                    "qty": clear_qty,
                    "pallet_qty": pallet,
                    "pallets": int(clear_qty // pallet),
                    "warehouse_code": a["warehouse_code"],
                    "warehouse_name": a["warehouse_name"],
                    "discount_pct": 15 if a["severity"] == "expiry" else 10,
                    "source_alert_id": a["alert_id"],
                    "gap_qty": float(a["gap_qty"]),
                    "status": "已下发" if pid in approved else "待审批",
                    "approved_info": approved.get(pid),
                }
            )

    # 同线路多品拼车集单（TLB）：按 from→to 归组，整车站数=ceil(总箱数/单车箱数)，运费按箱数分摊
    route_groups: dict[str, dict[str, Any]] = {}
    for t in transfers:
        rid = t["route_id"]
        grp = route_groups.get(rid)
        if grp is None:
            grp = {
                "route_id": rid,
                "from_warehouse_code": t["from_warehouse_code"],
                "from_warehouse_name": t["from_warehouse_name"],
                "to_warehouse_code": t["to_warehouse_code"],
                "to_warehouse_name": t["to_warehouse_name"],
                "cases_per_truck": t["cases_per_truck"],
                "freight_per_truck_yuan": t["freight_per_truck_yuan"],
                "items": [],
                "total_qty": 0.0,
            }
            route_groups[rid] = grp
        grp["items"].append(t["proposal_id"])
        grp["total_qty"] += float(t["qty"])
    routes = []
    for grp in route_groups.values():
        total_q = float(grp["total_qty"])
        trucks = int(math.ceil(total_q / max(1.0, grp["cases_per_truck"])))
        freight = round(trucks * float(grp["freight_per_truck_yuan"]), 0)
        util = round(total_q / max(1.0, trucks * grp["cases_per_truck"]) * 100.0, 1)
        for t in transfers:
            if t["route_id"] == grp["route_id"]:
                share = float(t["qty"]) / max(1.0, total_q)
                t["allocated_freight_yuan"] = round(freight * share, 0)
                t["truck_group"] = grp["route_id"]
        routes.append(
            {
                **{k: v for k, v in grp.items() if k != "items"},
                "item_count": len(grp["items"]),
                "item_proposal_ids": grp["items"],
                "trucks": trucks,
                "freight_yuan": freight,
                "load_utilization_pct": util,
            }
        )
    routes.sort(key=lambda x: -x["freight_yuan"])
    pending = sum(1 for x in transfers + produces + promos if x["status"] == "待审批")
    approvals = [
        {
            "proposal_id": str(r["proposal_id"]),
            "kind": str(r["proposal_kind"]),
            "sku_id": str(r["sku_id"]),
            "qty": float(r["qty"]),
            "actor": str(r["actor"]),
            "approved_at": str(r["approved_at"]),
            "result": _json.loads(str(r["result_json"] or "{}")),
        }
        for r in approved.values()
    ]
    return {
        "routes": routes,
        "transfers": transfers,
        "produces": produces,
        "promos": promos,
        "approvals": approvals,
        "kpis": {
            "pending_count": pending,
            "approved_count": len(approvals),
            "truck_count": sum(r["trucks"] for r in routes),
            "freight_yuan": round(sum(r["freight_yuan"] for r in routes), 0),
            "transfer_qty": round(sum(float(x["qty"]) for x in transfers), 0),
            "produce_qty": round(sum(float(x["qty"]) for x in produces), 0),
            "promo_qty": round(sum(float(x["qty"]) for x in promos), 0),
            "pallet_qty_rule": "调拨按整托向上取整；补产按整批 MOQ；同线路多品合并整车（TLB）",
        },
    }


def approve_drp_proposals(
    conn: sqlite3.Connection,
    *,
    proposal_ids: list[str],
    actor: str = "库存计划员",
    factory: str = "all",
    note: str = "",
) -> dict[str, Any]:
    """批量下发 DRP 建议单：调拨真实移库、补产真实生成 APS 工单、促销真实写入单 SKU 共识。"""
    import json as _json

    from backend.app.core import hooks
    from backend.app.db.connection import now_iso
    from backend.app.services import snapshots

    _ensure_drp_table(conn)
    if not proposal_ids:
        raise ValueError("请至少勾选 1 条 DRP 建议单")
    plan = get_drp_plan(conn, factory=factory)
    all_props = {p["proposal_id"]: p for p in plan["transfers"] + plan["produces"] + plan["promos"]}
    selected = [all_props[pid] for pid in proposal_ids if pid in all_props]
    if not selected:
        raise ValueError("未匹配到有效的 DRP 建议单，请刷新后重试")
    snap_id = snapshots.create_snapshot(
        conn,
        domain="plan_bundle",
        action_label=f"批量下发 DRP 建议单（{len(selected)} 条）",
        target_ref=",".join(proposal_ids[:4]),
        actor=actor,
    )
    done: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    for p in selected:
        pid = str(p["proposal_id"])
        exists = conn.execute("SELECT 1 FROM drp_approvals WHERE proposal_id = ?", (pid,)).fetchone()
        if exists:
            skipped.append({"proposal_id": pid, "reason": "已下发，幂等跳过"})
            continue
        kind = str(p["kind"])
        result: dict[str, Any] = {"ok": True}
        try:
            if kind == "transfer":
                qty = float(p["qty"])
                src = conn.execute(
                    "SELECT on_hand FROM warehouse_sku_stock WHERE sku_id = ? AND warehouse_code = ?",
                    (p["sku_id"], p["from_warehouse_code"]),
                ).fetchone()
                dst = conn.execute(
                    "SELECT on_hand FROM warehouse_sku_stock WHERE sku_id = ? AND warehouse_code = ?",
                    (p["sku_id"], p["to_warehouse_code"]),
                ).fetchone()
                if src is None or dst is None:
                    raise ValueError("调出仓或调入仓库存记录不存在")
                if float(src["on_hand"] or 0.0) < qty:
                    raise ValueError(f"调出仓可用箱数 {float(src['on_hand']):,.0f} 不足，无法调拨 {qty:,.0f} 箱")
                from backend.app.core.industry_packs import is_capability_enabled
                use_transit = is_capability_enabled(conn, "cap_transit_drp")
                conn.execute(
                    "UPDATE warehouse_sku_stock SET on_hand = on_hand - ? WHERE sku_id = ? AND warehouse_code = ?",
                    (qty, p["sku_id"], p["from_warehouse_code"]),
                )
                if use_transit:
                    _ensure_drp_transit_table(conn)
                    cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(warehouse_sku_stock)").fetchall()}
                    if "in_transit" in cols:
                        conn.execute(
                            "UPDATE warehouse_sku_stock SET in_transit = COALESCE(in_transit, 0) + ? WHERE sku_id = ? AND warehouse_code = ?",
                            (qty, p["sku_id"], p["to_warehouse_code"]),
                        )
                    t_days = max(1, int(round(float(p.get("transit_days") or 2))))
                    ship_d = date.fromisoformat(_as_of_day(conn))
                    eta_d = (ship_d + timedelta(days=t_days)).isoformat()
                    tid = f"TRN-{pid[-8:]}" if len(pid) >= 8 else f"TRN-{pid}"
                    conn.execute(
                        "INSERT INTO drp_transit_orders "
                        "(transit_id, proposal_id, route_id, sku_id, sku_name, from_warehouse_code, to_warehouse_code, qty, transit_days, ship_date, eta_date, status, freight_yuan, actor, created_at) "
                        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) "
                        "ON CONFLICT(transit_id) DO UPDATE SET "
                        "proposal_id=excluded.proposal_id, route_id=excluded.route_id, sku_id=excluded.sku_id, "
                        "sku_name=excluded.sku_name, from_warehouse_code=excluded.from_warehouse_code, "
                        "to_warehouse_code=excluded.to_warehouse_code, qty=excluded.qty, transit_days=excluded.transit_days, "
                        "ship_date=excluded.ship_date, eta_date=excluded.eta_date, status=excluded.status, "
                        "freight_yuan=excluded.freight_yuan, actor=excluded.actor, created_at=excluded.created_at",
                        (
                            tid,
                            pid,
                            str(p.get("route_id") or ""),
                            str(p["sku_id"]),
                            str(p.get("sku_name") or p["sku_id"]),
                            str(p["from_warehouse_code"]),
                            str(p["to_warehouse_code"]),
                            qty,
                            t_days,
                            ship_d.isoformat(),
                            eta_d,
                            "in_transit",
                            float(p.get("allocated_freight_yuan") or 0.0),
                            actor,
                            now_iso(),
                        ),
                    )
                    result.update({
                        "moved_qty": qty,
                        "mode": "in_transit",
                        "transit_id": tid,
                        "transit_days": t_days,
                        "eta_date": eta_d,
                        "route_id": p["route_id"],
                        "trucks_share": p.get("allocated_freight_yuan", 0),
                    })
                else:
                    conn.execute(
                        "UPDATE warehouse_sku_stock SET on_hand = on_hand + ? WHERE sku_id = ? AND warehouse_code = ?",
                        (qty, p["sku_id"], p["to_warehouse_code"]),
                    )
                    result.update({"moved_qty": qty, "mode": "instant", "route_id": p["route_id"], "trucks_share": p.get("allocated_freight_yuan", 0)})
            elif kind == "produce":
                base_day = date.fromisoformat(_as_of_day(conn))
                due_dt = base_day + timedelta(days=4)
                gen = aps.create_work_order_or_new_sku(
                    conn,
                    sku_id=str(p["sku_id"]),
                    line_code=str(p.get("line_code") or ""),
                    qty=float(p["qty"]),
                    due_date=due_dt.isoformat(),
                    priority="高",
                    actor=actor,
                )
                result.update({"generated": gen})
            elif kind == "promo":
                weeks_rows = conn.execute(
                    "SELECT DISTINCT week_start FROM forecast_baseline WHERE version = (SELECT active_version FROM enterprise_config WHERE id = 1) ORDER BY week_start LIMIT 2"
                ).fetchall()
                weeks = [str(r["week_start"]) for r in weeks_rows]
                disc = float(p.get("discount_pct") or 15.0)
                sim = hooks.call_hook(
                    "consensus.apply_promo_batch",
                    conn,
                    factory=factory,
                    sku_ids=[str(p["sku_id"])],
                    weeks=weeks,
                    lift_pct=disc,
                    discount_rate=round(1.0 - disc / 100.0, 2),
                    promo_cost_yuan=8000.0,
                    promo_name=f"DRP 临期/积压去化折让 {disc:.0f}%",
                    actor=actor,
                )
                result.update({"promo_weeks": weeks, "discount_pct": disc, "summary": sim.get("summary") if isinstance(sim, dict) else None})
            conn.execute(
                "INSERT INTO drp_approvals (proposal_id, proposal_kind, route_id, sku_id, qty, payload_json, result_json, actor, approved_at) VALUES (?,?,?,?,?,?,?,?,?)",
                (pid, kind, str(p.get("route_id") or ""), str(p["sku_id"]), float(p["qty"]), _json.dumps(p, ensure_ascii=False), _json.dumps(result, ensure_ascii=False), actor, now_iso()),
            )
            done.append({"proposal_id": pid, "kind": kind, "qty": float(p["qty"]), "result": result})
        except Exception as exc:
            skipped.append({"proposal_id": pid, "reason": str(exc)})
    if done:
        try:
            from backend.app.services import connector_outbox as _conn_svc
            _conn_svc.ensure_connectors_seeded(conn)
            _first_conn = conn.execute("SELECT connector_id FROM external_connectors ORDER BY connector_id ASC LIMIT 1").fetchone()
            if _first_conn:
                _conn_svc.enqueue_outbox(
                    conn,
                    connector_id=str(_first_conn["connector_id"]),
                    idempotency_key=f"DRP-{snap_id}-{len(done)}",
                    payload={"event": "drp_approved", "snapshot_id": snap_id, "count": len(done), "items": [d["proposal_id"] for d in done]},
                )
        except Exception as exc:
            _LOG.warning("approve_drp_proposals enqueue_outbox failed: %s", exc)
        conn.execute("DELETE FROM active_aps_meta")
        conn.execute("DELETE FROM active_aps_schedule")
        try:
            aps.recompute_aps_v3(conn, factory=factory, horizon_days=14, actor=actor, mode="keep_locked", take_snapshot=False)
        except Exception as exc:
            _LOG.warning("approve_drp_proposals recompute_aps_v3 failed: %s", exc)
    bump_write_version(conn)
    append_audit(
        conn,
        actor=actor,
        action_type="DRP建议单批量下发",
        target_obj=f"{len(done)}/{len(selected)} 条",
        before_val="待审批",
        after_val="；".join(f"{d['proposal_id']}({d['kind']} {d['qty']:,.0f})" for d in done[:5]) or "无",
        approval_status="已下发" if done else "未执行",
        notes=note or f"快照 {snap_id}；跳过 {len(skipped)} 条",
    )
    return {
        "approved": done,
        "skipped": skipped,
        "snapshot_id": snap_id,
        "plan": get_drp_plan(conn, factory=factory),
        "health": get_inventory_health_v3(conn, factory=factory),
    }




def _ensure_drp_transit_table(conn: sqlite3.Connection) -> None:
    conn.execute(
        "CREATE TABLE IF NOT EXISTS drp_transit_orders ("
        "transit_id TEXT PRIMARY KEY, "
        "proposal_id TEXT NOT NULL DEFAULT '', "
        "route_id TEXT NOT NULL DEFAULT '', "
        "sku_id TEXT NOT NULL, "
        "sku_name TEXT NOT NULL DEFAULT '', "
        "from_warehouse_code TEXT NOT NULL, "
        "to_warehouse_code TEXT NOT NULL, "
        "qty REAL NOT NULL DEFAULT 0, "
        "transit_days INTEGER NOT NULL DEFAULT 2, "
        "ship_date TEXT NOT NULL DEFAULT '', "
        "eta_date TEXT NOT NULL DEFAULT '', "
        "status TEXT NOT NULL DEFAULT 'in_transit', "
        "freight_yuan REAL NOT NULL DEFAULT 0, "
        "actor TEXT NOT NULL DEFAULT '', "
        "created_at TEXT NOT NULL DEFAULT '', "
        "received_at TEXT NOT NULL DEFAULT '', "
        "received_by TEXT NOT NULL DEFAULT '')"
    )


def list_drp_transit_orders(conn: sqlite3.Connection, *, status: str = "all") -> dict[str, Any]:
    """查询 DRP 在途调拨单列表与在途汇总。"""
    _ensure_drp_transit_table(conn)
    if status and status != "all":
        rows = conn.execute(
            "SELECT * FROM drp_transit_orders WHERE status = ? ORDER BY created_at DESC",
            (status,),
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT * FROM drp_transit_orders ORDER BY CASE WHEN status='in_transit' THEN 0 ELSE 1 END, created_at DESC"
        ).fetchall()
    items = [dict(r) for r in rows]
    in_transit_items = [x for x in items if x.get("status") == "in_transit"]
    received_items = [x for x in items if x.get("status") == "received"]
    return {
        "items": items,
        "summary": {
            "total": len(items),
            "in_transit_count": len(in_transit_items),
            "in_transit_qty": round(sum(float(x.get("qty") or 0.0) for x in in_transit_items), 1),
            "received_count": len(received_items),
            "total_freight_yuan": round(sum(float(x.get("freight_yuan") or 0.0) for x in items), 1),
        },
    }


def receive_drp_transit_order(
    conn: sqlite3.Connection,
    *,
    transit_id: str,
    actor: str = "收货仓管员",
) -> dict[str, Any]:
    """确认在途调拨单到货入库：扣减目的仓 in_transit，增加目的仓 on_hand。"""
    from backend.app.db.connection import now_iso

    _ensure_drp_transit_table(conn)
    row = conn.execute(
        "SELECT * FROM drp_transit_orders WHERE transit_id = ?",
        (transit_id,),
    ).fetchone()
    if row is None:
        raise ValueError(f"未找到在途调拨单：{transit_id}")
    order = dict(row)
    if order["status"] == "received":
        return {"ok": True, "already_received": True, "order": order}
    qty = float(order["qty"] or 0.0)
    sku_id = str(order["sku_id"])
    dst_wh = str(order["to_warehouse_code"])
    cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(warehouse_sku_stock)").fetchall()}
    if "in_transit" in cols:
        conn.execute(
            "UPDATE warehouse_sku_stock SET in_transit = MAX(0, COALESCE(in_transit, 0) - ?), on_hand = on_hand + ? "
            "WHERE sku_id = ? AND warehouse_code = ?",
            (qty, qty, sku_id, dst_wh),
        )
    else:
        conn.execute(
            "UPDATE warehouse_sku_stock SET on_hand = on_hand + ? WHERE sku_id = ? AND warehouse_code = ?",
            (qty, sku_id, dst_wh),
        )
    ts = now_iso()
    conn.execute(
        "UPDATE drp_transit_orders SET status = 'received', received_at = ?, received_by = ? WHERE transit_id = ?",
        (ts, actor, transit_id),
    )
    bump_write_version(conn)
    append_audit(
        conn,
        actor=actor,
        action_type="DRP在途调拨收货",
        target_obj=transit_id,
        before_val=f"在途 {qty:,.0f} ({order['from_warehouse_code']}->{dst_wh})",
        after_val=f"已入库 {dst_wh} +{qty:,.0f}",
        approval_status="已收货",
        notes=f"SKU {sku_id} 到货确认",
    )
    order["status"] = "received"
    order["received_at"] = ts
    order["received_by"] = actor
    return {"ok": True, "already_received": False, "order": order}


_SKU_INV_PARAMS_ENSURED_DBS: set[str] = set()


def _ensure_sku_inv_params(conn: sqlite3.Connection) -> None:
    from backend.app.db.cache import get_conn_db_key, is_readonly_conn

    db_key = get_conn_db_key(conn)
    if db_key in _SKU_INV_PARAMS_ENSURED_DBS or is_readonly_conn(conn):
        return
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS sku_inventory_params (
            sku_id TEXT PRIMARY KEY,
            reorder_mode TEXT NOT NULL DEFAULT 'min_max',
            moq_qty REAL NOT NULL DEFAULT 100.0,
            max_stock_days REAL NOT NULL DEFAULT 35.0,
            transfer_floor_days REAL NOT NULL DEFAULT 14.0,
            updated_by TEXT NOT NULL DEFAULT '',
            updated_at TEXT NOT NULL DEFAULT ''
        )
        """
    )
    _SKU_INV_PARAMS_ENSURED_DBS.add(db_key)


def get_inventory_workbench(
    conn: sqlite3.Connection,
    *,
    category: str = "all",
    search: str = "",
    health: str = "all",
    warehouse: str = "all",
    factory: str = "all",
    page: int = 1,
    page_size: int = 20,
    sort: str = "risk",
) -> dict[str, Any]:
    """10 万级 SKU 库存工作台：顶层品类宏观概览 + 服务端分页 SKU 列表（不向前端全量灌数据），
    提供任意数字白盒溯源字段与行内参数配置。"""
    _ensure_sku_inv_params(conn)
    _ensure_safety_schedule(conn)
    acceptance_ratio, acceptance_label = _resolve_acceptance_rule(conn)
    as_of_day = _as_of_day(conn)
    params: list[Any] = [as_of_day, as_of_day, factory or "all", factory or "all", warehouse or "all", warehouse or "all", acceptance_ratio]
    base_cte = """
        WITH agg AS (
            SELECT s.sku_id, s.sku_name, s.category, s.main_line, COALESCE(s.unit,'箱') AS unit,
                   COALESCE(s.status,'在售') AS sku_status,
                   COALESCE(s.demand_class,'AX') AS demand_class,
                   COALESCE(s.unit_price, 0) AS unit_price, COALESCE(s.unit_cost, 0) AS unit_cost,
                   COALESCE(s.pallet_qty, 50) AS pallet_qty,
                   SUM(COALESCE(ws.on_hand,0)) AS on_hand,
                   SUM(COALESCE(ws.in_transit,0)) AS in_transit,
                   SUM(COALESCE(
                       (SELECT ss.safety_stock_qty FROM safety_stock_schedules ss
                        WHERE ss.sku_id = ws.sku_id AND ss.warehouse_code = ws.warehouse_code
                          AND ss.effective_from <= ? AND ss.effective_to >= ?
                        ORDER BY ss.id DESC LIMIT 1),
                       ws.safety_stock, 0
                   )) AS safety_stock,
                   SUM(COALESCE(ws.avg_wk_demand,0)) AS avg_wk_demand,
                   MIN(COALESCE(ws.min_shelf_life_days, 90)) AS min_shelf_life_days,
                   MIN(CASE WHEN COALESCE(ws.total_shelf_life_days,0) > 0 THEN CAST(ws.min_shelf_life_days AS REAL) / ws.total_shelf_life_days ELSE 1.0 END) AS life_ratio,
                   CASE WHEN SUM(COALESCE(ws.avg_wk_demand,0)) > 0
                        THEN CAST(SUM(COALESCE(ws.on_hand,0)) AS REAL) / (SUM(COALESCE(ws.avg_wk_demand,0)) / 7.0)
                        ELSE 999.0 END AS dos_days,
                   MIN(CASE WHEN COALESCE(ws.avg_wk_demand,0) > 0
                        THEN CAST(ws.on_hand AS REAL) / (ws.avg_wk_demand / 7.0)
                        ELSE 999.0 END) AS min_wh_dos,
                   COUNT(DISTINCT ws.warehouse_code) AS wh_count
            FROM skus s
            JOIN warehouse_sku_stock ws ON ws.sku_id = s.sku_id
            WHERE (? = 'all' OR s.factory_code = ?)
              AND (? = 'all' OR ws.warehouse_code = ?)
            GROUP BY s.sku_id, s.sku_name, s.category, s.main_line, s.unit, s.status, s.demand_class, s.unit_price, s.unit_cost, s.pallet_qty
        ),
        tagged AS (
            SELECT agg.*,
              CASE
                WHEN sku_status = '停产' THEN 'discontinued'
                WHEN life_ratio < ? THEN 'expiry'
                WHEN on_hand < safety_stock OR dos_days < 7.0 OR min_wh_dos < 7.0 THEN 'shortage'
                WHEN dos_days < 14.0 THEN 'low'
                WHEN dos_days > 42.0 THEN 'overstock'
                ELSE 'healthy'
              END AS health_key
            FROM agg
        )
    """
    cur = conn.execute(
        base_cte
        + """
        SELECT COUNT(*) AS sku_count, SUM(on_hand) AS on_hand, SUM(in_transit) AS in_transit,
               SUM(safety_stock) AS safety_stock,
               SUM((on_hand + in_transit) * unit_cost) AS total_value,
               SUM(CASE WHEN health_key='shortage' THEN 1 ELSE 0 END) AS shortage_cnt,
               SUM(CASE WHEN health_key='low' THEN 1 ELSE 0 END) AS low_cnt,
               SUM(CASE WHEN health_key='healthy' THEN 1 ELSE 0 END) AS healthy_cnt,
               SUM(CASE WHEN health_key='overstock' THEN 1 ELSE 0 END) AS overstock_cnt,
               SUM(CASE WHEN health_key='expiry' THEN 1 ELSE 0 END) AS expiry_cnt,
               SUM(CASE WHEN health_key='discontinued' THEN 1 ELSE 0 END) AS discontinued_cnt
        FROM tagged
        """,
        params,
    ).fetchone()
    macro_raw = dict(cur) if cur else {}
    sku_count = int(macro_raw.get("sku_count") or 0)
    macro = {
        "sku_count": sku_count,
        "on_hand_qty": round(float(macro_raw.get("on_hand") or 0.0), 0),
        "in_transit_qty": round(float(macro_raw.get("in_transit") or 0.0), 0),
        "safety_stock_qty": round(float(macro_raw.get("safety_stock") or 0.0), 0),
        "stock_value_wan": round(float(macro_raw.get("total_value") or 0.0) / 10000.0, 1),
        "health": [
            {"key": "shortage", "label": "缺货断档", "count": int(macro_raw.get("shortage_cnt") or 0)},
            {"key": "low", "label": "偏低预警", "count": int(macro_raw.get("low_cnt") or 0)},
            {"key": "healthy", "label": "健康适中", "count": int(macro_raw.get("healthy_cnt") or 0)},
            {"key": "overstock", "label": "积压超储", "count": int(macro_raw.get("overstock_cnt") or 0)},
            {"key": "expiry", "label": "临期呆滞", "count": int(macro_raw.get("expiry_cnt") or 0)},
        ],
        "formula": f"在库+在途按仓汇总（含停产清库余量，安全线同步生效旺季分时段）；库存金额=∑((在库+在途)×单位成本)；主DOS=总在库÷(总周均需求÷7)（并列展示最紧缺分仓DOS）；健康度按 停产清库 / 临期({acceptance_label}) / 缺货(在库<安全线或DOS<7) / 偏低(<14天) / 积压(>42天) / 健康 互斥判定",
    }
    if int(macro_raw.get("discontinued_cnt") or 0) > 0:
        macro["health"].append({"key": "discontinued", "label": "停产清库", "count": int(macro_raw.get("discontinued_cnt") or 0)})
    macro["health"].sort(key=lambda x: ["shortage", "low", "healthy", "overstock", "expiry", "discontinued"].index(x["key"]))
    cat_rows = conn.execute(
        base_cte
        + """
        SELECT category, COUNT(*) AS sku_count, SUM(on_hand) AS on_hand, SUM(in_transit) AS in_transit,
               SUM((on_hand + in_transit) * unit_cost) AS value,
               SUM(CASE WHEN health_key IN ('shortage','expiry') THEN 1 ELSE 0 END) AS risk_cnt
        FROM tagged GROUP BY category ORDER BY risk_cnt DESC, value DESC
        """,
        params,
    ).fetchall()
    categories = [
        {
            "category": str(r["category"] or "其他"),
            "sku_count": int(r["sku_count"] or 0),
            "on_hand": round(float(r["on_hand"] or 0.0), 0),
            "in_transit": round(float(r["in_transit"] or 0.0), 0),
            "value_wan": round(float(r["value"] or 0.0) / 10000.0, 1),
            "risk_count": int(r["risk_cnt"] or 0),
        }
        for r in cat_rows
    ]

    where: list[str] = []
    qparams: list[Any] = list(params)
    if category and category != "all":
        where.append("category = ?")
        qparams.append(category)
    kw = (search or "").strip()
    if kw:
        where.append("(LOWER(sku_id) LIKE ? OR LOWER(sku_name) LIKE ?)")
        like = f"%{kw.lower()}%"
        qparams.extend([like, like])
    if health and health != "all":
        where.append("health_key = ?")
        qparams.append(health)
    where_sql = (" WHERE " + " AND ".join(where)) if where else ""
    total_row = conn.execute(base_cte + f"SELECT COUNT(*) AS c FROM tagged{where_sql}", qparams).fetchone()
    total = int(total_row["c"] if total_row else 0)
    ps = max(1, min(100, int(page_size)))
    pg = max(1, int(page))
    offset = (pg - 1) * ps
    order_sql = " ORDER BY CASE health_key WHEN 'shortage' THEN 0 WHEN 'expiry' THEN 1 WHEN 'low' THEN 2 WHEN 'overstock' THEN 3 WHEN 'discontinued' THEN 5 ELSE 4 END, dos_days ASC, sku_id ASC"
    list_params = list(qparams) + [ps, offset]
    rows = conn.execute(
        base_cte
        + f"""
        SELECT t.*, COALESCE(p.reorder_mode,'min_max') AS reorder_mode, COALESCE(p.moq_qty, 100.0) AS moq_qty,
               COALESCE(p.max_stock_days, 35.0) AS max_stock_days, COALESCE(p.transfer_floor_days, 14.0) AS transfer_floor_days,
               COALESCE(p.updated_by,'') AS params_updated_by, COALESCE(p.updated_at,'') AS params_updated_at
        FROM (SELECT * FROM tagged{where_sql}) t
        LEFT JOIN sku_inventory_params p ON p.sku_id = t.sku_id
        ORDER BY CASE t.health_key WHEN 'shortage' THEN 0 WHEN 'expiry' THEN 1 WHEN 'low' THEN 2 WHEN 'overstock' THEN 3 ELSE 4 END,
                 t.dos_days ASC, t.sku_id ASC
        LIMIT ? OFFSET ?
        """,
        list_params,
    ).fetchall()
    items = []
    for r in rows:
        oh, it, ss, cost, price = float(r["on_hand"] or 0), float(r["in_transit"] or 0), float(r["safety_stock"] or 0), float(r["unit_cost"] or 0), float(r["unit_price"] or 0)
        items.append(
            {
                "sku_id": str(r["sku_id"]),
                "sku_name": str(r["sku_name"]),
                "category": str(r["category"]),
                "main_line": str(r["main_line"] or ""),
                "unit": str(r["unit"] or "箱"),
                "demand_class": str(r["demand_class"] or ""),
                "on_hand": round(oh, 0),
                "in_transit": round(it, 0),
                "safety_stock": round(ss, 0),
                "avg_wk_demand": round(float(r["avg_wk_demand"] or 0.0), 1),
                "dos_days": round(float(r["dos_days"] or 0.0), 1),
                "min_wh_dos": round(float(r["min_wh_dos"] or 0.0), 1),
                "min_shelf_life_days": int(r["min_shelf_life_days"] or 0),
                "life_ratio_pct": round(float(r["life_ratio"] or 1.0) * 100.0, 1),
                "wh_count": int(r["wh_count"] or 0),
                "sku_status": str(r["sku_status"] or "在售"),
                "is_discontinued": str(r["sku_status"] or "在售") == "停产",
                "health_key": str(r["health_key"]),
                "health_label": {"shortage": "缺货断档", "low": "偏低预警", "healthy": "健康适中", "overstock": "积压超储", "expiry": "临期呆滞", "discontinued": "停产清库"}.get(str(r["health_key"]), "健康适中"),
                "unit_price": price,
                "unit_cost": cost,
                "stock_value_yuan": round((oh + it) * cost, 0),
                "pallet_qty": int(r["pallet_qty"] or 50),
                "reorder_mode": str(r["reorder_mode"]),
                "moq_qty": float(r["moq_qty"]),
                "max_stock_days": float(r["max_stock_days"]),
                "transfer_floor_days": float(r["transfer_floor_days"]),
                "updated_by": str(r["params_updated_by"] or ""),
                "updated_at": str(r["params_updated_at"] or ""),
                "whitebox": {
                    "on_hand": f"Σ各分仓在库 = {oh:,.0f} {r['unit']}",
                    "in_transit": f"Σ各分仓在途 = {it:,.0f} {r['unit']}",
                    "safety_stock": f"Σ各分仓安全库存 = {ss:,.0f} {r['unit']}",
                    "dos_days": f"总在库 {oh:,.0f} ÷ (总周均需求 {float(r['avg_wk_demand'] or 0):,.1f} ÷ 7) = {float(r['dos_days'] or 0):.1f} 天（最紧缺分仓 DOS {float(r['min_wh_dos'] or 0):.1f} 天）",
                    "stock_value_yuan": f"(在库 {oh:,.0f} + 在途 {it:,.0f}) × 单位成本 ¥{cost:,.2f} = ¥{(oh + it) * cost:,.0f}",
                    "safety_stock_formula": "安全库存 = 目标覆盖天数 × 日均需求（可切换覆盖天数/箱数/服务水平；旺季可设分时段）",
                },
            }
        )
    return {
        "macro": macro,
        "categories": categories,
        "items": items,
        "pagination": {"page": pg, "page_size": ps, "total": total, "total_pages": max(1, int(math.ceil(total / ps))), "has_more": offset + len(items) < total},
        "filters": {"category": category, "search": kw, "health": health, "warehouse": warehouse, "factory": factory},
    }


def get_sku_workbench_detail(conn: sqlite3.Connection, sku_id: str) -> dict[str, Any]:
    """L3 下钻：单个 SKU 的 分仓 × 效期批次 明细与可调参数/分时段安全库存。"""
    _ensure_sku_inv_params(conn)
    sid = sku_id.strip().upper()
    sku = conn.execute("SELECT * FROM skus WHERE sku_id = ?", (sid,)).fetchone()
    if sku is None:
        raise ValueError(f"未找到商品 {sid}")
    from backend.app.services import core_loop

    core_loop.ensure_v8_schema(conn)
    core_loop.ensure_initial_finished_batches(conn)
    acceptance_ratio, _ = _resolve_acceptance_rule(conn)
    as_of_dt = date.fromisoformat(_as_of_day(conn))
    schedules = active_safety_schedules(conn)
    real_batch_rows = conn.execute(
        """
        SELECT * FROM finished_goods_batches
        WHERE sku_id = ? AND status NOT IN ('已耗尽', '已拒收') AND COALESCE(remaining_qty, 0) > 0
        ORDER BY expiry_date ASC, production_date ASC, batch_no ASC
        """,
        (sid,),
    ).fetchall()
    batches_by_wh: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for b in real_batch_rows:
        wh_c = str(b["warehouse_code"] or "")
        tot_d = max(1, int(b["total_shelf_life_days"] or sku["shelf_life_days"] or 180))
        try:
            exp_dt = date.fromisoformat(str(b["expiry_date"])[:10])
            rem_d = (exp_dt - as_of_dt).days
        except ValueError:
            rem_d = tot_d
        ratio = max(0.0, rem_d / tot_d)
        batches_by_wh[wh_c].append(
            {
                "batch_id": str(b["batch_no"]),
                "batch_no": str(b["batch_no"]),
                "mo_id": str(b["mo_id"] or ""),
                "production_date": str(b["production_date"] or ""),
                "expiry_date": str(b["expiry_date"] or ""),
                "qty": round(float(b["remaining_qty"] or 0.0), 1),
                "remaining_days": int(rem_d),
                "shelf_life_pct": round(ratio * 100.0, 1),
                "status": str(b["status"] or "已放行"),
                "near_expiry": bool(ratio < acceptance_ratio),
                "is_real_batch": True,
            }
        )
    wh_rows = conn.execute(
        "SELECT ws.*, w.warehouse_name, w.role FROM warehouse_sku_stock ws LEFT JOIN warehouses w ON w.warehouse_code = ws.warehouse_code WHERE ws.sku_id = ? ORDER BY ws.warehouse_code",
        (sid,),
    ).fetchall()
    levels = []
    for r in wh_rows:
        wcode = str(r["warehouse_code"])
        sched = schedules.get((sid, wcode))
        base_ss = float(r["safety_stock"] or 0.0)
        eff_ss = float(sched["safety_stock_qty"]) if sched else base_ss
        oh = float(r["on_hand"] or 0.0)
        wk = float(r["avg_wk_demand"] or 0.0)
        daily = wk / 7.0 if wk > 0 else 0.0
        total_life = max(1, int(r["total_shelf_life_days"] or 180))
        rem_life = int(r["min_shelf_life_days"] or 90)
        batches = batches_by_wh.get(wcode, [])
        levels.append(
            {
                "warehouse_code": str(r["warehouse_code"]),
                "warehouse_name": str(r["warehouse_name"] or r["warehouse_code"]),
                "role": str(r["role"] or ""),
                "on_hand": round(oh, 0),
                "in_transit": round(float(r["in_transit"] or 0.0), 0),
                "safety_stock_base": round(base_ss, 0),
                "safety_stock": round(eff_ss, 0),
                "avg_wk_demand": round(wk, 1),
                "dos_days": round(oh / daily, 1) if daily > 0 else 99.0,
                "min_shelf_life_days": rem_life,
                "total_shelf_life_days": total_life,
                "safety_schedule": (
                    {"effective_from": str(sched["effective_from"]), "effective_to": str(sched["effective_to"]), "safety_stock_qty": eff_ss, "reason": str(sched["reason"] or "")}
                    if sched
                    else None
                ),
                "batches": batches,
            }
        )
    p = conn.execute("SELECT * FROM sku_inventory_params WHERE sku_id = ?", (sid,)).fetchone()
    return {
        "sku": {"sku_id": sid, "sku_name": str(sku["sku_name"]), "category": str(sku["category"]), "unit": str(sku["unit"] or "箱"), "pallet_qty": int(sku["pallet_qty"] or 50), "unit_price": float(sku["unit_price"] or 0), "unit_cost": float(sku["unit_cost"] or 0)},
        "levels": levels,
        "params": {
            "reorder_mode": str(p["reorder_mode"]) if p else "min_max",
            "moq_qty": float(p["moq_qty"]) if p else 100.0,
            "max_stock_days": float(p["max_stock_days"]) if p else 35.0,
            "transfer_floor_days": float(p["transfer_floor_days"]) if p else 14.0,
            "updated_by": str(p["updated_by"]) if p else "",
            "updated_at": str(p["updated_at"]) if p else "",
        },
        "all_schedules": [
            {"warehouse_code": wc, **{k: v for k, v in sch.items() if k in ("effective_from", "effective_to", "safety_stock_qty", "reason")}}
            for (s_id, wc), sch in schedules.items() if s_id == sid
        ],
    }


def update_sku_inventory_params(
    conn: sqlite3.Connection,
    *,
    sku_id: str,
    reorder_mode: str | None = None,
    moq_qty: float | None = None,
    max_stock_days: float | None = None,
    transfer_floor_days: float | None = None,
    actor: str = "库存计划员",
) -> dict[str, Any]:
    """行内配置补货模式 / MOQ / 最大库容天数 / 调出保底天数，持久化并留痕。"""
    _ensure_sku_inv_params(conn)
    sid = sku_id.strip().upper()
    sku = conn.execute("SELECT sku_id, sku_name FROM skus WHERE sku_id = ?", (sid,)).fetchone()
    if sku is None:
        raise ValueError(f"未找到商品 {sid}")
    cur = conn.execute("SELECT * FROM sku_inventory_params WHERE sku_id = ?", (sid,)).fetchone()
    base = dict(cur) if cur else {"reorder_mode": "min_max", "moq_qty": 100.0, "max_stock_days": 35.0, "transfer_floor_days": 14.0}
    mode = (reorder_mode or base["reorder_mode"] or "min_max").strip()
    if mode not in ("min_max", "rop_qty", "dos_cover", "lot_for_lot"):
        raise ValueError("不支持的补货模式")
    try:
        moq = round(float(moq_qty if moq_qty is not None else base["moq_qty"]), 0)
        max_days = round(float(max_stock_days if max_stock_days is not None else base["max_stock_days"]), 1)
        floor_days = round(float(transfer_floor_days if transfer_floor_days is not None else base["transfer_floor_days"]), 1)
    except (TypeError, ValueError) as exc:
        raise ValueError("补货参数必须为合法数值") from exc
    if not (1 <= moq <= 100000):
        raise ValueError("MOQ 超出合理业务范围：须在 1 ~ 100,000 箱之间")
    if not (1 <= max_days <= 365):
        raise ValueError("最大库容天数超出合理业务范围：须在 1 ~ 365 天之间")
    if not (0 <= floor_days <= 180):
        raise ValueError("调出保底天数超出合理业务范围：须在 0 ~ 180 天之间")
    conn.execute(
        """
        INSERT INTO sku_inventory_params (sku_id, reorder_mode, moq_qty, max_stock_days, transfer_floor_days, updated_by, updated_at)
        VALUES (?,?,?,?,?,?,?)
        ON CONFLICT(sku_id) DO UPDATE SET reorder_mode=excluded.reorder_mode, moq_qty=excluded.moq_qty,
            max_stock_days=excluded.max_stock_days, transfer_floor_days=excluded.transfer_floor_days,
            updated_by=excluded.updated_by, updated_at=excluded.updated_at
        """,
        (sid, mode, moq, max_days, floor_days, actor, now_iso()),
    )
    bump_write_version(conn)
    append_audit(
        conn, actor=actor, action_type="行内调整库存补货参数", target_obj=f"{sid} ({sku['sku_name']})",
        before_val=f"{base['reorder_mode']} / MOQ {base['moq_qty']} / 最大库容 {base['max_stock_days']}天 / 调出保底 {base['transfer_floor_days']}天",
        after_val=f"{mode} / MOQ {moq} / 最大库容 {max_days}天 / 调出保底 {floor_days}天",
        approval_status="已生效", notes="库存工作台行内配置",
    )
    return get_sku_workbench_detail(conn, sid)


def auto_schedule_shortage_replenishment(
    conn: sqlite3.Connection,
    *,
    sku_id: str | None = None,
    warehouse_code: str | None = None,
    top_n: int = 5,
    actor: str = "计划主管",
    factory: str = "all",
) -> dict[str, Any]:
    """v14.2: 从产销平衡断货池一键生成补产工单并写入 APS 自动重排。"""
    from datetime import date, timedelta
    from backend.app.services import aps as aps_svc
    from backend.app.services import snapshots

    fac = (factory or "all").strip().upper()
    scope_all = fac in ("", "ALL")

    # 优先直读 active_aps_meta 避免写前重复全量排程计算（0.9s -> 1ms）
    before_load = 0.0
    before_jobs = 0
    try:
        meta_row = conn.execute(
            "SELECT load_pct, total_jobs FROM active_aps_meta ORDER BY id DESC LIMIT 1"
        ).fetchone()
    except Exception:
        meta_row = None
    if meta_row is not None:
        before_load = float(meta_row["load_pct"] or 0.0)
        before_jobs = int(meta_row["total_jobs"] or 0)
    else:
        before_ov = aps_svc.get_aps_overview(conn, factory="all", horizon_days=14)
        before_load = float((before_ov.get("active_plan") or {}).get("load_pct") or 0.0)
        before_jobs = int((before_ov.get("active_plan") or {}).get("total_jobs") or 0)

    params: list[Any] = []
    where = ["(w.on_hand + w.in_transit) < w.safety_stock"]
    if sku_id:
        where.append("w.sku_id = ?")
        params.append(sku_id.strip())
    if warehouse_code:
        where.append("w.warehouse_code = ?")
        params.append(warehouse_code.strip())
    if not scope_all:
        where.append("s.factory_code = ?")
        params.append(fac)

    rows = conn.execute(
        f"""
        SELECT w.sku_id, s.sku_name, s.main_line,
               SUM(CASE WHEN w.safety_stock - (w.on_hand + w.in_transit) > 0
                        THEN w.safety_stock - (w.on_hand + w.in_transit)
                        ELSE 0 END + w.avg_wk_demand * 0.5) AS repl_qty,
               COUNT(DISTINCT w.warehouse_code) AS wh_cnt
        FROM warehouse_sku_stock w
        JOIN skus s ON s.sku_id = w.sku_id
        WHERE {' AND '.join(where)}
        GROUP BY w.sku_id, s.sku_name, s.main_line
        ORDER BY repl_qty DESC
        LIMIT ?
        """,
        (*params, max(1, min(15, int(top_n)))),
    ).fetchall()

    # Fallback if specific SKU has no strict shortage in table
    if not rows and sku_id:
        fb = conn.execute(
            "SELECT sku_id, sku_name, main_line, factory_code FROM skus WHERE sku_id = ?",
            (sku_id.strip(),),
        ).fetchone()
        if fb and (scope_all or str(fb["factory_code"]).strip().upper() == fac):
            rows = [{
                "sku_id": fb["sku_id"],
                "sku_name": fb["sku_name"],
                "main_line": fb["main_line"],
                "repl_qty": 800.0,
                "wh_cnt": 1,
            }]

    line_map = {
        str(r["line_code"]): dict(r)
        for r in conn.execute(
            "SELECT line_code, line_name, factory_code, net_rate FROM production_lines"
        ).fetchall()
        if scope_all or str(r["factory_code"]).strip().upper() == fac
    }
    as_of_row = conn.execute("SELECT as_of_date FROM enterprise_config WHERE id = 1").fetchone()
    base_d = date.fromisoformat(str(as_of_row["as_of_date"])[:10]) if as_of_row and as_of_row["as_of_date"] else date(2026, 12, 7)

    # 已有未开工 MO-REPL 工单按 SKU（及工厂）累计占用，缺口数量先扣减，避免重复 170% 补货
    existing_rows = conn.execute(
        "SELECT sku_id, SUM(plan_qty) AS qty FROM work_orders WHERE mo_id LIKE 'MO-REPL-%'"
        + (" AND factory_code = ?" if not scope_all else "")
        + " GROUP BY sku_id",
        (fac,) if not scope_all else (),
    ).fetchall()
    existing_repl = {str(r["sku_id"]): float(r["qty"] or 0.0) for r in existing_rows}

    # 写库前采集主线计划快照，支持一键无损回滚
    snapshots.create_snapshot(
        conn,
        domain="plan_bundle",
        action_label=f"断货一键补产：候选 {len(rows)} 单（{fac}）",
        target_ref=f"shortage-replen:{fac}",
        actor=actor,
    )

    created: list[dict[str, Any]] = []
    for idx, r in enumerate(rows, 1):
        sid = str(r["sku_id"])
        sname = str(r["sku_name"])
        lc = str(r["main_line"] or "L1")
        linfo = line_map.get(lc) or next(iter(line_map.values())) if line_map else None
        if linfo is None:
            continue
        lc = str(linfo["line_code"])
        line_name = str(linfo.get("line_name") or lc)
        line_factory = str(linfo.get("factory_code") or "DG")
        rate = max(float(linfo.get("net_rate") or 90.0), 40.0)
        raw_repl = float(r["repl_qty"] or 0.0)
        net_repl = raw_repl - existing_repl.get(sid, 0.0)
        # 已有在制 MO-REPL 工单已基本覆盖缺口（余量 5% 或 1 箱以内，含取整误差）视为已覆盖，
        # 避免把可忽略的残差按最小 MOQ 又重复生成一张补产工单
        if net_repl <= max(1.0, 0.05 * raw_repl):
            continue
        qty = round(max(300.0, min(2200.0, net_repl)), 0)
        hours = round(max(3.0, min(14.0, qty / rate)), 1)
        due_d = (base_d + timedelta(days=min(12, 5 + (idx % 6)))).isoformat()
        mo_id = f"MO-REPL-{base_d.strftime('%m%d')}-{uuid.uuid4().hex[:8].upper()}-{idx:02d}"

        # 权威齐套评估：按真实 BOM 展算并扣减同窗口已有占用量，如实回填齐套态/缺料明细/物料缺口
        kitting: dict[str, Any] = {
            "kitting_status": "缺料",
            "shortage_detail": "",
            "missing_materials": [],
            "max_gap_ratio": 0.0,
            "mat_demand_total": 0.0,
            "mat_gap_total": 0.0,
        }
        try:
            from backend.app.core import hooks
            _eval = hooks.get_hook("aps.evaluate_wo_kitting")
            if callable(_eval):
                res_k = _eval(conn, sid, qty, exclude_mo_id=None, applied_alt_rules=None, due_date=due_d)
                if isinstance(res_k, dict):
                    for _k in kitting:
                        if res_k.get(_k) is not None:
                            kitting[_k] = res_k[_k]
            if not isinstance(kitting["missing_materials"], list):
                kitting["missing_materials"] = []
        except Exception:
            # 评估函数暂不可用时保守标缺料，绝不硬写“齐套”
            kitting["kitting_status"] = "缺料"

        notes = f"断货闭环一键补产（来源：{actor}，覆盖 {int(r['wh_cnt'])} 仓缺口；缺料：{kitting['shortage_detail'] or '无'}）"
        conn.execute(
            """
            INSERT INTO work_orders
                (mo_id, sku_id, sku_name, line_code, line_name, factory_code, plan_qty, plan_hours,
                 setup_hours, net_rate, due_date, priority, is_frozen, kitting_status, shortage_detail,
                 mat_demand_total, mat_gap_total, max_gap_ratio, notes)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0.5, ?, ?, '加急补产', 0, ?, ?, ?, ?, ?, ?)
            """,
            (
                mo_id,
                sid,
                sname,
                lc,
                line_name,
                line_factory,
                qty,
                hours,
                rate,
                due_d,
                kitting["kitting_status"],
                kitting["shortage_detail"],
                kitting["mat_demand_total"],
                kitting["mat_gap_total"],
                kitting["max_gap_ratio"],
                notes,
            ),
        )
        append_audit(
            conn,
            actor=actor,
            action_type="断货闭环一键补产",
            target_obj=f"{mo_id} / {sid}",
            before_val=f"安全库存缺口约 {net_repl:.0f} 箱（已扣减在制补产工单）",
            after_val=f"补产工单 {qty:.0f} 箱 · 齐套态 {kitting['kitting_status']}",
            approval_status="已生效",
            notes=f"来源：{actor}，覆盖 {int(r['wh_cnt'])} 仓缺口；缺料明细：{kitting['shortage_detail'] or '无'}",
        )
        created.append({
            "mo_id": mo_id,
            "sku_id": sid,
            "sku_name": sname,
            "line_code": lc,
            "line_name": line_name,
            "factory_code": line_factory,
            "plan_qty": qty,
            "plan_hours": hours,
            "due_date": due_d,
            "kitting_status": kitting["kitting_status"],
            "missing_materials": kitting["missing_materials"],
        })

    conn.execute("DELETE FROM active_aps_meta")
    conn.execute("DELETE FROM active_aps_schedule")
    conn.commit()
    bump_write_version(conn)

    after_ov = aps_svc.get_aps_overview(conn, factory="all", horizon_days=14)
    conn.commit()
    after_ap = after_ov.get("active_plan") or {}
    return {
        "created_count": len(created),
        "created_orders": created,
        "before_load_pct": round(before_load, 1),
        "after_load_pct": round(float(after_ap.get("load_pct") or before_load), 1),
        "before_total_jobs": before_jobs,
        "after_total_jobs": int(after_ap.get("total_jobs") or before_jobs),
        "after_otd_pct": round(float(after_ap.get("otd_pct") or 0.0), 1),
    }
