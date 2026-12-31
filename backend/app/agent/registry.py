"""AI Agent 白名单工具注册表与执行守卫：只开放查询、试算、草稿与导出，严禁静默写回业务状态。"""

from __future__ import annotations

import json
import re
import sqlite3
from dataclasses import dataclass
from datetime import date
from typing import Any, Callable

from backend.app.services import aps, aps_orchestrator, autonomy_and_docs, cleaning_orchestrator, cockpit, consensus, demand_orchestrator, events, execution, executive_sandbox, exporter, factor_studio, forecasting, governance, governance_center, graph, ingestion, order_feasibility, planning_clocks, proactive, profiles, retrieval, root_cause, sop, sop_briefing

# 显式封禁的高危写回工具（必须由人工在页面显式点击确认）
FORBIDDEN_TOOLS = frozenset({
    "confirm_event_direct",
    "publish_aps_without_review",
    "modify_baseline_directly",
    "disable_kitting_constraint",
    "raw_sql",
    "delete_audit_log",
})


@dataclass(frozen=True)
class AgentTool:
    name: str
    description: str
    parameters: dict[str, Any]
    handler: Callable[[sqlite3.Connection, dict[str, Any]], dict[str, Any]]
    side_effect: str = "read"  # #087: 'read' | 'draft' | 'write'

    def openai_schema(self) -> dict[str, Any]:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.parameters,
            },
        }


def _tool_cockpit(conn: sqlite3.Connection, args: dict[str, Any]) -> dict[str, Any]:
    ov = cockpit.get_cockpit_overview(conn, version=args.get("version"), factory=args.get("factory") or "all")
    k = ov["kpis"]
    future_balance = [
        {
            "week": p.get("week"),
            "label": p.get("label"),
            "forecast_need": p.get("forecast_need"),
            "planned_output": p.get("planned_output"),
            "effective_capacity": p.get("effective_capacity"),
            "design_capacity": p.get("design_capacity"),
            "gap": p.get("gap"),
        }
        for p in (ov.get("balance_trend") or [])
        if p.get("phase") == "forecast"
    ][:8]
    return {
        "kpis": {
            "gross_profit_8w_yuan": k["gross_profit_8w"],
            "gross_profit_8w_wan": round(k["gross_profit_8w"] / 10000.0, 1),
            "revenue_8w_wan": round(k["revenue_8w"] / 10000.0, 1),
            "gross_margin_pct": k["gross_margin_pct"],
            "fill_rate_pct": k["fill_rate_pct"],
            "fill_target_pct": k["fill_target_pct"],
            "capacity_gap_units_8w": k["capacity_gap_units"],
            "inventory_total_qty": k["inventory_total_qty"],
            "inventory_on_hand_qty": k["inventory_on_hand_qty"],
            "inventory_in_transit_qty": k["inventory_transit_qty"],
            "inventory_near_expiry_qty": k["inventory_slow_qty"],
            "inventory_value_wan": round(k["inventory_value"] / 10000.0, 1),
            "inventory_dos_days": k["inventory_dos_days"],
            "low_inventory_skus": k["low_inventory_skus"],
            "backtest_accuracy_pct": k["backtest_accuracy_pct"],
            "wape_4w_pct": k["wape_4w"],
            "bias_4w_pct": k["bias_4w"],
            "material_gap_orders": k["material_gap_orders"],
        },
        "capacity_unit": "箱/周",
        "weekly_capacity_and_demand": future_balance,
        "events": ov.get("events", []),
        "top_alerts": ov.get("alerts", [])[:5],
        "resource_insights": ov.get("resource_insights", {}),
        "line_loads": ov.get("line_loads", []),
    }


def _tool_sku_forecast(conn: sqlite3.Connection, args: dict[str, Any]) -> dict[str, Any]:
    sku_id = str(args.get("sku_id") or "SKU-1002")
    detail = forecasting.get_sku_detail(conn, sku_id, version=args.get("version"))
    return {
        "sku": detail["sku"],
        "model_selection": detail["model_selection"],
        "waterfall": detail["waterfall"],
        "forecast_weeks_count": len(detail["forecast"]),
        "forecast_first_4w": detail["forecast"][:4],
        "events_count": len(detail["events"]),
        "profile_status": detail["profile"]["review_status"] if detail["profile"] else "none",
        "profile_notice": detail["profile"]["archive_notice"] if detail["profile"] else "",
    }


def _tool_draft_event(conn: sqlite3.Connection, args: dict[str, Any]) -> dict[str, Any]:
    return events.draft_event_impact(
        conn,
        sku_id=str(args.get("sku_id") or "SKU-1002"),
        reason=str(args.get("reason") or ""),
        start_week=args.get("start_week"),
        weeks=int(args.get("weeks") or 4),
    )


def _tool_sop_overview(conn: sqlite3.Connection, args: dict[str, Any]) -> dict[str, Any]:
    fm = str(args.get("focus_month") or "").strip() or None
    ov = sop.get_sop_overview(conn, factory=args.get("factory") or "all", focus_month=fm)
    return {
        "focus_month": ov["focus_month"],
        "selected_scene": ov["selected_scene"],
        "kpis": ov["kpis"],
        "monthly_balance": ov["monthly_balance"],
        "rccp_focus": ov["rccp_focus"],
        "scenarios": ov["scenarios"],
    }


def _tool_materials_kitting(conn: sqlite3.Connection, args: dict[str, Any]) -> dict[str, Any]:
    mat_v3 = sop.get_materials_v3(conn, factory=args.get("factory") or "all")
    risk_mats = [m for m in mat_v3["materials"] if m["status"] != "齐套充足" or m.get("alternate")]
    shortage_mats = [m for m in mat_v3["materials"] if m["status"] == "缺料"]
    blocked_wos = [
        dict(r)
        for r in conn.execute(
            """
            SELECT mo_id, sku_id, sku_name, line_code, line_name, plan_qty, due_date, kitting_status, shortage_detail
            FROM work_orders
            WHERE kitting_status = '缺料' AND (? = 'all' OR factory_code = ?)
            ORDER BY due_date, mo_id
            """,
            (args.get("factory") or "all", args.get("factory") or "all"),
        ).fetchall()
    ]
    return {
        "kpis": mat_v3["kpis"],
        "shortage_materials": shortage_mats[:10],
        "blocked_work_orders": blocked_wos,
        "risk_and_alternate_materials": risk_mats[:12],
    }


def _iso_week_code(week_start: str) -> str:
    try:
        d = date.fromisoformat(str(week_start)[:10])
        iso = d.isocalendar()
        return f"{str(iso.year)[-2:]}w{iso.week:02d}"
    except ValueError:
        return str(week_start)[:10]


from backend.app.services.forecasting import build_model_portfolio as _build_model_portfolio


def _tool_demand_consensus_v3(conn: sqlite3.Connection, args: dict[str, Any]) -> dict[str, Any]:
    sku_id = str(args.get("sku_id") or "").strip().upper()
    fac = str(args.get("factory") or "all")
    target_week_raw = str(args.get("target_week") or "").strip().lower()
    board = consensus.get_consensus_board(conn, factory=fac, horizon_weeks=12)
    ck_ov = cockpit.get_cockpit_overview(conn, factory=fac)
    model_portfolio = _build_model_portfolio(conn, factory=fac, sku_id=sku_id)

    ck_cap_by_ws = {
        str(p.get("week") or "")[:10]: p
        for p in (ck_ov.get("balance_trend") or [])
        if p.get("phase") == "forecast"
    }
    weekly_cap_demand = []
    for m in board["matrix"][:8]:
        ws_k = str(m["week_start"])[:10]
        ck_pt = ck_cap_by_ws.get(ws_k) or {}
        dem_v = round(float(m.get("consensus_qty") or ck_pt.get("forecast_need") or 0.0), 1)
        eff_cap_v = round(float(ck_pt.get("effective_capacity") or m.get("effective_capacity") or m.get("aps_scheduled_qty") or 0.0), 1)
        sched_v = round(float(m.get("aps_scheduled_qty") or ck_pt.get("planned_output") or 0.0), 1)
        gap_v = round(
            float(
                ck_pt.get("net_gap_after_prebuild")
                if ck_pt.get("net_gap_after_prebuild") is not None
                else max(0.0, dem_v - eff_cap_v)
            ),
            1,
        )
        pb_in_v = round(float(ck_pt.get("prebuild_in_qty") or 0.0), 1)
        plan_base_v = round(float(ck_pt.get("planned_output") or sched_v or 0.0), 1)
        weekly_cap_demand.append(
            {
                "week_start": str(m["week_start"]),
                "week_code": _iso_week_code(str(m["week_start"])),
                "week_label": str(m.get("week_label") or m["week_start"]),
                "demand_qty": dem_v,
                "effective_cap": eff_cap_v,
                "scheduled_qty": sched_v,
                "planned_with_prebuild_qty": round(plan_base_v + pb_in_v, 1),
                "prebuild_in_qty": pb_in_v,
                "prebuild_use_qty": round(float(ck_pt.get("prebuild_use_qty") or 0.0), 1),
                "gap_qty": gap_v,
            }
        )
    rec_summary = dict(board.get("reconciliation_summary") or {})
    rec_summary["consensus_total_qty"] = rec_summary.get("total_consensus_qty", 0.0)
    rec_summary["scheduled_total_qty"] = rec_summary.get("total_aps_scheduled_qty", 0.0)
    rec_summary["raw_gap_before_prebuild"] = round(float(ck_ov["kpis"]["capacity_gap_units"]), 1)
    rec_summary["prebuild_total_qty"] = round(sum(float(w["prebuild_in_qty"]) for w in weekly_cap_demand), 1)
    rec_summary["capacity_gap_units"] = round(sum(float(w["gap_qty"]) for w in weekly_cap_demand), 1)

    all_blocks = [
        {
            "week_start": b["week_start"],
            "week_code": _iso_week_code(str(b["week_start"])),
            "week_label": b["week_label"],
            "base_qty": b["base_qty"],
            "seasonal_qty": b["seasonal_qty"],
            "activity_qty": b["activity_qty"],
            "pullforward_qty": b["pullforward_qty"],
            "consensus_qty": b["consensus_qty"],
            "formula": b["formula"],
            "formula_closed": b["formula_closed"],
            "activities": [
                {
                    "title": a.get("title") or a.get("reason") or a.get("event_type") or "商业活动",
                    "event_type": a.get("event_type") or "促销活动",
                    "sku_id": a.get("sku_id") or "",
                    "sku_name": a.get("sku_name") or "",
                    "delta_qty": a.get("delta_qty"),
                    "status": a.get("status"),
                    "reason": a.get("reason") or "",
                }
                for a in (b.get("activities") or [])[:8]
            ],
        }
        for b in board["blocks"][:12]
    ]

    matched_block = None
    if target_week_raw:
        tw_clean = target_week_raw.replace("2026w", "26w").replace("2027w", "27w").replace(" ", "")
        for blk in all_blocks:
            wc = str(blk["week_code"]).lower()
            ws = str(blk["week_start"]).lower()
            if tw_clean in (wc, ws, wc[-3:], f"w{wc[-2:]}") or tw_clean in wc or tw_clean in ws:
                matched_block = dict(blk)
                break
    if matched_block is None and all_blocks:
        matched_block = dict(all_blocks[0])

    # 为目标周补充 Top SKU 贡献及其各自选中的真实预测模型
    if matched_block:
        ver = board["version"]
        ws_target = str(matched_block["week_start"])
        weekly_rows = forecasting.get_three_layer_weekly_rows(conn, version=ver, factory=fac)
        sku_model_map = {x["sku_id"]: x for x in model_portfolio["sku_models"]}
        w_rows = [r for r in weekly_rows if str(r["week_start"]) == ws_target and (not sku_id or str(r["sku_id"]) == sku_id)]
        w_rows.sort(key=lambda r: -float(r.get("current_qty") or 0.0))
        matched_block["top_sku_contributions"] = [
            {
                "sku_id": str(r["sku_id"]),
                "sku_name": str(r["sku_name"]),
                "category": str(r.get("category") or ""),
                "baseline_qty": round(float(r.get("baseline_qty") or 0.0), 0),
                "factor_qty": round(float(r.get("factor_qty") or 0.0), 0),
                "event_qty": round(float(r.get("event_qty") or 0.0), 0),
                "consensus_qty": round(float(r.get("current_qty") or 0.0), 0),
                "selected_model": str((sku_model_map.get(str(r["sku_id"])) or {}).get("selected_model") or "") or None,
                "backtest_wape": float((sku_model_map.get(str(r["sku_id"])) or {}).get("backtest_wape")) if (sku_model_map.get(str(r["sku_id"])) or {}).get("backtest_wape") is not None else None,
            }
            for r in w_rows[:6]
        ]

    if not sku_id:
        return {
            "version": board["version"],
            "scope": "全集团大盘（未来12周）",
            "formula_closed": board["formula_closed"],
            "reconciliation_summary": rec_summary,
            "weekly_capacity_and_demand": weekly_cap_demand,
            "weekly_matrix_8w": board["matrix"][:8],
            "target_week_detail": matched_block,
            "first_4w_building_blocks": all_blocks[:6],
            "model_portfolio": model_portfolio,
            "backtest_accuracy_pct": ck_ov["kpis"].get("backtest_accuracy_pct"),
            "wape_4w_pct": ck_ov["kpis"].get("wape_4w"),
        }

    # 单 SKU 级精确 Demand Building Blocks（与销售预测工作台白盒口径严格一致）
    sku_row = conn.execute("SELECT sku_id, sku_name, category FROM skus WHERE sku_id = ?", (sku_id,)).fetchone()
    sku_name = str(sku_row["sku_name"]) if sku_row else sku_id
    ver = board["version"]
    weekly = forecasting.get_three_layer_weekly_rows(conn, version=ver, factory=fac)
    weeks = board["weeks"][:4]
    sku_blocks = []
    for ws in weeks:
        rows_w = [r for r in weekly if str(r["sku_id"]) == sku_id and str(r["week_start"]) == ws]
        base_i = int(round(sum(float(r["baseline_qty"] or 0.0) for r in rows_w)))
        seas_i = int(round(sum(float(r["factor_qty"] or 0.0) for r in rows_w)))
        ev_sum = sum(float(r["event_qty"] or 0.0) for r in rows_w)
        act_i = int(round(max(0.0, ev_sum)))
        pull_i = int(round(max(0.0, -ev_sum)))
        cons_i = base_i + seas_i + act_i - pull_i
        ev_rows = [
            {"title": a.get("title") or a.get("event_name") or "", "delta_qty": a.get("delta_qty"), "status": a.get("status")}
            for a in consensus._activity_rows(conn, ws, fac)
            if not a.get("sku_id") or str(a.get("sku_id")) == sku_id
        ][:4]
        sku_blocks.append(
            {
                "week_start": ws,
                "base_qty": base_i,
                "seasonal_qty": seas_i,
                "activity_qty": act_i,
                "pullforward_qty": pull_i,
                "consensus_qty": cons_i,
                "formula": f"{base_i:,} {'+' if seas_i >= 0 else '-'} {abs(seas_i):,} + {act_i:,} - {pull_i:,} = {cons_i:,}",
                "formula_closed": (base_i + seas_i + act_i - pull_i) == cons_i,
                "activities": ev_rows,
            }
        )
    return {
        "version": ver,
        "scope": f"{sku_id} {sku_name}",
        "sku_id": sku_id,
        "sku_name": sku_name,
        "formula_closed": True,
        "first_4w_building_blocks": sku_blocks,
        "target_week_detail": matched_block,
        "model_portfolio": model_portfolio,
        "group_first_week_reference": board["blocks"][0] if board["blocks"] else None,
    }


