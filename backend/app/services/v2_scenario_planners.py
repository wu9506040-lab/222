"""SCM v2 异常场景/切换/字典试算规划器（P1-4，从 planning_engine 拆出以满足服务体量棘轮）。

包含：GS-03 紧急插单、GS-04 产线停机、GS-05 来料质检不合格三方案、
GS-02 MTS/MTO 快切、GS-07 字典公式试算、GS-06 经验规则闭环重跑。
核心上下文、净需求/库存/产能/原料评估与工单包在 v2_planning_engine.py。
"""
from __future__ import annotations

import copy
import json
import math
from typing import Any

from backend.app.services import v2_business_dictionary as dict_svc
from backend.app.services import v2_control_plane as cp_svc
from backend.app.services import v2_experience_rules as rule_svc
from backend.app.services.v2_planning_engine import (
    EPS,
    RULE_NOTE_FALLBACK,
    PlanningContext,
    _active_orders,
    _all_orders,
    _cap_row,
    _capacity_map,
    _capacity_patch_map,
    _date_list,
    _deferred_order_map,
    _effective_ss,
    _f,
    _fmt2,
    _fmt_qty,
    _get_order,
    _gross_series,
    _item_safety_stock,
    _line_of_item,
    _line_schedule_metrics,
    _new_wo,
    _normalize_order,
    _plan_mode,
    _rate,
    _routing_order_items,
    _rule_list,
    _setup_minutes,
    _target_production,
    build_decision_brief,
    evaluate_plan,
    rule_forbids_defer,
)

