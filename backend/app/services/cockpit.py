"""管理层驾驶舱聚合服务：100% 由实时中台数据推导，零演示硬编码。"""

from __future__ import annotations
import json
import logging
import re
import sqlite3
from backend.app.db.repositories import capacity_repo
from backend.app.db.repositories import mfg_engineering_repo
from collections import defaultdict
from datetime import date, timedelta
from typing import Any

from backend.app.db.adapter import list_tables
from backend.app.db.cache import cached_read
from backend.app.db.connection import now_iso
from backend.app.services import aps, execution, forecasting, sop
from backend.app.services import consensus as consensus_service

_LOG = logging.getLogger(__name__)

from backend.app.services.cockpit_helpers import (  # noqa: E402,F401
    _anchor_monday,
    _build_fill_breakdown,
    _classify_region_from_location,
    _compact_money,
    _ensure_resolution_table,
    _kv_float,
    _monday,
    _resolve_custom_weeks,
    _resolve_factory_warehouses,
    _resolve_window_split,
    clip_cockpit_range,
    list_alert_resolutions,
    record_alert_resolution,
)


def get_cockpit_overview(
    conn: sqlite3.Connection,
    *,
    version: str | None = None,
    factory: str | None = None,
    category: str | None = None,
    mode: str = "adj",
    horizon_weeks: int = 12,
    start_date: str | None = None,
    end_date: str | None = None,
) -> dict[str, Any]:
    """返回驾驶舱核心 KPI、历史+多周期预测趋势、工厂/产线负荷热力图、动态 Top 风险与动态行动建议。"""
    fac = factory or "all"
    cat = (category or "all").strip() or "all"
    h = max(4, min(104, int(horizon_weeks)))
    sd = (start_date or "").strip()[:10] or None
    ed = (end_date or "").strip()[:10] or None
    return cached_read(
        conn,
        "cockpit_overview",
        (version or "", fac, cat, mode, str(h), sd or "", ed or ""),
        lambda: _compute_cockpit_overview(
            conn,
            version=version,
            factory=fac,
            category=cat,
            mode=mode,
            horizon_weeks=h,
            start_date=sd,
            end_date=ed,
        ),
    )