def _tool_sku_360(conn: sqlite3.Connection, args: dict[str, Any]) -> dict[str, Any]:
    """单品 360° 全链路 SSOT 真值查询：三仓库存+效期、确认实单+未来周共识需求、产销缺口、在排工单与优选预测模型。"""
    sku_id = str(args.get("sku_id") or "").strip().upper()
    fac = str(args.get("factory") or "all")
    sku_row = conn.execute(
        """
        SELECT s.sku_id, s.sku_name, s.category, s.main_line, s.factory_code,
               s.unit_price, s.unit_cost, l.line_name
        FROM skus s
        LEFT JOIN production_lines l ON l.line_code = s.main_line
        WHERE s.sku_id = ?
        """,
        (sku_id,),
    ).fetchone()
    if not sku_row:
        return {"ok": False, "error_code": "ENTITY_NOT_FOUND", "error": f"未找到商品 {sku_id}"}

    # 1. 三仓库存健康（100% SSOT 同源）
    h = sop.get_inventory_health_v3(conn, factory=fac)
    prod = next((p for p in (h.get("products") or []) if p["sku_id"] == sku_id), None)
    sku_alerts = [a for a in (h.get("alerts") or []) if a["sku_id"] == sku_id]
    wh_levels = (prod or {}).get("warehouse_levels") or []
    on_hand = round(float((prod or {}).get("on_hand") or 0.0), 0)
    in_transit = round(float((prod or {}).get("in_transit") or 0.0), 0)
    total_stock = round(on_hand + in_transit, 0)
    safety_stock = round(float((prod or {}).get("safety_stock") or 0.0), 0)
    dos_days = round(float((prod or {}).get("dos_days") or 0.0), 1)
    min_shelf = int((prod or {}).get("min_shelf_life_days") or 0)
    tot_shelf = int((prod or {}).get("total_shelf_life_days") or 180)
    inv_status = str((prod or {}).get("status") or "健康适中")

    # 2. 净需求与实单（与销售预测工作台 100% 同源）
    net_plan = consensus.compute_net_requirements(conn, factory=fac)
    net_item = next((it for it in (net_plan.get("items") or []) if it["sku_id"] == sku_id), {})
    ord_rows = conn.execute(
        """
        SELECT order_id, customer, channel, due_date, qty, status
        FROM sales_orders
        WHERE sku_id = ? AND status NOT IN ('已取消', '已关闭')
        ORDER BY due_date ASC
        """,
        (sku_id,),
    ).fetchall()
    confirmed_order_qty = round(sum(float(r["qty"] or 0.0) for r in ord_rows), 0)
    confirmed_order_count = len(ord_rows)

    board = consensus.get_consensus_board(conn, factory=fac, horizon_weeks=8)
    weekly = forecasting.get_three_layer_weekly_rows(conn, version=board["version"], factory=fac)
    sku_wk_rows = [r for r in weekly if str(r["sku_id"]) == sku_id]
    sku_wk_map = {str(r["week_start"]): float(r.get("current_qty") or 0.0) for r in sku_wk_rows}
    future_8w = board["weeks"][:8]
    weekly_forecast_4w = [
        {
            "week_start": ws,
            "week_code": _iso_week_code(ws),
            "consensus_qty": round(sku_wk_map.get(ws, 0.0), 0),
        }
        for ws in future_8w[:4]
    ]
    consensus_4w_qty = round(sum(sku_wk_map.get(ws, 0.0) for ws in future_8w[:4]), 0)
    consensus_8w_qty = round(sum(sku_wk_map.get(ws, 0.0) for ws in future_8w), 0)

    # 3. 未来 14 天在排工单与产线节拍
    wo_rows = conn.execute(
        """
        SELECT w.mo_id, w.line_code, w.plan_qty, w.due_date, w.priority, w.is_frozen,
               w.kitting_status, w.shortage_detail,
               COALESCE(s.start_date, w.pinned_start_date, '') AS start_date,
               COALESCE(s.end_date, '') AS end_date,
               COALESCE(s.status, CASE WHEN w.kitting_status = '缺料' THEN '缺料待排' ELSE '待排产' END) AS status
        FROM work_orders w
        LEFT JOIN active_aps_schedule s ON s.mo_id = w.mo_id
        WHERE w.sku_id = ?
        ORDER BY w.due_date ASC, w.mo_id ASC
        """,
        (sku_id,),
    ).fetchall()
    active_wos = [dict(r) for r in wo_rows[:8]]
    scheduled_wo_qty = round(sum(float(r["plan_qty"] or 0.0) for r in wo_rows), 0)

    # 4. 预测模型
    mp = _build_model_portfolio(conn, factory=fac, sku_id=sku_id)
    sm = (mp.get("sku_models") or [{}])[0]

    # 5. 缺口判定（同时检查全网 2 周净需求缺口、4 周供需缺口与分仓缺货）
    net_2w_gap = round(float(net_item.get("net_qty") or 0.0), 0)
    planned_order_qty = round(float(net_item.get("planned_order_qty") or 0.0), 0)
    gross_2w_qty = round(float(net_item.get("gross_qty") or 0.0), 0)
    gap_4w = round(max(0.0, consensus_4w_qty + safety_stock - on_hand - in_transit - scheduled_wo_qty), 0)
    shortage_whs = [
        {
            "warehouse_name": wl["warehouse_name"],
            "on_hand": wl["on_hand"],
            "safety_stock": wl["safety_stock"],
            "shortfall": round(max(0.0, float(wl["safety_stock"]) - float(wl["on_hand"])), 0),
            "dos_days": wl["dos_days"],
        }
        for wl in wh_levels
        if float(wl.get("on_hand") or 0.0) < float(wl.get("safety_stock") or 0.0)
    ]
    if net_2w_gap > 0 or gap_4w > 0:
        gap_verdict = f"存在供需缺口（近2周净缺口 {net_2w_gap:,.0f} 箱 / 未来4周综合缺口 {gap_4w:,.0f} 箱）"
        has_gap = True
    elif shortage_whs:
        wh_txt = "、".join(f"{w['warehouse_name']}差 {w['shortfall']:,.0f} 箱" for w in shortage_whs)
        gap_verdict = f"全网总量充足，但存在结构性分仓缺口（{wh_txt}，可跨仓调拨平衡）"
        has_gap = True
    else:
        gap_verdict = "全网及各分仓均无供需缺口，库存充足健康"
        has_gap = False

    return {
        "sku_id": sku_id,
        "sku_name": str(sku_row["sku_name"]),
        "category": str(sku_row["category"] or ""),
        "main_line": str(sku_row["main_line"] or ""),
        "line_name": str(sku_row["line_name"] or sku_row["main_line"] or ""),
        "inventory": {
            "total_stock_cases": total_stock,
            "on_hand_cases": on_hand,
            "in_transit_cases": in_transit,
            "safety_stock_cases": safety_stock,
            "free_above_safety_cases": round(max(0.0, on_hand - safety_stock), 0),
            "dos_days": dos_days,
            "min_shelf_life_days": min_shelf,
            "total_shelf_life_days": tot_shelf,
            "status": inv_status,
            "warehouses": [
                {
                    "warehouse_code": w["warehouse_code"],
                    "warehouse_name": w["warehouse_name"],
                    "on_hand": w["on_hand"],
                    "in_transit": w["in_transit"],
                    "safety_stock": w["safety_stock"],
                    "dos_days": w["dos_days"],
                    "max_transferable": w["max_transferable"],
                }
                for w in wh_levels
            ],
        },
        "demand_and_orders": {
            "confirmed_order_count": confirmed_order_count,
            "confirmed_order_qty_cases": confirmed_order_qty,
            "gross_2w_demand_cases": gross_2w_qty,
            "consensus_4w_cases": consensus_4w_qty,
            "consensus_8w_cases": consensus_8w_qty,
            "weekly_forecast_4w": weekly_forecast_4w,
            "recent_orders": [
                {
                    "order_id": str(r["order_id"]),
                    "customer": str(r["customer"] or ""),
                    "channel": str(r["channel"] or ""),
                    "due_date": str(r["due_date"] or ""),
                    "qty_cases": round(float(r["qty"] or 0.0), 0),
                    "status": str(r["status"] or ""),
                }
                for r in ord_rows[:5]
            ],
        },
        "supply_and_gap": {
            "has_gap": has_gap,
            "gap_verdict": gap_verdict,
            "net_2w_gap_cases": net_2w_gap,
            "gap_4w_cases": gap_4w,
            "planned_order_qty_cases": planned_order_qty,
            "order_tier": str(net_item.get("order_tier") or "库存充足"),
            "scheduled_14d_wo_cases": scheduled_wo_qty,
            "active_work_order_count": len(wo_rows),
            "active_work_orders": active_wos,
            "shortage_warehouses": shortage_whs,
            "active_alerts": [
                {"severity": a["severity"], "warehouse_name": a["warehouse_name"], "title": a["title"], "gap_qty": a["gap_qty"]}
                for a in sku_alerts[:4]
            ],
        },
        "forecast_model": {
            "selected_model": str(sm.get("selected_model") or "") or None,
            "backtest_wape_pct": float(sm.get("backtest_wape")) if sm.get("backtest_wape") is not None else None,
        },
    }


