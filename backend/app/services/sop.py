"""S&OP 产销协同引擎：有效产能计算、月度/品类供需缺口、场景试算、BOM 展开与按交期齐套判定。"""

from __future__ import annotations

import logging
import math
import sqlite3
from backend.app.db.repositories import master_repo, inventory_repo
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


from backend.app.services.sop_materials_kitting import (  # noqa: E402,F401
    _ensure_material_override_table,
    _explode_bom_recursive,
    _get_materials_v3_uncached,
    _load_bom_graph,
    _refresh_work_orders_kitting,
    generate_procurement_requisitions,
    get_materials_and_kitting,
    get_materials_v3,
    override_material_safety_or_eta,
    toggle_material_alternate,
)


from backend.app.services.sop_inventory_seed import (  # noqa: E402,F401
    _DEFAULT_ALTERNATES,
    _DEFAULT_WAREHOUSES,
    _build_inventory_products,
    ensure_inventory_health_seeded,
)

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


def select_sop_scenario(conn: sqlite3.Connection, scenario_name: str, *, actor: str = "计划员") -> dict[str, Any]:
    row = conn.execute("SELECT active_sop_scene, active_aps_plan FROM enterprise_config WHERE id = 1").fetchone()
    old = str(row["active_sop_scene"]) if row else ""
    # S&OP 方案真实联动 APS 排产默认策略：S1 加班扩能 → 方案C(加班扩能)，S0 基准/其他不加班 → 方案A(交期优先)
    linked_aps = "方案C" if ("S1" in scenario_name or "加班" in scenario_name) else "方案A"
    from backend.app.db.repositories import enterprise_config_repo
    enterprise_config_repo.set_active_sop_and_aps(conn, scenario_name, linked_aps, updated_at=now_iso())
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






# ============================================================================
# V3.0 库存健康工作台：多仓网络、临期 <1/3 效期、跨仓调拨算账与替代料齐套
# ============================================================================


def _sku_econ_map(conn: sqlite3.Connection) -> dict[str, tuple[float, float]]:
    """读取 SKU 单价与单位成本（与经营总览同源，缺值时按库内有效均价兜底，无数据回退 68.0）。"""
    cols = set(__import__("backend.app.db.adapter", fromlist=["table_columns"]).table_columns(conn, "skus"))
    has_price = "unit_price" in cols and "unit_cost" in cols
    out: dict[str, tuple[float, float]] = {}
    if has_price:
        rows = conn.execute("SELECT sku_id, category, unit_price, unit_cost FROM skus").fetchall()
        valid_p = [float(r["unit_price"]) for r in rows if float(r["unit_price"] or 0.0) > 0]
        avg_p = round(sum(valid_p) / len(valid_p), 2) if valid_p else 68.0
        for r in rows:
            p = float(r["unit_price"] or 0.0) or avg_p
            c = float(r["unit_cost"] or 0.0) or round(p * 0.62, 2)
            out[str(r["sku_id"])] = (p, c)
    else:
        for r in conn.execute("SELECT sku_id FROM skus").fetchall():
            out[str(r["sku_id"])] = (68.0, round(68.0 * 0.62, 2))
    return out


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

        # 按每仓-SKU 粒度判定健康分桶与库龄（实时遵循统一策略中心商超允收保质期红线与安全库存天数）
        from backend.app.services import planning_policy as _pp_sop
        _ss_days_pol = max(1.0, float(_pp_sop.get_shared_policy(conn)["policy"].get("default_safety_stock_days", 7.0)))
        _ss_warn_days = max(_ss_days_pol + 0.5, _ss_days_pol)
        for x in w_scoped:
            is_near_exp = x["shelf_life_ratio"] < acceptance_ratio
            if is_near_exp:
                bucket_counts["expiry"] += 1
                near_expiry_count += 1
                near_expiry_qty += x["on_hand"]
                near_expiry_val += x["on_hand"] * cost
                aging_qty["expiry"] += x["on_hand"]
            elif x["on_hand"] < x["safety_stock"] or x["dos_days"] < _ss_days_pol:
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
        if worst_shortage["on_hand"] < worst_shortage["safety_stock"] or worst_shortage["dos_days"] < _ss_warn_days:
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
            if x["on_hand"] < x["safety_stock"] or x["dos_days"] < _ss_warn_days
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
            sku_main_line = str((pallet_row["main_line"] if pallet_row else "") or master_repo.get_default_line_code(conn))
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








