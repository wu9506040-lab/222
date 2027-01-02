"""SCM v2 标准四阶段可追溯输出（需求来源 → 净需求 → MPS 主计划 → APS 排程）。

所有数量来自确定性引擎 PlanningContext + evaluate_plan 结果，不调用大模型、不写死任何演示数据。
"""
from __future__ import annotations

from datetime import date, timedelta
from typing import Any

from backend.app.services.v2_planning_engine import (
    EPS,
    PlanningContext,
    _f,
    _primary_routing,
    _rate,
    _setup_minutes,
)


def _week_start(dt: str) -> str:
    d = date.fromisoformat(str(dt)[:10])
    return (d - timedelta(days=d.weekday())).isoformat()


def _item_uom(ctx: PlanningContext, item_code: str) -> str:
    row = ctx.items.get(item_code) or {}
    return str(row.get("base_uom") or row.get("unit") or "")


def _alternate_lines(ctx: PlanningContext, item_code: str) -> list[str]:
    lines: list[str] = []
    primary = _primary_routing(ctx, item_code)
    main_line = str(primary.get("line_code") or "")
    for row in ctx.bom_rows:
        if str(row.get("parent_item_code") or "") != item_code:
            continue
        line = str(row.get("line_code") or "")
        if line and line != main_line and line not in lines:
            lines.append(line)
    return sorted(lines)