def _replace_line_wos(
    ctx: PlanningContext,
    base_wos: list[dict[str, Any]],
    line_code: str,
    new_line_wos: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    others = [dict(w) for w in base_wos if str(w.get("line_code")) != line_code]
    ordered = list(new_line_wos)
    for idx, wo in enumerate(ordered):
        if not wo.get("wo_no"):
            wo["wo_no"] = f"WO-L-{idx + 1:03d}"
    return others + ordered


def _max_qty(net_hours: float, setup_minutes: float, need_setup: bool, rate: float) -> int:
    avail = net_hours - (setup_minutes / 60.0 if need_setup else 0.0)
    if avail <= EPS:
        return 0
    return int(math.floor(avail * rate + 1e-7))


def _plan_rush_a(
    ctx: PlanningContext,
    base_wos: list[dict[str, Any]],
    event: dict[str, Any],
    extra_order: dict[str, Any],
    *,
    capacity_overrides: Any = None,
) -> dict[str, Any]:
    line = _line_of_item(ctx, str(event["item_code"]))
    item = str(event["item_code"])
    rush_qty = _f(event.get("affected_qty"))
    due = str(extra_order.get("due_date") or event.get("due_date") or "")[:10]
    cap_map = _capacity_map(ctx, capacity_overrides)
    wos_line = [dict(w) for w in base_wos if str(w.get("line_code")) == line]
    wos_line.sort(key=lambda w: (w["calendar_date"], w.get("wo_no", "")))
    rate = _rate(ctx, item, line)
    setup = _setup_minutes(ctx, item, line)

    due_wo = None
    for wo in wos_line:
        if wo["calendar_date"] == due and wo["item_code"] == item:
            due_wo = wo
            break
    if due_wo is not None:
        original_qty = _f(due_wo["qty"])
        metrics = _line_schedule_metrics(ctx, _replace_line_wos(ctx, base_wos, line, wos_line), line)
        current_load = _f((metrics["by_day"].get(due) or {}).get("load_hours"))
        cap = _cap_row(cap_map, line, due, ctx.plan_dates)
        net = _f(cap.get("net_available_hours"))
        ot_cap = _f(cap.get("overtime_cap_hours"))
        planned_shift = _f(cap.get("planned_shift_hours"), net)
        target_max_load = min(net + ot_cap, max(net, planned_shift))
        extra_hours = max(0.0, target_max_load - current_load)
        extra_cap = int(math.floor(extra_hours * rate + 1e-7))
        extra_qty = min(int(round(rush_qty)), extra_cap)
        due_wo["qty"] = original_qty + extra_qty
        added = extra_qty
    else:
        metrics = _line_schedule_metrics(ctx, _replace_line_wos(ctx, base_wos, line, wos_line), line)
        current_load = _f((metrics["by_day"].get(due) or {}).get("load_hours"))
        cap = _cap_row(cap_map, line, due, ctx.plan_dates)
        net = _f(cap.get("net_available_hours"))
        ot_cap = _f(cap.get("overtime_cap_hours"))
        planned_shift = _f(cap.get("planned_shift_hours"), net)
        target_max_load = min(net + ot_cap, max(net, planned_shift))
        need_setup = True
        co_h = setup / 60.0 if need_setup else 0.0
        extra_cap = int(math.floor(max(0.0, target_max_load - current_load - co_h) * rate + 1e-7))
        extra_qty = min(int(round(rush_qty)), extra_cap)
        wos_line.append(_new_wo(ctx, line, due, item, extra_qty, existing=wos_line))
        wos_line.sort(key=lambda w: (w["calendar_date"], w["wo_no"]))
        added = extra_qty

    remaining = int(round(rush_qty)) - added
    if remaining > 0:
        working = sorted({
            dt for (ln, dt), row in cap_map.items()
            if ln == line and _f(row.get("net_available_hours")) > EPS and dt > due
        })
        for dt in working:
            trial_wos = [dict(w) for w in wos_line]
            trial_wos.append(_new_wo(ctx, line, dt, item, remaining, existing=wos_line))
            trial_wos.sort(key=lambda w: (w["calendar_date"], w["wo_no"]))
            trial_ctx = _replace_line_wos(ctx, base_wos, line, trial_wos)
            metrics = _line_schedule_metrics(ctx, trial_ctx, line)
            load = _f((metrics["by_day"].get(dt) or {}).get("load_hours"))
            cap = _cap_row(cap_map, line, dt, ctx.plan_dates)
            if load <= _f(cap.get("net_available_hours")) + 1e-4:
                wos_line = trial_wos
                remaining = 0
                break
        if remaining > 0:
            # 兜底：按可用净产能从后往前拆批，避免无解时丢失数量
            for dt in working:
                cap = _cap_row(cap_map, line, dt, ctx.plan_dates)
                metrics = _line_schedule_metrics(ctx, _replace_line_wos(ctx, base_wos, line, wos_line), line)
                cur_load = _f((metrics["by_day"].get(dt) or {}).get("load_hours"))
                max_add = int(math.floor(max(0.0, _f(cap.get("net_available_hours")) - cur_load - setup / 60.0) * rate + 1e-7))
                qty = min(remaining, max_add)
                if qty > 0:
                    wos_line.append(_new_wo(ctx, line, dt, item, qty, existing=wos_line))
                    wos_line.sort(key=lambda w: (w["calendar_date"], w["wo_no"]))
                    remaining -= qty
                if remaining <= 0:
                    break
    if remaining > 0:
        partial_eval = evaluate_plan(
            ctx,
            _replace_line_wos(ctx, base_wos, line, wos_line),
            extra_orders=[extra_order],
            capacity_overrides=capacity_overrides,
        )
        partial_eval["capacity_constrained_qty"] = round(float(remaining), 4)
        return partial_eval
    return evaluate_plan(
        ctx,
        _replace_line_wos(ctx, base_wos, line, wos_line),
        extra_orders=[extra_order],
        capacity_overrides=capacity_overrides,
    )


def _build_rush_rebalanced(
    ctx: PlanningContext,
    base_wos: list[dict[str, Any]],
    event: dict[str, Any],
    extra_order: dict[str, Any],
    *,
    defer_other_orders: bool,
    capacity_overrides: Any = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    line = _line_of_item(ctx, str(event["item_code"]))
    rush_item = str(event["item_code"])
    rush_qty = _f(event.get("affected_qty"))
    due = str(extra_order.get("due_date") or event.get("due_date") or "")[:10]
    all_orders = _all_orders(ctx, [extra_order])
    line_items = _routing_order_items(ctx, line)
    other_items = [it for it in line_items if it != rush_item]
    if not other_items:
        # 单 SKU 边界：没有可重排的对照 SKU，退回基线工单（由确定性评估给出缺口与顺延建议）
        return [dict(w) for w in base_wos], []
    other_item = other_items[0]
    deferred: list[dict[str, Any]] = []
    if defer_other_orders:
        for o in sorted(all_orders, key=lambda x: (x["due_date"], x["order_no"])):
            if o["item_code"] == other_item and o["due_date"] >= due:
                deferred.append(o)
    deferred_map = _deferred_order_map(all_orders, deferred)
    active = _active_orders(all_orders, deferred_map)
    target_rush = _target_production(ctx, rush_item, active)
    target_other = _target_production(ctx, other_item, active)

    cap_map = _capacity_map(ctx, capacity_overrides)
    working = sorted({
        dt for (ln, dt), row in cap_map.items()
        if ln == line and _f(row.get("net_available_hours")) > EPS
    })
    if not working:
        return [dict(w) for w in base_wos], []
    rate_r = _rate(ctx, rush_item, line)
    setup_r = _setup_minutes(ctx, rush_item, line)
    rate_o = _rate(ctx, other_item, line)
    setup_o = _setup_minutes(ctx, other_item, line)

    def net_of(dt: str) -> float:
        return _f(_cap_row(cap_map, line, dt, ctx.plan_dates).get("net_available_hours"))

    new_line: list[dict[str, Any]] = []
    prev_sku: str | None = None
    rem_o = int(round(target_other))
    rem_r = int(round(target_rush))
    seq = 0

    def add_wo(dt: str, item: str, qty: int) -> None:
        nonlocal seq
        seq += 1
        new_line.append(_new_wo(ctx, line, dt, item, qty, existing=base_wos, wo_no=f"WO-R-{seq:03d}"))

    # 第 1 天先保对照 SKU 安全库存；第 2 天保留 2h 连续生产再让紧急 SKU 插入，
    # 避免过早切换把原料消耗峰值推到在途到货之前；交期日优先排紧急订单基准量。
    d1 = working[0]
    q1 = min(rem_o, _max_qty(net_of(d1), setup_o, True, rate_o))
    if q1 > 0:
        add_wo(d1, other_item, q1)
        rem_o -= q1
        prev_sku = other_item

    idx = 1
    if idx < len(working) and rem_o > 0:
        dt = working[idx]
        q_o2 = min(rem_o, int(math.floor(2.0 * rate_o + 1e-7)))
        if q_o2 > 0:
            add_wo(dt, other_item, q_o2)
            rem_o -= q_o2
            prev_sku = other_item
            load_used = q_o2 / rate_o
            avail_h = net_of(dt) - load_used - setup_r / 60.0
            q_r2 = min(rem_r, int(math.floor(max(0.0, avail_h) * rate_r + 1e-7))) if avail_h > EPS else 0
            if q_r2 > 0:
                add_wo(dt, rush_item, q_r2)
                rem_r -= q_r2
                prev_sku = rush_item
        idx += 1
    while idx < len(working) and rem_r > 0:
        dt = working[idx]
        need_setup = prev_sku != rush_item
        if dt == due:
            q = min(rem_r, int(round(rush_qty)), _max_qty(net_of(dt), setup_r, need_setup, rate_r))
        else:
            q = min(rem_r, _max_qty(net_of(dt), setup_r, need_setup, rate_r))
        if q > 0:
            add_wo(dt, rush_item, q)
            rem_r -= q
            prev_sku = rush_item
        idx += 1
    while idx < len(working) and rem_o > 0:
        dt = working[idx]
        need_setup = prev_sku != other_item
        q = min(rem_o, _max_qty(net_of(dt), setup_o, need_setup, rate_o))
        if q > 0:
            add_wo(dt, other_item, q)
            rem_o -= q
            prev_sku = other_item
        idx += 1
    if rem_r > 0 or rem_o > 0:
        # 产能不足时返回部分满足计划，不抛错；缺口由上层 unscheduled_qty/capacity_shortage 标明
        return _replace_line_wos(ctx, base_wos, line, new_line), deferred
    return _replace_line_wos(ctx, base_wos, line, new_line), deferred


def _attach_rush_meta(
    ctx: PlanningContext,
    evaluation: dict[str, Any],
    rush_qty: float,
    extra_order: dict[str, Any],
) -> dict[str, Any]:
    order_no = str(extra_order.get("order_no") or "")
    on_time = _f((evaluation.get("order_on_time_qty") or {}).get(order_no))
    constrained = _f(evaluation.get("capacity_constrained_qty"), 0.0)
    unscheduled = round(max(0.0, rush_qty - on_time, constrained), 4)
    line = _line_of_item(ctx, str(extra_order.get("item_code") or "")) if extra_order.get("item_code") else ""
    rate = _rate(ctx, str(extra_order.get("item_code") or ""), line) if line else 1.0
    suggestions: list[str] = []
    if unscheduled > EPS:
        suggestions = [
            "启用受控加班或增开可用班次补足剩余产能",
            "评估跨产线转移或外协可排产能",
            "与客户协商分批交付，并顺延低优先级非紧急订单",
        ]
    evaluation["unscheduled_qty"] = unscheduled
    evaluation["capacity_shortage"] = unscheduled
    evaluation["capacity_shortage_hours"] = round(unscheduled / max(rate, EPS), 4) if unscheduled > EPS else 0.0
    evaluation["scheduling_suggestions"] = suggestions
    evaluation["partial_fulfillment"] = bool(unscheduled > EPS)
    return evaluation


def plan_rush_event(
    ctx: PlanningContext,
    event: dict[str, Any],
    extra_order: dict[str, Any],
    *,
    capacity_overrides: Any = None,
    active_rules: Any = None,
) -> dict[str, Any]:
    """GS-03 紧急插单：A 保交期（加班）/ B 控成本换型（无加班+顺延）/ C 平衡。"""
    baseline_eval = evaluate_plan(ctx, ctx.baseline_work_orders)
    item = str(event["item_code"])
    rush_qty = _f(event.get("affected_qty"))
    due = str(extra_order.get("due_date") or "")[:10]
    event_parsed = {
        "event_type": str(event.get("event_type") or "RUSH_ORDER"),
        "item_code": item,
        "affected_qty": rush_qty,
        "batch_or_order_no": str(event.get("batch_or_order_no") or extra_order.get("order_no") or ""),
        "due_date": due,
        "priority_level": int(_f(extra_order.get("priority_level"), 1)),
    }

    def _fallback() -> dict[str, Any]:
        ev = evaluate_plan(
            ctx, ctx.baseline_work_orders, extra_orders=[extra_order],
            capacity_overrides=capacity_overrides, active_rules=active_rules,
        )
        return _attach_rush_meta(ctx, ev, rush_qty, extra_order)

    try:
        eval_a = _plan_rush_a(ctx, ctx.baseline_work_orders, event, extra_order, capacity_overrides=capacity_overrides)
    except ValueError as exc:
        import logging
        logging.getLogger(__name__).warning("rush plan A degraded to partial baseline: %s", exc)
        eval_a = _fallback()
    eval_a = _attach_rush_meta(ctx, eval_a, rush_qty, extra_order)
    eval_a["brief"] = build_decision_brief(
        "A", f"在 {due} 原工单通过加班吸收插单 {_fmt_qty(rush_qty)} 件（按物料主单位），缺口由后续可用净产能补足",
        baseline_eval, eval_a, "保交期优先：优先保证紧急插单按期足量交付，仅使用受控加班吸收峰值负荷",
    )

    try:
        wos_b, deferred_b = _build_rush_rebalanced(
            ctx, ctx.baseline_work_orders, event, extra_order, defer_other_orders=True, capacity_overrides=capacity_overrides
        )
        eval_b = evaluate_plan(
            ctx, wos_b, deferred_orders=deferred_b, extra_orders=[extra_order],
            capacity_overrides=capacity_overrides, active_rules=active_rules,
        )
    except ValueError as exc:
        import logging
        logging.getLogger(__name__).warning("rush plan B degraded to partial baseline: %s", exc)
        eval_b = _fallback()
    eval_b = _attach_rush_meta(ctx, eval_b, rush_qty, extra_order)
    eval_b["brief"] = build_decision_brief(
        "B", "不加班，重排同产线工单并顺延低优先/预测外订单以释放产能",
        baseline_eval, eval_b, "控成本换型优先：不增加加班与换型，用顺延非紧急订单换取产能",
    )

    try:
        wos_c, deferred_c = _build_rush_rebalanced(
            ctx, ctx.baseline_work_orders, event, extra_order, defer_other_orders=False, capacity_overrides=capacity_overrides
        )
        eval_c = evaluate_plan(
            ctx, wos_c, deferred_orders=deferred_c, extra_orders=[extra_order],
            capacity_overrides=capacity_overrides, active_rules=active_rules,
        )
    except ValueError as exc:
        import logging
        logging.getLogger(__name__).warning("rush plan C degraded to partial baseline: %s", exc)
        eval_c = _fallback()
    eval_c = _attach_rush_meta(ctx, eval_c, rush_qty, extra_order)
    eval_c["brief"] = build_decision_brief(
        "C", "不加班、不顺延，重排同产线工单并把插单集中前移后按净产能补齐",
        baseline_eval, eval_c, "平衡推荐：同时保住全部交期与零加班，换型次数不增加",
    )
    return {"parsed_event": event_parsed, "plans": {"A": eval_a, "B": eval_b, "C": eval_c}}


def _outage_dates_from_overrides(line: str, capacity_overrides: Any) -> list[str]:
    out: list[str] = []
    for (ln, dt), patch in _capacity_patch_map(capacity_overrides).items():
        if ln != line:
            continue
        if "net_available_hours" in patch and _f(patch.get("net_available_hours")) <= EPS:
            out.append(dt)
        elif str(patch.get("disruption_mode") or "").upper() == "DERATING" or "capacity_ratio" in patch:
            out.append(dt)
    return sorted(set(out))


def _insert_new_after_same_day(wos_line: list[dict[str, Any]], new_wo: dict[str, Any]) -> list[dict[str, Any]]:
    trial = [dict(w) for w in wos_line]
    same_day_idx = [i for i, w in enumerate(trial) if w["calendar_date"] == new_wo["calendar_date"]]
    if same_day_idx:
        insert_pos = max(same_day_idx) + 1
        trial.insert(insert_pos, new_wo)
    else:
        trial.append(new_wo)
    indexed = list(enumerate(trial))
    indexed.sort(key=lambda pair: (str(pair[1].get("calendar_date") or ""), pair[0]))
    return [w for _, w in indexed]


def _plan_outage_a(
    ctx: PlanningContext,
    base_wos: list[dict[str, Any]],
    line: str,
    outage_dates: set[str],
    capacity_overrides: Any,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    cap_map = _capacity_map(ctx, capacity_overrides)
    wos_line = [dict(w) for w in base_wos if str(w.get("line_code")) == line]
    wos_line.sort(key=lambda w: (w["calendar_date"], w.get("wo_no", "")))
    outage_wos = [w for w in wos_line if w["calendar_date"] in outage_dates]
    remaining_line = [w for w in wos_line if w["calendar_date"] not in outage_dates]
    working = sorted({
        dt for (ln, dt), row in cap_map.items()
        if ln == line and _f(row.get("net_available_hours")) > EPS and dt not in outage_dates
    })
    for wo in outage_wos:
        earliest_outage = min(outage_dates) if outage_dates else wo["calendar_date"]
        candidates = [dt for dt in working if dt < earliest_outage]
        candidates.sort(reverse=True)
        placed = False
        for dt in candidates:
            new_wo = _new_wo(
                ctx, line, dt, wo["item_code"], _f(wo["qty"]),
                existing=base_wos + [wo],
                linked_orders=list(wo.get("linked_orders") or []),
                linked_qty=dict(wo.get("linked_qty") or {}),
            )
            trial_line = _insert_new_after_same_day(remaining_line, new_wo)
            metrics = _line_schedule_metrics(ctx, _replace_line_wos(ctx, base_wos, line, trial_line), line)
            cap = _cap_row(cap_map, line, dt, ctx.plan_dates)
            net = _f(cap.get("net_available_hours"))
            ot_cap = _f(cap.get("overtime_cap_hours"))
            planned_shift = _f(cap.get("planned_shift_hours"), net)
            allowed_max = min(net + ot_cap, max(net, planned_shift))
            load = _f((metrics["by_day"].get(dt) or {}).get("load_hours"))
            if load <= allowed_max + 1e-5:
                remaining_line = trial_line
                placed = True
                break
        if not placed:
            # 停机前产能不足：尝试顺延到停机后的可用工作日；仍无产能则保留为未排缺口（不抛错）
            post_candidates = [
                dt for dt in working
                if dt not in outage_dates and dt >= earliest_outage
            ]
            for dt in post_candidates:
                new_wo = _new_wo(
                    ctx, line, dt, wo["item_code"], _f(wo["qty"]),
                    existing=base_wos + [wo],
                    linked_orders=list(wo.get("linked_orders") or []),
                    linked_qty=dict(wo.get("linked_qty") or {}),
                )
                trial_line = _insert_new_after_same_day(remaining_line, new_wo)
                metrics = _line_schedule_metrics(ctx, _replace_line_wos(ctx, base_wos, line, trial_line), line)
                cap = _cap_row(cap_map, line, dt, ctx.plan_dates)
                allowed_max = max(_f(cap.get("net_available_hours")), 0.0) + max(_f(cap.get("overtime_cap_hours")), 0.0)
                load = _f((metrics["by_day"].get(dt) or {}).get("load_hours"))
                if load <= allowed_max + 1e-5:
                    remaining_line = trial_line
                    placed = True
                    break
        if not placed:
            continue
    return _replace_line_wos(ctx, base_wos, line, remaining_line), []


def _plan_outage_pack(
    ctx: PlanningContext,
    base_wos: list[dict[str, Any]],
    line: str,
    outage_dates: set[str],
    capacity_overrides: Any,
    *,
    deferred_orders: list[dict[str, Any]],
    extra_orders: list[dict[str, Any]] | None = None,
    active_rules: Any = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    all_orders = _all_orders(ctx, extra_orders)
    deferred_map = _deferred_order_map(all_orders, deferred_orders)
    active = _active_orders(all_orders, deferred_map)
    line_items = _routing_order_items(ctx, line)
    outage_wos = [
        w for w in base_wos
        if str(w.get("line_code")) == line and str(w.get("calendar_date"))[:10] in outage_dates
    ]
    affected_items = sorted({str(w["item_code"]) for w in outage_wos})
    if not affected_items:
        affected_items = list(line_items[:1])
    if not affected_items:
        return [dict(w) for w in base_wos], list(deferred_orders)
    affected = affected_items[0]
    other_items = [it for it in line_items if it != affected]
    other = other_items[0] if other_items else None

    cap_map = _capacity_map(ctx, capacity_overrides)
    working = sorted({
        dt for (ln, dt), row in cap_map.items()
        if ln == line and _f(row.get("net_available_hours")) > EPS and dt not in outage_dates
    })
    if not working:
        # 全周期均停机/无可用工作日：返回部分满足（基线工单保留，由评估给出缺口），不抛错
        return [dict(w) for w in base_wos], list(deferred_orders)
    outage_start = min(outage_dates) if outage_dates else working[0]
    pre_split = [dt for dt in working if dt < outage_start]
    split_day = max(pre_split) if pre_split else working[0]
    pre_days = [dt for dt in working if dt < split_day]
    from_idx = working.index(split_day)

    target_other = int(round(_target_production(ctx, other, active))) if other else 0
    target_aff = int(round(_target_production(ctx, affected, active)))
    rate_o = _rate(ctx, other, line) if other else 1.0
    setup_o = _setup_minutes(ctx, other, line) if other else 0.0
    rate_a = _rate(ctx, affected, line)
    setup_a = _setup_minutes(ctx, affected, line)

    def net_of(dt: str) -> float:
        return _f(_cap_row(cap_map, line, dt, ctx.plan_dates).get("net_available_hours"))

    new_line: list[dict[str, Any]] = []
    prev_sku: str | None = None
    rem_o = target_other
    rem_a = target_aff
    seq = 0

    def add_wo(dt: str, item: str, qty: int) -> None:
        nonlocal seq
        seq += 1
        new_line.append(_new_wo(ctx, line, dt, item, qty, existing=base_wos, wo_no=f"WO-O-{seq:03d}"))

    for dt in pre_days:
        if rem_o <= 0 or other is None:
            break
        need_setup = prev_sku != other
        q = min(rem_o, _max_qty(net_of(dt), setup_o, need_setup, rate_o))
        if q > 0:
            add_wo(dt, other, q)
            rem_o -= q
            prev_sku = other

    for dt in working[from_idx:]:
        day_net = net_of(dt)
        day_load = 0.0
        if rem_a > 0:
            need_setup = prev_sku != affected
            co_h = setup_a / 60.0 if need_setup else 0.0
            q = min(rem_a, _max_qty(day_net, setup_a, need_setup, rate_a))
            if q > 0:
                add_wo(dt, affected, q)
                rem_a -= q
                day_load += co_h + q / rate_a
                prev_sku = affected
        if rem_a == 0 and rem_o > 0 and other is not None:
            need_setup = prev_sku != other
            co_h = setup_o / 60.0 if need_setup else 0.0
            avail_h = day_net - day_load - co_h
            if avail_h > EPS:
                q = min(rem_o, int(math.floor(avail_h * rate_o + 1e-7)))
                if q > 0:
                    add_wo(dt, other, q)
                    rem_o -= q
                    day_load += co_h + q / rate_o
                    prev_sku = other
    # 产能不足时返回部分满足计划，不抛错；剩余缺口由评估与上层字段体现
    return _replace_line_wos(ctx, base_wos, line, new_line), deferred_orders


def _choose_outage_deferral(
    ctx: PlanningContext,
    line: str,
    outage_dates: set[str],
    active_rules: Any,
    *,
    extra_orders: list[dict[str, Any]] | None = None,
) -> dict[str, Any] | None:
    all_orders = _all_orders(ctx, extra_orders)
    outage_items = {
        str(w["item_code"]) for w in ctx.baseline_work_orders
        if str(w.get("line_code")) == line and str(w.get("calendar_date"))[:10] in outage_dates
    }
    line_items = _routing_order_items(ctx, line)
    other_items = [it for it in line_items if it not in outage_items]
    candidates = [
        o for o in all_orders
        if o["item_code"] in other_items and o["due_date"] >= ctx.plan_start
    ]
    if not candidates:
        candidates = [
            o for o in all_orders
            if o["due_date"] >= ctx.plan_start and (not other_items or o["item_code"] in outage_items)
        ]
    if not candidates:
        candidates = [o for o in all_orders if o["due_date"] >= ctx.plan_start]
    candidates.sort(key=lambda o: (o["due_date"], o["order_no"]), reverse=True)
    for o in candidates:
        if rule_forbids_defer(active_rules, o, ctx.factory_code):
            continue
        return o
    return None


def _resolve_disruption_mode(event: dict[str, Any], capacity_overrides: Any) -> tuple[str, float]:
    mode = str(event.get("disruption_mode") or "").strip().upper()
    ratio: Any = event.get("capacity_ratio")
    for patch in _capacity_patch_map(capacity_overrides).values():
        patch_mode = str(patch.get("disruption_mode") or "").strip().upper()
        if not mode and patch_mode:
            mode = patch_mode
        if ratio is None and patch.get("capacity_ratio") is not None:
            ratio = patch.get("capacity_ratio")
    if mode not in ("FULL_OUTAGE", "DERATING"):
        if ratio is not None and str(ratio).strip() != "":
            mode = "DERATING"
        else:
            mode = "FULL_OUTAGE"
    if mode == "FULL_OUTAGE":
        return mode, 0.0
    try:
        ratio_f = float(ratio) if ratio is not None and str(ratio).strip() != "" else 0.5
    except (TypeError, ValueError):
        ratio_f = 0.5
    return mode, round(max(0.0, min(1.0, ratio_f)), 4)


def _attach_outage_meta(
    ctx: PlanningContext,
    evaluation: dict[str, Any],
    *,
    mode: str,
    ratio: float,
    line: str,
    outage_dates: set[str],
    no_affected: bool = False,
) -> dict[str, Any]:
    shortage = max(0.0, _f((evaluation.get("kpis") or {}).get("shortage_qty")))
    deferred = max(0.0, _f(evaluation.get("deferred_qty_total")))
    unscheduled = round(max(0.0, shortage - deferred), 4)
    suggestions: list[str] = []
    if no_affected:
        suggestions = ["停机时段内没有受影响工单，无需重排"]
    elif unscheduled > EPS:
        suggestions = [
            "将受影响工单跨产线转移到有剩余产能的可用产线，或安排外协",
            "在受控范围内启用加班或增开可用班次",
            "与客户协商分批交付并顺延低优先级非紧急订单",
        ]
    evaluation["disruption_mode"] = mode
    evaluation["capacity_ratio"] = ratio
    evaluation["unscheduled_qty"] = unscheduled
    evaluation["capacity_shortage"] = unscheduled
    evaluation["scheduling_suggestions"] = suggestions
    evaluation["no_affected_work_orders"] = bool(no_affected)
    evaluation["outage_line_code"] = line
    evaluation["outage_dates"] = sorted(outage_dates)
    return evaluation


def _line_cap_hours(cap: dict[str, Any], use_overtime: bool) -> float:
    net = max(0.0, _f(cap.get("net_available_hours")))
    if not use_overtime:
        return net
    return net + max(0.0, _f(cap.get("overtime_cap_hours")))


def _rebalance_wos_under_capacity(
    ctx: PlanningContext,
    base_wos: list[dict[str, Any]],
    cap_map: dict[tuple[str, str], dict[str, Any]],
    *,
    use_overtime: bool,
) -> list[dict[str, Any]]:
    """降载模式：按折减后可用产能（可选加班）把工单重排到可容纳的日期，无解则保留部分满足。"""
    lines = sorted({str(w.get("line_code") or "") for w in base_wos if w.get("line_code")})
    out: list[dict[str, Any]] = []
    for line in lines:
        line_wos = sorted(
            [dict(w) for w in base_wos if str(w.get("line_code")) == line and _f(w.get("qty")) > EPS],
            key=lambda w: (str(w.get("calendar_date") or ""), str(w.get("wo_no") or "")),
        )
        if not line_wos:
            continue
        metrics = _line_schedule_metrics(ctx, line_wos, line)
        fits = True
        for dt in ctx.plan_dates:
            cap = _cap_row(cap_map, line, dt, ctx.plan_dates)
            day = metrics["by_day"].get(dt) or {"load_hours": 0.0}
            if _f(day.get("load_hours")) > _line_cap_hours(cap, use_overtime) + 1e-5:
                fits = False
                break
        if fits:
            out.extend(line_wos)
            continue
        # 降载重排：先锚定未超载日期的原有工单，避免拆东墙补西墙挤占正常日期导致安全库存断档
        orig_metrics = _line_schedule_metrics(ctx, line_wos, line)
        by_day_wos: dict[str, list[dict[str, Any]]] = {}
        for wo in line_wos:
            by_day_wos.setdefault(str(wo.get("calendar_date") or "")[:10], []).append(wo)
        used: dict[str, float] = {dt: 0.0 for dt in ctx.plan_dates}
        last_item: dict[str, str | None] = {dt: None for dt in ctx.plan_dates}
        remaining: list[dict[str, Any]] = []
        for dt in ctx.plan_dates:
            day_wos = by_day_wos.get(dt) or []
            if not day_wos:
                continue
            cap = _cap_row(cap_map, line, dt, ctx.plan_dates)
            day = orig_metrics["by_day"].get(dt) or {"load_hours": 0.0}
            if _f(day.get("load_hours")) <= _line_cap_hours(cap, use_overtime) + 1e-5:
                out.extend(dict(w) for w in day_wos)
                used[dt] = _f(day.get("load_hours"))
                last_item[dt] = str(day_wos[-1].get("item_code") or "")
            else:
                remaining.extend(day_wos)
        for wo in sorted(remaining, key=lambda w: (str(w.get("calendar_date") or ""), str(w.get("wo_no") or ""))):
            item = str(wo.get("item_code") or "")
            qty_left = _f(wo.get("qty"))
            rate = _rate(ctx, item, line)
            setup_h = _setup_minutes(ctx, item, line) / 60.0
            candidate_dates = list(ctx.plan_dates)
            # 优先整单迁移到能容纳的日期，避免拆单产生低于 MOQ 的小工单
            placed_whole = False
            for dt in candidate_dates:
                if dt not in used or qty_left <= EPS:
                    continue
                cap = _cap_row(cap_map, line, dt, ctx.plan_dates)
                allowed = _line_cap_hours(cap, use_overtime)
                co_h = 0.0 if last_item[dt] == item else setup_h
                avail_h = allowed - used[dt] - co_h
                if avail_h + 1e-6 < setup_h + qty_left / max(rate, EPS):
                    continue
                piece = dict(wo)
                piece["calendar_date"] = dt
                piece["qty"] = float(qty_left)
                out.append(piece)
                used[dt] += co_h + qty_left / max(rate, EPS)
                last_item[dt] = item
                placed_whole = True
                break
            if placed_whole:
                continue
            # 整单放不下时才拆单，但每段都必须满足最小起订量 MOQ，禁止产出碎单
            moq = max(0.0, _f((ctx.items.get(item) or {}).get("min_order_qty")))
            piece_idx = 0
            for dt in candidate_dates:
                if qty_left <= EPS:
                    break
                if dt not in used:
                    continue
                cap = _cap_row(cap_map, line, dt, ctx.plan_dates)
                allowed = _line_cap_hours(cap, use_overtime)
                co_h = 0.0 if last_item[dt] == item else setup_h
                avail_h = allowed - used[dt] - co_h
                if avail_h <= 1e-6:
                    continue
                max_take = math.floor(avail_h * rate + 1e-7)
                if max_take <= 0:
                    continue
                remain = qty_left - max_take
                if remain > EPS and remain < moq - 1e-9:
                    alt = qty_left - moq
                    max_take = math.floor(alt + 1e-7) if alt >= moq - 1e-9 else 0
                if max_take <= 0:
                    continue
                if max_take < qty_left - 1e-9 and max_take < moq - 1e-9:
                    continue
                take = min(qty_left, max_take)
                piece = dict(wo)
                piece["calendar_date"] = dt
                piece["qty"] = float(take)
                piece["wo_no"] = str(wo.get("wo_no") or "WO") if piece_idx == 0 else f"{wo.get('wo_no') or 'WO'}-D{piece_idx + 1}"
                piece_idx += 1
                out.append(piece)
                used[dt] += co_h + take / max(rate, EPS)
                last_item[dt] = item
                qty_left -= take
            if qty_left > EPS and piece_idx == 0:
                # 完全无容量可放时保留零产出，缺口由后续评估/建议体现
                continue
    return sorted(out, key=lambda w: (str(w.get("calendar_date") or ""), str(w.get("line_code") or ""), str(w.get("wo_no") or "")))


def _plan_derating_event(
    ctx: PlanningContext,
    event: dict[str, Any],
    capacity_overrides: Any,
    *,
    active_rules: Any,
    extra_orders: list[dict[str, Any]] | None,
    line: str,
    ratio: float,
) -> dict[str, Any]:
    mode = "DERATING"
    derate_dates = sorted({
        dt for (ln, dt), patch in _capacity_patch_map(capacity_overrides).items()
        if ln == line and (
            str(patch.get("disruption_mode") or "").upper() == "DERATING"
            or "capacity_ratio" in patch
        )
    })
    if not derate_dates and event.get("outage_start_time"):
        start = str(event["outage_start_time"])[:10]
        end = str(event.get("outage_end_time") or start)[:10]
        derate_dates = _date_list(start, end)
    base_cap_map = _capacity_map(ctx, capacity_overrides)
    effective_overrides: list[dict[str, Any]] = []
    for dt in derate_dates:
        row = dict(base_cap_map.get((line, dt)) or _cap_row(base_cap_map, line, dt, ctx.plan_dates))
        row["line_code"] = line
        row["calendar_date"] = dt
        row["net_available_hours"] = round(max(0.0, _f(row.get("net_available_hours")) * ratio), 6)
        row["overtime_cap_hours"] = round(max(0.0, _f(row.get("overtime_cap_hours")) * ratio), 6)
        row["planned_shift_hours"] = round(max(0.0, _f(row.get("planned_shift_hours")) * ratio), 6)
        row["disruption_mode"] = mode
        row["capacity_ratio"] = ratio
        effective_overrides.append(row)
    cap_map = _capacity_map(ctx, effective_overrides)
    # 降载只在受影响日期折减可用工时/加班上限（已写入 effective_overrides），
    # 不得把整条产线全周期的标准节拍都乘 ratio，否则非降载日也被误伤。
    ctx_eff = copy.deepcopy(ctx)
    baseline_eval = evaluate_plan(
        ctx_eff, ctx_eff.baseline_work_orders, capacity_overrides=effective_overrides,
        extra_orders=extra_orders, active_rules=active_rules,
    )
    all_orders = _all_orders(ctx_eff, extra_orders)
    deferral_candidates = [o for o in all_orders if o.get("due_date", "") >= ctx_eff.plan_start]
    deferral_candidates.sort(key=lambda o: (o.get("due_date", ""), o.get("order_no", "")), reverse=True)
    deferred_b: list[dict[str, Any]] = []
    for o in deferral_candidates:
        if not rule_forbids_defer(active_rules, o, ctx_eff.factory_code):
            deferred_b = [o]
            break
    wos_a = _rebalance_wos_under_capacity(ctx_eff, ctx_eff.baseline_work_orders, cap_map, use_overtime=True)
    wos_b = _rebalance_wos_under_capacity(ctx_eff, ctx_eff.baseline_work_orders, cap_map, use_overtime=False)
    wos_c = _rebalance_wos_under_capacity(ctx_eff, ctx_eff.baseline_work_orders, cap_map, use_overtime=False)
    eval_a = evaluate_plan(
        ctx_eff, wos_a, capacity_overrides=effective_overrides, extra_orders=extra_orders,
        active_rules=active_rules,
    )
    eval_b = evaluate_plan(
        ctx_eff, wos_b, deferred_orders=deferred_b, capacity_overrides=effective_overrides,
        extra_orders=extra_orders, active_rules=active_rules,
    )
    eval_c = evaluate_plan(
        ctx_eff, wos_c, capacity_overrides=effective_overrides, extra_orders=extra_orders,
        active_rules=active_rules,
    )
    rule_codes = [str(r.get("rule_code")) for r in _rule_list(active_rules) if str(r.get("constraint_strength")) == "HARD"]
    eval_a = _attach_outage_meta(ctx_eff, eval_a, mode=mode, ratio=ratio, line=line, outage_dates=set(derate_dates))
    eval_b = _attach_outage_meta(ctx_eff, eval_b, mode=mode, ratio=ratio, line=line, outage_dates=set(derate_dates))
    eval_c = _attach_outage_meta(ctx_eff, eval_c, mode=mode, ratio=ratio, line=line, outage_dates=set(derate_dates))
    eval_a["brief"] = build_decision_brief(
        "A", f"{line} 降载（产能系数 {ratio}）期间使用可用产能与受控加班优先保住交期",
        baseline_eval, eval_a, "保交期优先：按降载后的可用工时与加班上限重排，尽量全部按期交付",
        rule_codes=rule_codes,
    )
    eval_b["brief"] = build_decision_brief(
        "B", f"{line} 降载期间不加班，顺延最晚交期订单并压缩产出",
        baseline_eval, eval_b, "控成本换型优先：不增加加班，用少量非关键订单顺延适配降载后的产能",
        rule_codes=rule_codes,
    )
    eval_c["brief"] = build_decision_brief(
        "C", f"{line} 降载期间不加班、不顺延，按折减后净产能重排并给出缺口/降载影响",
        baseline_eval, eval_c, "平衡推荐：在降载产能内尽量平衡交期与负荷，超出部分明确列出缺口",
        rule_codes=rule_codes,
    )
    outage_output = 0.0
    outage_load = 0.0
    for idx, ev in enumerate((eval_a, eval_b, eval_c)):
        out_qty = sum(
            _f(w.get("qty")) for w in ev.get("work_orders", [])
            if str(w.get("line_code")) == line and str(w.get("calendar_date"))[:10] in derate_dates
        )
        load = sum(
            _f(v.get("load_hours")) for v in (ev.get("line_days") or {}).values()
            if str(v.get("line_code")) == line and str(v.get("calendar_date"))[:10] in derate_dates
        )
        ev["outage_output_qty"] = round(out_qty, 4)
        ev["outage_window_load"] = round(load, 6)
        ev["derating_impact"] = {
            "capacity_ratio": ratio,
            "derated_dates": derate_dates,
            "available_hours_by_date": {
                dt: round(_line_cap_hours(_cap_row(cap_map, line, dt, ctx_eff.plan_dates), True), 4)
                for dt in derate_dates
            },
            "net_available_hours_by_date": {
                dt: round(max(0.0, _f(_cap_row(cap_map, line, dt, ctx_eff.plan_dates).get("net_available_hours"))), 4)
                for dt in derate_dates
            },
            "deferred_orders": list((ev.get("kpis") or {}).get("deferred_orders") or []),
        }
        if idx == 0:
            outage_output = out_qty
            outage_load = load
    win_net = round(sum(max(0.0, _f(_cap_row(cap_map, line, dt, ctx_eff.plan_dates).get("net_available_hours"))) for dt in derate_dates), 6)
    win_ot = round(sum(max(0.0, _f(_cap_row(cap_map, line, dt, ctx_eff.plan_dates).get("overtime_cap_hours"))) for dt in derate_dates), 6)
    return {
        "disruption_mode": mode,
        "capacity_ratio": ratio,
        "no_affected_work_orders": False,
        "derating_impact": eval_a.get("derating_impact"),
        "outage_window": {
            "line_code": line,
            "dates": derate_dates,
            "net_available_hours": win_net,
            "overtime_cap_hours": win_ot,
            "disruption_mode": mode,
            "capacity_ratio": ratio,
        },
        "outage_window_output_and_load": round(outage_output + outage_load, 6),
        "plans": {"A": eval_a, "B": eval_b, "C": eval_c},
    }


def plan_outage_event(
    ctx: PlanningContext,
    event: dict[str, Any],
    capacity_overrides: Any,
    *,
    active_rules: Any = None,
    extra_orders: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """GS-04 产线停机：A 保交期（前移+受控加班）/ B 控成本（顺延+压缩换型）/ C 平衡。

    支持 FULL_OUTAGE（停机日零产能）与 DERATING（按 capacity_ratio 降载）双模式；
    单 SKU、窗口首末/窗外停机与产能不足场景均返回部分满足方案与松弛建议，不抛错崩溃。
    """
    line = str(event.get("line_code") or "")
    mode, ratio = _resolve_disruption_mode(event, capacity_overrides)
    if mode == "DERATING":
        return _plan_derating_event(
            ctx, event, capacity_overrides, active_rules=active_rules,
            extra_orders=extra_orders, line=line, ratio=ratio,
        )
    outage_dates = set(_outage_dates_from_overrides(line, capacity_overrides))
    if not outage_dates and event.get("outage_start_time"):
        start = str(event["outage_start_time"])[:10]
        end = str(event.get("outage_end_time") or start)[:10]
        outage_dates = set(_date_list(start, end))
    baseline_eval = evaluate_plan(
        ctx, ctx.baseline_work_orders, capacity_overrides=capacity_overrides,
        active_rules=active_rules,
    )
    outage_wos = [
        w for w in ctx.baseline_work_orders
        if str(w.get("line_code")) == line and str(w.get("calendar_date"))[:10] in outage_dates
    ]
    if not outage_wos:
        plans = {}
        for label, why in (
            ("A", "停机窗口内无受影响工单，保持基线排程"),
            ("B", "停机窗口内无受影响工单，保持基线排程"),
            ("C", "停机窗口内无受影响工单，保持基线排程"),
        ):
            ev = copy.deepcopy(baseline_eval)
            _attach_outage_meta(
                ctx, ev, mode=mode, ratio=ratio, line=line,
                outage_dates=outage_dates, no_affected=True,
            )
            ev["outage_output_qty"] = 0.0
            ev["outage_window_load"] = 0.0
            ev["brief"] = build_decision_brief(label, why, baseline_eval, ev, "停机时段未命中任何基线工单，无需重排")
            plans[label] = ev
        cap_map = _capacity_map(ctx, capacity_overrides)
        win_net = round(sum(_f(_cap_row(cap_map, line, dt, ctx.plan_dates).get("net_available_hours")) for dt in sorted(outage_dates)), 6)
        win_ot = round(sum(_f(_cap_row(cap_map, line, dt, ctx.plan_dates).get("overtime_cap_hours")) for dt in sorted(outage_dates)), 6)
        return {
            "disruption_mode": mode,
            "capacity_ratio": ratio,
            "no_affected_work_orders": True,
            "outage_window": {
                "line_code": line,
                "dates": sorted(outage_dates),
                "net_available_hours": 0.0 if mode == "FULL_OUTAGE" else win_net,
                "overtime_cap_hours": 0.0 if mode == "FULL_OUTAGE" else win_ot,
                "disruption_mode": mode,
                "capacity_ratio": ratio,
            },
            "outage_window_output_and_load": 0.0,
            "plans": plans,
        }

    def _fallback() -> dict[str, Any]:
        return copy.deepcopy(baseline_eval)

    try:
        wos_a, deferred_a = _plan_outage_a(ctx, ctx.baseline_work_orders, line, outage_dates, capacity_overrides)
        eval_a = evaluate_plan(
            ctx, wos_a, deferred_orders=deferred_a, extra_orders=extra_orders,
            capacity_overrides=capacity_overrides, active_rules=active_rules,
        )
    except ValueError as exc:
        import logging
        logging.getLogger(__name__).warning("outage plan A degraded to partial baseline: %s", exc)
        eval_a = _fallback()
    eval_a = _attach_outage_meta(
        ctx, eval_a, mode=mode, ratio=ratio, line=line, outage_dates=outage_dates
    )
    eval_a["brief"] = build_decision_brief(
        "A", f"将 {line} 停机日工单前移到停机前可用工作日并受控加班吸收峰值",
        baseline_eval, eval_a, "保交期优先：把停机损失前移吸收，确保全部订单按期",
    )

    try:
        deferred_order_b = _choose_outage_deferral(ctx, line, outage_dates, active_rules, extra_orders=extra_orders)
        deferred_list_b = [deferred_order_b] if deferred_order_b else []
        wos_b, deferred_b = _plan_outage_pack(
            ctx, ctx.baseline_work_orders, line, outage_dates, capacity_overrides,
            deferred_orders=deferred_list_b, extra_orders=extra_orders, active_rules=active_rules,
        )
        eval_b = evaluate_plan(
            ctx, wos_b, deferred_orders=deferred_b, extra_orders=extra_orders,
            capacity_overrides=capacity_overrides, active_rules=active_rules,
        )
    except ValueError as exc:
        import logging
        logging.getLogger(__name__).warning("outage plan B degraded to partial baseline: %s", exc)
        eval_b = _fallback()
    eval_b = _attach_outage_meta(
        ctx, eval_b, mode=mode, ratio=ratio, line=line, outage_dates=outage_dates
    )
    rule_codes = [str(r.get("rule_code")) for r in _rule_list(active_rules) if str(r.get("constraint_strength")) == "HARD"]
    eval_b["brief"] = build_decision_brief(
        "B", f"不加班，压缩 {line} 换型批次并顺延最晚交期订单",
        baseline_eval, eval_b, "控成本换型优先：减少换型次数与加班，用单张非关键订单顺延换取产线可执行",
        rule_codes=rule_codes,
    )

    try:
        wos_c, deferred_c = _plan_outage_pack(
            ctx, ctx.baseline_work_orders, line, outage_dates, capacity_overrides,
            deferred_orders=[], extra_orders=extra_orders, active_rules=active_rules,
        )
        eval_c = evaluate_plan(
            ctx, wos_c, deferred_orders=deferred_c, extra_orders=extra_orders,
            capacity_overrides=capacity_overrides, active_rules=active_rules,
        )
    except ValueError as exc:
        import logging
        logging.getLogger(__name__).warning("outage plan C degraded to partial baseline: %s", exc)
        eval_c = _fallback()
    eval_c = _attach_outage_meta(
        ctx, eval_c, mode=mode, ratio=ratio, line=line, outage_dates=outage_dates
    )
    eval_c["brief"] = build_decision_brief(
        "C", f"不加班、不顺延，重排 {line} 工单并按净产能补齐停机缺口",
        baseline_eval, eval_c, "平衡推荐：全部订单按期且零加班、换型不增加",
        rule_codes=rule_codes,
    )
    outage_output = 0.0
    outage_load = 0.0
    for ev_name, ev in (("A", eval_a), ("B", eval_b), ("C", eval_c)):
        out_qty = sum(
            _f(w.get("qty")) for w in ev.get("work_orders", [])
            if str(w.get("line_code")) == line and str(w.get("calendar_date"))[:10] in outage_dates
        )
        load = sum(
            _f(v.get("load_hours")) for k, v in (ev.get("line_days") or {}).items()
            if str(v.get("line_code")) == line and str(v.get("calendar_date"))[:10] in outage_dates
        )
        ev["outage_output_qty"] = round(out_qty, 4)
        ev["outage_window_load"] = round(load, 6)
        if ev_name == "A":
            outage_output = out_qty
            outage_load = load
    cap_map = _capacity_map(ctx, capacity_overrides)
    win_net = round(sum(_f(_cap_row(cap_map, line, dt, ctx.plan_dates).get("net_available_hours")) for dt in sorted(outage_dates)), 6)
    win_ot = round(sum(_f(_cap_row(cap_map, line, dt, ctx.plan_dates).get("overtime_cap_hours")) for dt in sorted(outage_dates)), 6)
    return {
        "disruption_mode": mode,
        "capacity_ratio": ratio,
        "no_affected_work_orders": False,
        "outage_window": {
            "line_code": line,
            "dates": sorted(outage_dates),
            "net_available_hours": 0.0 if mode == "FULL_OUTAGE" else win_net,
            "overtime_cap_hours": 0.0 if mode == "FULL_OUTAGE" else win_ot,
            "disruption_mode": mode,
            "capacity_ratio": ratio,
        },
        "outage_window_output_and_load": round(outage_output + outage_load, 6),
        "plans": {"A": eval_a, "B": eval_b, "C": eval_c},
    }


# ─────────────────────────────────────────────────────────────────────────────
# GS-05 来料质检不合格：原料缺口 → 三方案（保留单张工单号/数量变更）
# ─────────────────────────────────────────────────────────────────────────────


def _trim_sku_production(
    ctx: PlanningContext,
    wos: list[dict[str, Any]],
    item_code: str,
    reduction: float,
    *,
    existing_for_new: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    remaining = round(float(reduction), 6)
    if remaining <= EPS:
        return [dict(w) for w in wos]
    item_wos = [
        (i, w) for i, w in enumerate(wos) if str(w.get("item_code")) == item_code and _f(w.get("qty")) > EPS
    ]
    if not item_wos:
        raise ValueError(f"无法在物料 {item_code} 扣减产量 {reduction}：没有工单")
    ordered = sorted(item_wos, key=lambda pair: (str(pair[1].get("calendar_date") or ""), pair[0]), reverse=True)
    # 优先在“数量足够一次扣完”的最近一张工单上调整；否则从最近工单依次整单扣/删
    chosen = None
    for idx, wo in ordered:
        if _f(wo.get("qty")) >= remaining - 1e-5:
            chosen = (idx, wo)
            break
    out = [dict(w) for w in wos]
    if chosen is not None:
        idx, wo = chosen
        new_qty = round(_f(wo["qty"]) - remaining, 4)
        if new_qty <= EPS:
            out.pop(idx)
        else:
            out[idx]["qty"] = new_qty
        return out
    for idx, wo in ordered:
        if remaining <= EPS:
            break
        qty = _f(out[idx].get("qty"))
        if qty <= remaining + 1e-5:
            remaining -= qty
            out[idx]["qty"] = 0.0
        else:
            out[idx]["qty"] = round(qty - remaining, 4)
            remaining = 0.0
    out = [w for w in out if _f(w.get("qty")) > EPS]
    if remaining > 1e-5:
        raise ValueError(f"物料 {item_code} 工单数量不足以扣减 {reduction}")
    return out


def _build_deferred_plan(
    ctx: PlanningContext,
    baseline_wos: list[dict[str, Any]],
    all_orders: list[dict[str, Any]],
    deferred_orders: list[dict[str, Any]],
    *,
    batch_overrides: Any = None,
    capacity_overrides: Any = None,
    active_rules: Any = None,
    extra_orders: list[dict[str, Any]] | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any], dict[str, float]]:
    deferred_map = _deferred_order_map(all_orders, deferred_orders)
    active = _active_orders(all_orders, deferred_map)
    wos = [dict(w) for w in baseline_wos]
    baseline_by_item: dict[str, float] = {}
    for w in baseline_wos:
        baseline_by_item[w["item_code"]] = baseline_by_item.get(w["item_code"], 0.0) + _f(w["qty"])
    affected_items = sorted({o["item_code"] for o in deferred_orders})
    for item in affected_items:
        target = _target_production(ctx, item, active)
        reduction = baseline_by_item.get(item, 0.0) - target
        if reduction > EPS:
            wos = _trim_sku_production(ctx, wos, item, reduction, existing_for_new=baseline_wos)
        elif reduction < -EPS:
            raise ValueError(f"顺延订单后 {item} 产量目标反增，需专用补产逻辑")
    evaluate = evaluate_plan(
        ctx, wos, deferred_orders=deferred_orders, extra_orders=extra_orders,
        capacity_overrides=capacity_overrides, batch_overrides=batch_overrides,
        active_rules=active_rules,
    )
    return wos, evaluate, baseline_by_item


def _order_gross_reduction(
    ctx: PlanningContext,
    all_orders: list[dict[str, Any]],
    order: dict[str, Any],
    combined: list[dict[str, Any]],
    mode_overrides: dict[str, str] | None = None,
) -> float:
    item = order["item_code"]
    before_active = _active_orders(all_orders, _deferred_order_map(all_orders, []))
    after_active = _active_orders(all_orders, _deferred_order_map(all_orders, combined))
    before = _gross_series(ctx, item, before_active, mode_overrides)
    after = _gross_series(ctx, item, after_active, mode_overrides)
    return round(sum(before.values()) - sum(after.values()), 6)


def _raw_saving_for_order(
    ctx: PlanningContext,
    all_orders: list[dict[str, Any]],
    order: dict[str, Any],
    combined: list[dict[str, Any]],
    raw_item: str,
) -> float:
    gross_red = _order_gross_reduction(ctx, all_orders, order, combined)
    if gross_red <= EPS:
        return 0.0
    comps = ctx.item_components.get(order["item_code"]) or []
    factor = sum(
        _f(c.get("qty_per_parent")) * (1.0 + _f(c.get("scrap_rate")))
        for c in comps
        if str(c.get("child_item_code")) == raw_item
    )
    return round(gross_red * factor, 4)


def plan_rm_qc_reject_event(
    ctx: PlanningContext,
    event: dict[str, Any],
    batch_overrides: Any,
    *,
    capacity_overrides: Any = None,
    active_rules: Any = None,
) -> dict[str, Any]:
    """GS-05 来料质检不合格：先算重排前阻塞工单，再生成 A/B/C 三方案。"""
    all_orders = _all_orders(ctx)
    baseline_eval = evaluate_plan(
        ctx, ctx.baseline_work_orders, batch_overrides=batch_overrides,
        capacity_overrides=capacity_overrides, active_rules=active_rules,
    )
    raw_base = baseline_eval["raw_material"]
    pre_blocked = {
        "count": len(raw_base.get("blocked_work_orders") or []),
        "blocked_work_orders": list(raw_base.get("blocked_keys") or []),
        "shortage_kg": round(_f(raw_base.get("total_shortage_kg")), 2),
        "allocation_assumption": raw_base.get("allocation_assumption") or "",
    }
    blocked = raw_base.get("blocked_work_orders") or []
    total_shortage = _f(raw_base.get("total_shortage_kg"))
    rejected_batch_no = ""
    if isinstance(event.get("batch_or_order_no"), str):
        rejected_batch_no = event["batch_or_order_no"]
    batch_status = "REJECTED"
    for b in raw_base.get("batches") or []:
        if str(b.get("batch_no")) == rejected_batch_no:
            batch_status = str(b.get("qc_status") or "REJECTED")
    inv_effect = raw_base.get("inventory_effect") or {}
    if not blocked or total_shortage <= EPS:
        raw_required = (raw_base.get("bom_explosion") or {}).get("raw_net_requirements") or {}
        transit_by_item: dict[str, float] = {}
        for tr in ctx.raw_in_transit:
            code = str(tr.get("item_code") or "")
            transit_by_item[code] = transit_by_item.get(code, 0.0) + _f(tr.get("in_transit_qty"))
        surplus_report = []
        for item, info in sorted(inv_effect.items()):
            usable = _f((info or {}).get("usable_available_qty"))
            required = _f(raw_required.get(item))
            available_total = usable + transit_by_item.get(item, 0.0)
            surplus_report.append({
                "item_code": item,
                "required_qty": round(required, 4),
                "usable_available_qty": round(usable, 4),
                "in_transit_qty": round(transit_by_item.get(item, 0.0), 4),
                "remaining_surplus_qty": round(max(0.0, available_total - required), 4),
            })
        plans_absorbed: dict[str, Any] = {}
        for label, why in (
            ("A", "拒收批次已被可用库存/合规在途完全吸收，无需调整工单"),
            ("B", "拒收批次已被可用库存/合规在途完全吸收，无需顺延或换型"),
            ("C", "拒收批次已被可用库存/合规在途完全吸收，保持基线排程"),
        ):
            ev = copy.deepcopy(baseline_eval)
            ev["status"] = "ABSORBED"
            ev["scheduling_suggestions"] = []
            ev["brief"] = build_decision_brief(label, why, baseline_eval, ev, "来料拒收后可用库存与在途仍满足需求，无需重排")
            plans_absorbed[label] = ev
        return {
            "status": "ABSORBED",
            "message": "拒收批次后仍无原料缺口，排程已被现有可用库存/合规在途吸收，不需要重排工单",
            "rejected_batch": {
                rejected_batch_no: {
                    "qc_status": batch_status,
                    "allocated_qty": round(_f(raw_base.get("rejected_batch_allocated_qty")), 4),
                }
            },
            "inventory_effect": inv_effect,
            "inventory_surplus_report": surplus_report,
            "pre_replan_blocked": pre_blocked,
            "plans": plans_absorbed,
        }
    first_blocked = blocked[0]
    raw_item = str(first_blocked.get("missing_item") or "")

    # 方案 A：保交期 —— 优先顺延被阻塞 SKU 的最低优先级订单，仅做最小产量扣减
    candidate_a = [
        o for o in all_orders
        if o["item_code"] == first_blocked["item_code"]
        and o["due_date"] == first_blocked["calendar_date"]
        and o["open_qty"] > EPS
    ]
    if not candidate_a:
        candidate_a = [o for o in all_orders if o["item_code"] == first_blocked["item_code"]]
    candidate_a.sort(key=lambda o: (-o["priority_level"], o["due_date"], o["order_no"]))
    if not candidate_a:
        plans_no_order: dict[str, Any] = {}
        for label in ("A", "B", "C"):
            ev = copy.deepcopy(baseline_eval)
            ev["status"] = "NO_DEFERRABLE_ORDER"
            ev["scheduling_suggestions"] = ["当前缺口对应物料没有可顺延客户订单，请评估跨线补产或调整原料到货"]
            ev["brief"] = build_decision_brief(
                label, "来料拒收造成缺口但未找到可顺延订单，保留基线并提示补产/调货",
                baseline_eval, ev, "缺少可顺延订单，需由人工确认补产或跨线方案",
            )
            plans_no_order[label] = ev
        return {
            "status": "NO_DEFERRABLE_ORDER",
            "message": "来料拒收导致原料缺口，但没有可顺延的客户订单，请评估跨线补产或紧急调货",
            "rejected_batch": {
                rejected_batch_no: {
                    "qc_status": batch_status,
                    "allocated_qty": round(_f(raw_base.get("rejected_batch_allocated_qty")), 4),
                }
            },
            "inventory_effect": inv_effect,
            "pre_replan_blocked": pre_blocked,
            "plans": plans_no_order,
        }
    order_a = candidate_a[0]
    deferred_a = [order_a]
    try:
        wos_a, eval_a, _ = _build_deferred_plan(
            ctx, ctx.baseline_work_orders, all_orders, deferred_a,
            batch_overrides=batch_overrides, capacity_overrides=capacity_overrides, active_rules=active_rules,
        )
    except ValueError as exc:
        import logging
        logging.getLogger(__name__).warning("rm qc plan A degraded to baseline: %s", exc)
        eval_a = copy.deepcopy(baseline_eval)
        eval_a["scheduling_suggestions"] = ["方案 A 无法在现有约束内完成扣减，请评估人工调整订单或跨线补产"]
    eval_a["brief"] = build_decision_brief(
        "A", f"剔除拒收批次后，顺延最低优先级订单 {order_a['order_no']} 并同步扣减对应工单",
        baseline_eval, eval_a, "保交期优先：只动最低等级订单释放被拒收批次占用的原料缺口，保住高优与其余订单",
    )

    # 方案 B：控成本换型 —— 在 A 基础上挑选可整段取消尾批换型的订单顺延
    deferred_candidates = [o for o in all_orders if o["order_no"] != order_a["order_no"]]
    best_b: tuple[tuple[Any, ...], list[dict[str, Any]], dict[str, Any], list[dict[str, Any]]] | None = None
    for cand in sorted(deferred_candidates, key=lambda o: (o["due_date"], o["order_no"]), reverse=True):
        if not cand["open_qty"] > EPS:
            continue
        combo = [order_a, cand]
        try:
            wos_b, eval_b_try, _ = _build_deferred_plan(
                ctx, ctx.baseline_work_orders, all_orders, combo,
                batch_overrides=batch_overrides, capacity_overrides=capacity_overrides, active_rules=active_rules,
            )
        except ValueError:
            continue
        if eval_b_try["kpis"]["hard_constraints"] != "OK":
            continue
        score = (
            eval_b_try["kpis"]["changeover_count"],
            eval_b_try["kpis"]["changeover_minutes"],
            eval_b_try.get("soft_penalty_score", 0.0),
            eval_b_try["kpis"]["overtime_hours"],
            -eval_b_try["kpis"]["otif_rate"],
            cand["due_date"],
            cand["order_no"],
        )
        if best_b is None or score < best_b[0]:
            best_b = (score, wos_b, eval_b_try, combo)
    if best_b is None:
        wos_b, eval_b, deferred_b = wos_a, eval_a, deferred_a
    else:
        _, wos_b, eval_b, deferred_b = best_b
    eval_b["brief"] = build_decision_brief(
        "B", "在来料缺口基础上顺延可取消尾批换型的订单，合并产线连续批次",
        baseline_eval, eval_b, "控成本换型优先：利用来料缺口同步取消尾批换型，以较少订单顺延换更少换型",
    )

    # 方案 C：平衡 —— 同一非 KA/C 客户的小单组合，刚好覆盖原料缺口且不改换型
    orders_by_customer: dict[str, list[dict[str, Any]]] = {}
    for o in all_orders:
        if o["customer_tier"] in ("KA", "C"):
            continue
        if o["open_qty"] <= EPS or o["customer_code"] == order_a["customer_code"]:
            continue
        orders_by_customer.setdefault(o["customer_code"], []).append(o)
    best_c: tuple[tuple[Any, ...], list[dict[str, Any]], dict[str, Any], list[dict[str, Any]]] | None = None
    for cust, cust_orders in sorted(orders_by_customer.items()):
        pool = sorted(cust_orders, key=lambda o: (o["due_date"], o["order_no"]))
        n = len(pool)
        for mask in range(1, 1 << n):
            if bin(mask).count("1") > 3:
                continue
            combo = [pool[i] for i in range(n) if mask & (1 << i)]
            saving = 0.0
            for o in combo:
                saving += _raw_saving_for_order(ctx, all_orders, o, combo + [order_a], raw_item)
            # 以“不含 A 方案首单”的平衡口径校验对整体缺口的覆盖
            saving = sum(_raw_saving_for_order(ctx, all_orders, o, combo, raw_item) for o in combo)
            if saving + 1e-6 < total_shortage:
                continue
            total_open = sum(_f(o["open_qty"]) for o in combo)
            try:
                wos_c, eval_c_try, _ = _build_deferred_plan(
                    ctx, ctx.baseline_work_orders, all_orders, combo,
                    batch_overrides=batch_overrides, capacity_overrides=capacity_overrides, active_rules=active_rules,
                )
            except ValueError:
                continue
            if eval_c_try["kpis"]["hard_constraints"] != "OK":
                continue
            score = (
                total_open,
                len(combo),
                eval_c_try["kpis"]["changeover_count"],
                eval_c_try.get("soft_penalty_score", 0.0),
                -eval_c_try["kpis"]["otif_rate"],
                cust,
                tuple(o["order_no"] for o in combo),
            )
            if best_c is None or score < best_c[0]:
                best_c = (score, wos_c, eval_c_try, combo)
    if best_c is None:
        wos_c, eval_c, deferred_c = wos_a, eval_a, deferred_a
    else:
        _, wos_c, eval_c, deferred_c = best_c
    eval_c["brief"] = build_decision_brief(
        "C", "从同一非 KA/C 客户的小单中挑选刚好覆盖原料缺口的组合，同步微调对应工单数量",
        baseline_eval, eval_c, "平衡推荐：不增换型、不加班，仅让少量预测外增量小单延期，保住高优与 C 类订单",
    )

    return {
        "status": "REPLAN_REQUIRED",
        "message": "来料拒收批次导致原料缺口，已生成 A/B/C 重排方案",
        "rejected_batch": {
            rejected_batch_no: {
                "qc_status": batch_status,
                "allocated_qty": round(_f((raw_base.get("rejected_batch_allocated_qty"))), 4),
            }
        },
        "inventory_effect": inv_effect,
        "pre_replan_blocked": pre_blocked,
        "plans": {"A": eval_a, "B": eval_b, "C": eval_c},
    }


# ─────────────────────────────────────────────────────────────────────────────
# GS-02 MTS/MTO 快切 / GS-07 字典试算 / GS-06 规则闭环辅助
# ─────────────────────────────────────────────────────────────────────────────


def plan_mto_switch(
    ctx: PlanningContext,
    conn: Any,
    item_code: str,
    *,
    effective_on: str | None = None,
) -> dict[str, Any]:
    """GS-02：按控制面生效版本把指定 SKU 切 MTO（预测权重 0，绑定真实订单）。"""
    eff_date = effective_on or ctx.plan_start
    pm = cp_svc.get_planning_mode(
        conn, ctx.tenant_id, item_code=item_code, effective_on=eff_date
    )
    mode = str(pm.get("plan_mode") or _plan_mode(ctx, item_code))
    forecast_weight = int(_f(pm.get("forecast_weight"), 1 if mode == "MTS" else 0))
    all_orders = _all_orders(ctx)
    sku_orders = [o for o in all_orders if o["item_code"] == item_code]
    sku_orders.sort(key=lambda o: (o["due_date"], o["order_no"]))
    gross_total = sum(_f(o["open_qty"]) for o in sku_orders) if mode == "MTO" else sum(
        _gross_series(ctx, item_code, _active_orders(all_orders, {})).values()
    )
    effective_ss = 0.0 if mode == "MTO" else _item_safety_stock(ctx, item_code)
    initial = _f(ctx.initial_available.get(item_code))
    planned_total = round(max(0.0, gross_total + effective_ss - initial), 4)

    line = _line_of_item(ctx, item_code)
    rate = _rate(ctx, item_code, line)
    # 将产出绑定到真实订单行（初始库存先冲抵，剩余由工单产出绑定）
    remaining_prod = planned_total
    production_links: dict[str, float] = {}
    for o in sku_orders:
        if remaining_prod <= EPS:
            break
        take = min(remaining_prod, _f(o["open_qty"]))
        if take > EPS:
            production_links[o["order_no"]] = round(take, 4)
            remaining_prod -= take
    planned_wos: list[dict[str, Any]] = []
    if planned_total > EPS:
        first_due = sku_orders[0]["due_date"] if sku_orders else ctx.plan_start
        planned_wos.append({
            "wo_no": f"WO-MTO-{item_code}",
            "calendar_date": first_due,
            "line_code": line,
            "item_code": item_code,
            "qty": planned_total,
            "rate_per_hour": rate,
            "linked_orders": list(production_links.keys()),
            "linked_qty": production_links,
        })
    linked_total = sum(_f(v) for v in production_links.values())
    mto_bound_pct = round(linked_total / planned_total, 4) if planned_total > EPS else 1.0
    bound_lines = [f"{o['order_no']}:{_fmt_qty(_f(o['open_qty']))}" for o in sku_orders]
    forecast_driven = 1 if (mode == "MTS" and forecast_weight > 0) else 0
    return {
        "item_code": item_code,
        "planning_mode": mode,
        "forecast_weight": forecast_weight,
        "forecast_driven_work_orders": forecast_driven,
        "gross_requirement_total": round(gross_total, 4),
        "effective_safety_stock": effective_ss,
        "planned_production_total": planned_total,
        "mto_output_bound_to_real_order_pct": 1.0 if mode == "MTO" and mto_bound_pct >= 0.9999 else mto_bound_pct,
        "bound_order_lines": bound_lines,
        "planned_work_orders": planned_wos,
        "control_plane_version_no": pm.get("version_no"),
        "profit_amount_nullable": None,
    }


def preview_formula_version_30d(
    conn: Any,
    tenant_id: str,
    term_code: str = "otif_rate",
    *,
    snapshot_date: str | None = None,
    days: int = 30,
) -> dict[str, Any]:
    """GS-07：读取业务数据字典生效版本并试算 v2 草稿 30 天历史影响（快照日动态解析，不写死）。"""
    effective_date, _source = dict_svc.resolve_snapshot_date(tenant_id, requested_date=snapshot_date)
    active = dict_svc.get_active_dictionary_term(conn, tenant_id, term_code, effective_on=effective_date)
    versions = [
        dict_svc.get_dictionary_term_version(conn, tenant_id, term_code, v)
        for v in (1, 2)
        if dict_svc.get_dictionary_term_version(conn, tenant_id, term_code, v) is not None
    ]
    v1 = next((v for v in versions if int(v.get("version_no") or 0) == 1), active)
    v2 = next((v for v in versions if int(v.get("version_no") or 0) == 2), None)
    if v2 is None:
        raise ValueError("业务数据字典缺少 v2 草稿版本")
    preview = dict_svc.preview_formula_version_30d(
        conn,
        tenant_id,
        term_code,
        str(v2.get("formula_expression") or ""),
        date_to=effective_date,
        days=days,
        persist=False,
    )
    profit = dict_svc.get_active_dictionary_term(conn, tenant_id, "profit_amount_nullable")

    def _round_or_none(value: Any, digits: int) -> float | None:
        if value is None:
            return None
        return round(_f(value), digits)

    no_data = bool(preview.get("no_data"))
    v1_value = v1.get("value") if v1 and v1.get("value") is not None else preview.get("old_value")
    return {
        term_code: {
            "v1": {
                "version_no": int(v1.get("version_no") or 1) if v1 else None,
                "status": str(v1.get("status") or "ACTIVE") if v1 else None,
                "formula_expression": str(v1.get("formula_expression") or "") if v1 else "",
                "value": _round_or_none(v1_value, 6),
            },
            "v2": {
                "version_no": int(v2.get("version_no") or 2),
                "status": str(v2.get("status") or "DRAFT"),
                "formula_expression": str(v2.get("formula_expression") or ""),
                "value": _round_or_none(preview.get("new_value"), 6),
                "by_item": {k: round(_f(v), 6) for k, v in (preview.get("by_item") or {}).items()},
                "delta": _round_or_none(preview.get("delta"), 6),
                "delta_pp": _round_or_none(preview.get("delta_pp"), 4),
            },
        },
        "history_snapshot": {
            effective_date: {term_code: _round_or_none(v1_value, 6)}
        },
        "effective_otif_rate_version": int(active.get("version_no")) if active and active.get("version_no") else None,
        "profit_amount_nullable": None if profit is None or profit.get("formula_expression") is None else profit.get("formula_expression"),
        "no_data": no_data,
        "reason": preview.get("reason") or ("NO_ACTIVE_DICTIONARY_TERM" if active is None else ""),
        "message": preview.get("message") or "",
    }


def confirm_and_rerun_with_rules(
    ctx: PlanningContext,
    conn: Any,
    event: dict[str, Any],
    capacity_overrides: Any,
    *,
    rule_code: str,
    customer_code: str,
    default_rule_code: str,
    approved_by: str = "system",
) -> dict[str, Any]:
    """GS-06：确认指定经验规则生效后重跑产线停机场景并统计命中（HARD 禁排约束生效）。"""
    rule_before = rule_svc.get_experience_rule(conn, ctx.tenant_id, rule_code)
    if rule_before is None:
        raise ValueError(f"经验规则 {rule_code} 不存在")
    pre = plan_outage_event(ctx, event, capacity_overrides, active_rules=[])
    pre_deferred = pre["plans"]["B"]["kpis"]["deferred_orders"]
    pre_deferred_cust: dict[str, list[str]] = {}
    for s in pre_deferred:
        order_no = s.split(":", 1)[0]
        o = _get_order(_all_orders(ctx), order_no)
        if o:
            pre_deferred_cust.setdefault(o["customer_code"], []).append(order_no)

    activated = rule_svc.confirm_activate_rule(conn, ctx.tenant_id, rule_code, approved_by=approved_by)
    active_rules = rule_svc.get_active_rules_for_context(
        conn, ctx.tenant_id, factory_code=ctx.factory_code, customer_code=customer_code
    )
    hit_before = int(activated.get("hit_count") or 0)
    post = plan_outage_event(ctx, event, capacity_overrides, active_rules=active_rules)
    hit_map = rule_svc.increment_rule_hits(conn, ctx.tenant_id, [rule_code])
    hit_after = int(hit_map.get(rule_code, hit_before + 1))
    rule_after = rule_svc.get_experience_rule(conn, ctx.tenant_id, rule_code) or {}

    default_rule = rule_svc.get_experience_rule(conn, ctx.tenant_id, default_rule_code) or {}
    rule_ctx_detail = rule_after.get("conflict_detail_json") or {}
    if isinstance(rule_ctx_detail, str):
        rule_ctx_detail = json.loads(rule_ctx_detail or "{}")
    note = str(rule_ctx_detail.get("note") or rule_after.get("title_zh") or RULE_NOTE_FALLBACK)
    # 校验目标客户订单在重跑方案 B 中按期比例
    target_orders = [o for o in _all_orders(ctx) if o["customer_code"] == customer_code]
    post_b = post["plans"]["B"]
    on_time_pct: dict[str, float] = {}
    for o in target_orders:
        on_time = _f((post_b.get("order_on_time_qty") or {}).get(o["order_no"]))
        on_time_pct[o["order_no"]] = round(on_time / _f(o["open_qty"]), 4) if _f(o["open_qty"]) > EPS else 1.0
    default_detail = default_rule.get("conflict_detail_json") or {}
    if isinstance(default_detail, str):
        default_detail = json.loads(default_detail or "{}")
    return {
        "pre_rerun_deferred_customer_orders": pre_deferred_cust.get(customer_code, []),
        "post_rerun_customer_on_time_pct": on_time_pct,
        "post_rerun_brief_why": str((post_b.get("brief") or {}).get("why") or ""),
        "post_rerun_plan": post_b,
        "rules": {
            rule_code: {
                "constraint_strength": str(rule_after.get("constraint_strength") or ""),
                "priority_weight": int(_f(rule_after.get("priority_weight"))),
                "compiled_dsl_json": rule_after.get("compiled_dsl_json"),
                "scope_json": rule_after.get("scope_json"),
                "conflict_check_status": str(rule_after.get("conflict_check_status") or ""),
                "status": str(rule_after.get("status") or ""),
                "hit_count": {"before": hit_before, "after": hit_after},
                "manual_escalation_note": note,
            },
            default_rule_code: {
                "constraint_strength": str(default_rule.get("constraint_strength") or ""),
                "priority_weight": int(_f(default_rule.get("priority_weight"))),
                "conflict_check_status": str(default_rule.get("conflict_check_status") or ""),
                "status": str(default_rule.get("status") or ""),
                "conflict_detail_result": str(default_detail.get("result") or ""),
            },
        },
        "default_rule_strength": str(default_rule.get("constraint_strength") or ""),
    }