def _tool_inventory_health_v3(conn: sqlite3.Connection, args: dict[str, Any]) -> dict[str, Any]:
    sku_filter = str(args.get("sku_id") or "").strip().upper()
    wh_raw = str(args.get("warehouse") or "all").strip()
    wh_filter = wh_raw
    if wh_raw and wh_raw.lower() != "all":
        wh_rows = conn.execute("SELECT warehouse_code, warehouse_name, region FROM warehouses").fetchall()
        matched_code = None
        for wr in wh_rows:
            wc = str(wr["warehouse_code"])
            wn = str(wr["warehouse_name"])
            rg = str(wr["region"] or "")
            if wh_raw.upper() == wc.upper() or wh_raw in wn or wn in wh_raw or (rg and wh_raw in rg):
                matched_code = wc
                break
        if matched_code:
            wh_filter = matched_code
        elif any(k in wh_raw for k in ("天津", "华北")):
            wh_filter = "WH-TJ"
        elif any(k in wh_raw for k in ("东莞", "华南")):
            wh_filter = "WH-DG"
        elif any(k in wh_raw for k in ("嘉兴", "华东")):
            wh_filter = "WH-JX"
        elif any(k in wh_raw for k in ("成都", "西南")):
            wh_filter = "WH-CD"
        elif any(k in wh_raw for k in ("武汉", "华中")):
            wh_filter = "WH-WH"
        elif any(k in wh_raw for k in ("沈阳", "东北")):
            wh_filter = "WH-SY"
        else:
            wh_filter = "all"
    h = sop.get_inventory_health_v3(conn, factory=args.get("factory") or "all", warehouse=wh_filter if wh_filter != "all" else "all")
    alerts = h["alerts"]
    if sku_filter:
        alerts = [a for a in alerts if a["sku_id"] == sku_filter]
    # 为每条异常补算默认推荐方案的车次、运费与净收益，确保 AI 回答与前端滑块算账 100% 一致
    enriched_alerts = []
    for a in alerts[:6]:
        tp = a["transfer_plan"]
        tr_q = float(tp["recommended_transfer_qty"])
        pr_q = float(tp["recommended_produce_qty"])
        trucks = int((tr_q + tp["cases_per_truck"] - 1) // max(1.0, tp["cases_per_truck"])) if tr_q > 0 else 0
        freight_wan = round(trucks * tp["freight_per_truck_yuan"] / 10000.0, 2)
        covered = min(float(a["gap_qty"]), tr_q + pr_q)
        saved_margin_wan = round(covered * float(a["unit_margin"]) / 10000.0, 2)
        ot_extra_wan = round(pr_q * float(a["unit_cost"]) * 0.06 / 10000.0, 2)
        net_gain_wan = round(saved_margin_wan - freight_wan - ot_extra_wan, 2)
        donor_rem_days = round(max(0.0, tp["from_on_hand"] - tr_q) / max(0.1, tp["from_daily_demand"]), 1)
        enriched_alerts.append(
            {
                "sku_id": a["sku_id"],
                "sku_name": a["sku_name"],
                "severity": a["severity"],
                "target_warehouse": a["warehouse_name"],
                "gap_qty": a["gap_qty"],
                "donor_warehouse": tp["from_warehouse_name"],
                "max_transfer_qty": tp["max_transfer_qty"],
                "recommended_transfer_qty": tr_q,
                "recommended_produce_qty": pr_q,
                "trucks": trucks,
                "freight_wan": freight_wan,
                "donor_rem_safety_days": donor_rem_days,
                "saved_margin_wan": saved_margin_wan,
                "net_gain_wan": net_gain_wan,
            }
        )
    near_expiry_batches = [
        {
            "sku_id": a["sku_id"],
            "sku_name": a["sku_name"],
            "warehouse_name": a["warehouse_name"],
            "qty_cases": a["gap_qty"],
            "remaining_shelf_life_days": a["min_shelf_life_days"],
            "total_shelf_life_days": a["total_shelf_life_days"],
            "value_wan": a["impact_revenue_wan"],
        }
        for a in h["alerts"]
        if a.get("severity") == "expiry"
    ]
    all_products_summary = [
        {
            "sku_id": p["sku_id"],
            "sku_name": p["sku_name"],
            "category": p["category"],
            "on_hand_cases": p["on_hand"],
            "in_transit_cases": p["in_transit"],
            "safety_stock_cases": p["safety_stock"],
            "dos_days": p["dos_days"],
            "status": p["status"],
        }
        for p in (h.get("products") or [])
        if (not sku_filter or p["sku_id"] == sku_filter)
    ]
    return {
        "warehouses": [
            {
                "code": w["warehouse_code"],
                "name": w["warehouse_name"],
                "role": w["role"],
                "used_cases": w["used_cases"],
                "capacity_cases": w["capacity_cases"],
                "free_cases": w.get("free_cases", max(0, w["capacity_cases"] - w["used_cases"])),
                "saturation_pct": w["saturation_pct"],
                "status": w["status"],
                "top_skus": w.get("top_skus", [])[:4],
            }
            for w in h["warehouses"]
        ],
        "kpis": {
            "total_stock_qty": h["kpis"]["total_stock_qty"],
            "on_hand_qty": h["kpis"]["on_hand_qty"],
            "in_transit_qty": h["kpis"]["in_transit_qty"],
            "total_stock_value_wan": h["kpis"]["total_stock_value_wan"],
            "dos_days": h["kpis"]["dos_days"],
            "near_expiry_count": h["kpis"]["expiry_risk"]["near_expiry_count"],
            "near_expiry_qty": h["kpis"]["expiry_risk"]["near_expiry_qty"],
            "near_expiry_value_wan": h["kpis"]["expiry_risk"]["near_expiry_value_wan"],
            "shelf_life_rule": h["kpis"]["expiry_risk"]["shelf_life_rule"],
            "health_buckets": [(b["label"], b["count"], b["pct"]) for b in h["kpis"]["health_buckets"]],
        },
        "near_expiry_batches": near_expiry_batches,
        "all_products_summary": all_products_summary,
        "transfer_and_alert_plans": enriched_alerts,
    }


def _tool_platform_knowledge(conn: sqlite3.Connection, args: dict[str, Any]) -> dict[str, Any]:
    """权威平台全链路架构、前端指标口径字典与真实 SKU-产线映射。"""
    topic = str(args.get("topic") or "").strip().lower()
    sku_lines = [
        {
            "sku_id": str(r["sku_id"]),
            "sku_name": str(r["sku_name"]),
            "category": str(r["category"] or ""),
            "line_code": str(r["main_line"] or ""),
            "line_name": str(r["line_name"] or r["main_line"] or ""),
        }
        for r in conn.execute(
            """
            SELECT s.sku_id, s.sku_name, s.category, s.main_line, l.line_name
            FROM skus s
            LEFT JOIN production_lines l ON l.line_code = s.main_line
            WHERE s.status != '停产'
            ORDER BY s.sku_id
            """
        ).fetchall()
    ]
    architecture = {
        "platform": "MTS 智能产销决策平台 V3.0（食品饮料行业企业：东莞鼎峰食品有限公司）",
        "structure": "4 大核心工作台 + 1 个全站平行推演态 + 1 个配置与排障中心（扁平四页签）（4+1+1）",
        "workbenches": [
            {
                "name": "1. 经营总览 (/)",
                "role": "全局指挥驾驶舱：监控未来 8 周毛利、现货交付率 Fill Rate、全网总库存与 DOS、近 4 周预测准确度，以及 12 周产销平衡与库存走势大盘；识别产能缺口/需求峰值后可一键拉起全站平行推演。",
            },
            {
                "name": "2. 销售预测 (/demand)",
                "role": "需求共识起点：4 级 Middle-Out 树（集团→品类→SPU→分仓 SKU）、12 周预测曲线、S&OP 共识矩阵与 Demand Building Blocks 严格闭合公式；输出最终共识需求与实单冲减 GR_t 给库存与排产。",
            },
            {
                "name": "3. 库存健康 (/sop)",
                "role": "产销承上启下层：含「成品库存与分仓调拨」（全网 6 仓水位对比、跨仓调拨+紧急补产实时算账，支持单仓 N=1 自动降级）与「原材料齐套与保供」（缺料预警、在途 PO ETA、已审批替代料一键启用/撤销）；输出补产建议与齐套状态给排产。",
            },
            {
                "name": "4. 智能排产 MPS/APS (/aps)",
                "role": "车间执行落地点：14 天双区甘特图（D1–D3 硬冻结区 + D4–D14 弹性排程区）、换线与食品 CIP 深度清洗可视化、缺料拦截校验与 MES 影子下发（Shadow Mode）。",
            },
        ],
        "cross_page_linkage": "销售预测（共识需求 GR_t） → 库存健康（算净缺口、跨仓调拨、原料齐套与替代料） → 智能排产（有限产能 14 天排程与冻结派工） → 经营总览（实时汇总毛利/交付率/库存/产销平衡闭环）；任意页面触发「全站平行推演态」都会跨 4 页同步对比 Diff，审核签发统一变更单（CR-...）后才生效。",
        "governance": "右上角 ⚙️ 配置与排障中心（扁平四页签）：企业管理员层（三速时钟参数、每日 ERP-WMS 对账与 0.5% 熔断、脏数据隔离、模型配置）+ 运维排障层（双血缘 Trace 瀑布与原地重放）。",
    }
    glossary = {
        "有效产能": {
            "definition": "产线在扣除合理换线/食品 CIP 清洗损耗与计划设备检修后，实际可用于正常生产的净产能上限。",
            "formula": "有效产能 = 设计最大产能 − 换线/CIP 清洗损耗 − 计划设备检修耗时",
            "difference_from_design_capacity": "设计最大产能是理论满负荷上限（未扣换线与检修）；有效产能是真实可排产上限，当周预测需求超过有效产能时，经营总览主图即标记「产能缺口」。",
        },
        "预测准确度与WAPE": {
            "definition": "预测准确度与 WAPE（加权绝对百分比误差）互为补数，均基于近 4 周滚动历史回测计算。",
            "formula": "预测准确度 = 100% − WAPE；WAPE = Σ|实际销量 − 预测销量| / Σ实际销量",
            "example": "WAPE 4.8% 对应预测准确度 95.2%（100% - 4.8%）；Bias > 0 表示预测偏高，Bias < 0 表示预测偏低。",
        },
        "Demand Building Blocks": {
            "definition": "需求预测白盒拆解的严格闭合加法公式。",
            "formula": "共识预测 = 基础自然需求 + 季节性增量 + 已确认商业活动净增量 − 促后透支回落",
        },
        "实单冲减": {
            "definition": "中时钟（计划层）防止预测与真实客户订单重复计算的标准公式。",
            "formula": "总需求 GR_t = max(共识预测 F_t, 已接实单 O_t)",
        },
        "库存5色健康度与食品临期": {
            "definition": "按覆盖天数与效期将库存划分为 5 色：健康适中、偏低预警、缺货断档、积压超储、临期呆滞；食品饮料行业剩余保质期 < 1/3 即触发临期预警。",
            "single_warehouse_degradation": "多仓表 warehouses[] 当前按中型制造工厂规模默认覆盖 6 仓（华南东莞总仓/华东嘉兴中转仓/华北天津分仓/成都西南仓/武汉华中仓/沈阳东北仓）；当企业仅 1 仓（N=1）时前端自动隐藏跨仓调拨与干线运费，平滑降级为单仓安全库存 + 紧急补产/促销清仓建议。",
        },
        "三速时钟与风控护栏": {
            "slow_clock": "慢时钟（策略层）：安全库存 ±15% 死区防抖，死区内微小波动不触发补产重排报警。",
            "medium_clock": "中时钟（计划层）：周度实单冲减 GR_t = max(F_t, O_t)。",
            "fast_clock": "快时钟（执行层）：前 3 天（D1–D3）硬冻结区禁止直接改排（须走全站平行推演紧急插单审批）；每日 ERP-WMS 账实对账差异超 0.5% 触发熔断；Shadow Mode 影子下发只预览不写正式 MES 派工。",
        },
    }

    if topic:
        matched_glossary = {
            k: v for k, v in glossary.items()
            if topic in k.lower() or topic in json.dumps(v, ensure_ascii=False).lower()
        }
    else:
        matched_glossary = glossary

    wh_list = [
        f"{r['warehouse_name']} ({r['warehouse_code']})"
        for r in conn.execute("SELECT warehouse_code, warehouse_name FROM warehouses ORDER BY warehouse_code").fetchall()
    ] or ["华南东莞总仓 (WH-DG)", "华东嘉兴中转仓 (WH-JX)", "华北天津分仓 (WH-TJ)", "成都西南仓 (WH-CD)", "武汉华中仓 (WH-WH)", "沈阳东北仓 (WH-SY)"]

    return {
        "architecture": architecture,
        "glossary": matched_glossary or glossary,
        "sku_line_mapping": sku_lines,
        "warehouses": wh_list,
    }


def _tool_audit_preschedule_data(conn: sqlite3.Connection, args: dict[str, Any]) -> dict[str, Any]:
    """排产前确定性脏数据排雷（0 幻觉）：扫描 SKU×产线速率、多工序路线、临期库存污染、缺料 ETA 与高负荷产线。"""
    fac = str(args.get("factory") or "all")
    issues: list[dict[str, Any]] = []

    # 1. 检查缺少独立速率的活跃 SKU
    active_skus = [dict(r) for r in conn.execute("SELECT sku_id, sku_name, main_line FROM skus WHERE status != '停产'").fetchall()]
    rated_pairs = {(str(r["sku_id"]), str(r["line_code"])) for r in conn.execute("SELECT sku_id, line_code FROM sku_line_rates").fetchall()}
    missing_rates = [s for s in active_skus if (s["sku_id"], s["main_line"]) not in rated_pairs]
    if missing_rates:
        issues.append({
            "severity": "warn",
            "category": "主数据速率缺失",
            "count": len(missing_rates),
            "detail": f"{len(missing_rates)} 个 SKU 尚未维护主产线独立工艺节拍：" + "、".join(s["sku_id"] for s in missing_rates[:4]),
            "route": "/aps",
        })

    # 2. 检查脏数据隔离区未处置记录
    q_rows = conn.execute("SELECT item_id, entity, issue FROM gov_quarantine WHERE status = '待处置'").fetchall()
    if q_rows:
        issues.append({
            "severity": "risk",
            "category": "脏数据隔离待处置",
            "count": len(q_rows),
            "detail": "；".join(f"{r['entity']}({r['issue']})" for r in q_rows[:3]),
            "route": "/config",
        })

    # 3. 检查临期风险批次
    inv = sop.get_inventory_health_v3(conn, factory=fac)
    exp_cnt = int(inv["kpis"]["expiry_risk"]["near_expiry_count"] or 0)
    exp_qty = float(inv["kpis"]["expiry_risk"]["near_expiry_qty"] or 0.0)
    if exp_cnt > 0:
        issues.append({
            "severity": "warn",
            "category": "临期批次效期风险",
            "count": exp_cnt,
            "detail": f"{exp_cnt} 批成品（共 {exp_qty:,.0f} 箱）低于商超保质期允收红线，净需求已自动剔除",
            "route": "/sop?tab=expiry",
        })

    # 4. 检查缺料拦截工单与缺失 ETA
    mat = sop.get_materials_v3(conn, factory=fac)
    blk_cnt = int(mat["kpis"]["blocked_wo_count"] or 0)
    if blk_cnt > 0:
        issues.append({
            "severity": "risk",
            "category": "齐套门禁拦截工单",
            "count": blk_cnt,
            "detail": f"未来 14 天共 {blk_cnt} 张工单因包材/原料缺口拦截，可前往启用已审批替代料或催采提前 ETA",
            "route": "/sop?tab=materials",
        })

    # 5. 检查排程瓶颈与设备故障
    ov = aps.get_aps_overview(conn, factory=fac, horizon_days=14)
    hot_lines = [l for l in ov["active_plan"]["line_summary"] if float(l.get("load_pct") or 0) >= 85.0]
    if hot_lines:
        issues.append({
            "severity": "warn",
            "category": "高负荷瓶颈产线",
            "count": len(hot_lines),
            "detail": "；".join(f"{l['line_name']} ({l['load_pct']}%)" for l in hot_lines[:3]),
            "route": "/aps",
        })

    return {
        "total_issues": len(issues),
        "risk_count": sum(1 for x in issues if x["severity"] == "risk"),
        "warn_count": sum(1 for x in issues if x["severity"] == "warn"),
        "active_sku_count": len(active_skus),
        "sku_rates_configured": len(rated_pairs),
        "issues": issues,
        "ready_for_scheduling": sum(1 for x in issues if x["severity"] == "risk") == 0,
    }


def _tool_detect_implicit_rules(conn: sqlite3.Connection, args: dict[str, Any]) -> dict[str, Any]:
    """从排产员历史手工拖拽、改线、调班与检修调整记录中挖掘高频隐性约束，建议沉淀为正式规则。"""
    logs = [
        dict(r)
        for r in conn.execute(
            """
            SELECT action_type, target_obj, before_val, after_val, actor, logged_at
            FROM audit_logs
            WHERE action_type IN ('甘特图拖拽调产', '工单微调', '调整SKU工艺节拍', '按日调整产线班次与加班', '删除设备检修窗口')
            ORDER BY id DESC
            LIMIT 40
            """
        ).fetchall()
    ]
    from collections import Counter

    line_moves = Counter()
    action_counts = Counter()
    for lg in logs:
        act = str(lg["action_type"] or "")
        action_counts[act] += 1
        m = re.search(r"(L\d+).*?(L\d+)", f"{lg['before_val']} -> {lg['after_val']}")
        if m and m.group(1) != m.group(2):
            line_moves[(m.group(1), m.group(2))] += 1

    suggestions: list[dict[str, Any]] = []
    for (src, dst), cnt in line_moves.most_common(3):
        suggestions.append({
            "rule_type": "preferred_reroute",
            "title": f"高频跨线规律：{src} → {dst}（累计手工改线 {cnt} 次）",
            "suggested_rule": f"当 {src} 负荷超 90% 时，自动将可兼容弹性工单优先路由至 {dst}",
            "evidence_count": cnt,
            "route": "/config?tab=rules",
        })
    if not suggestions:
        suggestions.append({
            "rule_type": "baseline_observation",
            "title": "排产操作习惯基线监测中",
            "suggested_rule": "建议在计划与排程规则开启「负载均衡优先」选线策略，并保留 D1–D3 硬冻结与 45m 过敏原 CIP 清洗规则；后续手工高频拖拽超过 2 次将自动提示沉淀为硬规则。",
            "evidence_count": len(logs),
            "route": "/config?tab=rules",
        })
    return {
        "scanned_manual_actions": len(logs),
        "action_breakdown": dict(action_counts),
        "candidate_rules": suggestions,
    }


def _tool_preview_event_sandbox(conn: sqlite3.Connection, args: dict[str, Any]) -> dict[str, Any]:
    """在隔离沙箱中为突发事件演算 3 套可执行候选方案（只读预览，生成后自动清理临时会话不污染库）。"""
    from backend.app.services import sandbox_engine

    ev_text = str(args.get("event_text") or "").strip()
    fac = str(args.get("factory") or "all")
    res = sandbox_engine.start_event_sandbox(conn, event_text=ev_text, factory=fac, actor="AI 助手试算")
    if res.get("needs_clarification"):
        return res
    sid = res["session_id"]
    sandbox_engine.discard_sandbox(conn, sid)
    return {
        "event_text": ev_text,
        "event_meta": res.get("event_meta") or {},
        "formal_kpis": res["comparison"]["formal"],
        "candidates": [
            {
                "candidate_id": c["candidate_id"],
                "title": c["title"],
                "strategy_tag": c["strategy_tag"],
                "recommended": c["recommended"],
                "otd_pct": c["kpis"]["otd_pct"],
                "max_line_load_pct": c["kpis"]["max_line_load_pct"],
                "extra_cost_yuan": c["delta"]["extra_cost_yuan"],
                "net_profit_delta_wan": c["delta"]["net_profit_delta_wan"],
                "wo_changes": f"新增 {c['wo_diff']['added_count']} 单 / 调整 {c['wo_diff']['modified_count']} 单",
                "conflicts": len(c["conflict_alerts"]),
            }
            for c in (res.get("candidates") or [])
        ],
    }


def _tool_governance_center_v3(conn: sqlite3.Connection, args: dict[str, Any]) -> dict[str, Any]:
    gov = governance_center.get_governance_center(conn)
    clocks = planning_clocks.get_clock_policies(conn)
    recon = gov.get("reconciliation", {})
    hist = recon.get("history") or []
    quar = gov.get("quarantine", {})
    return {
        "reconciliation_today": recon.get("today"),
        "reconciliation_yesterday": hist[-2] if len(hist) >= 2 else (hist[-1] if hist else None),
        "reconciliation_recent_3d": hist[-3:],
        "breaker_threshold_pct": recon.get("threshold_pct", 0.5),
        "breach_days": recon.get("breach_days", 0),
        "last_breach_date": recon.get("last_breach_date", ""),
        "max_diff_pct": recon.get("max_diff_pct", 0.0),
        "quarantine_summary": {
            "pending_count": quar.get("pending_count"),
            "resolved_count": quar.get("resolved_count"),
            "sample_items": (quar.get("items") or [])[:4],
        },
        "clocks": clocks,
        "flags": gov.get("flags"),
    }


def _tool_aps_overview(conn: sqlite3.Connection, args: dict[str, Any]) -> dict[str, Any]:
    aps.ensure_aps_v3_seeded(conn)
    ov = aps.get_aps_overview(
        conn,
        factory=args.get("factory") or "all",
        plan_id=args.get("plan_id") or "方案C",
        horizon_days=14,
    )
    ap = ov["active_plan"]
    lines = ap.get("line_summary") or []
    bottleneck = max(lines, key=lambda x: float(x.get("load_pct") or 0.0)) if lines else None
    setup_h = round(float(ap.get("setup_hours") or 0.0), 1)
    cip_h = round(float(ap.get("cip_hours") or 0.0), 1)
    all_items = ap.get("items") or []
    abnormal_work_orders = [
        {
            "mo_id": x["mo_id"],
            "sku_id": x["sku_id"],
            "sku_name": x["sku_name"],
            "line_code": x["line_code"],
            "line_name": x["line_name"],
            "plan_qty_cases": x["plan_qty"],
            "status": x["status"],
            "kitting_status": x["kitting_status"],
            "on_time": x.get("on_time"),
            "start_date": x.get("start_date") or "",
            "end_date": x.get("end_date") or "",
            "due_date": x.get("due_date") or "",
            "is_frozen": bool(x.get("is_frozen")),
            "root_cause_type": x.get("root_cause_type") or "",
            "root_cause_detail": x.get("root_cause_detail") or "",
        }
        for x in all_items
        if x.get("status") in ("缺料待排", "排不下") or x.get("on_time") is False or x.get("check_status") == "red"
    ]
    frozen_work_orders = [
        {
            "mo_id": x["mo_id"],
            "sku_id": x["sku_id"],
            "sku_name": x["sku_name"],
            "line_code": x["line_code"],
            "start_date": x.get("start_date") or "",
            "due_date": x.get("due_date") or "",
        }
        for x in all_items
        if bool(x.get("is_frozen")) or (x.get("start_day") is not None and int(x["start_day"]) < int(ov.get("freeze_days") or 3))
    ]
    active_downtimes = [
        {
            "id": d.get("id"),
            "line_code": d.get("line_code"),
            "down_type": d.get("down_type"),
            "start_date": str(d.get("start_date") or "")[:10],
            "impact_h": d.get("impact_h"),
            "reason": d.get("reason"),
        }
        for d in (ov.get("downtime_events") or [])
        if str(d.get("start_date") or "")[:10] <= str(ov.get("plan_week") or "")[-10:]
    ]
    return {
        "plan_week": ov["plan_week"],
        "horizon_days": ov["horizon_days"],
        "freeze_days": ov.get("freeze_days", 3),
        "shadow_mode": ov.get("shadow_mode", False),
        "selected_plan_id": ov["selected_plan_id"],
        "otd_pct": ap["otd_pct"],
        "load_pct": ap["load_pct"],
        "overtime_cost_yuan": ap.get("overtime_cost", 0.0),
        "total_jobs": ap["total_jobs"],
        "shortage_jobs": ap.get("shortage_jobs", 0),
        "late_jobs": ap["late_jobs"],
        "overflow_jobs": ap.get("overflow_jobs", 0),
        "setup_hours": setup_h,
        "cip_hours": cip_h,
        "total_setup_and_cip_hours": round(setup_h + cip_h, 1),
        "bottleneck_line": bottleneck,
        "line_summary": lines,
        "downtime_events": active_downtimes,
        "abnormal_work_orders": abnormal_work_orders,
        "frozen_work_orders": frozen_work_orders[:12],
        "plans_comparison": ov.get("plans_comparison", []),
        "ai_recommendations": ov.get("ai_recommendations", []),
        "conflicts": ov["conflicts"][:12],
    }


def _tool_simulate_urgent(conn: sqlite3.Connection, args: dict[str, Any]) -> dict[str, Any]:
    return aps.simulate_urgent_order(
        conn,
        sku_id=str(args.get("sku_id") or "SKU-1002"),
        qty=float(args.get("qty") or 800),
        due_date=str(args.get("due_date") or "2026-12-11"),
    )


def _tool_execution_overview(conn: sqlite3.Connection, args: dict[str, Any]) -> dict[str, Any]:
    ov = execution.get_execution_overview(conn, factory=args.get("factory") or "all")
    return {
        "kpis": ov["kpis"],
        "line_performance": ov["line_performance"],
        "causes": ov["causes"],
    }


def _tool_reviews_and_kb(conn: sqlite3.Connection, args: dict[str, Any]) -> dict[str, Any]:
    ov = governance.get_ops_overview(conn)
    pending = [t for t in ov["todos"] if t["status"] == "待审核"]
    return {
        "active_batch_id": ov["active_batch_id"],
        "pending_review_count": ov["pending_review_count"],
        "pending_todos": pending[:8],
        "knowledge_rules_count": len(ov["knowledge_rules"]),
        "sample_rules": ov["knowledge_rules"][:6],
    }


def _tool_sku_profile(conn: sqlite3.Connection, args: dict[str, Any]) -> dict[str, Any]:
    sku_id = str(args.get("sku_id") or "SKU-1002")
    prof = profiles.get_profile(conn, sku_id)
    if prof is None:
        return {"error": f"SKU {sku_id} 暂无画像档案"}
    return {
        "profile_id": prof["profile_id"],
        "profile_version": prof["profile_version"],
        "review_status": prof["review_status"],
        "archive_notice": prof["archive_notice"],
        "facts": prof["facts"],
        "tags": prof["tags"],
        "ai_summary": prof["ai_summary"],
        "risk_explanation": prof["risk_explanation"],
        "revisions_count": len(prof["revisions"]),
    }


def _tool_export_report(conn: sqlite3.Connection, args: dict[str, Any]) -> dict[str, Any]:
    rtype = str(args.get("report_type") or "forecast")
    _path, fname = exporter.export_report(conn, rtype, factory=args.get("factory") or "all")
    return {
        "report_type": rtype,
        "filename": fname,
        "download_url": f"/api/v1/ops/exports/{rtype}",
    }


def _tool_entity_graph(conn: sqlite3.Connection, args: dict[str, Any]) -> dict[str, Any]:
    return graph.query_entity_graph(
        conn,
        entity_type=str(args.get("entity_type") or "sku"),
        entity_id=str(args.get("entity_id") or "SKU-1002"),
        version=args.get("version"),
    )


def _tool_flexible_metrics(conn: sqlite3.Connection, args: dict[str, Any]) -> dict[str, Any]:
    return graph.query_flexible_metrics(
        conn,
        metric=str(args.get("metric") or "sku_forecast_series"),
        sku_id=args.get("sku_id"),
        month=args.get("month"),
        category=args.get("category"),
        factory=str(args.get("factory") or "all"),
        version=args.get("version"),
    )


def _tool_profile_scenario_draft(conn: sqlite3.Connection, args: dict[str, Any]) -> dict[str, Any]:
    return profiles.generate_special_scenario_draft(
        conn,
        sku_id=str(args.get("sku_id") or "SKU-1012"),
        scenario_type=str(args.get("scenario_type") or "cold_start"),
        prompt_hint=str(args.get("prompt_hint") or ""),
        weeks=int(args.get("weeks") or 4),
        version=args.get("version"),
    )


def _tool_preview_mps(conn: sqlite3.Connection, args: dict[str, Any]) -> dict[str, Any]:
    res = sop.preview_mps_work_orders(
        conn,
        version=args.get("version"),
        factory=str(args.get("factory") or "all"),
        horizon_weeks=int(args.get("horizon_weeks") or 1),
    )
    return {
        **res,
        "chart_spec": {
            "type": "bar",
            "title": f"MPS 净需求建议补产工单（{res['version']} · 未来 {len(res['target_weeks'])} 周）",
            "xKey": "sku_id",
            "unit": "箱",
            "series": [
                {"key": "net_gap", "name": "净需求缺口", "color": "#d97706"},
                {"key": "suggested_qty", "name": "建议补产工单", "color": "#2563eb"},
            ],
            "data": [
                {"sku_id": it["sku_id"], "net_gap": it["net_gap"], "suggested_qty": it["suggested_qty"]}
                for it in res["items"][:8]
            ],
        },
        "whitebox_evidence": [
            "净需求公式：建议补产 = 向上取整50(max(0, 预测周需求 + 安全库存 - 成品在库 - 在途 - 已有本周工单))",
            f"覆盖周次：{', '.join(res['target_weeks'])} · 预计交期 {res['due_date']} · 实时联动 BOM 齐套检查",
        ],
    }


def _tool_data_readiness(conn: sqlite3.Connection, args: dict[str, Any]) -> dict[str, Any]:
    return ingestion.get_data_readiness(conn)


def _tool_cleaning_diagnosis(conn: sqlite3.Connection, args: dict[str, Any]) -> dict[str, Any]:
    return cleaning_orchestrator.run_ai_cleaning_diagnosis(
        conn,
        playbook_id=args.get("playbook_id") or None,
        user_intent=str(args.get("user_intent") or ""),
        auto_execute=False,
        actor="AI 助手",
    )


def _tool_screen_factors(conn: sqlite3.Connection, args: dict[str, Any]) -> dict[str, Any]:
    """AI 对话调用时默认只做只读因子体检预览，真正重算写库由用户点击 action_draft 确认。"""
    studio = factor_studio.get_factor_studio(conn)
    factors = studio.get("factors") or []
    active_f = [f for f in factors if f.get("status") == "已采纳"]
    cand_f = [f for f in factors if f.get("status") != "已采纳"]
    return {
        "preview_only": True,
        "total_factors": len(factors),
        "adopted_count": len(active_f),
        "candidate_count": len(cand_f),
        "top_factors": [
            {"factor_name": f.get("factor_name"), "status": f.get("status"), "correlation": f.get("correlation")}
            for f in factors[:8]
        ],
        "action_draft": {
            "kind": "factor_screen",
            "title": f"执行全品类因子自动衍生与统计筛选（当前 {len(active_f)} 个已采纳 / {len(cand_f)} 个候选）",
            "button_label": "确认执行因子重算并写入贡献表",
            "method": "POST",
            "endpoint": "/factors/auto-screen",
            "payload": {"recompute_contributions": True},
            "rationale": "AI 严禁在对话中静默改写因子权重表，需由数据管理员或计划主管点击确认后落库",
        },
    }


def _tool_auto_plan(conn: sqlite3.Connection, args: dict[str, Any]) -> dict[str, Any]:
    """AI 对话调用时只做全链路就绪度与自治策略预检，真正触发全链路跑批由用户点击确认。"""
    fac = str(args.get("factory") or "all")
    policy = autonomy_and_docs.get_autonomy_policy(conn)
    readiness = ingestion.get_data_readiness(conn)
    return {
        "preview_only": True,
        "factory": fac,
        "autonomy_mode": policy["autonomy_mode"],
        "mode_label": policy["mode_label"],
        "readiness_score_pct": readiness["score_pct"],
        "ready_domains": f"{readiness['ready_count']}/{readiness['total_domains']}",
        "action_draft": {
            "kind": "auto_plan_run",
            "title": f"启动全链路智能计划（{policy['mode_label']} · 工厂={fac}）",
            "button_label": "确认启动全链路一键计划",
            "method": "POST",
            "endpoint": "/ops/auto-plan/run",
            "payload": {"factory": fac, "trigger_source": "AI助手确认触发"},
            "rationale": "将按当前自治策略顺序执行：12步清洗 → 因子筛选 → 高精度预测 → 有限排产（全流程自动留快照可回滚）",
        },
    }


def _tool_proactive_packs(conn: sqlite3.Connection, args: dict[str, Any]) -> dict[str, Any]:
    return proactive.scan_proactive_decision_packs(conn, factory=str(args.get("factory") or "all"))


def _tool_order_feasibility(conn: sqlite3.Connection, args: dict[str, Any]) -> dict[str, Any]:
    return order_feasibility.evaluate_order_feasibility(
        conn,
        raw_text=str(args.get("raw_text") or ""),
        sku_id_override=args.get("sku_id"),
        qty_override=float(args["qty"]) if args.get("qty") else None,
        due_date_override=args.get("due_date"),
    )


def _tool_sop_briefing(conn: sqlite3.Connection, args: dict[str, Any]) -> dict[str, Any]:
    fm = str(args.get("focus_month") or "").strip() or None
    return sop_briefing.generate_sop_briefing(
        conn,
        factory=str(args.get("factory") or "all"),
        focus_month=fm,
    )


def _tool_root_cause(conn: sqlite3.Connection, args: dict[str, Any]) -> dict[str, Any]:
    return root_cause.audit_plan_distortion(conn, factory=str(args.get("factory") or "all"))


def _tool_exec_sandbox(conn: sqlite3.Connection, args: dict[str, Any]) -> dict[str, Any]:
    return executive_sandbox.run_executive_sandbox(
        conn,
        demand_growth_pct=float(args.get("demand_growth_pct") or 0.0),
        target_category=str(args.get("target_category") or "all"),
        extra_shift_lines=list(args.get("extra_shift_lines") or []),
        drop_tail_skus=int(args.get("drop_tail_skus") or 0),
        outsource_ratio_pct=float(args.get("outsource_ratio_pct") or 0.0),
        factory=str(args.get("factory") or "all"),
    )


def _tool_hybrid_search(conn: sqlite3.Connection, args: dict[str, Any]) -> dict[str, Any]:
    return retrieval.hybrid_search(
        conn,
        query=str(args.get("query") or ""),
        domains=list(args["domains"]) if args.get("domains") else None,
        top_k=int(args.get("top_k") or 6),
    )


def _tool_run_demand_orchestration(conn: sqlite3.Connection, args: dict[str, Any]) -> dict[str, Any]:
    draft = demand_orchestrator.run_ai_demand_orchestration(
        conn,
        playbook_id=args.get("playbook_id") or None,
        user_intent=str(args.get("user_intent") or ""),
        factory=str(args.get("factory") or "all"),
        actor="AI 预测编排助手",
    )
    sd = draft["shadow_diff"]
    rs = draft["result_summary"]
    return {
        "draft_id": draft["draft_id"],
        "version_no": draft["version_no"],
        "status": draft["status"],
        "playbook_name": draft["playbook_name"],
        "matched_rules": draft["matched_rules"],
        "trace": draft["trace"],
        "shadow_diff": sd,
        "chart_spec": {
            "type": "line",
            "title": f"AI 预测草案 {draft['draft_id']} 概率分位数（P10 / P50 / P90）",
            "xKey": "week",
            "unit": "箱",
            "series": [
                {"key": "p10", "name": "P10 下界", "color": "#94a3b8", "dashed": True},
                {"key": "p50", "name": "P50 主预测", "color": "#2563eb"},
                {"key": "p90", "name": "P90 风险上界", "color": "#d97706", "dashed": True},
            ],
            "data": [
                {"week": w["week_start"][5:], "p10": w["p10_qty"], "p50": w["p50_qty"], "p90": w["p90_qty"]}
                for w in (rs.get("weekly_band_series") or [])[:12]
            ],
        },
        "whitebox_evidence": [
            f"草案编号：{draft['draft_id']} (v{draft['version_no']}) · 状态：{draft['status']}（未覆盖线上基线）",
            f"核心 WAPE：{sd['wape_after']}%（较 {sd['baseline_version']} {sd['wape_delta']:+.1f}%）· 断货还原 {sd['uncensored_weeks']} 周",
            f"层级调和：{sd['reconciled_categories']} 个品类 · 12 周 P10~P90 区间 {sd['total_12w_p10']:,.0f} ~ {sd['total_12w_p90']:,.0f} 箱",
        ],
    }


def _tool_run_aps_orchestration(conn: sqlite3.Connection, args: dict[str, Any]) -> dict[str, Any]:
    draft = aps_orchestrator.run_ai_aps_orchestration(
        conn,
        playbook_id=args.get("playbook_id") or None,
        user_intent=str(args.get("user_intent") or ""),
        factory=str(args.get("factory") or "all"),
        actor="AI 编排助手",
    )
    rp = draft["result_plan"]
    sd = draft["shadow_diff"]
    return {
        "draft_id": draft["draft_id"],
        "version_no": draft["version_no"],
        "status": draft["status"],
        "playbook_name": draft["playbook_name"],
        "user_intent": draft["user_intent"],
        "ai_mode": draft["ai_mode"],
        "matched_rules": draft["matched_rules"],
        "trace": draft["trace"],
        "shadow_diff": sd,
        "summary": {
            "otd_pct": rp["otd_pct"],
            "setup_hours": rp["setup_hours"],
            "cip_hours": rp["cip_hours"],
            "overtime_cost": rp["overtime_cost"],
            "overflow_jobs": rp["overflow_jobs"],
            "shortage_jobs": rp["shortage_jobs"],
            "load_pct": rp["load_pct"],
        },
        "chart_spec": {
            "type": "bar",
            "title": f"AI 排产草案 {draft['draft_id']} vs 基线 {sd['baseline_plan_id']} 影子对比",
            "xKey": "metric",
            "unit": "",
            "series": [
                {"key": "before", "name": f"当前基线({sd['baseline_plan_id']})", "color": "#94a3b8"},
                {"key": "after", "name": f"草案 v{draft['version_no']}", "color": "#2563eb"},
            ],
            "data": [
                {"metric": "准时率(%)", "before": sd["otd_pct_before"], "after": sd["otd_pct_after"]},
                {"metric": "平均负荷(%)", "before": sd["load_pct_before"], "after": sd["load_pct_after"]},
                {"metric": "换线/CIP(h)", "before": sd["setup_hours_before"], "after": sd["setup_hours_after"]},
            ],
        },
        "whitebox_evidence": [
            f"草案编号：{draft['draft_id']} (v{draft['version_no']}) · 状态：{draft['status']}（需人工审核后生效）",
            f"命中知识库规则：{', '.join(r['rule_id'] for r in draft['matched_rules']) or 'KB-010/KB-014'}",
            f"求解器：有限产能确定性算子求解（CIP 深度清洗 {rp['cip_hours']}h，加班成本 ¥{rp['overtime_cost']:,.0f}）",
        ],
    }


TOOLS: dict[str, AgentTool] = {
    t.name: t
    for t in (
        AgentTool(
            name="get_cockpit_summary",
            description="获取管理层驾驶舱全局 KPI、工厂负荷、Top 风险与今日行动建议",
            parameters={"type": "object", "properties": {"factory": {"type": "string", "description": "all/DG/FS"}}},
            handler=_tool_cockpit,
        ),
        AgentTool(
            name="query_sku_forecast",
            description="查询指定 SKU 的三层预测（基线+因子+已采纳事件）、因子瀑布、模型择优 WAPE/FVA 与事件数",
            parameters={"type": "object", "properties": {"sku_id": {"type": "string", "description": "例如 SKU-1002"}}, "required": ["sku_id"]},
            handler=_tool_sku_forecast,
        ),
        AgentTool(
            name="draft_demand_event",
            description="根据业务事件自然语言描述，为指定 SKU 生成各周调整建议草稿（仅起草不生效，需人工采纳）",
            parameters={
                "type": "object",
                "properties": {
                    "sku_id": {"type": "string"},
                    "reason": {"type": "string", "description": "业务原因描述"},
                    "weeks": {"type": "integer", "default": 4},
                },
                "required": ["sku_id", "reason"],
            },
            handler=_tool_draft_event,
        ),
        AgentTool(
            name="query_sop_balance",
            description="查询 S&OP 月度供需平衡、品类/产线 RCCP 缺口与 S0-S3 场景对比",
            parameters={"type": "object", "properties": {"factory": {"type": "string"}, "focus_month": {"type": "string", "default": "2027-01"}}},
            handler=_tool_sop_overview,
        ),
        AgentTool(
            name="query_materials_kitting",
            description="查询 BOM 展开后的缺料清单、齐套异常工单与低库存覆盖成品 SKU",
            parameters={"type": "object", "properties": {"factory": {"type": "string"}}},
            handler=_tool_materials_kitting,
        ),
        AgentTool(
            name="query_aps_schedule",
            description="查询 APS 方案 A/B/C 排产对比（OTD/负荷/换线/加班成本）、冲突清单与插单记录",
            parameters={"type": "object", "properties": {"factory": {"type": "string"}, "plan_id": {"type": "string"}}},
            handler=_tool_aps_overview,
        ),
        AgentTool(
            name="simulate_urgent_order",
            description="对急单/插单执行 What-if 影响模拟（不改原排程），输出工时缺口与 W1拆批/W2整单/W3外协评估",
            parameters={
                "type": "object",
                "properties": {
                    "sku_id": {"type": "string"},
                    "qty": {"type": "number"},
                    "due_date": {"type": "string", "description": "YYYY-MM-DD"},
                },
                "required": ["sku_id", "qty", "due_date"],
            },
            handler=_tool_simulate_urgent,
        ),
        AgentTool(
            name="query_execution_report",
            description="查询上周工单报工达成率、产线偏差工时与设备/物料/工艺归因",
            parameters={"type": "object", "properties": {"factory": {"type": "string"}}},
            handler=_tool_execution_overview,
        ),
        AgentTool(
            name="query_reviews_and_kb",
            description="查询待审核异常待办列表与规则知识库摘要",
            parameters={"type": "object", "properties": {}},
            handler=_tool_reviews_and_kb,
        ),
        AgentTool(
            name="query_sku_profile",
            description="查询指定 SKU 的画像档案（含档案室状态 unseen/seen/verified、确定性事实与修订数）",
            parameters={"type": "object", "properties": {"sku_id": {"type": "string"}}, "required": ["sku_id"]},
            handler=_tool_sku_profile,
        ),
        AgentTool(
            side_effect="draft", name="export_excel_report",
            description="生成指定业务域的真实 Excel 报表文件并返回下载链接（forecast/sop/aps/execution）",
            parameters={
                "type": "object",
                "properties": {
                    "report_type": {"type": "string", "enum": ["forecast", "sop", "aps", "execution"]},
                    "factory": {"type": "string"},
                },
                "required": ["report_type"],
            },
            handler=_tool_export_report,
        ),
        AgentTool(
            name="query_entity_graph",
            description="在关系型网状数据中台中双向穿透查询实体上下游影响链（支持 sku/material/line/work_order/factory）",
            parameters={
                "type": "object",
                "properties": {
                    "entity_type": {"type": "string", "enum": ["sku", "material", "line", "work_order", "factory"]},
                    "entity_id": {"type": "string", "description": "如 SKU-1002 / M-003 / L4 / MO-2612-006"},
                },
                "required": ["entity_type", "entity_id"],
            },
            handler=_tool_entity_graph,
        ),
        AgentTool(
            name="query_flexible_metrics",
            description="灵活查询看板上有或没有的任意维度中台指标并返回动态图表 specs（sku_forecast_series/category_monthly_demand/channel_demand_breakdown/inventory_coverage_rank）",
            parameters={
                "type": "object",
                "properties": {
                    "metric": {
                        "type": "string",
                        "enum": ["sku_forecast_series", "category_monthly_demand", "channel_demand_breakdown", "inventory_coverage_rank"],
                    },
                    "sku_id": {"type": "string"},
                    "month": {"type": "string", "description": "如 2026-12 / 2027-01 / 2027-02"},
                    "category": {"type": "string"},
                    "factory": {"type": "string"},
                },
                "required": ["metric"],
            },
            handler=_tool_flexible_metrics,
        ),
        AgentTool(
            name="draft_profile_scenario",
            description="基于 SKU 画像与类比品，为新品冷启动(cold_start)/极端促销(promo_spike)/缺料权衡(shortage_tradeoff)生成带依据与图表的数值草案（人工确认后生效）",
            parameters={
                "type": "object",
                "properties": {
                    "sku_id": {"type": "string"},
                    "scenario_type": {"type": "string", "enum": ["cold_start", "promo_spike", "shortage_tradeoff"]},
                    "prompt_hint": {"type": "string"},
                    "weeks": {"type": "integer", "default": 4},
                },
                "required": ["sku_id", "scenario_type"],
            },
            handler=_tool_profile_scenario_draft,
        ),
        AgentTool(
            name="preview_mps_work_orders",
            description="根据当前预测版本、成品库存、安全库存和已有工单计算净需求缺口，预览待下发至 APS 的 MPS 建议生产工单及 BOM 齐套状态",
            parameters={
                "type": "object",
                "properties": {
                    "factory": {"type": "string"},
                    "horizon_weeks": {"type": "integer", "default": 1},
                },
            },
            handler=_tool_preview_mps,
        ),
        AgentTool(
            name="check_data_readiness",
            description="执行数据中台 6 大域完备度体检，检查缺失表、孤儿 SKU 与可解锁的计划模块",
            parameters={"type": "object", "properties": {}},
            handler=_tool_data_readiness,
        ),
        AgentTool(
            name="run_ai_aps_orchestration",
            description="基于企业算子配置、排产剧本（PB-SPRINT/PB-LEAN/PB-FOOD-CIP）、知识库规则与自然语言意图，编排有限产能排产并生成待人工审核草案与影子对比",
            parameters={
                "type": "object",
                "properties": {
                    "playbook_id": {"type": "string", "description": "可选：PB-SPRINT / PB-LEAN / PB-FOOD-CIP"},
                    "user_intent": {"type": "string", "description": "自然语言排产约束或意图，如 L2禁止加班，坚果放最后并做45分钟CIP清洗"},
                    "factory": {"type": "string"},
                },
            },
            handler=_tool_run_aps_orchestration,
        ),
        AgentTool(
            name="run_ai_demand_orchestration",
            description="基于需求预测算子库（断货还原/外生因子入模/Global集成/P10-P90分位数/层级调和）、预测剧本与知识库规则，生成待人工审核的高精度预测草案与影子对比",
            parameters={
                "type": "object",
                "properties": {
                    "playbook_id": {"type": "string", "description": "可选：DPB-PEAK-PROMO / DPB-STEADY-LEAN / DPB-NEW-SKU"},
                    "user_intent": {"type": "string", "description": "预测编排意图，如 开启断货还原和全局模型集成，输出P90备货上界"},
                    "factory": {"type": "string"},
                },
            },
            handler=_tool_run_demand_orchestration,
        ),
        AgentTool(
            name="scan_proactive_decision_packs",
            description="执行全链路主动巡检（缺料溢出、MES节拍漂移、断货预测低估、待办审核），输出带影响链与一键可执行方案的待拍板决策包",
            parameters={"type": "object", "properties": {"factory": {"type": "string"}}},
            handler=_tool_proactive_packs,
        ),
        AgentTool(
            name="run_ai_cleaning_diagnosis",
            description="执行 12 维数据体检并由 AI 按需勾选数据清洗算子（不盲目全跑，大促尖峰防误杀），输出清洗影子预览",
            parameters={"type": "object", "properties": {"playbook_id": {"type": "string"}, "user_intent": {"type": "string"}}},
            handler=_tool_cleaning_diagnosis,
        ),
        AgentTool(
            name="screen_enterprise_factors",
            description="自动衍生标准日历/大促/季节因子并执行分品类 Pearson/Spearman/Lag 滞后检验与岭回归动态贡献重算",
            parameters={"type": "object", "properties": {"recompute_contributions": {"type": "boolean", "default": True}}},
            handler=_tool_screen_factors,
        ),
        AgentTool(
            name="run_full_chain_auto_plan",
            description="按企业分级自治策略一键串行运行全链路智能计划（12步清洗→分品类因子→高精度预测→有限排产），安全项自动放行、仅例外推给人拍板",
            parameters={"type": "object", "properties": {"factory": {"type": "string"}}},
            handler=_tool_auto_plan,
        ),
        AgentTool(
            name="evaluate_order_feasibility",
            description="对急单/客户加单文本执行 10 秒接单可行性秒答（现货库存+多级BOM齐套+APS插单模拟+回复销售话术）",
            parameters={
                "type": "object",
                "properties": {
                    "raw_text": {"type": "string", "description": "订单原文或截图文字描述"},
                    "sku_id": {"type": "string"},
                    "qty": {"type": "number"},
                    "due_date": {"type": "string"},
                },
            },
            handler=_tool_order_feasibility,
        ),
        AgentTool(
            name="generate_sop_briefing",
            description="自动汇总全链路真实数据生成《每周 S&OP 产销协同会前决策简报》与 Word 下载链接",
            parameters={"type": "object", "properties": {"factory": {"type": "string"}, "focus_month": {"type": "string", "default": "2027-01"}}},
            handler=_tool_sop_briefing,
        ),
        AgentTool(
            name="audit_plan_distortion",
            description="计划失真体检官：自动算清上周期计划达成率下滑与延期的 4 大根因占比（节拍漂移/缺料/插单/预测误差）并输出修复建议",
            parameters={"type": "object", "properties": {"factory": {"type": "string"}}},
            handler=_tool_root_cause,
        ),
        AgentTool(
            name="run_executive_sandbox",
            description="老板专属纯沙箱经营沙盘推演（SAVEPOINT 强制回滚不污染真数据）：测算大促冲量/增开夜班/砍长尾/外协的全链路影响",
            parameters={
                "type": "object",
                "properties": {
                    "demand_growth_pct": {"type": "number", "description": "需求增减百分比，如 30 表示 +30%"},
                    "target_category": {"type": "string", "default": "all"},
                    "extra_shift_lines": {"type": "array", "items": {"type": "string"}},
                    "drop_tail_skus": {"type": "integer", "default": 0},
                    "outsource_ratio_pct": {"type": "number", "default": 0.0},
                    "factory": {"type": "string"},
                },
            },
            handler=_tool_exec_sandbox,
        ),
        AgentTool(
            name="hybrid_search_knowledge",
            description="混合检索引擎（BM25全文+语义向量+RRF融合）：跨知识库规则、SOP文档切片(带页码)、商品画像别名、ERP/OMS外部编码映射与指标口径字典检索",
            parameters={
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "自然语言查询、同义词、外部系统编码或指标名"},
                    "domains": {"type": "array", "items": {"type": "string"}},
                    "top_k": {"type": "integer", "default": 6},
                },
                "required": ["query"],
            },
            handler=_tool_hybrid_search,
        ),
        AgentTool(
            name="query_demand_consensus",
            description="V5.0 销售预测与周次白盒依据查询：支持按指定周次（如 27w01 / W50 / 2027-01-04）返回精确需求构成（基础+季节+活动-透支=共识）、当周所有商业活动明细、以及真实优选算法模型分布（LightGBM/Prophet/Holt-Winters/Croston 等）与回测 WAPE",
            parameters={
                "type": "object",
                "properties": {
                    "sku_id": {"type": "string", "description": "可选 SKU 编码，如 SKU-1002；不传查集团大盘"},
                    "target_week": {"type": "string", "description": "可选目标周次，如 27w01、W50 或 2027-01-04"},
                    "factory": {"type": "string", "default": "all"},
                },
            },
            handler=_tool_demand_consensus_v3,
        ),
        AgentTool(
            name="query_sku_360",
            description="单品 360° 全链路 SSOT 真值查询：一次性返回指定 SKU 的三仓现货/在途/安全库存/可售天数、确认客户实单量与未来 4/8 周共识预测需求、全网及分仓产销缺口、14 天在排工单与优选预测模型（单位：箱）",
            parameters={
                "type": "object",
                "properties": {
                    "sku_id": {"type": "string", "description": "商品编码，如 SKU-1001、SKU-1002"},
                    "factory": {"type": "string", "default": "all"},
                },
                "required": ["sku_id"],
            },
            handler=_tool_sku_360,
        ),
        AgentTool(
            name="query_inventory_health",
            description="全网库存健康与多仓调拨实时算账查询：返回全网 6 仓饱和度、总库存与 DOS、5 色健康度、临期(<1/3效期)及跨仓调拨车次/运费实时算账",
            parameters={
                "type": "object",
                "properties": {
                    "sku_id": {"type": "string", "description": "可选 SKU 编码，如 SKU-1002、SKU-1009"},
                    "warehouse": {"type": "string", "default": "all"},
                    "factory": {"type": "string", "default": "all"},
                },
            },
            handler=_tool_inventory_health_v3,
        ),
        AgentTool(
            name="query_governance_center",
            description="V3.0 配置与排障中心（扁平四页签）真值查询：返回每日 ERP-WMS 账实对账差异与 0.5% 熔断阈值、脏数据隔离区明细、三速时钟参数（15%死区/3天冻结期）及 Shadow Mode 状态",
            parameters={"type": "object", "properties": {}},
            handler=_tool_governance_center_v3,
        ),
        AgentTool(
            name="query_platform_knowledge",
            description="权威查询本平台 4+1+1 产品架构、四页联动关系、前端指标口径与公式（有效产能、WAPE与准确度、Demand Building Blocks、实单冲减、5色健康度、三速时钟/冻结期/熔断/Shadow Mode/单仓降级）及全量 SKU 所属产线真实映射",
            parameters={
                "type": "object",
                "properties": {
                    "topic": {"type": "string", "description": "可选主题关键词，如 有效产能 / WAPE / 架构 / 产线 / 冻结期；留空返回完整权威口径"},
                },
            },
            handler=_tool_platform_knowledge,
        ),
        AgentTool(
            name="audit_preschedule_data",
            description="排产前脏数据排雷与主数据就绪度扫描：自动检测缺失 SKU×产线速率、未配置多工序路线、临期库存污染、缺失 ETA 的缺料原料与高负荷瓶颈产线，给出逐条可点击定位证据",
            parameters={
                "type": "object",
                "properties": {"factory": {"type": "string", "default": "all"}},
            },
            handler=lambda conn, args: _tool_audit_preschedule_data(conn, args),
        ),
        AgentTool(
            name="detect_implicit_scheduling_rules",
            description="从排产员历史高频手工拖拽/改线/调班审计记录中挖掘隐性排程规律（如常把某品移离瓶颈线、固定回避某班次），输出结构化规则沉淀草案（只读建议，需人工确认）",
            parameters={"type": "object", "properties": {}},
            handler=lambda conn, args: _tool_detect_implicit_rules(conn, args),
        ),
        AgentTool(
            name="preview_event_sandbox_candidates",
            description="将自然语言突发事件（急单插单/产线停机/原料延迟/大促加量）交由底层确定性沙箱求解器在隔离快照上演算 3 套可执行工单候选方案（只读预览不污染正式库）",
            parameters={
                "type": "object",
                "properties": {
                    "event_text": {"type": "string", "description": "突发事件自然语言描述，如 客户急单 SKU-1002 600箱 后天交货"},
                    "factory": {"type": "string", "default": "all"},
                },
                "required": ["event_text"],
            },
            handler=lambda conn, args: _tool_preview_event_sandbox(conn, args),
        ),
    )
}