def build_planning_stages(
    ctx: PlanningContext,
    evaluation: dict[str, Any],
    *,
    window: dict[str, str] | None = None,
    plan_type: str = "BASELINE",
) -> dict[str, Any]:
    """把一次确定性评估整理成四阶段可追溯明细（Stage1~Stage4）。"""
    fg_items = sorted(
        code for code, row in ctx.items.items()
        if str(row.get("item_type") or "") == "FG"
    )
    orders = list(ctx.sales_orders or [])
    plan_dates = list(ctx.plan_dates or [])
    date_set = set(plan_dates)
    inventory = evaluation.get("inventory") or {}
    gross_by_item = evaluation.get("gross_by_item") or {}
    forecast_daily_map = evaluation.get("forecast_daily") or {}
    effective_ss = evaluation.get("effective_safety_stock") or {}
    raw = evaluation.get("raw_material") or {}
    kpis = evaluation.get("kpis") or {}

    # ── Stage 1：需求来源（MTS 预测 + 订单冲减；MTO 跳预测仅已确认客户订单）────────
    stage1_items: dict[str, Any] = {}
    forecast_total_all = 0.0
    order_total_all = 0.0
    gross_total_all = 0.0
    for item in fg_items:
        info = ctx.planning_modes.get(item) or {}
        mode = str(info.get("plan_mode") or ("MTS" if _f((ctx.items.get(item) or {}).get("safety_stock_qty")) > 0 else "MTO")).upper()
        forecast_weight = 0 if mode == "MTO" else int(_f(info.get("forecast_weight"), 1))
        if mode == "MTO":
            forecast_weight = 0
        raw_forecast = forecast_daily_map.get(item)
        if isinstance(raw_forecast, dict):
            forecasts = {dt: round(_f(raw_forecast.get(dt)), 4) for dt in plan_dates}
        else:
            fc_scalar = round(_f(raw_forecast), 4) if mode == "MTS" else 0.0
            forecasts = {dt: fc_scalar for dt in plan_dates}
        if mode == "MTO":
            forecasts = {dt: 0.0 for dt in plan_dates}
        item_orders = []
        order_daily: dict[str, float] = {}
        for o in orders:
            if o.get("item_code") != item:
                continue
            dt = str(o.get("due_date") or "")[:10]
            order_daily[dt] = order_daily.get(dt, 0.0) + _f(o.get("open_qty"))
            item_orders.append({
                "order_no": o.get("order_no"),
                "customer_code": o.get("customer_code"),
                "due_date": dt,
                "open_qty": round(_f(o.get("open_qty")), 4),
                "priority_level": o.get("priority_level"),
                "is_rush_order": o.get("is_rush_order"),
                "due_in_plan_window": dt in date_set,
            })
        effective_gross = {
            dt: round(_f((gross_by_item.get(item) or {}).get(dt)), 4) for dt in plan_dates
        }
        deduction_rows = []
        for dt in plan_dates:
            fc = _f(forecasts.get(dt))
            od = _f(order_daily.get(dt))
            effective = _f(effective_gross.get(dt))
            if mode == "MTS":
                deduction_rows.append({
                    "date": dt,
                    "forecast_qty": round(fc, 4),
                    "sales_order_qty": round(od, 4),
                    "order_excess_over_forecast": round(max(0.0, od - fc), 4),
                    "forecast_absorbed_by_orders": round(min(fc, od), 4),
                    "effective_gross_requirement": round(effective, 4),
                })
            else:
                deduction_rows.append({
                    "date": dt,
                    "forecast_qty": 0.0,
                    "sales_order_qty": round(od, 4),
                    "effective_gross_requirement": round(effective, 4),
                })
        fc_total = sum(forecasts.values())
        od_total = sum(order_daily.values())
        gross_total = sum(effective_gross.values())
        forecast_total_all += fc_total
        order_total_all += od_total
        gross_total_all += gross_total
        stage1_items[item] = {
            "item_code": item,
            "item_name": str((ctx.items.get(item) or {}).get("item_name") or item),
            "base_uom": _item_uom(ctx, item),
            "plan_mode": mode,
            "forecast_weight": forecast_weight,
            "forecast_daily": forecasts,
            "forecast_total": round(fc_total, 4),
            "sales_orders": item_orders,
            "sales_order_daily": {k: round(v, 4) for k, v in sorted(order_daily.items())},
            "sales_order_open_total": round(od_total, 4),
            "effective_gross_daily": effective_gross,
            "effective_gross_total": round(gross_total, 4),
            "deduction_rule": (
                "MTS：预测基线 + 在手销售订单按日冲减（当日订单高于预测仅追加超出部分）"
                if mode == "MTS"
                else "MTO：跳过预测（预测权重=0），仅取已确认客户订单"
            ),
            "daily_deduction": deduction_rows,
        }
    stage1 = {
        "rule_summary": "MTS 预测+订单冲减；MTO 跳过预测仅取已确认客户订单（预测权重=0）",
        "by_item": stage1_items,
        "summary": {
            "forecast_total": round(forecast_total_all, 4),
            "sales_order_open_total": round(order_total_all, 4),
            "effective_gross_total": round(gross_total_all, 4),
            "mts_items": sorted(k for k, v in stage1_items.items() if v["plan_mode"] == "MTS"),
            "mto_items": sorted(k for k, v in stage1_items.items() if v["plan_mode"] == "MTO"),
        },
    }

    # ── Stage 2：净需求（SKU × 日期：期初可用、安全库存、在途、毛需求、净需求）─────────
    transit_by_item_date: dict[str, dict[str, float]] = {}
    for tr in ctx.raw_in_transit:
        code = str(tr.get("item_code") or "")
        eta = str(tr.get("eta_date") or "")[:10]
        if code and eta:
            slot = transit_by_item_date.setdefault(code, {})
            slot[eta] = slot.get(eta, 0.0) + _f(tr.get("in_transit_qty"))
    stage2_by_item: dict[str, Any] = {}
    for item in fg_items:
        rows: dict[str, Any] = {}
        ss = _f(effective_ss.get(item))
        inv_rows = inventory.get(item) or {}
        total_net = 0.0
        for dt in plan_dates:
            inv = inv_rows.get(dt) or {}
            opening_available = _f(inv.get("opening"))
            gross_req = _f(inv.get("gross"))
            arrivals = _f((transit_by_item_date.get(item) or {}).get(dt))
            net_req = round(max(0.0, gross_req + ss - opening_available - arrivals), 4)
            total_net += net_req
            rows[dt] = {
                "date": dt,
                "opening_available": round(opening_available, 4),
                "safety_stock": round(ss, 4),
                "in_transit_eta_arrivals": round(arrivals, 4),
                "gross_requirement": round(gross_req, 4),
                "net_requirement": net_req,
                "planned_production": round(_f(inv.get("production")), 4),
                "projected_ending_inventory": round(_f(inv.get("ending")), 4),
                "base_uom": _item_uom(ctx, item),
            }
        stage2_by_item[item] = {
            "item_code": item,
            "base_uom": _item_uom(ctx, item),
            "safety_stock": round(ss, 4),
            "total_gross_requirement": round(sum(_f((gross_by_item.get(item) or {}).get(dt)) for dt in plan_dates), 4),
            "total_net_requirement": round(total_net, 4),
            "by_date": rows,
        }
    stage2 = {
        "formula_ref": "net_requirement_qty",
        "explanation": "净需求 = max(0, 毛需求 + 安全库存 - 期初可用 - 按 ETA 到货的合规在途)",
        "by_item": stage2_by_item,
        "raw_net_requirements": dict((raw.get("bom_explosion") or {}).get("raw_net_requirements") or {}),
    }

    # ── Stage 3：MPS 主计划（SKU × 日/周产出与库存平衡表）────────────────────────
    mps_by_item: dict[str, Any] = {}
    weekly: dict[str, dict[str, Any]] = {}
    for item in fg_items:
        inv_rows = inventory.get(item) or {}
        daily: dict[str, Any] = {}
        for dt in plan_dates:
            inv = inv_rows.get(dt) or {}
            daily[dt] = {
                "date": dt,
                "gross_requirement": round(_f(inv.get("gross")), 4),
                "planned_production": round(_f(inv.get("production")), 4),
                "projected_ending_inventory": round(_f(inv.get("ending")), 4),
                "safety_stock": round(_f(inv.get("safety_stock")), 4),
                "below_safety_stock": _f(inv.get("ending")) < _f(inv.get("safety_stock")) - 1e-5,
            }
            wk = _week_start(dt)
            bucket = weekly.setdefault(wk, {
                "week_start": wk,
                "planned_production_total": 0.0,
                "gross_requirement_total": 0.0,
                "ending_inventory_by_item": {},
            })
            bucket["planned_production_total"] += _f(inv.get("production"))
            bucket["gross_requirement_total"] += _f(inv.get("gross"))
            bucket["ending_inventory_by_item"][item] = round(_f(inv.get("ending")), 4)
        mps_by_item[item] = {
            "item_code": item,
            "base_uom": _item_uom(ctx, item),
            "daily_balance": daily,
            "total_planned_production": round(sum(_f((inv_rows.get(dt) or {}).get("production")) for dt in plan_dates), 4),
            "total_gross_requirement": round(sum(_f((inv_rows.get(dt) or {}).get("gross")) for dt in plan_dates), 4),
        }
    stage3 = {
        "by_item": mps_by_item,
        "weekly_summary": [
            {
                "week_start": wk,
                "planned_production_total": round(_f(v["planned_production_total"]), 4),
                "gross_requirement_total": round(_f(v["gross_requirement_total"]), 4),
                "ending_inventory_by_item": v["ending_inventory_by_item"],
            }
            for wk, v in sorted(weekly.items())
        ],
        "balance_equation": "期末库存 = 期初可用 + 计划产出 - 毛需求（逐日滚动并独立聚合交叉校验）",
    }

    # ── Stage 4：APS 排程（产线 × 日期 × 班次工单明细、产能负荷率、换型、原料 FEFO 齐套）──
    enriched_by_line_date: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for wo in evaluation.get("enriched_work_orders") or evaluation.get("work_orders") or []:
        ln = str(wo.get("line_code") or "")
        dt = str(wo.get("calendar_date") or "")[:10]
        enriched_by_line_date.setdefault((ln, dt), []).append(dict(wo))
    alloc_by_wo: dict[str, list[dict[str, Any]]] = {}
    for alloc in raw.get("allocations") or []:
        alloc_by_wo.setdefault(str(alloc.get("wo_no")), []).append(dict(alloc))
    cap_map = {
        (str(row.get("line_code") or ""), str(row.get("calendar_date") or "")[:10]): dict(row)
        for row in ctx.capacity
    }
    overrides_by_key: dict[tuple[str, str], dict[str, Any]] = {}
    if evaluation.get("capacity_overrides") is not None:
        # 评估层不直接暴露原始覆盖表，此处用 line_days 的净产能/加班上限做对账
        overrides_by_key = {}
    line_days = evaluation.get("line_days") or {}
    shifts_calendar = ctx.shifts_calendar or {}
    week_pattern = shifts_calendar.get("week_pattern") if isinstance(shifts_calendar.get("week_pattern"), list) else []
    weekday_shift_map: dict[int, dict[str, Any]] = {}
    for pat in week_pattern:
        if isinstance(pat, dict) and pat.get("weekday") is not None:
            try:
                weekday_shift_map[int(pat["weekday"])] = dict(pat)
            except (TypeError, ValueError):
                continue
    stage4_by_line: dict[str, dict[str, Any]] = {}
    line_codes = sorted(
        {ln for ln, _ in enriched_by_line_date}
        | {ln for ln, _ in cap_map}
        | {str(row.get("line_code") or "") for row in ctx.lines if row.get("line_code")}
    )
    for line in line_codes:
        if not line:
            continue
        line_days_out: dict[str, Any] = {}
        for dt in plan_dates:
            day_metric = line_days.get(f"{line}|{dt}") or {}
            cap_row = cap_map.get((line, dt)) or {}
            wos_day = enriched_by_line_date.get((line, dt)) or []
            load_hours = _f(day_metric.get("load_hours"))
            net_hours = _f(day_metric.get("net_available_hours"))
            ot_cap = _f(day_metric.get("overtime_cap_hours"))
            weekday = date.fromisoformat(dt).isoweekday()
            pat = weekday_shift_map.get(weekday) or {}
            shift_hours = _f(pat.get("shift_hours"), _f(cap_row.get("planned_shift_hours"), net_hours))
            shift_ot_cap = _f(pat.get("overtime_cap_hours"), _f(cap_row.get("overtime_cap_hours"), ot_cap))
            shift_code = "DEFAULT_SHIFT"
            utilization = round(load_hours / net_hours, 4) if net_hours > EPS else 0.0
            max_utilization = round(load_hours / (net_hours + ot_cap), 4) if (net_hours + ot_cap) > EPS else 0.0
            lines_wos: list[dict[str, Any]] = []
            for wo in wos_day:
                item = str(wo.get("item_code") or "")
                wo_no = str(wo.get("wo_no") or "")
                lines_wos.append({
                    "wo_no": wo_no,
                    "line_code": line,
                    "calendar_date": dt,
                    "shift_code": shift_code,
                    "item_code": item,
                    "item_name": str((ctx.items.get(item) or {}).get("item_name") or item),
                    "base_uom": _item_uom(ctx, item),
                    "qty": round(_f(wo.get("qty")), 4),
                    "rate_per_hour": round(_f(wo.get("rate_per_hour")), 4),
                    "run_hours": round(_f(wo.get("run_hours")), 4),
                    "changeover_minutes": round(_f(wo.get("changeover_min"), _f(wo.get("changeover_minutes"))), 4),
                    "changeover_hours": round(_f(wo.get("changeover_hours")), 4),
                    "total_hours": round(_f(wo.get("total_hours")), 4),
                    "linked_orders": list(wo.get("linked_orders") or []),
                    "linked_qty": dict(wo.get("linked_qty") or {}),
                    "material_allocations": alloc_by_wo.get(wo_no, []),
                })
            line_days_out[dt] = {
                "line_code": line,
                "calendar_date": dt,
                "shifts": [{
                    "shift_code": shift_code,
                    "shift_hours": round(shift_hours, 4),
                    "overtime_cap_hours": round(shift_ot_cap, 4),
                }],
                "work_orders": lines_wos,
                "output_qty": round(sum(_f(w.get("qty")) for w in wos_day), 4),
                "load_hours": round(load_hours, 6),
                "run_hours": round(sum(_f(w.get("run_hours")) for w in wos_day), 6),
                "net_available_hours": round(net_hours, 6),
                "overtime_cap_hours": round(ot_cap, 6),
                "overtime_hours": round(_f(day_metric.get("overtime_hours")), 6),
                "capacity_utilization_rate": utilization,
                "capacity_utilization_with_overtime": max_utilization,
                "changeover_minutes": round(_f(day_metric.get("changeover_minutes")), 4),
                "changeover_count": sum(1 for w in wos_day if _f(w.get("changeover_min")) > EPS),
                "capacity_violation": bool(day_metric.get("violation")) or load_hours > net_hours + ot_cap + 1e-5,
                "derating_factor": round(_f(cap_row.get("derating_factor"), 1.0), 4),
                "env_deduct_hours": round(_f(cap_row.get("env_deduct_hours")), 4),
            }
        stage4_by_line[line] = {
            "line_code": line,
            "line_name": str(next((ln.get("line_name") for ln in ctx.lines if str(ln.get("line_code")) == line), "") or ""),
            "by_date": line_days_out,
            "total_output_qty": round(sum(_f(v.get("output_qty")) for v in line_days_out.values()), 4),
            "total_load_hours": round(sum(_f(v.get("load_hours")) for v in line_days_out.values()), 6),
            "total_overtime_hours": round(sum(_f(v.get("overtime_hours")) for v in line_days_out.values()), 6),
            "capacity_violation_days": sum(1 for v in line_days_out.values() if v.get("capacity_violation")),
        }
    routing_detail: dict[str, Any] = {}
    for item in fg_items:
        primary = _primary_routing(ctx, item)
        routing_detail[item] = {
            "primary_line": str(primary.get("line_code") or ""),
            "alternate_lines": _alternate_lines(ctx, item),
            "std_rate_per_hour": _rate(ctx, item),
            "std_changeover_minutes": _setup_minutes(ctx, item),
            "min_order_qty": _f((ctx.items.get(item) or {}).get("min_order_qty")),
            "base_uom": _item_uom(ctx, item),
        }
    stage4 = {
        "by_line": stage4_by_line,
        "routing_and_method": routing_detail,
        "raw_material_kitting": {
            "allocations": raw.get("allocations") or [],
            "shortage_by_item": raw.get("allocation_shortage_by_item") or {},
            "total_shortage_kg": raw.get("total_shortage_kg", 0.0),
            "expired_blocked_qty": raw.get("expired_blocked_qty", 0.0),
            "expired_skipped_allocations": raw.get("expired_skipped_allocations") or [],
            "rejected_batch_allocs": raw.get("rejected_batch_allocs", 0),
            "kitting_shortage_by_item": raw.get("kitting_shortage_by_item") or {},
            "bom_explosion": raw.get("bom_explosion") or {},
        },
        "five_m_one_e": evaluation.get("five_m_one_e") or {},
        "five_m_one_e_warnings": evaluation.get("five_m_one_e_warnings") or [],
    }

    effective_window = dict(window or {
        "snapshot_date": ctx.snapshot_date,
        "plan_start": ctx.plan_start,
        "plan_end": ctx.plan_end,
    })
    traceability = {
        "generated_from": "deterministic_solver",
        "llm_used_for_numbers": False,
        "plan_type": plan_type,
        "tenant_id": ctx.tenant_id,
        "factory_code": ctx.factory_code,
        "window": effective_window,
        "work_order_count": len(evaluation.get("work_orders") or []),
        "kpi": kpis,
        "financials": evaluation.get("financials"),
        "applied_rules": evaluation.get("applied_rules") or [],
        "soft_penalty_score": evaluation.get("soft_penalty_score", 0.0),
        "out_of_window_orders": evaluation.get("out_of_window_orders") or [],
        "ss_violations_count": len(evaluation.get("ss_violations") or []),
        "hard_constraints": kpis.get("hard_constraints"),
    }
    return {
        "tenant_id": ctx.tenant_id,
        "factory_code": ctx.factory_code,
        "window": effective_window,
        "plan_type": plan_type,
        "stages": {
            "stage1_demand_sources": stage1,
            "stage2_net_requirements": stage2,
            "stage3_mps": stage3,
            "stage4_aps": stage4,
        },
        "stage1_demand_sources": stage1,
        "stage2_net_requirements": stage2,
        "stage3_mps": stage3,
        "stage4_aps": stage4,
        "five_m_one_e": evaluation.get("five_m_one_e") or {},
        "five_m_one_e_warnings": evaluation.get("five_m_one_e_warnings") or [],
        "traceability": traceability,
        "message": "" if (fg_items or ctx.baseline_work_orders) else "当前租户/工厂暂无可排程事实数据（数仓为空且未配置基线工单）",
    }