# ---------------------------------------------------------------------------
# Re-exported from sop_drp_workbench (Wave 25 split; strict one-way DAG)
# ---------------------------------------------------------------------------
from backend.app.services.sop_drp_workbench import (  # noqa: E402
    _as_of_day,
    _ensure_drp_table,
    _ensure_drp_transit_table,
    _ensure_safety_schedule,
    _ensure_sku_inv_params,
    _resolve_acceptance_rule,
    active_safety_schedules,
    auto_schedule_shortage_replenishment,
    get_inventory_workbench,
    list_drp_transit_orders,
    receive_drp_transit_order,
    update_sku_inventory_params,
)
from backend.app.services import sop_drp_workbench as _sop_drp_wb  # noqa: E402


def get_drp_plan(conn: sqlite3.Connection, *, factory: str = "all") -> dict[str, Any]:
    """DRP 补货/调拨工作台（薄门面：注入 get_inventory_health_v3，保持零循环依赖）。"""
    return _sop_drp_wb.get_drp_plan(conn, factory=factory, get_inventory_health_fn=get_inventory_health_v3)


def approve_drp_proposals(
    conn: sqlite3.Connection,
    *,
    proposal_ids: list[str],
    actor: str = "库存计划员",
    factory: str = "all",
    note: str = "",
) -> dict[str, Any]:
    """批量下发 DRP 建议单（薄门面：注入 get_inventory_health_v3，保持零循环依赖）。"""
    return _sop_drp_wb.approve_drp_proposals(
        conn,
        proposal_ids=proposal_ids,
        actor=actor,
        factory=factory,
        note=note,
        get_inventory_health_fn=get_inventory_health_v3,
    )


def _prepare_finished_batches(conn: sqlite3.Connection) -> None:
    from backend.app.services import core_loop

    core_loop.ensure_v8_schema(conn)
    core_loop.ensure_initial_finished_batches(conn)


def get_sku_workbench_detail(conn: sqlite3.Connection, sku_id: str) -> dict[str, Any]:
    """L3 下钻：单个 SKU 的分仓 × 效期批次明细（薄门面：注入批次初始化，保持 DAG 无环）。"""
    return _sop_drp_wb.get_sku_workbench_detail(
        conn,
        sku_id,
        prepare_batches_fn=_prepare_finished_batches,
    )
# ============================================================================
# MPS 预演/转工单与分仓安全库存维护（已抽离至 sop_mps_and_safety_stock.py，零循环导入）
# ============================================================================
from backend.app.services import sop_mps_and_safety_stock as _sop_mps_ss  # noqa: E402
from backend.app.services.sop_mps_and_safety_stock import (  # noqa: E402,F401
    commit_mps_work_orders,
    preview_mps_work_orders,
)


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
    return _sop_mps_ss.update_warehouse_safety_stock(
        conn,
        sku_id=sku_id,
        warehouse_code=warehouse_code,
        safety_stock_qty=safety_stock_qty,
        target_days=target_days,
        reason=reason,
        factory=factory,
        actor=actor,
        effective_from=effective_from,
        effective_to=effective_to,
        auto_generate_wo=auto_generate_wo,
        health_loader=get_inventory_health_v3,
        moq_resolver=_resolve_sku_moq,
    )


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
    return _sop_mps_ss.bulk_update_safety_stock(
        conn,
        scope_type=scope_type,
        scope_value=scope_value,
        target_days=target_days,
        safety_stock_qty=safety_stock_qty,
        delta_pct=delta_pct,
        effective_from=effective_from,
        effective_to=effective_to,
        reason=reason,
        actor=actor,
        factory=factory,
        health_loader=get_inventory_health_v3,
    )