# 工具元数据契约：(domain, access_mode, allowed_roles)
# allowed_roles 为空元组表示全角色可见；access_mode 严格区分只读与草案，杜绝静默写库
TOOL_META: dict[str, tuple[str, str, tuple[str, ...]]] = {
    "get_cockpit_summary": ("core", "read_only", ()),
    "query_entity_graph": ("core", "read_only", ()),
    "query_flexible_metrics": ("core", "read_only", ()),
    "query_sku_forecast": ("demand", "read_only", ()),
    "query_sku_profile": ("demand", "read_only", ()),
    "draft_demand_event": ("demand", "draft_only", ("管理层", "需求计划员", "需求计划员")),
    "draft_profile_scenario": ("demand", "draft_only", ("管理层", "需求计划员", "需求计划员")),
    "run_ai_demand_orchestration": ("demand", "draft_only", ("管理层", "需求计划员", "需求计划员")),
    "query_sop_balance": ("sop", "read_only", ()),
    "query_materials_kitting": ("sop", "read_only", ()),
    "preview_mps_work_orders": ("sop", "read_only", ("管理层", "需求计划员", "需求计划员", "排程主管")),
    "generate_sop_briefing": ("sop", "read_only", ()),
    "query_aps_schedule": ("aps", "read_only", ()),
    "simulate_urgent_order": ("aps", "read_only", ()),
    "evaluate_order_feasibility": ("aps", "read_only", ()),
    "run_ai_aps_orchestration": ("aps", "draft_only", ("管理层", "需求计划员", "排程主管")),
    "query_execution_report": ("execution", "read_only", ()),
    "query_reviews_and_kb": ("ops", "read_only", ("管理层", "需求计划员", "数据管理员", "需求计划员", "排程主管")),
    "audit_plan_distortion": ("ops", "read_only", ()),
    "scan_proactive_packs": ("ops", "read_only", ("管理层", "需求计划员", "排程主管", "需求计划员")),
    "run_full_chain_auto_plan": ("ops", "draft_only", ("管理层", "需求计划员")),
    "check_data_readiness": ("config", "read_only", ("管理层", "需求计划员", "数据管理员")),
    "run_ai_cleaning_diagnosis": ("config", "draft_only", ("管理层", "需求计划员", "数据管理员")),
    "screen_enterprise_factors": ("config", "draft_only", ("管理层", "需求计划员", "数据管理员", "需求计划员")),
    "run_executive_sandbox": ("cockpit", "read_only", ("管理层", "需求计划员")),
    "hybrid_search_knowledge": ("core", "read_only", ()),
    "export_excel_report": ("core", "read_only", ()),
    "query_demand_consensus": ("core", "read_only", ()),
    "query_sku_360": ("core", "read_only", ()),
    "query_inventory_health": ("core", "read_only", ()),
    "query_governance_center": ("core", "read_only", ()),
    "query_platform_knowledge": ("core", "read_only", ()),
    "audit_preschedule_data": ("aps", "read_only", ()),
    "detect_implicit_scheduling_rules": ("aps", "read_only", ()),
    "preview_event_sandbox_candidates": ("aps", "read_only", ()),
}