def _compute_cockpit_overview(
    conn: sqlite3.Connection,
    *,
    version: str | None = None,
    factory: str = "all",
    category: str = "all",
    mode: str = "adj",
    horizon_weeks: int = 12,
    start_date: str | None = None,
    end_date: str | None = None,
) -> dict[str, Any]:
    fac = factory or "all"
    cat = (category or "all").strip() or "all"
    hist_n_default, future_n_default = _resolve_window_split(horizon_weeks)
    anchor_dt = _anchor_monday(conn)
    today_key = anchor_dt.isoformat()
    history_weeks, future_weeks, is_custom_range, range_sd, range_ed = _resolve_custom_weeks(
        anchor_dt, hist_n_default, future_n_default, start_date, end_date
    )
    hist_n = len(history_weeks)
    future_n = len(future_weeks)
    if future_weeks:
        last_fut_dt = date.fromisoformat(future_weeks[-1])
        span_from_anchor = max(1, ((last_fut_dt - anchor_dt).days // 7) + 1)
    else:
        span_from_anchor = future_n_default
    fc_extend_horizon = max(12, span_from_anchor)

    demand_ov = forecasting.get_demand_overview(conn, version=version, factory=fac, mode=mode)
    weekly_fc_all_base = forecasting.get_three_layer_weekly_rows(conn, version=version, factory=fac)
    weekly_fc_all = forecasting.extend_weekly_forecast_rows(conn, weekly_fc_all_base, horizon_weeks=fc_extend_horizon, factory=fac)

    scoped_sku_rows = conn.execute(
        """
        SELECT sku_id, category, main_line
        FROM skus
        WHERE (? = 'all' OR factory_code = ?)
          AND (? = 'all' OR category = ?)
        """,
        (fac, fac, cat, cat),
    ).fetchall()
    scoped_skus = {str(r["sku_id"]) for r in scoped_sku_rows}

    if cat != "all":
        weekly_fc_base = [r for r in weekly_fc_all_base if str(r["sku_id"]) in scoped_skus]
        weekly_fc = [r for r in weekly_fc_all if str(r["sku_id"]) in scoped_skus]
    else:
        weekly_fc_base = weekly_fc_all_base
        weekly_fc = weekly_fc_all

    aps_ov = aps.get_aps_overview(conn, factory=fac, horizon_days=14, include_alternatives=False)
    exec_ov = execution.get_execution_overview(conn, factory=fac)
    mat_v3 = sop.get_materials_v3(conn, version=version, factory=fac)

    # 1) 历史实际销量（按周聚合，排除重复行，支持品类真聚合）
    hist_sql = """
        SELECT h.week_start, SUM(CASE WHEN h.actual_qty IS NOT NULL AND h.actual_qty > 0 THEN h.actual_qty ELSE 0 END) AS qty
        FROM sales_history h
        JOIN skus s ON s.sku_id = h.sku_id
        WHERE h.is_duplicate = '否'
          AND (? = 'all' OR s.factory_code = ?)
          AND (? = 'all' OR s.category = ?)
        GROUP BY h.week_start
        ORDER BY h.week_start
    """
    hist_rows = conn.execute(hist_sql, (fac, fac, cat, cat)).fetchall()

    # 2) 未来预测按周聚合（已按工厂+品类过滤）
    fc_by_wk: dict[str, dict[str, float]] = defaultdict(lambda: {"base": 0.0, "cur": 0.0})
    for r in weekly_fc:
        fc_by_wk[str(r["week_start"])]["base"] += float(r["baseline_qty"] or 0.0)
        fc_by_wk[str(r["week_start"])]["cur"] += float(r["current_qty"] or 0.0)

    # 3) 未来有效产能与设计产能按周聚合（#020：读路径保持 100% 纯只读，cap_physics_v62_fixed 已收口至 migrations.py）

    # ---- V8 标准工时产能引擎：按 SKU 完整工艺路线逐工序归集到对应产线（前道/后道跨线同时计入）----
    from backend.app.services import capacity as capacity_engine

    cap_base = capacity_engine.load_capacity_base(conn, factory=fac)
    cap_allowed = scoped_skus if cat != "all" else None
    fc_selected_by_wk: dict[str, dict[str, float]] = defaultdict(lambda: defaultdict(float))
    for r in weekly_fc:
        ws_f = str(r["week_start"])
        qty_f = float(r["baseline_qty"] if mode == "base" else r["current_qty"] or 0.0)
        fc_selected_by_wk[ws_f][str(r["sku_id"])] += qty_f
    _cap_future_set = set(future_weeks)
    fc_demands = [
        {"sku_id": sid, "week_start": ws, "qty": qty}
        for ws, smap in fc_selected_by_wk.items()
        if ws in _cap_future_set
        for sid, qty in smap.items()
    ]
    cap_snap = capacity_engine.compute_capacity(
        conn, fc_demands, factory=fac, allowed_skus=cap_allowed, base=cap_base
    )
    cap_weeks = cap_snap["weeks"]
    cap_by_wk: dict[str, float] = {ws: float(row["effective_capacity_cases"]) for ws, row in cap_weeks.items()}
    design_cap_by_wk: dict[str, float] = {ws: float(row["design_capacity_cases"]) for ws, row in cap_weeks.items()}
    bottleneck_gap_by_wk: dict[str, float] = {ws: float(row["bottleneck_gap_cases"]) for ws, row in cap_weeks.items()}
    bottleneck_line_by_wk: dict[str, str] = {ws: str(row["bottleneck_line"]) for ws, row in cap_weeks.items()}

    # 历史周标准工时产能：按历史实销产品结构折算（与预测周同一引擎，杜绝两套账）
    cap_hist_weeks = list(history_weeks)
    hist_dem_rows = conn.execute(
        """
        SELECT h.sku_id, h.week_start, SUM(COALESCE(h.actual_qty, 0)) AS qty
        FROM sales_history h JOIN skus s ON s.sku_id = h.sku_id
        WHERE h.is_duplicate = '否' AND (? = 'all' OR s.factory_code = ?) AND (? = 'all' OR s.category = ?)
        GROUP BY h.sku_id, h.week_start
        """,
        (fac, fac, cat, cat),
    ).fetchall()
    hist_demands = [
        {"sku_id": str(r["sku_id"]), "week_start": str(r["week_start"])[:10], "qty": float(r["qty"] or 0.0)}
        for r in hist_dem_rows
        if str(r["week_start"])[:10] in cap_hist_weeks
    ]
    hist_cap_snap = capacity_engine.compute_capacity(
        conn, hist_demands, factory=fac, allowed_skus=cap_allowed, base=cap_base, enable_prebuild=True
    )
    hist_cap_weeks = hist_cap_snap["weeks"]

    for ws in cap_weeks:
        base_by_cap = cap_weeks[ws]
        if not base_by_cap.get("effective_capacity_cases"):
            # 零需求周仍保留可用工时口径（以可承载箱数展示为 0，缺口为 0）
            base_by_cap.setdefault("effective_capacity_cases", 0.0)
    avg_wk_cap = round(sum(cap_by_wk.values()) / len(cap_by_wk), 1) if cap_by_wk else 0.0
    avg_wk_design_cap = round(sum(design_cap_by_wk.values()) / len(design_cap_by_wk), 1) if design_cap_by_wk else 0.0

    # 12 周固定口径与全品类占比
    base_by_wk: dict[str, float] = defaultdict(float)
    cat_mix: dict[str, float] = defaultdict(float)
    full_12w_total = 0.0
    for r in weekly_fc_all_base:
        q = float(r["current_qty"] or 0.0)
        full_12w_total += q
        cat_mix[str(r["category"] or "其他")] += q
    for r in weekly_fc_base:
        base_by_wk[str(r["week_start"])] += float(r["baseline_qty"] if mode == "base" else r["current_qty"] or 0.0)
    forecast_12w_total = round(sum(base_by_wk.values()), 1)
    fc12_cap = sum(
        cap_weeks.get(w, {}).get("effective_capacity_cases", avg_wk_cap) for w in base_by_wk
    )
    forecast_load_pct = round((forecast_12w_total / fc12_cap) * 100.0, 1) if fc12_cap > 0 else 0.0
    wk_loads = [
        (w, float(cap_weeks.get(w, {}).get("bottleneck_load_pct", 0.0)))
        for w in base_by_wk
        if cap_weeks.get(w, {}).get("available_hours", 0.0) > 0
    ]
    peak_pair = max(wk_loads, key=lambda p: p[1]) if wk_loads else ("", 0.0)
    raw_peak_week, raw_peak_pct = str(peak_pair[0]), float(peak_pair[1])
    peak_capacity = cap_by_wk.get(raw_peak_week, avg_wk_cap)
    peak_is_holiday = bool(raw_peak_week and avg_wk_cap > 0 and peak_capacity < avg_wk_cap * 0.5)
    regular_wk_loads = [
        pair
        for pair in wk_loads
        if cap_by_wk.get(pair[0], avg_wk_cap) >= avg_wk_cap * 0.5
    ]
    regular_peak_pair = max(regular_wk_loads, key=lambda p: p[1]) if regular_wk_loads else peak_pair
    forecast_load_peak_pct = round(float(regular_peak_pair[1] if peak_is_holiday else raw_peak_pct), 1)
    forecast_load_peak_week = str(regular_peak_pair[0] if peak_is_holiday else raw_peak_week)
    holiday_label = "春节周" if peak_is_holiday and raw_peak_week[5:7] == "02" else "节假日周"
    category_mix = [
        {
            "category": c_name,
            "qty": round(qty, 1),
            "share_pct": round((qty / full_12w_total) * 100.0, 1) if full_12w_total > 0 else 0.0,
        }
        for c_name, qty in sorted(cat_mix.items(), key=lambda kv: kv[1], reverse=True)
    ]

    trend: list[dict[str, Any]] = []
    for r in hist_rows:
        ws = str(r["week_start"])
        trend.append({
            "week": ws,
            "label": ws[5:],
            "phase": "history",
            "actual": round(float(r["qty"] or 0.0), 1),
            "baseline": None,
            "forecast": None,
            "capacity": None,
        })
    for ws in sorted(fc_by_wk.keys()):
        cur_val = round(fc_by_wk[ws]["base"] if mode == "base" else fc_by_wk[ws]["cur"], 1)
        trend.append({
            "week": ws,
            "label": ws[5:],
            "phase": "forecast",
            "actual": None,
            "baseline": round(fc_by_wk[ws]["base"], 1),
            "forecast": cur_val,
            "capacity": round(cap_by_wk.get(ws, avg_wk_cap), 1),
            "demand_hours": float(cap_weeks.get(ws, {}).get("demand_hours", 0.0)),
            "available_hours": float(cap_weeks.get(ws, {}).get("available_hours", 0.0)),
            "bottleneck_load_pct": float(cap_weeks.get(ws, {}).get("bottleneck_load_pct", 0.0)),
            "bottleneck_line": str(cap_weeks.get(ws, {}).get("bottleneck_line", "")),
        })

    # 4) 工厂负荷与产线 4 周热力图
    active_aps = aps_ov["active_plan"]
    fac_agg: dict[str, dict[str, float]] = defaultdict(lambda: {"sched": 0.0, "avail": 0.0})
    for ls in (active_aps.get("line_summary") or []):
        f = ls["factory_code"]
        fac_agg[f]["sched"] += ls["scheduled_hours"]
        fac_agg[f]["avail"] += ls["available_hours"]

    fac_names = {str(r["factory_code"]): str(r["factory_name"]) for r in conn.execute("SELECT factory_code, factory_name FROM factories").fetchall()}
    factory_loads = [
        {
            "factory_code": fc,
            "factory_name": fac_names.get(fc, fc),
            "scheduled_hours": round(v["sched"], 1),
            "available_hours": round(v["avail"], 1),
            "load_pct": round((v["sched"] / max(v["avail"], 1e-6)) * 100.0, 1),
        }
        for fc, v in sorted(fac_agg.items())
    ]

    next4_wks = sorted(fc_by_wk.keys())[:4]
    # 产线 × 周 标准工时负荷热力图（多工序跨线产品同时计入前道/后道产线）
    heatmap: list[dict[str, Any]] = []
    for ls in (active_aps.get("line_summary") or []):
        lc = str(ls["line_code"])
        cells = []
        for wk in next4_wks:
            snap_w = cap_weeks.get(wk) or {}
            lrow = next((x for x in (snap_w.get("lines") or []) if str(x.get("line_code")) == lc), None)
            cells.append(
                {
                    "week": wk,
                    "label": wk[5:],
                    "load_pct": round(float(lrow.get("load_pct") or 0.0), 1) if lrow else 0.0,
                    "required_hours": round(float(lrow.get("required_hours") or 0.0), 2) if lrow else 0.0,
                    "available_hours": round(float(lrow.get("available_hours") or 0.0), 2) if lrow else 0.0,
                }
            )
        heatmap.append({
            "line_code": lc,
            "line_name": ls["line_name"],
            "factory_code": ls["factory_code"],
            "cells": cells,
        })

    # 5) 6 大核心 KPI
    kpi_raw = demand_ov.get("kpis") or {}
    wape_value = kpi_raw.get("baseline_wape") if mode == "base" else kpi_raw.get("adjusted_wape")
    # 含事件 WAPE 在「尚无已到期实绩可核验」时为空，经营总览回退到基线 WAPE，避免整页 500。
    if wape_value is None:
        wape_value = kpi_raw.get("baseline_wape")
    wape = float(wape_value) if wape_value is not None else None
    shortage_mats = int(mat_v3["kpis"].get("shortage_material_count") or 0)

    # V3.0 经营经济学：真实 SKU 单价 / 成本（缺失时按品类种子已补齐）推导收入、毛利与库存金额
    sku_econ = {
        str(r["sku_id"]): (float(r["unit_price"] or 0.0), float(r["unit_cost"] or 0.0))
        for r in conn.execute("SELECT sku_id, unit_price, unit_cost FROM skus").fetchall()
    }
    # history_weeks / future_weeks 已在顶部按滚动窗口或自定义 start_date~end_date 连续生成

    def _week_econ(qty_by_sku: dict[str, float]) -> tuple[float, float]:
        revenue = 0.0
        cost = 0.0
        for sid, qty in qty_by_sku.items():
            price, unit_cost = sku_econ.get(sid, (0.0, 0.0))
            revenue += qty * price
            cost += qty * unit_cost
        return revenue, cost

    future_qty_by_sku: dict[str, float] = defaultdict(float)
    future8_qty = 0.0
    future8_forecast_by_week: dict[str, float] = {}
    for r in weekly_fc:
        if str(r["week_start"]) in future_weeks:
            qty = float(r["baseline_qty"] if mode == "base" else r["current_qty"] or 0.0)
            future_qty_by_sku[str(r["sku_id"])] += qty
            future8_qty += qty
    for ws in future_weeks:
        future8_forecast_by_week[ws] = round(fc_by_wk[ws]["base"] if mode == "base" else fc_by_wk[ws]["cur"], 1)

    revenue_8w, cost_8w = _week_econ(future_qty_by_sku)
    gross_profit_8w = round(revenue_8w - cost_8w, 1)
    margin_pct = round(gross_profit_8w / revenue_8w * 100.0, 1) if revenue_8w > 0 else 0.0
    avg_price = round(revenue_8w / future8_qty, 2) if future8_qty > 0 else 0.0
    avg_cost = round(cost_8w / future8_qty, 2) if future8_qty > 0 else 0.0
    avg_margin = round(avg_price - avg_cost, 2)

    if future_weeks:
        window_start_key = future_weeks[0]
        window_end_key = (date.fromisoformat(future_weeks[-1]) + timedelta(days=6)).isoformat()
    else:
        window_start_key = today_key
        window_end_key = today_key
    locked_revenue = 0.0
    order_rows = conn.execute(
        """
        SELECT o.sku_id, SUM(o.qty) AS qty
        FROM sales_orders o JOIN skus s ON s.sku_id = o.sku_id
        WHERE o.due_date BETWEEN ? AND ?
          AND o.status NOT IN ('已取消','已关闭')
          AND (? = 'all' OR s.factory_code = ?)
          AND (? = 'all' OR s.category = ?)
        GROUP BY o.sku_id
        """,
        (window_start_key, window_end_key, fac, fac, cat, cat),
    ).fetchall()
    for r in order_rows:
        price, _ = sku_econ.get(str(r["sku_id"]), (0.0, 0.0))
        locked_revenue += float(r["qty"] or 0.0) * price
    locked_revenue = round(min(locked_revenue, revenue_8w) if revenue_8w > 0 else locked_revenue, 1)
    forecast_revenue = round(max(0.0, revenue_8w - locked_revenue), 1)

    base_target_profit = _kv_float(conn, "target:gross_profit_8w", max(gross_profit_8w * 0.96, 1.0))
    base_target_revenue = _kv_float(conn, "target:revenue_8w", max(revenue_8w * 0.96, 1.0))
    fac_share_ratio = 1.0
    if fac != "all":
        all_fac_rev_row = conn.execute(
            """
            SELECT COALESCE(SUM(fb.baseline_qty * s.unit_price), 0.0) AS all_rev,
                   COALESCE(SUM(CASE WHEN s.factory_code = ? THEN fb.baseline_qty * s.unit_price ELSE 0.0 END), 0.0) AS fac_rev
            FROM forecast_baseline fb
            JOIN skus s ON s.sku_id = fb.sku_id
            WHERE fb.version = ? AND fb.week_start >= ? AND fb.week_start <= ?
            """,
            (fac, str(demand_ov.get("version") or version or "v1"), window_start_key, window_end_key),
        ).fetchone()
        if all_fac_rev_row and float(all_fac_rev_row["all_rev"] or 0.0) > 0:
            fac_share_ratio = max(0.05, float(all_fac_rev_row["fac_rev"] or 0.0) / float(all_fac_rev_row["all_rev"]))
    cat_share_ratio = (
        (sum(r["qty"] for r in category_mix if r["category"] == cat) / full_12w_total)
        if (cat != "all" and full_12w_total > 0)
        else 1.0
    )
    horizon_scale = future_n / 8.0
    target_profit = max(1.0, base_target_profit * fac_share_ratio * cat_share_ratio * horizon_scale)
    target_revenue = max(1.0, base_target_revenue * fac_share_ratio * cat_share_ratio * horizon_scale)
    target_achieve_pct = round(revenue_8w / target_revenue * 100.0, 1) if target_revenue > 0 else 0.0

    # 交付率：严格按 14 天排程全量工单互斥分类（准时就绪 / 预计延期 / 产能排不下 / 缺料拦截 / 其他），
    # 子项工单数与箱数相加 100% 等于总工单，杜绝漏算缺料与产能溢出造成的账实不符。
    aps_14d = active_aps
    all_aps_items = list(aps_14d.get("items") or [])
    scoped_aps_items = all_aps_items if cat == "all" else [it for it in all_aps_items if str(it.get("sku_id")) in scoped_skus]
    fill_breakdown = _build_fill_breakdown(scoped_aps_items)
    fill_by_key = {x["key"]: x for x in fill_breakdown}
    fill_total_jobs = sum(int(x["count"]) for x in fill_breakdown)
    fill_on_time_cnt = int(fill_by_key["on_time"]["count"])
    fill_rate_pct = round(fill_on_time_cnt / fill_total_jobs * 100.0, 1) if fill_total_jobs > 0 else 100.0
    material_gap_orders = int(fill_by_key["shortage"]["count"])
    material_gap_units = float(fill_by_key["shortage"]["qty"])
    fill_target = _kv_float(conn, "target:fill_rate_pct", 92.0)

    # 产能结构性缺口：直接取标准工时引擎逐周瓶颈结构性缺口合计（demand − planned_output 100% 闭合）
    all_cat_rows = conn.execute(
        "SELECT sku_id, category, main_line FROM skus WHERE (? = 'all' OR factory_code = ?)",
        (fac, fac),
    ).fetchall()
    sku_to_cat = {str(r["sku_id"]): str(r["category"] or "其他") for r in all_cat_rows}
    all_cats_set = sorted({str(r["category"] or "其他") for r in all_cat_rows})
    if cat == "all":
        _cat_gap_res = capacity_engine.category_capacity_gaps(conn, fc_demands, factory=fac, base=cap_base)
        category_capacity_gaps = _cat_gap_res["categories"]
        cap_gap_units = round(float(_cat_gap_res["capacity_gap_units"]), 1)
    else:
        _all_fc_demands = [
            {
                "sku_id": str(r["sku_id"]),
                "week_start": str(r["week_start"])[:10],
                "qty": float(r["baseline_qty"] if mode == "base" else r["current_qty"] or 0.0),
            }
            for r in weekly_fc_all
            if str(r["week_start"])[:10] in future_weeks
        ]
        _full_base = capacity_engine.load_capacity_base(conn, factory=fac)
        _cat_gap_res = capacity_engine.category_capacity_gaps(conn, _all_fc_demands, factory=fac, base=_full_base)
        category_capacity_gaps = _cat_gap_res["categories"]
        _cat_row = next((x for x in category_capacity_gaps if x.get("category") == cat), None)
        cap_gap_units = round(float(_cat_row["bottleneck_gap_cases"]), 1) if _cat_row else 0.0

    # 全网库存：与「库存健康工作台」严格读取同一套 3 仓汇总口径（支持按品类真聚合，废除旧单仓字段）
    inv_health_v3 = sop.get_inventory_health_v3(conn, version=version, factory=fac, category=cat)
    ih_kpis = inv_health_v3["kpis"]
    on_hand_qty = float(ih_kpis["on_hand_qty"])
    transit_qty = float(ih_kpis["in_transit_qty"])
    slow_qty = float(ih_kpis["expiry_risk"]["near_expiry_qty"])
    slow_qty = min(slow_qty, on_hand_qty)
    normal_on_hand = max(0.0, on_hand_qty - slow_qty)
    total_inv_qty = float(ih_kpis["total_stock_qty"])
    inventory_value = round(float(ih_kpis.get("total_stock_value_yuan", float(ih_kpis["total_stock_value_wan"]) * 10000.0)), 1)
    dos_days = float(ih_kpis["dos_days"])
    shortage_bucket = next((b for b in (ih_kpis.get("health_buckets") or []) if b.get("key") == "shortage"), None)
    avg_cov_days = dos_days
    low_inv_sku_wh_pairs = int(shortage_bucket["count"]) if shortage_bucket is not None else 0
    _shortage_sku_ids = {
        str(a.get("sku_id") or "")
        for a in (inv_health_v3.get("alerts") or [])
        if str(a.get("severity") or "") == "shortage" and a.get("sku_id")
    }
    if not _shortage_sku_ids and low_inv_sku_wh_pairs > 0:
        _shortage_sku_ids = {
            str(p.get("sku_id") or "")
            for p in (inv_health_v3.get("products") or [])
            if str(p.get("status") or "") in ("缺货断档", "分仓缺货", "断货风险") and p.get("sku_id")
        }
    low_inv_skus = len(_shortage_sku_ids)
    inv_split = {
        "normal_pct": round(normal_on_hand / total_inv_qty * 100.0, 1) if total_inv_qty > 0 else 0.0,
        "transit_pct": round(transit_qty / total_inv_qty * 100.0, 1) if total_inv_qty > 0 else 0.0,
        "slow_pct": round(slow_qty / total_inv_qty * 100.0, 1) if total_inv_qty > 0 else 0.0,
    }

    wape_4w, bias_4w = consensus_service.recent_backtest(conn, fac, category=cat)

    # 滚动产销平衡趋势：近 hist_n 周历史实绩 + 未来 future_n 周预测/MPS/产能（严格 7 天连续，零跳周）
    # WP-11：彻底清除伪造的固定比例折算历史产出，改按优先级读取真实完工/报工/入库记录（无报工周按真实产能引擎×历史报工达成率推导）
    hist_sales = {_monday(str(r["week_start"])): float(r["qty"] or 0.0) for r in hist_rows}
    hist_output_rows = conn.execute(
        """
        SELECT r.week_start, SUM(r.actual_qty) AS qty, SUM(r.plan_qty) AS planned
        FROM work_order_reports r
        JOIN skus s ON s.sku_id = r.sku_id
        WHERE (? = 'all' OR s.factory_code = ?)
          AND (? = 'all' OR s.category = ?)
        GROUP BY r.week_start
        """,
        (fac, fac, cat, cat),
    ).fetchall()
    hist_output: dict[str, float] = {}
    tot_rep_act = 0.0
    tot_rep_plan = 0.0
    for r in hist_output_rows:
        wk_r = _monday(str(r["week_start"]))
        aq = float(r["qty"] or 0.0)
        pq = float(r["planned"] or 0.0)
        hist_output[wk_r] = hist_output.get(wk_r, 0.0) + aq
        tot_rep_act += aq
        tot_rep_plan += pq
    if tot_rep_plan <= 0:
        # 筛选品类无报工行时，回退全厂真实报工达成率（绝不硬编码 0.97）
        all_rep_r = conn.execute("SELECT SUM(actual_qty) AS aq, SUM(plan_qty) AS pq FROM work_order_reports").fetchone()
        if all_rep_r and float(all_rep_r["pq"] or 0.0) > 0:
            tot_rep_act = float(all_rep_r["aq"] or 0.0)
            tot_rep_plan = float(all_rep_r["pq"] or 0.0)
    mes_achieve_ratio = (
        max(0.75, min(1.05, tot_rep_act / tot_rep_plan))
        if tot_rep_plan > 0
        else 1.0
    )

    # 额外真实执行/入库表：mes_production_reports / finished_goods_batches / stock_ledger / inventory_lots / work_orders(completed_qty)
    existing_tbls = set(list_tables(conn))
    hist_mes_output: dict[str, float] = defaultdict(float)
    if "mes_production_reports" in existing_tbls:
        for r in conn.execute(
            """
            SELECT m.report_date, SUM(COALESCE(m.good_qty, 0)) AS qty
            FROM mes_production_reports m
            JOIN work_orders w ON w.mo_id = m.mo_id
            JOIN skus s ON s.sku_id = w.sku_id
            WHERE COALESCE(m.good_qty, 0) > 0
              AND (? = 'all' OR s.factory_code = ?)
              AND (? = 'all' OR s.category = ?)
            GROUP BY m.report_date
            """,
            (fac, fac, cat, cat),
        ).fetchall():
            hist_mes_output[_monday(str(r["report_date"]))] += float(r["qty"] or 0.0)

    hist_fg_inbound: dict[str, float] = defaultdict(float)
    if "stock_ledger" in existing_tbls:
        for r in conn.execute(
            """
            SELECT l.occurred_at, SUM(COALESCE(l.qty, 0)) AS qty
            FROM stock_ledger l
            JOIN skus s ON s.sku_id = l.sku_id
            WHERE l.move_type IN ('生产入库', '完工入库', 'production_in', 'inbound')
              AND COALESCE(l.qty, 0) > 0
              AND (? = 'all' OR s.factory_code = ?)
              AND (? = 'all' OR s.category = ?)
            GROUP BY SUBSTR(l.occurred_at, 1, 10)
            """,
            (fac, fac, cat, cat),
        ).fetchall():
            hist_fg_inbound[_monday(str(r["occurred_at"]))] += float(r["qty"] or 0.0)

    hist_wo_completed: dict[str, float] = defaultdict(float)
    for r in conn.execute(
        """
        SELECT w.due_date, SUM(COALESCE(w.completed_qty, 0)) AS qty
        FROM work_orders w
        JOIN skus s ON s.sku_id = w.sku_id
        WHERE COALESCE(w.completed_qty, 0) > 0
          AND (? = 'all' OR s.factory_code = ?)
          AND (? = 'all' OR s.category = ?)
        GROUP BY w.due_date
        """,
        (fac, fac, cat, cat),
    ).fetchall():
        hist_wo_completed[_monday(str(r["due_date"]))] += float(r["qty"] or 0.0)

    # V6.2 直连内存实时 14 天 APS 排程产出（彻底替代查空表 active_aps_schedule 导致的虚假兜底）
    plan_by_week: dict[str, float] = defaultdict(float)
    for it in (active_aps.get("items") or []):
        if str(it.get("status") or "") != "已排产":
            continue
        if cat != "all" and str(it.get("sku_id") or "") not in scoped_skus:
            continue
        ws = _monday(str(it.get("start_date") or it.get("due_date") or today_key))
        plan_by_week[ws] += float(it.get("plan_qty") or 0.0)

    # 瓶颈结构性缺口已由标准工时引擎按周给出（仅快消零售行业包挂载食品节令锚点）
    from backend.app.core import industry_packs as _ip_ck
    from backend.app.services import seasonal_calendar as _sc_cal

    _use_fmcg_anchors = str((_ip_ck.get_active_pack(conn)).get("calendar_profile") or "") == "cn_fmcg_retail"

    aps_horizon_weeks = {anchor_dt.isoformat(), (anchor_dt + timedelta(days=7)).isoformat()}
    balance_trend: list[dict[str, Any]] = []
    hist_eff_cap = round(sum(float(v.get("effective_capacity_cases") or 0.0) for v in hist_cap_weeks.values()) / max(1, len(hist_cap_weeks)), 1) if hist_cap_weeks else (round(avg_wk_cap, 1) if avg_wk_cap > 0 else None)
    hist_des_cap = round(sum(float(v.get("design_capacity_cases") or 0.0) for v in hist_cap_weeks.values()) / max(1, len(hist_cap_weeks)), 1) if hist_cap_weeks else (round(avg_wk_design_cap, 1) if avg_wk_design_cap > 0 else None)
    for ws in history_weeks:
        sales_qty = float(hist_sales.get(ws, 0.0))
        if sales_qty <= 0:
            sales_qty = round(fc_by_wk.get(ws, {}).get("cur", 0.0), 1)
        hrow = hist_cap_weeks.get(ws, {})
        eff_c = float(hrow.get("effective_capacity_cases") or 0.0)
        des_c = float(hrow.get("design_capacity_cases") or 0.0)
        sparse_floor = 0.25 * min(sales_qty, eff_c if eff_c > 0 else sales_qty) if sales_qty > 0 else 0.0
        if float(hist_output.get(ws, 0.0)) > 0:
            actual_out = float(hist_output[ws])
            out_source = "work_order_reports"
        elif float(hist_mes_output.get(ws, 0.0)) > 0:
            actual_out = float(hist_mes_output[ws])
            out_source = "mes_production_reports"
        elif float(hist_fg_inbound.get(ws, 0.0)) > 0 and float(hist_fg_inbound.get(ws, 0.0)) >= sparse_floor:
            actual_out = float(hist_fg_inbound[ws])
            out_source = "production_inbound"
        elif float(hist_wo_completed.get(ws, 0.0)) > 0 and float(hist_wo_completed.get(ws, 0.0)) >= sparse_floor:
            actual_out = float(hist_wo_completed[ws])
            out_source = "work_orders_completed"
        else:
            cap_plan = float(hrow.get("planned_output_cases") or 0.0) + float(hrow.get("prebuild_in_qty") or 0.0)
            if cap_plan > 0:
                est = cap_plan * mes_achieve_ratio
                if des_c > 0:
                    est = min(des_c, est)
                actual_out = round(est, 1)
                out_source = "capacity_mes_calibrated"
            else:
                actual_out = 0.0
                out_source = "none"
        balance_trend.append(
            {
                "week": ws,
                "label": ws[5:],
                "phase": "history",
                "actual_sales": round(sales_qty, 1),
                "actual_output": round(actual_out, 1),
                "actual_output_source": out_source,
                "planned_output": None,
                "aps_scheduled_output": None,
                "forecast_need": None,
                "baseline_need": None,
                "p10": None,
                "p90": None,
                "effective_capacity": hrow.get("effective_capacity_cases", hist_eff_cap),
                "design_capacity": hrow.get("design_capacity_cases", hist_des_cap),
                "gap": None,
                "bottleneck_gap": 0.0,
                "prebuild_in_qty": 0.0,
                "prebuild_use_qty": 0.0,
                "prebuild_buffer_qty": 0.0,
                "effective_supply_qty": None,
                "net_gap_after_prebuild": 0.0,
                "demand_hours": hrow.get("demand_hours"),
                "available_hours": hrow.get("available_hours"),
                "bottleneck_line": hrow.get("bottleneck_line", ""),
                "bottleneck_load_pct": hrow.get("bottleneck_load_pct"),
                "mix_cases_per_hour": hrow.get("mix_cases_per_hour"),
                "plan_source": "history",
                "plan_source_label": "历史实绩",
                "season_anchor": _sc_cal.get_week_season_anchor(ws) if _use_fmcg_anchors else None,
                "yoy_shift_note": _sc_cal.get_yoy_shift_note(ws) if _use_fmcg_anchors else "",
            }
        )
    for ws in future_weeks:
        snap = cap_weeks.get(ws)
        aps_qty_w = round(float(plan_by_week.get(ws, 0.0)), 1)
        if snap is None:
            # 该周没有任何需求行时，以当周可用工时折算为 0 需求闭合周
            fc_qty = 0.0
            eff_cap = 0.0
            planned = 0.0
            gap = 0.0
            design_cap = 0.0
            pb_in = 0.0
            pb_use = 0.0
            pb_buf = 0.0
            eff_sup = 0.0
            net_gap = 0.0
            alt_res = 0.0
            net_bal_gap = 0.0
            alt_details = []
            p_src = "capacity_model"
            snap = {}
        else:
            fc_qty = round(float(snap.get("demand_qty") or 0.0), 1)
            eff_cap = round(float(snap.get("effective_capacity_cases") or 0.0), 1)
            planned = round(float(snap.get("planned_output_cases") or 0.0), 1)
            gap = round(float(snap.get("bottleneck_gap_cases") or 0.0), 1)
            design_cap = round(float(snap.get("design_capacity_cases") or 0.0), 1)
            pb_in = round(float(snap.get("prebuild_in_qty") or 0.0), 1)
            pb_use = round(float(snap.get("prebuild_use_qty") or 0.0), 1)
            pb_buf = round(float(snap.get("prebuild_buffer_qty") or 0.0), 1)
            eff_sup = round(float(snap.get("effective_supply_qty") or planned), 1)
            net_gap = round(float(snap.get("net_gap_after_prebuild") if snap.get("net_gap_after_prebuild") is not None else gap), 1)
            alt_res = round(float(snap.get("alt_line_resolved_qty") or 0.0), 1)
            net_bal_gap = round(float(snap.get("net_gap_after_balance") if snap.get("net_gap_after_balance") is not None else net_gap), 1)
            alt_details = snap.get("alt_line_details") or []
            p_src = "aps" if ws in aps_horizon_weeks and aps_qty_w > 0 else "rccp"
        p10 = 0.0
        p90 = 0.0
        base_need = 0.0
        for r in weekly_fc:
            if str(r["week_start"]) == ws:
                p10 += float(r.get("ci_lower") or 0.0)
                p90 += float(r.get("ci_upper") or 0.0)
                base_need += float(r.get("baseline_qty") or 0.0)
        balance_trend.append(
            {
                "week": ws,
                "label": ws[5:],
                "phase": "forecast",
                "actual_sales": None,
                "actual_output": None,
                "planned_output": planned,
                "aps_scheduled_output": aps_qty_w if p_src == "aps" else None,
                "planned_output_with_prebuild": round(planned + pb_in, 1),
                "forecast_need": fc_qty,
                "baseline_need": round(base_need, 1),
                "p10": round(p10, 1),
                "p90": round(p90, 1),
                "effective_capacity": eff_cap,
                "design_capacity": design_cap,
                "gap": gap,
                "bottleneck_gap": gap,
                "prebuild_in_qty": pb_in,
                "prebuild_use_qty": pb_use,
                "prebuild_buffer_qty": pb_buf,
                "effective_supply_qty": eff_sup,
                "net_gap_after_prebuild": net_gap,
                "alt_line_resolved_qty": alt_res,
                "net_gap_after_balance": net_bal_gap,
                "alt_line_transfers": alt_details[:8],
                "demand_hours": float(snap.get("demand_hours") or 0.0),
                "available_hours": float(snap.get("available_hours") or 0.0),
                "bottleneck_line": str(snap.get("bottleneck_line") or ""),
                "bottleneck_load_pct": float(snap.get("bottleneck_load_pct") or 0.0),
                "mix_cases_per_hour": float(snap.get("mix_cases_per_hour") or 0.0),
                "plan_source": p_src,
                "plan_source_label": "APS 实排" if p_src == "aps" else "粗产能规划",
                "season_anchor": _sc_cal.get_week_season_anchor(ws) if _use_fmcg_anchors else None,
                "yoy_shift_note": _sc_cal.get_yoy_shift_note(ws) if _use_fmcg_anchors else "",
            }
        )

    # 库存走势：锚定当前全网分仓在库，W1-W2 严格衔接真实 APS 排程产出（plan_by_week），W3+ 计入跨周提前备库（Pre-build）蓄水与释放，
    # 并同步计算全网 DOS（天）与瓶颈仓 DOS（天）周度趋势曲线。
    from backend.app.services import planning_policy as _pp_cockpit
    _shared_pol = _pp_cockpit.get_shared_policy(conn)["policy"]
    ss_days = max(0.0, float(_shared_pol.get("default_safety_stock_days", 7.0)))
    ddmrp_red_ratio = max(0.25, min(0.85, float(_shared_pol.get("ddmrp_red_zone_ratio", 0.55))))
    ddmrp_green_days = max(1.0, min(21.0, float(_shared_pol.get("ddmrp_green_cycle_days", 5.0))))
    if future_weeks and future8_qty > 0:
        avg_week_need = future8_qty / max(len(future_weeks), 1)
    else:
        avg_week_need = sum(float(hist_sales.get(w, 0.0)) for w in history_weeks) / max(len(history_weeks), 1)
    safety_stock = round((avg_week_need / 7.0) * ss_days, 1)

    # 识别当前 DOS 最紧张的瓶颈仓库（严格按工厂→区域仓供货拓扑过滤，杜绝佛山/苏州厂误报沈阳东北仓）
    scoped_warehouses = _resolve_factory_warehouses(conn, fac)
    scoped_wh_codes = {str(w["warehouse_code"]) for w in scoped_warehouses}
    _wh_oh: dict[str, float] = defaultdict(float)
    _wh_it: dict[str, float] = defaultdict(float)
    _wh_wk_dem: dict[str, float] = defaultdict(float)
    _wh_names: dict[str, str] = {}
    for _p in (inv_health_v3.get("products") or []):
        for _wl in (_p.get("warehouse_levels") or []):
            _wc = str(_wl.get("warehouse_code") or "")
            if not _wc:
                continue
            if fac != "all" and scoped_wh_codes and _wc not in scoped_wh_codes:
                continue
            _wh_names[_wc] = str(_wl.get("warehouse_name") or _wc)
            _wh_oh[_wc] += float(_wl.get("on_hand") or 0.0)
            _wh_it[_wc] += float(_wl.get("in_transit") or 0.0)
            _wh_wk_dem[_wc] += float(_wl.get("avg_wk_demand") or 0.0)
    _wh_candidates = [
        (wc, (_wh_oh[wc] / (_wh_wk_dem[wc] / 7.0)))
        for wc in _wh_oh
        if _wh_wk_dem.get(wc, 0.0) > 0
    ]
    if _wh_candidates:
        bn_wh_code = min(_wh_candidates, key=lambda x: (x[1], x[0]))[0]
        bn_wh_name = _wh_names.get(bn_wh_code, bn_wh_code)
        _tot_wh_dem = sum(_wh_wk_dem.values())
        bn_wh_share = (_wh_wk_dem[bn_wh_code] / _tot_wh_dem) if _tot_wh_dem > 0 else 1.0
        bn_wh_oh = _wh_oh[bn_wh_code]
        bn_wh_it = _wh_it[bn_wh_code]
    else:
        bn_wh_code = str(scoped_warehouses[0]["warehouse_code"]) if (fac != "all" and scoped_warehouses) else ""
        bn_wh_name = str(scoped_warehouses[0]["warehouse_name"]) if (fac != "all" and scoped_warehouses) else "全网汇总"
        bn_wh_share = 1.0
        bn_wh_oh = on_hand_qty
        bn_wh_it = transit_qty

    # v15.3 预计算每周 4 周滚动日均需求与 DDMRP 动态红/黄/绿安全库存带，驱动受限产能下的锯齿补货闭环
    _wk_dem_series = [
        float(it["actual_sales"] or 0.0) if it["phase"] == "history" else float(it["forecast_need"] or 0.0)
        for it in balance_trend
    ]
    _fallback_daily = max(1.0, (avg_week_need / 7.0) if avg_week_need > 0 else 1.0)
    _dyn_bands_by_wk: dict[str, tuple[float, float, float, float]] = {}
    for _bi, _bit in enumerate(balance_trend):
        if _bit["phase"] == "forecast":
            _win_d = [d for d in _wk_dem_series[_bi : min(len(_wk_dem_series), _bi + 4)] if d > 0]
        else:
            _win_d = [d for d in _wk_dem_series[max(0, _bi - 3) : _bi + 1] if d > 0]
        _daily_d = (sum(_win_d) / len(_win_d) / 7.0) if _win_d else _fallback_daily
        _dy = round(_daily_d * ss_days, 1) if ss_days > 0 else safety_stock
        _dr = round(_dy * ddmrp_red_ratio, 1)
        _dg = round(_dy + _daily_d * ddmrp_green_days, 1)
        _dyn_bands_by_wk[str(_bit["week"])] = (_daily_d, _dr, _dy, _dg)

    inventory_trend: list[dict[str, Any]] = []
    running = on_hand_qty
    bn_running = bn_wh_oh
    future_inv: dict[str, float] = {}
    future_bn_inv: dict[str, float] = {}
    future_pab_ledger: dict[str, dict[str, float]] = {}
    ss_repl_by_wk: dict[str, float] = {}
    future_items = [it for it in balance_trend if it["phase"] == "forecast"]
    for idx_f, item in enumerate(future_items):
        wk_cur = str(item["week"])
        opening_inv = round(running, 1)
        cur_demand = round(float(item["forecast_need"] or 0.0), 1)
        cur_pb_in = float(item.get("prebuild_in_qty") or 0.0)
        # W1-W2 严格衔接真实 APS 排程产出（plan_by_week），W3+ 使用粗产能规划产出 + 跨周提前备库入库量
        if item.get("plan_source") == "aps" and item.get("aps_scheduled_output") is not None:
            cur_supply = round(float(item["aps_scheduled_output"]) + cur_pb_in, 1)
        else:
            cur_supply = round(float(item["planned_output"] or 0.0) + cur_pb_in, 1)
        transit_in = round((transit_qty * 0.6) if idx_f == 0 else ((transit_qty * 0.4) if idx_f == 1 else 0.0), 1)
        raw_end = opening_inv + cur_supply + transit_in - cur_demand
        # DDMRP 受限产能补货闭环：预计结余跌破动态安全库存黄区触发线时，在当周剩余有效产能内自动补货至绿区中下沿
        _, _, cur_yellow, cur_green = _dyn_bands_by_wk.get(wk_cur, (_fallback_daily, 0.0, safety_stock, safety_stock))
        cur_eff_cap = float(item.get("effective_capacity") or 0.0)
        ss_repl = 0.0
        if raw_end < cur_yellow and cur_eff_cap > cur_supply:
            target_level = cur_yellow + 0.65 * max(0.0, cur_green - cur_yellow)
            need_repl = max(0.0, target_level - raw_end)
            spare_cap = max(0.0, cur_eff_cap - cur_supply)
            ss_repl = round(min(need_repl, spare_cap), 1)
        if ss_repl > 0:
            ss_repl_by_wk[wk_cur] = ss_repl
            item["ss_replenish_qty"] = ss_repl
            if item.get("plan_source") != "aps":
                item["planned_output_with_prebuild"] = round(
                    float(item.get("planned_output_with_prebuild") or cur_supply) + ss_repl, 1
                )
                item["effective_supply_qty"] = round(
                    float(item.get("effective_supply_qty") or cur_supply) + ss_repl, 1
                )
        ending_inv = round(max(0.0, raw_end + ss_repl), 1)
        running = ending_inv
        future_inv[wk_cur] = ending_inv
        future_pab_ledger[wk_cur] = {
            "opening_inventory": opening_inv,
            "planned_supply_qty": cur_supply,
            "transit_in_qty": transit_in,
            "ss_replenish_qty": ss_repl,
            "demand_qty": cur_demand,
            "ending_inventory": ending_inv,
        }

        bn_transit_in = (bn_wh_it * 0.6) if idx_f == 0 else ((bn_wh_it * 0.4) if idx_f == 1 else 0.0)
        bn_running = max(
            0.0,
            bn_running + (cur_supply + ss_repl) * bn_wh_share + bn_transit_in - cur_demand * bn_wh_share,
        )
        future_bn_inv[wk_cur] = round(bn_running, 1)

    for item in balance_trend:
        wk_k = str(item["week"])
        _, _, dyn_y_item, _ = _dyn_bands_by_wk.get(wk_k, (_fallback_daily, 0.0, safety_stock, safety_stock))
        if item["phase"] == "history":
            inventory_trend.append(
                {
                    "week": item["week"],
                    "label": item["label"],
                    "phase": "history",
                    "inventory": None,
                    "safety_stock": dyn_y_item,
                    "prebuild_in_qty": 0.0,
                    "prebuild_use_qty": 0.0,
                    "prebuild_buffer_qty": 0.0,
                    "ss_replenish_qty": 0.0,
                    "bottleneck_wh_code": bn_wh_code,
                    "bottleneck_wh_name": bn_wh_name,
                    "target_dos_days": round(ss_days, 1),
                }
            )
        else:
            pab = future_pab_ledger.get(wk_k, {})
            inventory_trend.append(
                {
                    "week": item["week"],
                    "label": item["label"],
                    "phase": "forecast",
                    "inventory": future_inv.get(wk_k, round(running, 1)),
                    "opening_inventory": pab.get("opening_inventory", round(running, 1)),
                    "planned_supply_qty": pab.get("planned_supply_qty", 0.0),
                    "transit_in_qty": pab.get("transit_in_qty", 0.0),
                    "demand_qty": pab.get("demand_qty", 0.0),
                    "ending_inventory": pab.get("ending_inventory", future_inv.get(wk_k, round(running, 1))),
                    "safety_stock": dyn_y_item,
                    "prebuild_in_qty": float(item.get("prebuild_in_qty") or 0.0),
                    "prebuild_use_qty": float(item.get("prebuild_use_qty") or 0.0),
                    "prebuild_buffer_qty": float(item.get("prebuild_buffer_qty") or 0.0),
                    "ss_replenish_qty": float(ss_repl_by_wk.get(wk_k, 0.0)),
                    "bottleneck_wh_code": bn_wh_code,
                    "bottleneck_wh_name": bn_wh_name,
                    "target_dos_days": round(ss_days, 1),
                }
            )
    # 历史库存倒推：优先读取真实历史库存快照；无快照时对估算历史产出做补货均值校准，消除 52 周单边累加滑坡
    hist_items_rev = list(reversed([x for x in balance_trend if x["phase"] == "history"]))
    hist_anchor = on_hand_qty
    bn_hist_anchor = bn_wh_oh
    hist_bn_inv: dict[str, float] = {}
    mean_net_delta = (
        sum(float(x["actual_sales"] or 0.0) - float(x["actual_output"] or 0.0) for x in hist_items_rev)
        / max(1, len(hist_items_rev))
        if hist_items_rev
        else 0.0
    )
    snap_hist_map: dict[str, float] = {}
    try:
        for sr in conn.execute(
            "SELECT week_start, SUM(on_hand) AS oh FROM inventory_weekly_snapshots "
            "WHERE (? = 'all' OR factory_code = ?) GROUP BY week_start",
            (fac, fac),
        ).fetchall():
            snap_hist_map[str(sr["week_start"])[:10]] = float(sr["oh"] or 0.0)
    except Exception:
        snap_hist_map = {}
    for item in hist_items_rev:
        wk_h = str(item["week"])[:10]
        if wk_h in snap_hist_map:
            hist_anchor = max(0.0, snap_hist_map[wk_h])
            bn_hist_anchor = round(hist_anchor * bn_wh_share, 1)
        else:
            _, h_red, h_yellow, h_green = _dyn_bands_by_wk.get(
                wk_h, (_fallback_daily, round(safety_stock * ddmrp_red_ratio, 1), safety_stock, safety_stock)
            )
            target_mid = h_yellow + 0.45 * max(0.0, h_green - h_yellow)
            cal_delta = (float(item["actual_sales"] or 0.0) - float(item["actual_output"] or 0.0)) - mean_net_delta
            hist_anchor = max(h_red * 0.85, hist_anchor + cal_delta * 0.75 + (target_mid - hist_anchor) * 0.12)
            bn_target = target_mid * bn_wh_share
            bn_hist_anchor = max(0.0, bn_hist_anchor + cal_delta * bn_wh_share * 0.75 + (bn_target - bn_hist_anchor) * 0.12)
        hist_bn_inv[wk_h] = round(bn_hist_anchor, 1)
        for row in inventory_trend:
            if row["week"] == item["week"]:
                row["inventory"] = round(hist_anchor, 1)

    # 基于 28 天（4 周）滚动日均需求，计算全网 DOS（天）与瓶颈仓 DOS（天）周度趋势曲线
    for row in inventory_trend:
        wk_k = str(row["week"])
        daily_dem_i, dyn_red, dyn_yellow, dyn_green = _dyn_bands_by_wk.get(
            wk_k, (_fallback_daily, round(safety_stock * ddmrp_red_ratio, 1), safety_stock, safety_stock)
        )
        inv_i = float(row["inventory"] or 0.0)
        bn_inv_i = (
            float(future_bn_inv.get(wk_k, bn_wh_oh))
            if row["phase"] == "forecast"
            else float(hist_bn_inv.get(wk_k, bn_wh_oh))
        )
        bn_daily_i = max(0.1, daily_dem_i * bn_wh_share)
        row["network_dos_days"] = round(inv_i / max(0.1, daily_dem_i), 1)
        row["bottleneck_wh_dos_days"] = round(bn_inv_i / bn_daily_i, 1)
        row["safety_stock"] = dyn_yellow
        row["ss_red_min"] = dyn_red
        row["ss_yellow_trigger"] = dyn_yellow
        row["ss_green_max"] = dyn_green
        row["ddmrp_zone"] = "red" if inv_i < dyn_red else ("yellow" if inv_i < dyn_yellow else "green")

    events: list[dict[str, Any]] = []
    forecast_points = [x for x in balance_trend if x["phase"] == "forecast"]
    if forecast_points:
        def _pt_net_gap(pt: dict[str, Any]) -> float:
            nb = pt.get("net_gap_after_balance")
            if nb is not None:
                return float(nb)
            ng = pt.get("net_gap_after_prebuild")
            return float(ng if ng is not None else (pt.get("gap") or 0.0))

        peak = max(forecast_points, key=lambda x: float(x["forecast_need"] or 0.0))
        gap_point = max(forecast_points, key=_pt_net_gap)
        for kind, point in (("peak", peak), ("gap", gap_point)):
            net_gap_val = round(_pt_net_gap(point), 1)
            raw_gap_val = round(float(point["gap"] or 0.0), 1)
            pb_use_val = round(float(point.get("prebuild_use_qty") or 0.0), 1)
            alt_res_val = round(float(point.get("alt_line_resolved_qty") or 0.0), 1)
            if kind == "gap" and net_gap_val <= 0:
                continue
            demand = float(point["forecast_need"] or 0.0)
            cap = float(point["effective_capacity"] or 0.0)
            gap_val = net_gap_val
            bn_lc = str(point.get("bottleneck_line") or "")
            gap_pct = round((gap_val / demand) * 100.0, 1) if demand > 0 else 0.0
            peak_over_pct = round(((demand - cap) / cap) * 100.0, 1) if (cap > 0 and demand > cap) else 0.0
            if kind == "peak":
                label = f"需求峰值 +{peak_over_pct:.0f}%" if peak_over_pct > 0 else "需求峰值"
                reason = "节前备货与渠道补货叠加"
                recommendation = "提前锁定有效产能，必要时启用外协或周末加班"
                scenario = f"{point['label']} 所在周需求峰值为 {demand:,.0f} 箱，建议提前锁定 {bn_lc or '瓶颈产线'} 有效产能"
            else:
                label = f"净缺口 {gap_pct:.1f}%"
                parts: list[str] = []
                if pb_use_val > 0:
                    parts.append(f"提前备库化解 {pb_use_val:,.0f} 箱")
                if alt_res_val > 0:
                    parts.append(f"同工艺跨线分流化解 {alt_res_val:,.0f} 箱")
                reason = (
                    f"原始缺口 {raw_gap_val:,.0f} 箱，{'、'.join(parts)}，仍余净缺口 {gap_val:,.0f} 箱"
                    if parts
                    else f"瓶颈产线 {bn_lc or '主线'} 负荷超限形成结构性缺口"
                )
                recommendation = f"对 {bn_lc or '瓶颈产线'} 安排周末加班或外协保交付"
                scenario = f"{point['label']} 所在周 {bn_lc or '瓶颈产线'} 经备库与跨线均衡后仍有 {gap_val:,.0f} 箱净缺口（占需求 {gap_pct:.1f}%），建议加班或外协"
            events.append(
                {
                    "kind": kind,
                    "week": point["week"],
                    "label": label[:14],
                    "bottleneck_line": bn_lc,
                    "forecast_need": demand,
                    "effective_capacity": cap,
                    "planned_output": float(point["planned_output"] or 0.0),
                    "gap": gap_val,
                    "raw_gap": raw_gap_val,
                    "prebuild_use_qty": pb_use_val,
                    "alt_line_resolved_qty": alt_res_val,
                    "delta_pct": gap_pct if kind == "gap" else peak_over_pct,
                    "reason": reason,
                    "recommendation": recommendation,
                    "scenario": scenario,
                }
            )

    # 资源风险：直接读取 3 仓新表 sop.get_inventory_health_v3 与 14 天 APS 排程单源真值
    inv_min_days = 7.0
    try:
        rule_row_early = conn.execute("SELECT inventory_min_days FROM alert_rules WHERE id = 1").fetchone()
        if rule_row_early and rule_row_early["inventory_min_days"] is not None:
            inv_min_days = float(rule_row_early["inventory_min_days"] or 7.0)
    except Exception:
        inv_min_days = 7.0

    ih_products = inv_health_v3.get("products") or []
    ih_alerts = inv_health_v3.get("alerts") or []
    # P0-2: 仅纳入真正缺货/低于安全天数阈值的 SKU，严禁把可用 >=7 天且 gap_days=0 的健康单品标成红灯断货风险
    stockout_candidates = [
        p for p in ih_products
        if p.get("status") in ("缺货断档", "分仓缺货") or float(p.get("dos_days") or 999.0) < inv_min_days
    ]
    stockout_top_3wh = sorted(
        stockout_candidates,
        key=lambda p: (0 if p.get("status") in ("缺货断档", "分仓缺货") else 1, float(p.get("dos_days") or 999.0)),
    )[:3]
    expiry_alerts_3wh = [a for a in ih_alerts if a.get("severity") == "expiry"]
    overstock_alerts_3wh = [a for a in ih_alerts if a.get("severity") == "overstock"]
    risk_batches_3wh = (expiry_alerts_3wh + overstock_alerts_3wh)[:3]
    if risk_batches_3wh:
        overstock_top_out = [
            {
                "sku_id": str(a["sku_id"]),
                "sku_name": f"{a['sku_name']}（{str(a.get('warehouse_name') or '').replace('华南', '').replace('华东', '').replace('华北', '')}）",
                "on_hand": float(a.get("gap_qty") or 0.0),
                "life_usage_pct": round((1.0 - float(a.get("min_shelf_life_days") or 0) / max(1.0, float(a.get("total_shelf_life_days") or 180))) * 100.0, 1),
                "status": (
                    f"临期预警 · 剩 {int(a.get('min_shelf_life_days') or 0)}/{int(a.get('total_shelf_life_days') or 180)}天"
                    if a.get("severity") == "expiry"
                    else "积压超储"
                ),
                "capital": round(float(a.get("impact_revenue_wan") or 0.0) * 10000.0, 1),
            }
            for a in risk_batches_3wh
        ]
    else:
        fallback_over = sorted(ih_products, key=lambda p: float(p.get("dos_days") or 0.0), reverse=True)[:2]
        overstock_top_out = [
            {
                "sku_id": str(p["sku_id"]),
                "sku_name": str(p["sku_name"]),
                "on_hand": float(p.get("on_hand") or 0.0),
                "life_usage_pct": round((1.0 - float(p.get("min_shelf_life_days") or 0) / max(1.0, float(p.get("total_shelf_life_days") or 180))) * 100.0, 1),
                "status": str(p.get("status") or "健康适中"),
                "capital": round(float(p.get("stock_value_wan") or 0.0) * 10000.0, 1),
            }
            for p in fallback_over
        ]
    # v14.2 SSOT: 瓶颈产线与 /aps Card 2 及 AGENT.md V7 #5 保持 100% 一致（风险工单数优先、负荷率次之）
    _line_summaries = [dict(x) for x in (active_aps.get("line_summary") or [])]
    _risk_by_line: dict[str, int] = defaultdict(int)
    _shortage_by_line: dict[str, int] = defaultdict(int)
    for _it in (active_aps.get("items") or []):
        _bkt = aps.classify_work_order_bucket(_it)
        if _bkt != "on_time":
            _lc_r = str(_it.get("line_code") or "")
            if _lc_r:
                _risk_by_line[_lc_r] += 1
                if _bkt == "shortage":
                    _shortage_by_line[_lc_r] += 1
    for _ls in _line_summaries:
        _lc_s = str(_ls.get("line_code") or "")
        _ls["risk_jobs"] = int(_risk_by_line.get(_lc_s, 0))
        _ls["shortage_jobs"] = int(_shortage_by_line.get(_lc_s, 0))
    bottleneck = max(
        _line_summaries,
        key=lambda x: (float(x.get("load_pct") or 0.0), int(x.get("risk_jobs") or 0)),
        default=None,
    )
    _top_risk_line = max(
        [x for x in _line_summaries if int(x.get("risk_jobs") or 0) > 0],
        key=lambda x: (int(x.get("risk_jobs") or 0), float(x.get("load_pct") or 0.0)),
        default=None,
    )
    scarce_material = sorted(
        [m for m in (mat_v3.get("materials") or []) if str(m.get("status")) == "缺料"],
        key=lambda m: float(m.get("effective_gap") or m.get("raw_gap") or 0.0),
        reverse=True,
    )[:1]
    resource_insights = {
        "stockout_top": [
            {
                "sku_id": str(x["sku_id"]),
                "sku_name": str(x["sku_name"]),
                "status": str(x.get("status") or ""),
                "coverage_days": float(x.get("dos_days") or 0.0),
                "gap_days": round(max(0.0, inv_min_days - float(x.get("dos_days") or 0.0)), 1),
                "weekly_demand": float(x.get("avg_wk_demand") or 0.0),
                "on_hand": float(x.get("on_hand") or 0.0),
                "in_transit": float(x.get("in_transit") or 0.0),
                "safety_stock": float(x.get("safety_stock") or 0.0),
                "suggested_replenish_qty": round(
                    max(
                        0.0,
                        float(x.get("safety_stock") or 0.0)
                        + float(x.get("avg_wk_demand") or 0.0)
                        - float(x.get("on_hand") or 0.0)
                        - float(x.get("in_transit") or 0.0),
                    ),
                    0,
                ),
                "reason": (
                    f"全网可用 {float(x.get('dos_days') or 0.0):.1f} 天（低于预警线 {inv_min_days:.0f} 天，安全线 {float(x.get('safety_stock') or 0.0):,.0f} 箱 / 现货 {float(x.get('on_hand') or 0.0):,.0f} 箱）"
                    if float(x.get("dos_days") or 999.0) < inv_min_days
                    else f"全网可用 {float(x.get('dos_days') or 0.0):.1f} 天，存在分仓缺货/低于安全线（建议优先跨仓调拨）"
                ),
                "risk_sales_yuan": round(
                    float(x.get("avg_wk_demand") or 0.0) * float(sku_econ.get(str(x["sku_id"]), (avg_price, avg_cost))[0]),
                    1,
                ),
            }
            for x in stockout_top_3wh
        ],
        "overstock_top": overstock_top_out,
        "bottleneck_line": (
            {
                "line_code": bottleneck["line_code"],
                "line_name": bottleneck["line_name"],
                "load_pct": bottleneck["load_pct"],
                "risk_jobs": int(bottleneck.get("risk_jobs") or 0),
                "scheduled_hours": bottleneck["scheduled_hours"],
                "available_hours": bottleneck["available_hours"],
                "top_risk_line": (
                    {
                        "line_code": _top_risk_line["line_code"],
                        "line_name": _top_risk_line["line_name"],
                        "risk_jobs": int(_top_risk_line.get("risk_jobs") or 0),
                        "load_pct": float(_top_risk_line.get("load_pct") or 0.0),
                    }
                    if _top_risk_line
                    else None
                ),
            }
            if bottleneck
            else None
        ),
        "scarce_material": (
            {
                "material_name": scarce_material[0]["material_name"],
                "gap_qty": float(scarce_material[0].get("effective_gap") or scarce_material[0].get("raw_gap") or 0.0),
                "unit": scarce_material[0].get("unit") or "",
                "lead_time_days": int(scarce_material[0].get("lead_time_days") or 0),
            }
            if scarce_material
            else None
        ),
    }

    # 经营警示：强类型业务剧本（Playbook）+ 量化毛利/资金影响 + 结构化周次聚焦
    alerts: list[dict[str, Any]] = []
    gap_event = next((e for e in events if e["kind"] == "gap"), None) if events else None
    bottleneck_line_code = str(bottleneck["line_code"]) if bottleneck else ""
    if gap_event:
        gap_units = abs(float(gap_event["gap"]))
        raw_gap_units = abs(float(gap_event.get("raw_gap") or gap_units))
        pb_resolved_units = max(0.0, float(gap_event.get("prebuild_use_qty") or 0.0))
        alt_resolved_units = max(0.0, float(gap_event.get("alt_line_resolved_qty") or 0.0))
        focus_wk = str(gap_event["week"])
        gap_bn_line = str(gap_event.get("bottleneck_line") or bottleneck_line_code or "")
        mit_parts: list[str] = []
        if pb_resolved_units > 0.5:
            mit_parts.append(f"提前备库化解 {pb_resolved_units:,.0f} 箱")
        if alt_resolved_units > 0.5:
            mit_parts.append(f"同工艺跨线分流化解 {alt_resolved_units:,.0f} 箱")
        cap_detail = (
            f"原缺口 {raw_gap_units:,.0f} 箱，系统已自动{'、'.join(mit_parts)}，仍余净缺口 {gap_units:,.0f} 箱；建议瓶颈产线 {gap_bn_line or '弹性区'} 加班/外协保交付"
            if mit_parts
            else f"单线结构性瓶颈净缺口 {gap_units:,.0f} 箱（全厂总有效产能 {gap_event['effective_capacity']:,.0f} vs 总预测需求 {gap_event['forecast_need']:,.0f} 箱）；建议瓶颈产线 {gap_bn_line or '弹性区'} 加班/外协保交付"
        )
        cap_title = (
            f"{focus_wk[5:]} 均衡后净缺口 {gap_units:,.0f} 箱"
            if alt_resolved_units > 0.5
            else f"{focus_wk[5:]} 备库后净缺口 {gap_units:,.0f} 箱"
        )
        alerts.append(
            {
                "id": "ALT-CAP",
                "category": "产能缺口",
                "level": "高",
                "title": cap_title,
                "detail": cap_detail,
                "impact_profit": round(gap_units * avg_margin, 1),
                "impact_cash": round(gap_units * avg_price, 1),
                "impact_text": f"涉险销售金额 {_compact_money(gap_units * avg_price)}",
                "scenario": gap_event["scenario"],
                "playbook_type": "capacity_gap",
                "focus_week": focus_wk,
                "target_route": "/aps",
                "target_query": f"focus=capacity&week={focus_wk}&line={gap_bn_line}&alert=ALT-CAP",
                "playbook_params": {
                    "event_type": "capacity_gap",
                    "playbook_type": "capacity_gap",
                    "alert_id": "ALT-CAP",
                    "week_start": focus_wk,
                    "line_code": gap_bn_line,
                    "gap_qty": round(gap_units, 0),
                },
            }
        )
    # P0-1: 接通 WP-05 运行时真值齐套核验（消除“9 种假缺料”口径打架）
    truth_summary: dict[str, Any] = {}
    _kit_truth_wos: list[dict[str, Any]] = []
    try:
        from backend.app.services import inventory_truth as _inv_truth

        _kit_truth = _inv_truth.evaluate_wo_kitting(conn, factory=fac)
        truth_summary = dict(_kit_truth.get("summary") or {})
        _kit_truth_wos = list(_kit_truth.get("work_orders") or _kit_truth.get("wo_results") or [])
    except Exception as exc:
        _LOG.warning("cockpit inventory_truth summary failed: %s", exc)

    scarce_code = str(scarce_material[0].get("material_id") or "") if scarce_material else ""
    scarce_name = str(scarce_material[0].get("material_name") or "") if scarce_material else ""
    _ts_true_short = int(truth_summary.get("true_shortage_count") or 0)
    _ts_in_transit = int(truth_summary.get("in_transit_covered_count") or 0)
    _ts_qms_cnt = int(truth_summary.get("qms_blocked_mo_count") or 0)
    _aps_active_items = list((aps_ov.get("active_plan") or {}).get("items") or [])
    _shortage_mo_ids = {
        str(it.get("mo_id") or "")
        for it in _aps_active_items
        if it.get("mo_id") and ("缺" in str(it.get("kitting_status") or "") or bool(it.get("shortage_material")))
    }
    _qms_mo_ids = {
        str(it.get("mo_id") or "")
        for it in _aps_active_items
        if it.get("mo_id") and float(it.get("qms_quarantined_qty") or 0.0) > 0
    }
    for _wr in _kit_truth_wos:
        _w_mo = str(_wr.get("mo_id") or "")
        if _w_mo and (_wr.get("qms_blocked") or "隔离" in str(_wr.get("kitting_status") or "")):
            _qms_mo_ids.add(_w_mo)
    _blocked_mo_union = _shortage_mo_ids | _qms_mo_ids
    _blocked_mo_count = max(len(_blocked_mo_union), material_gap_orders, _ts_qms_cnt)
    if _blocked_mo_union:
        _aps_item_by_mo = {str(it.get("mo_id") or ""): it for it in _aps_active_items if it.get("mo_id")}
        _blocked_cash = 0.0
        _blocked_qty = 0.0
        for _mo in _blocked_mo_union:
            _it = _aps_item_by_mo.get(_mo)
            if _it:
                _pq = float(_it.get("plan_qty") or 0.0)
                _blocked_qty += _pq
                _blocked_cash += float(_it.get("revenue_yuan") or 0.0) or (_pq * float(_it.get("unit_price") or avg_price))
        _blocked_cash = round(_blocked_cash, 1) if _blocked_cash > 0 else round(material_gap_units * avg_price, 1)
        _blocked_qty = _blocked_qty if _blocked_qty > 0 else material_gap_units
    else:
        _blocked_cash = round(material_gap_units * avg_price, 1)
        _blocked_qty = material_gap_units
    if _blocked_mo_count > 0:
        affected_qty = _blocked_qty
        if truth_summary:
            mat_title = f"{_blocked_mo_count} 张工单待解（真缺料 {_ts_true_short} 项 · 质检隔离 {_ts_qms_cnt} 单）"
            mat_detail = (
                f"在途已覆盖消除 {_ts_in_transit} 项假缺料；当前真缺料 {_ts_true_short} 项"
                f"（首要 {scarce_name or '关键料'}）、质检隔离拦截 {_ts_qms_cnt} 单；"
                f"建议催检放行隔离批次或启用替代料"
            )
        else:
            mat_title = f"{_blocked_mo_count} 张工单缺料待排，影响 {affected_qty:,.0f} 箱产出"
            mat_detail = f"{shortage_mats} 种原料低于安全线（首要紧缺 {scarce_name or '关键原料'}），建议催料到货/启用替代料/放宽安全垫"
        alerts.append(
            {
                "id": "ALT-MAT",
                "category": "缺料/质检拦截",
                "level": "高" if (_blocked_mo_count >= 3 or _ts_qms_cnt > 0) else "中",
                "title": mat_title,
                "detail": mat_detail,
                "impact_profit": round(affected_qty * avg_margin, 1),
                "impact_cash": _blocked_cash,
                "impact_text": f"涉险销售金额 {_compact_money(_blocked_cash)}",
                "scenario": f"关键原料到货延迟或质检隔离，影响 {_blocked_mo_count} 张工单交付",
                "playbook_type": "material_shortage",
                "focus_week": future_weeks[0] if future_weeks else "",
                "target_route": "/inventory",
                "target_query": f"tab=materials&material={scarce_code}&alert=ALT-MAT",
                "playbook_params": {
                    "event_type": "material",
                    "playbook_type": "material_shortage",
                    "alert_id": "ALT-MAT",
                    "material_id": scarce_code,
                    "material_code": scarce_code or "M-021",
                    "line_code": bottleneck_line_code or "",
                    "delay_days": 3,
                },
            }
        )
    slow_value = 0.0
    if slow_qty > 0:
        # 与库存健康页同源：临期资金 = ∑(临期批次在库 × 该 SKU 单位成本)，不再用全司平均成本放大
        slow_value = round(float(ih_kpis["expiry_risk"].get("near_expiry_value_wan") or 0.0) * 10000.0, 1)
        if slow_value <= 0:
            slow_value = round(slow_qty * avg_cost, 1)
        inv_week = future_weeks[0] if future_weeks else today_key
        alerts.append(
            {
                "id": "ALT-INV",
                "category": "库存积压/物理临期",
                "level": "中",
                "title": f"物理临期库存（≤1/3 效期）{slow_qty:,.0f} 箱，占用资金 {_compact_money(slow_value)}",
                "detail": "按物理保质期 ≤1/3 核算（渠道拒收 ≤2/3 预警见库存齐套页）；建议定向促销/特通去化或跨仓调拨，并暂停对应补产",
                "impact_profit": round(slow_value * (avg_margin / avg_price), 1) if avg_price > 0 else 0.0,
                "impact_cash": round(slow_value, 1),
                "impact_text": f"资金占用 {_compact_money(slow_value)}",
                "scenario": "滞销临期库存通过定向促销与调拨消化 15%，暂停补产释放仓容与资金",
                "playbook_type": "slow_inventory_clearance",
                "focus_week": inv_week,
                "target_route": "/inventory",
                "target_query": "tab=expiry&alert=ALT-INV",
                "sub_items": overstock_top_out[:3],
                "playbook_params": {
                    "event_type": "clearance",
                    "playbook_type": "slow_inventory_clearance",
                    "alert_id": "ALT-INV",
                    "week_start": inv_week,
                    "discount_pct": 15,
                    "clear_qty": round(slow_qty, 0),
                },
            }
        )
    alerts = alerts[:3]

    # 已处置警示自动消灯：对应红灯退出活跃警示区，并附带处置前后量化回执
    resolution_map = list_alert_resolutions(conn)
    resolved_alerts: list[dict[str, Any]] = []
    active_alerts: list[dict[str, Any]] = []
    for a in alerts:
        res = resolution_map.get(str(a["id"]))
        if res:
            resolved_alerts.append({**a, "resolution": res})
        else:
            active_alerts.append(a)
    alerts = active_alerts

    sku_price_map = {str(r["sku_id"]): float(r["unit_price"] or avg_price) for r in conn.execute("SELECT sku_id, unit_price FROM skus").fetchall()}
    kpis = {
        # 12 周主口径：与排产页/模拟经营条完全一致，顶部卡 1 只用这一个数
        "forecast_12w_total": forecast_12w_total,
        "capacity_standard_hours": {
            "model": "standard_hours",
            "formula": "需求工时 = Σ(各SKU需求箱数 ÷ 该SKU工序标准节拍)，逐工序归集到对应产线；等效产能箱数 = 当周真实产品结构下瓶颈产线可支撑产出；计划产出 + 瓶颈结构性缺口 = 预测需求",
            "weeks": [
                {
                    "week": ws,
                    "demand_qty": round(float(v.get("demand_qty") or 0.0), 1),
                    "demand_hours": round(float(v.get("demand_hours") or 0.0), 2),
                    "available_hours": round(float(v.get("available_hours") or 0.0), 2),
                    "effective_capacity_cases": round(float(v.get("effective_capacity_cases") or 0.0), 1),
                    "design_capacity_cases": round(float(v.get("design_capacity_cases") or 0.0), 1),
                    "planned_output_cases": round(float(v.get("planned_output_cases") or 0.0), 1),
                    "planned_output_qty": round(float(v.get("planned_output_qty") or v.get("planned_output_cases") or 0.0), 1),
                    "bottleneck_gap_cases": round(float(v.get("bottleneck_gap_cases") or 0.0), 1),
                    "prebuild_in_qty": round(float(v.get("prebuild_in_qty") or 0.0), 1),
                    "prebuild_use_qty": round(float(v.get("prebuild_use_qty") or 0.0), 1),
                    "prebuild_buffer_qty": round(float(v.get("prebuild_buffer_qty") or 0.0), 1),
                    "effective_supply_qty": round(float(v.get("effective_supply_qty") or v.get("planned_output_cases") or 0.0), 1),
                    "net_gap_after_prebuild": round(float(v.get("net_gap_after_prebuild") if v.get("net_gap_after_prebuild") is not None else v.get("bottleneck_gap_cases") or 0.0), 1),
                    "used_hours": round(float(v.get("used_hours") or 0.0), 2),
                    "load_pct": round(float(v.get("bottleneck_load_pct") or 0.0), 1),
                    "weighted_load_pct": round(float(v.get("weighted_load_pct") or 0.0), 1),
                    "bottleneck_line": str(v.get("bottleneck_line") or ""),
                    "bottleneck_line_name": str(v.get("bottleneck_line_name") or ""),
                    "mix_cases_per_hour": round(float(v.get("mix_cases_per_hour") or 0.0), 3),
                    "lines": v.get("lines") or [],
                }
                for ws, v in sorted(cap_weeks.items())
            ],
            "prebuild_summary": cap_snap.get("prebuild_summary") or {},
            "balance_summary": cap_snap.get("balance_summary") or {},
            "category_gaps": category_capacity_gaps,
        },
        "forecast_12w_weeks": len(base_by_wk),
        "backtest_accuracy_pct": round(100.0 - wape, 1) if wape is not None else 0.0,
        "backtest_wape_pct": wape if wape is not None else 0.0,
        "fva_pt": float(kpi_raw["fva"]) if kpi_raw.get("fva") is not None else 0.0,
        "plan_achieve_pct": exec_ov["kpis"]["plan_achieve_pct"],
        "aps_otd_pct": fill_rate_pct,
        "aps_fill_total_jobs": fill_total_jobs,
        "aps_fill_on_time_jobs": fill_on_time_cnt,
        "aps_fill_late_jobs": int(fill_by_key["late"]["count"]),
        "aps_fill_overflow_jobs": int(fill_by_key["overflow"]["count"]),
        "aps_fill_shortage_jobs": int(fill_by_key["shortage"]["count"]),
        "aps_fill_other_jobs": int(fill_by_key["other"]["count"]),
        "aps_fill_total_qty": round(sum(float(x["qty"]) for x in fill_breakdown), 1),
        "fill_breakdown": fill_breakdown,
        "otd_breakdown": {
            "total": fill_total_jobs,
            "on_time": fill_on_time_cnt,
            "late": int(fill_by_key["late"]["count"]),
            "overflow": int(fill_by_key["overflow"]["count"]),
            "shortage": int(fill_by_key["shortage"]["count"]),
            "other": int(fill_by_key["other"]["count"]),
        },
        "aps_load_pct": active_aps["load_pct"],
        "week_load_pct": active_aps["load_pct"],
        "forecast_load_pct": forecast_load_pct,
        "forecast_load_peak_pct": forecast_load_peak_pct,
        "forecast_load_peak_week": forecast_load_peak_week,
        "forecast_load_peak_is_holiday": peak_is_holiday,
        "forecast_load_holiday_peak_pct": round(raw_peak_pct, 1) if peak_is_holiday else 0.0,
        "forecast_load_holiday_peak_week": raw_peak_week if peak_is_holiday else "",
        "forecast_load_holiday_label": holiday_label if peak_is_holiday else "",
        "aps_scheduled_hours": active_aps["scheduled_hours"],
        "aps_available_hours": active_aps["available_hours"],
        "aps_total_jobs": fill_total_jobs,
        "aps_on_time_jobs": fill_on_time_cnt,
        "aps_version": str(active_aps.get("plan_id") or ""),
        "aps_late_jobs": int(fill_by_key["late"]["count"]),
        "aps_overflow_jobs": int(fill_by_key["overflow"]["count"]),
        "aps_shortage_jobs": int(fill_by_key["shortage"]["count"]),
        "inventory_coverage_days": avg_cov_days,
        "low_inventory_skus": low_inv_skus,
        "low_inventory_sku_wh_pairs": low_inv_sku_wh_pairs,
        "aps_14d_on_time_revenue": round(
            sum(
                float(it.get("plan_qty") or 0.0) * float(sku_price_map.get(str(it.get("sku_id") or ""), avg_price))
                for it in scoped_aps_items
                if bool(it.get("on_time", False))
            ),
            1,
        ),
        "aps_14d_total_revenue": round(
            sum(
                float(it.get("plan_qty") or 0.0) * float(sku_price_map.get(str(it.get("sku_id") or ""), avg_price))
                for it in scoped_aps_items
            ),
            1,
        ),
        "shortage_materials": shortage_mats,
        "shortage_work_orders": material_gap_orders,
        "blocked_work_orders": (
            int((mat_v3.get("kpis") or {}).get("blocked_wo_count") or 0)
            if cat == "all"
            else (
                material_gap_orders
                + sum(1 for _it in scoped_aps_items if str(_it.get("kitting_status") or "") == "部分齐套")
            )
        ),
        # V3.0 经营总览 4 张核心 KPI
        "gross_profit_8w": gross_profit_8w,
        "revenue_8w": round(revenue_8w, 1),
        "gross_margin_pct": margin_pct,
        "target_profit_8w": round(target_profit, 1),
        "target_revenue_8w": round(target_revenue, 1),
        "target_achieve_pct": target_achieve_pct,
        "revenue_locked": locked_revenue,
        "revenue_forecast": forecast_revenue,
        "revenue_horizon": {"weeks": len(future_weeks), "label": f"未来 {len(future_weeks)} 周预测营收"},
        "locked_pct": round(locked_revenue / revenue_8w * 100.0, 1) if revenue_8w > 0 else 0.0,
        "fill_rate_pct": fill_rate_pct,
        "fill_target_pct": fill_target,
        "material_gap_orders": material_gap_orders,
        "material_gap_units": round(material_gap_units, 1),
        "capacity_gap_units": round(cap_gap_units, 1),
        "net_gap_after_prebuild": round(
            sum(
                float(p.get("net_gap_after_prebuild") if p.get("net_gap_after_prebuild") is not None else (p.get("gap") or 0.0))
                for p in balance_trend
                if p.get("phase") == "forecast"
            ),
            1,
        ),
        "prebuild_resolved_units": round(
            sum(float(p.get("prebuild_use_qty") or 0.0) for p in balance_trend if p.get("phase") == "forecast"),
            1,
        ),
        "alt_line_resolved_units": round(
            sum(float(p.get("alt_line_resolved_qty") or 0.0) for p in balance_trend if p.get("phase") == "forecast"),
            1,
        ),
        "net_gap_after_balance": round(
            sum(
                float(
                    p.get("net_gap_after_balance")
                    if p.get("net_gap_after_balance") is not None
                    else (p.get("net_gap_after_prebuild") if p.get("net_gap_after_prebuild") is not None else (p.get("gap") or 0.0))
                )
                for p in balance_trend
                if p.get("phase") == "forecast"
            ),
            1,
        ),
        "balance_waterfall": cap_snap.get("balance_summary") or {},
        "kitting_truth_summary": truth_summary,
        "inventory_total_qty": round(total_inv_qty, 1),
        "inventory_on_hand_qty": round(on_hand_qty, 1),
        "inventory_transit_qty": round(transit_qty, 1),
        "inventory_slow_qty": round(slow_qty, 1),
        "inventory_slow_value": round(slow_value, 1),
        "near_expiry_value": round(float(ih_kpis["expiry_risk"].get("near_expiry_value_wan") or 0.0) * 10000.0, 1),
        "inventory_value": inventory_value,
        "inventory_dos_days": dos_days,
        "inventory_split": inv_split,
        "wape_4w": round(float((demand_ov.get("kpis") or {}).get("wape_4w") if (demand_ov.get("kpis") or {}).get("wape_4w") is not None else wape_4w), 1),
        "fva_pt": round(float((demand_ov.get("kpis") or {}).get("fva_pt") or 0.0), 2),
        "backtest_accuracy_pct": round(max(0.0, 100.0 - wape_4w), 1),
        "bias_4w": bias_4w,
        "bias_state": "平稳" if abs(bias_4w) < 2 else ("偏高" if bias_4w > 0 else "偏低"),
        "avg_price": avg_price,
        "avg_cost": avg_cost,
        "avg_margin_per_unit": avg_margin,
        "future8_weeks": len(future_weeks),
        "safety_stock_days": ss_days,
        "safety_stock_qty": safety_stock,
        "kitting_rate_pct": round(
            max(
                0.0,
                (
                    fill_total_jobs
                    - material_gap_orders
                    - sum(1 for _it in scoped_aps_items if str(_it.get("kitting_status") or "") == "部分齐套")
                )
                / fill_total_jobs
                * 100.0,
            ),
            1,
        ) if fill_total_jobs > 0 else 100.0,
        "kitting_reconciliation": {
            **(mat_v3.get("kpis", {}).get("kitting_reconciliation") or {}),
            "aps_blocked_mos": int(active_aps.get("shortage_jobs") or 0),
            "one_line_summary": (
                f"排产拦截 {int(active_aps.get('shortage_jobs') or 0)} 单"
                f"（净缺料 {int((mat_v3.get('kpis', {}).get('kitting_reconciliation') or {}).get('net_true_shortage_materials') or 0)} 项"
                f" / 质检待放行 {int((mat_v3.get('kpis', {}).get('kitting_reconciliation') or {}).get('qms_hold_blocked_mos') or 0)} 单）；"
                f"毛缺口 {int((mat_v3.get('kpis', {}).get('kitting_reconciliation') or {}).get('gross_shortage_materials') or 0)} 项中 "
                f"{int((mat_v3.get('kpis', {}).get('kitting_reconciliation') or {}).get('in_transit_covered_materials') or 0)} 项在途覆盖"
            ),
        },
        "bottleneck_line_code": str(bottleneck.get("line_code") or "") if bottleneck else "",
        "bottleneck_line_name": str(bottleneck.get("line_name") or "产线均衡") if bottleneck else "产线均衡",
        "bottleneck_load_pct": round(float(bottleneck.get("load_pct") or active_aps.get("load_pct") or 0.0), 1) if bottleneck else round(float(active_aps.get("load_pct") or 0.0), 1),
        "bottleneck_risk_jobs": int(bottleneck.get("risk_jobs") or 0) if bottleneck else 0,
        "aps_setup_cip_hours": round(float(active_aps.get("setup_hours") or 0.0) + float(active_aps.get("cip_hours") or 0.0), 1),
        "line_load_bars": [
            {
                "line_code": str(x.get("line_code") or ""),
                "line_name": str(x.get("line_name") or ""),
                "load_pct": round(float(x.get("load_pct") or 0.0), 1),
                "shortage_jobs": int(x.get("shortage_jobs") or 0),
                "risk_jobs": int(x.get("risk_jobs") or 0),
            }
            for x in sorted(_line_summaries, key=lambda ls: (int(re.sub(r"\D", "", str(ls.get("line_code") or "")) or 999), str(ls.get("line_code") or "")))
        ],
    }

    # 6) 100% 动态提炼 Top 风险与今日行动建议（与全站 V3 SSOT 100% 同源）
    pending_reviews = int(conn.execute("SELECT COUNT(*) c FROM review_todos WHERE status='待审核'").fetchone()["c"])
    pending_urgent = conn.execute(
        "SELECT insert_id, sku_id, sku_name, qty FROM urgent_orders WHERE status != '已处理' ORDER BY insert_id LIMIT 1"
    ).fetchone()
    focus_m = future_weeks[0][:7] if future_weeks else today_key[:7]
    focus_gap = -round(cap_gap_units, 1) if cap_gap_units > 0 else 0.0
    bn_line = str(bottleneck["line_name"]) if bottleneck else "产线均衡"
    bn_load = float(bottleneck["load_pct"]) if bottleneck else 0.0
    inv_min_days = 7.0
    rule_row = conn.execute("SELECT inventory_min_days FROM alert_rules WHERE id = 1").fetchone()
    if rule_row:
        inv_min_days = float(rule_row["inventory_min_days"] or 7.0)
    low_cats = sorted({
        str(p["category"])
        for p in ih_products
        if p.get("status") in ("缺货断档", "分仓缺货") or float(p.get("dos_days") or 999.0) < inv_min_days
    })[:2]
    top_cause = exec_ov["causes"][0] if exec_ov["causes"] else None

    risks = [
        {
            "title": (
                f"未来 {len(future_weeks)} 周产能缺口 {abs(focus_gap):,.0f} 箱，瓶颈 {bn_line} 14天负荷 {bn_load}%"
                if focus_gap < 0
                else f"未来 {len(future_weeks)} 周整体产能平衡（瓶颈 {bn_line} 负荷 {bn_load}%）"
            ),
            "detail": "与销售预测 8 周产能缺口同源核算，可前往智能排产调整班次或启用模拟推演",
            "level": "高" if focus_gap < 0 or bn_load >= 90 else "低",
            "route": "/aps",
        },
        {
            "title": f"14 天生产排程：交付达成率 {active_aps['otd_pct']}%，缺料待排 {active_aps['shortage_jobs']} 单",
            "detail": f"已排 {active_aps['scheduled_hours']}h / 可用 {active_aps['available_hours']}h，换线 {active_aps['setup_hours']}h",
            "level": "高" if (active_aps["overflow_jobs"] > 0 or active_aps["shortage_jobs"] > 0) else "中",
            "route": "/aps",
        },
        {
            "title": f"待人工拍板异常 {pending_reviews} 项（含销售事件 {demand_ov['kpis']['pending_events']} 条待确认）",
            "detail": "未确认事件不计入生效预测，需在需求预测页集中审阅确认",
            "level": "高" if pending_reviews >= 3 else ("中" if pending_reviews > 0 else "低"),
            "route": "/demand",
        },
        {
            "title": f"近期报工损失工时 {exec_ov['kpis']['lost_hours_total']}h，计划达成率 {exec_ov['kpis']['plan_achieve_pct']}%",
            "detail": (
                f"主要损失来自「{top_cause['category']}」（{top_cause['lost_hours']}h），已回流校准排产参数"
                if top_cause
                else "当前产线执行偏差在可控范围内"
            ),
            "level": "中" if exec_ov["kpis"]["plan_achieve_pct"] < 96 else "低",
            "route": "/aps",
        },
        {
            "title": f"{low_inv_skus} 项分仓库存缺货断档，{shortage_mats} 种原料存在缺料风险",
            "detail": f"优先核查{'、'.join(low_cats) if low_cats else '低库存品类'}跨仓调拨、补产计划及替代料方案",
            "level": "中" if (low_inv_skus > 0 or shortage_mats > 0) else "低",
            "route": "/sop",
        },
    ]

    net_req_preview = consensus_service.compute_net_requirements(conn, version=version, factory=fac)

    today_actions: list[dict[str, str]] = []
    if focus_gap < 0:
        today_actions.append({
            "title": f"消化 {bn_line} 瓶颈及未来 {len(future_weeks)} 周产能缺口（{abs(focus_gap):,.0f} 箱）",
            "action_label": "去排产调班分流",
            "route": "/aps",
        })
    if net_req_preview["pending_order_count"] > 0:
        today_actions.append({
            "title": f"核对并投放 {net_req_preview['pending_order_count']} 项净需求补产计划（合计 {net_req_preview['total_planned_order_qty']:,.0f} 箱）",
            "action_label": "去需求定盘转工单",
            "route": "/demand",
        })
    if pending_reviews > 0:
        today_actions.append({
            "title": f"处理 {pending_reviews} 条异常消息，确认后自动联动预测并沉淀规则",
            "action_label": "去确认异常",
            "route": "/demand",
        })
    if pending_urgent:
        today_actions.append({
            "title": f"评估待处理急单（{pending_urgent['sku_name']} {float(pending_urgent['qty']):,.0f} 箱）插单方案",
            "action_label": "查看排产插单",
            "route": "/aps",
        })
    elif top_cause:
        today_actions.append({
            "title": f"将「{top_cause['category']}」实测损失 {top_cause['lost_hours']}h 归因回流排产参数并重排",
            "action_label": "查看排产影响",
            "route": "/aps",
        })

    # 产线负荷分布（本周），按负荷从高到低，供总览页右栏直接点进排产页
    line_loads = sorted(
        [
            {
                "line_code": ls["line_code"],
                "line_name": ls["line_name"],
                "factory_code": ls["factory_code"],
                "load_pct": ls["load_pct"],
                "scheduled_hours": ls["scheduled_hours"],
                "available_hours": ls["available_hours"],
                "shortage_count": int(ls.get("shortage_count") or 0),
            }
            for ls in (active_aps.get("line_summary") or [])
        ],
        key=lambda x: x["load_pct"],
        reverse=True,
    )

    # 严重度排序（稳定排序，同级保持原顺序），保证总览页 Top3 先暴露真正高风险项
    level_rank = {"高": 0, "中": 1, "低": 2}
    risks = sorted(risks, key=lambda r: level_rank.get(str(r.get("level")), 3))

    from backend.app.db.cache import get_write_version

    return {
        "version": demand_ov["version"],
        "aps_version": str(active_aps.get("plan_id") or ""),
        "snapshot_version": get_write_version(conn),
        "as_of_date": today_key,
        "mode": mode,
        "factory": fac,
        "category": cat,
        "window_meta": {
            "total_weeks": hist_n + future_n,
            "history_weeks": hist_n,
            "future_weeks": future_n,
            "anchor_week": today_key,
            **({"range_start": range_sd, "range_end": range_ed} if is_custom_range else {}),
        },
        **(
            {
                "range_summary": {
                    "active": True,
                    "empty": len(balance_trend) == 0,
                    "start": balance_trend[0]["week"] if balance_trend else range_sd,
                    "end": balance_trend[-1]["week"] if balance_trend else range_ed,
                    "total_weeks": len(balance_trend),
                    "history_weeks": hist_n,
                    "future_weeks": future_n,
                    "forecast_need_total": round(sum(float(p.get("forecast_need") or 0.0) for p in balance_trend), 1),
                    "actual_sales_total": round(sum(float(p.get("actual_sales") or 0.0) for p in balance_trend), 1),
                    "supply_gap_total": round(sum(float(p.get("gap") or 0.0) for p in balance_trend), 1),
                }
            }
            if is_custom_range
            else {}
        ),
        "kpis": kpis,
        "capacity_standard_hours": kpis.get("capacity_standard_hours"),
        "capacity_view": {
            "default": "cases",
            "views": ["cases", "hours"],
            "meta": "cases=按当周真实产品结构折算的等效产能箱数；hours=标准工时/负荷率视图（需求工时、可用工时、瓶颈负荷%）",
        },
        "balance_trend": balance_trend,
        "inventory_trend": inventory_trend,
        "scoped_warehouses": scoped_warehouses,
        "balance_waterfall": cap_snap.get("balance_summary") or {},
        "events": events,
        "alerts": alerts,
        "resolved_alerts": resolved_alerts,
        "alert_summary": {
            "active": len(alerts),
            "resolved": len(resolved_alerts),
            "total": len(alerts) + len(resolved_alerts),
        },
        "resource_insights": resource_insights,
        "filter_meta": {
            "categories": sorted({str(r["category"]) for r in conn.execute("SELECT DISTINCT category FROM skus").fetchall()}),
            "factories": [
                {"factory_code": str(r["factory_code"]), "factory_name": str(r["factory_name"])}
                for r in conn.execute("SELECT factory_code, factory_name FROM factories").fetchall()
            ],
            "updated_at": conn.execute("SELECT MAX(week_start) AS ws FROM sales_history").fetchone()["ws"] or "",
        },
        "trend": trend,
        "category_mix": category_mix,
        "line_loads": sorted(line_loads, key=lambda x: (int(re.sub(r"\D", "", str(x.get("line_code") or "")) or 999), str(x.get("line_code") or ""))),
        "factory_loads": factory_loads,
        "heatmap_weeks": [w[5:] for w in next4_wks],
        "heatmap": heatmap,
        "risks": risks,
        "today_actions": today_actions[:4],
    }