_ROUTE_DOMAIN_MAP = {
    "/": {"core", "cockpit", "sop", "aps", "demand", "ops"},
    "/demand": {"core", "demand", "sop"},
    "/mps": {"core", "sop", "aps", "demand"},
    "/inventory": {"core", "sop", "demand", "aps"},
    "/sop": {"core", "sop", "demand", "aps"},
    "/aps": {"core", "aps", "sop"},
    "/decisions": {"core", "ops", "aps", "sop", "demand"},
    "/governance": {"core", "ops", "config", "sop", "aps"},
    "/execution": {"core", "execution", "aps", "ops"},
    "/ops": {"core", "ops", "execution"},
    "/config": {"core", "config", "demand"},
}

_KEYWORD_DOMAINS: list[tuple[tuple[str, ...], str]] = [
    (("沙盘", "大促", "夜班", "砍长尾", "外协", "战略", "毛利", "风险"), "cockpit"),
    (("急单", "插单", "排产", "甘特", "换线", "cip", "CIP", "工单", "冻结", "负荷", "瓶颈"), "aps"),
    (("产销", "简报", "sop", "S&OP", "齐套", "缺料", "物料", "补产", "mps", "替代料", "调拨", "嘉兴", "东莞", "天津", "临期", "库存"), "sop"),
    (("预测", "画像", "冷启动", "基线", "促销", "弹性", "wape", "WAPE", "共识", "活动", "归因"), "demand"),
    (("清洗", "因子", "完备度", "缺表", "导入", "对账", "熔断", "脏数据", "治理"), "config"),
    (("体检", "失真", "扯皮", "归因", "审核", "待办", "知识库", "巡检", "全链路", "对账", "熔断", "脏数据"), "ops"),
    (("报工", "达成", "执行", "偏差"), "execution"),
]


def is_tool_allowed_for_role(tool_name: str, actor_role: str | None) -> bool:
    meta = TOOL_META.get(tool_name)
    if not meta or not meta[2]:
        return True
    if not actor_role:
        return False
    if actor_role == "管理层":
        return True
    return actor_role in meta[2]


_V3_CORE_TOOLS = (
    "get_cockpit_summary",
    "query_sku_360",
    "query_demand_consensus",
    "query_inventory_health",
    "query_materials_kitting",
    "query_aps_schedule",
    "query_governance_center",
    "query_platform_knowledge",
    "evaluate_order_feasibility",
    "simulate_urgent_order",
)


def select_tools_for_context(
    *,
    actor_role: str | None = None,
    page_route: str = "/",
    question: str = "",
) -> list[dict[str, Any]]:
    """精简高信噪比工具路由：默认下发 7 个 V3.0 核心真值工具（大幅降低延迟与误选率），按关键词按需追加专项工具。"""
    q_low = (question or "").lower()
    chosen_names: list[str] = list(_V3_CORE_TOOLS)
    if (page_route or "/") == "/":
        chosen_names.append("run_executive_sandbox")
    elif page_route == "/demand":
        chosen_names.append("query_sku_forecast")

    extra_triggers: list[tuple[tuple[str, ...], str]] = [
        (("沙盘", "夜班", "砍长尾", "外协"), "run_executive_sandbox"),
        (("失真", "扯皮"), "audit_plan_distortion"),
        (("简报", "word"), "generate_sop_briefing"),
        (("清洗", "完备度"), "check_data_readiness"),
        (("知识库", "文档", "制度"), "hybrid_search_knowledge"),
        (("画像", "冷启动"), "query_sku_profile"),
        (("预测模型", "历史回测"), "query_sku_forecast"),
        (("导出", "excel"), "export_excel_report"),
        (("排雷", "脏数据", "就绪", "漏配", "主数据体检"), "audit_preschedule_data"),
        (("隐性", "习惯", "规律", "沉淀", "手工拖拽"), "detect_implicit_scheduling_rules"),
        (("3套方案", "多方案", "候选方案", "沙箱方案", "突发事件"), "preview_event_sandbox_candidates"),
    ]
    for kws, tname in extra_triggers:
        if any(k in q_low for k in kws) and tname not in chosen_names:
            chosen_names.append(tname)

    selected: list[dict[str, Any]] = []
    for name in chosen_names:
        tool = TOOLS.get(name)
        if tool is not None and is_tool_allowed_for_role(name, actor_role):
            selected.append(tool.openai_schema())
    return selected


def _validate_and_coerce_args(
    conn: sqlite3.Connection,
    tool: AgentTool,
    raw_args: dict[str, Any],
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """严格校验入参类型与核心实体 ID 存在性，失败返回结构化自愈提示包供 LLM 下轮自纠。"""
    if not isinstance(raw_args, dict):
        return {}, {
            "ok": False,
            "error_code": "INVALID_ARGS_TYPE",
            "message": "工具参数必须为 JSON 对象",
            "hint": "请以合法 JSON 对象传参",
        }
    props = (tool.parameters or {}).get("properties") or {}
    req = (tool.parameters or {}).get("required") or []
    for rk in req:
        if rk not in raw_args or raw_args[rk] in (None, ""):
            return {}, {
                "ok": False,
                "error_code": "MISSING_REQUIRED_ARG",
                "message": f"缺少必填参数：{rk}",
                "hint": f"请补充参数 `{rk}` 后重新调用 {tool.name}",
            }

    coerced = dict(raw_args)
    for k, v in list(coerced.items()):
        if v is None or k not in props:
            continue
        expected_t = props[k].get("type")
        try:
            if expected_t == "number":
                coerced[k] = float(v)
            elif expected_t == "integer":
                coerced[k] = int(round(float(v)))
            elif expected_t == "boolean" and isinstance(v, str):
                coerced[k] = v.strip().lower() in ("1", "true", "yes", "是")
            elif expected_t == "array" and isinstance(v, str):
                coerced[k] = [x.strip() for x in v.split(",") if x.strip()]
        except (ValueError, TypeError):
            return {}, {
                "ok": False,
                "error_code": "INVALID_ARG_VALUE",
                "message": f"参数 `{k}` 的值 `{v}` 无法转换为 {expected_t}",
                "hint": f"请为 `{k}` 提供合法的 {expected_t} 类型数值",
            }
        enum_vals = props[k].get("enum")
        if enum_vals and coerced[k] not in enum_vals:
            return {}, {
                "ok": False,
                "error_code": "INVALID_ENUM",
                "message": f"参数 `{k}` 取值 `{coerced[k]}` 不在允许枚举内",
                "hint": f"允许值：{', '.join(map(str, enum_vals))}",
            }

    # 实体存在性快速预检（针对 sku_id），给出真实可用 SKU 列表供模型自愈
    if coerced.get("sku_id"):
        sid = str(coerced["sku_id"]).strip().upper()
        coerced["sku_id"] = sid
        hit = conn.execute("SELECT 1 FROM skus WHERE sku_id = ?", (sid,)).fetchone()
        if not hit:
            sample = [str(r["sku_id"]) for r in conn.execute("SELECT sku_id FROM skus WHERE status != '停产' ORDER BY sku_id LIMIT 8").fetchall()]
            return {}, {
                "ok": False,
                "error_code": "ENTITY_NOT_FOUND",
                "message": f"未找到商品编码 {sid}",
                "hint": f"当前系统活跃 SKU 示例：{', '.join(sample)}",
            }
    return coerced, None


def execute_tool(
    conn: sqlite3.Connection,
    tool_name: str,
    args: dict[str, Any],
    *,
    actor_role: str | None = None,
) -> dict[str, Any]:
    """受控工具执行入口：禁令强拒 + 白名单校验 + 角色 ACL + 入参类型/实体自愈校验。"""
    if tool_name in FORBIDDEN_TOOLS:
        raise PermissionError(f"工具 {tool_name} 属于人工确认专属或高危禁令操作，AI 不允许直接执行")
    tool = TOOLS.get(tool_name)
    if tool is None:
        raise ValueError(f"工具 {tool_name} 不在白名单内，已拦截")
    if not is_tool_allowed_for_role(tool_name, actor_role):
        allowed = TOOL_META.get(tool_name, ("", "", ()))[2]
        raise PermissionError(f"当前角色「{actor_role}」无权调用工具 {tool_name}（需：{'/'.join(allowed)}）")
    coerced, err_env = _validate_and_coerce_args(conn, tool, args or {})
    if err_env is not None:
        return err_env
    return tool.handler(conn, coerced)
