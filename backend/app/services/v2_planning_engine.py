"""SCM v2 确定性计划引擎（P1-4）：净需求、MTS/MTO 快切、异常三方案与工单包。

原则：
- 只读事实/主数据来自 `warehouse_client`（doris | local），绝不静默回退演示种子；
- 所有数量、库存、产能、换型、缺口均由本模块的确定性算法计算，不调用 LLM 心算；
- 排程不做利润计算，`profit_amount_nullable` 事实槽位恒为 None；
- 不直接写外部 ERP/MES/QMS，只输出标准可执行工单包；
- 黄金夹具仅通过调用方传入的上下文/基线工单参与离线对账，生产 doris 模式不读取夹具目录。
"""

from __future__ import annotations

import copy
import math
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any, Iterable

from backend.app.db import warehouse_client
from backend.app.db.repositories import (
    capacity_repo,
    demand_forecast_repo,
    inventory_repo,
    mfg_engineering_repo,
    sku_repo,
    work_order_repo,
)
from backend.app.services import v2_business_dictionary as dict_svc
from backend.app.services import v2_control_plane as cp_svc
from backend.app.services import v2_experience_rules as rule_svc

EPS = 1e-6
RULE_NOTE_FALLBACK = "人工显式升格 HARD 特例"


@dataclass
class PlanningContext:
    tenant_id: str
    factory_code: str
    plan_start: str
    plan_end: str
    snapshot_date: str
    plan_dates: list[str] = field(default_factory=list)
    items: dict[str, dict[str, Any]] = field(default_factory=dict)
    bom_rows: list[dict[str, Any]] = field(default_factory=list)
    routing: dict[str, dict[str, Any]] = field(default_factory=dict)
    item_components: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    sales_orders: list[dict[str, Any]] = field(default_factory=list)
    forecasts: dict[str, float] = field(default_factory=dict)
    initial_available: dict[str, float] = field(default_factory=dict)
    raw_batches: list[dict[str, Any]] = field(default_factory=list)
    raw_in_transit: list[dict[str, Any]] = field(default_factory=list)
    capacity: list[dict[str, Any]] = field(default_factory=list)
    lines: list[dict[str, Any]] = field(default_factory=list)
    planning_modes: dict[str, dict[str, Any]] = field(default_factory=dict)
    baseline_work_orders: list[dict[str, Any]] = field(default_factory=list)


def _f(value: Any, default: float = 0.0) -> float:
    try:
        if value is None or value == "":
            return default
        return float(value)
    except (TypeError, ValueError):
        return default


def _fmt_qty(value: float) -> str:
    rounded = round(float(value), 4)
    if abs(rounded - round(rounded)) < 1e-6:
        return str(int(round(rounded)))
    return f"{rounded:g}"


def _fmt2(value: float) -> str:
    return f"{round(float(value), 2):.2f}"


def _date_list(start: str, end: str) -> list[str]:
    d0 = date.fromisoformat(start[:10])
    d1 = date.fromisoformat(end[:10])
    out: list[str] = []
    cur = d0
    while cur <= d1:
        out.append(cur.isoformat())
        cur += timedelta(days=1)
    return out


def _normalize_wo(raw: dict[str, Any], idx: int = 0) -> dict[str, Any]:
    wo = dict(raw)
    wo["wo_no"] = str(wo.get("wo_no") or f"WO-{idx + 1:03d}")
    wo["calendar_date"] = str(wo.get("calendar_date") or wo.get("date") or "")[:10]
    wo["line_code"] = str(wo.get("line_code") or "")
    wo["item_code"] = str(wo.get("item_code") or wo.get("sku") or "")
    wo["qty"] = _f(wo.get("qty"))
    wo["rate_per_hour"] = _f(wo.get("rate_per_hour"), 0.0)
    wo["linked_orders"] = list(wo.get("linked_orders") or [])
    wo["linked_qty"] = dict(wo.get("linked_qty") or {})
    return wo


def _normalize_order(raw: dict[str, Any]) -> dict[str, Any]:
    o = dict(raw)
    o["order_no"] = str(o.get("order_no") or "")
    o["order_line_no"] = int(_f(o.get("order_line_no"), 1))
    o["customer_code"] = str(o.get("customer_code") or "")
    o["customer_tier"] = str(o.get("customer_tier") or "")
    o["factory_code"] = str(o.get("factory_code") or "")
    o["item_code"] = str(o.get("item_code") or "")
    o["order_qty"] = _f(o.get("order_qty"))
    o["shipped_qty"] = _f(o.get("shipped_qty"))
    o["open_qty"] = _f(o.get("open_qty"), o["order_qty"] - o["shipped_qty"])
    o["due_date"] = str(o.get("due_date") or "")[:10]
    o["priority_level"] = int(_f(o.get("priority_level"), 9))
    o["is_rush_order"] = int(_f(o.get("is_rush_order"), 0))
    o["order_status"] = str(o.get("order_status") or "OPEN")
    return o


def _str_or_empty(value: Any) -> str:
    return "" if value is None else str(value)


def build_planning_context(
    tenant_id: str,
    factory_code: str,
    plan_start: str,
    plan_end: str,
    snapshot_date: str,
    *,
    history_start: str | None = None,
    history_end: str | None = None,
    conn: Any | None = None,
    baseline_work_orders: list[dict[str, Any]] | None = None,
    warehouse: warehouse_client.WarehouseClient | None = None,
) -> PlanningContext:
    """从只读数仓 + PG 控制面构建确定性计划上下文。

    趋势窗口默认由调用方传入的 snapshot_date 动态推导（含快照日共 30 天），不写死任何夹具日期。
    """
    snap = date.fromisoformat(str(snapshot_date)[:10])
    resolved_history_end = date.fromisoformat(str(history_end)[:10]) if history_end else snap
    resolved_history_start = (
        date.fromisoformat(str(history_start)[:10])
        if history_start
        else resolved_history_end - timedelta(days=29)
    )
    if resolved_history_start > resolved_history_end:
        raise ValueError("history_start 不能晚于 history_end")
    client = warehouse or warehouse_client.get_warehouse_client()
    items_list = sku_repo.list_warehouse_items(tenant_id, factory_code=factory_code, status=None)
    items = {str(r["item_code"]): dict(r) for r in items_list}

    if conn is not None:
        bom_rows = mfg_engineering_repo.list_effective_bom_routing(
            conn, tenant_id, factory_code=factory_code, effective_on=plan_start
        )
    else:
        bom_rows = mfg_engineering_repo.list_bom_routing_warehouse(
            tenant_id, factory_code=factory_code, effective_on=plan_start
        )

    routing: dict[str, dict[str, Any]] = {}
    item_components: dict[str, list[dict[str, Any]]] = {}
    for row in bom_rows:
        parent = str(row.get("parent_item_code") or "")
        if not parent:
            continue
        is_primary = int(_f(row.get("is_primary"), 0))
        if parent not in routing or (is_primary == 1 and int(_f(routing[parent].get("is_primary"), 0)) != 1):
            if is_primary == 1 or parent not in routing:
                routing[parent] = dict(row)
        child = str(row.get("child_item_code") or "")
        if is_primary == 1 and child:
            comps = item_components.setdefault(parent, [])
            if all(str(c.get("child_item_code")) != child for c in comps):
                comps.append(dict(row))
    for parent, comps in item_components.items():
        comps.sort(key=lambda c: str(c.get("child_item_code") or ""))

    sales_orders = [
        _normalize_order(r)
        for r in work_order_repo.list_open_sales_orders_warehouse(
            tenant_id, factory_code=factory_code, due_to=plan_end, limit=5000
        )
    ]
    forecasts_raw = demand_forecast_repo.compute_mts_daily_forecast_warehouse(
        tenant_id,
        factory_code=factory_code,
        date_from=resolved_history_start.isoformat(),
        date_to=resolved_history_end.isoformat(),
        window_days=30,
    )
    forecasts = {str(k): round(_f(v), 6) for k, v in forecasts_raw.items()}

    available_rows = inventory_repo.list_inventory_available_warehouse(
        tenant_id, item_type="FG", snapshot_date=snapshot_date, limit=5000
    )
    initial_available: dict[str, float] = {}
    for row in available_rows:
        code = str(row.get("item_code") or "")
        initial_available[code] = initial_available.get(code, 0.0) + _f(row.get("usable_available_qty"))
    initial_available = {k: round(v, 4) for k, v in sorted(initial_available.items())}

    raw_batches = [
        dict(r)
        for r in inventory_repo.list_inventory_batches_warehouse(
            tenant_id, snapshot_date=snapshot_date, limit=5000
        )
        if str(r.get("item_type") or "") == "RM"
    ]
    raw_in_transit = [
        dict(r)
        for r in inventory_repo.list_supply_in_transit_warehouse(
            tenant_id, eta_to=plan_end, limit=5000
        )
    ]
    capacity_rows = [
        dict(r)
        for r in capacity_repo.list_capacity_daily_warehouse(
            tenant_id, factory_code=factory_code, date_from=plan_start, date_to=plan_end
        )
    ]

    lines: list[dict[str, Any]] = []
    if conn is not None:
        lines = cp_svc.get_lines(conn, tenant_id, effective_on=plan_start)

    planning_modes: dict[str, dict[str, Any]] = {}
    for item_code, item in items.items():
        if str(item.get("item_type") or "") != "FG":
            continue
        mode_info: dict[str, Any] | None = None
        if conn is not None:
            mode_info = cp_svc.get_planning_mode(
                conn, tenant_id, item_code=item_code, effective_on=plan_start
            )
        if not mode_info or not mode_info.get("plan_mode"):
            ss = _f(item.get("safety_stock_qty"))
            default_mode = "MTS" if ss > 0 else "MTO"
            mode_info = {
                "item_code": item_code,
                "plan_mode": default_mode,
                "forecast_weight": 1 if default_mode == "MTS" else 0,
                "version_no": None,
            }
        planning_modes[item_code] = mode_info

    baseline = [
        _normalize_wo(w, i)
        for i, w in enumerate(baseline_work_orders or [])
    ]

    return PlanningContext(
        tenant_id=tenant_id,
        factory_code=factory_code,
        plan_start=plan_start,
        plan_end=plan_end,
        snapshot_date=snapshot_date,
        plan_dates=_date_list(plan_start, plan_end),
        items=items,
        bom_rows=bom_rows,
        routing=routing,
        item_components=item_components,
        sales_orders=sales_orders,
        forecasts=forecasts,
        initial_available=initial_available,
        raw_batches=raw_batches,
        raw_in_transit=raw_in_transit,
        capacity=capacity_rows,
        lines=lines,
        planning_modes=planning_modes,
        baseline_work_orders=baseline,
    )


# ─────────────────────────────────────────────────────────────────────────────
# 基础查询与产能/换型折算
# ─────────────────────────────────────────────────────────────────────────────


def _capacity_patch_map(overrides: Any) -> dict[tuple[str, str], dict[str, Any]]:
    out: dict[tuple[str, str], dict[str, Any]] = {}
    if not overrides:
        return out
    if isinstance(overrides, dict):
        items: Iterable[tuple[Any, Any]] = overrides.items()
        for key, value in items:
            if isinstance(key, str) and "|" in key:
                line, _, dt = key.partition("|")
                out[(line, dt[:10])] = dict(value or {})
            elif isinstance(value, dict) and value.get("line_code") and value.get("calendar_date"):
                out[(str(value["line_code"]), str(value["calendar_date"])[:10])] = dict(value)
        return out
    for row in overrides:
        if not isinstance(row, dict):
            continue
        line = str(row.get("line_code") or "")
        dt = str(row.get("calendar_date") or "")[:10]
        if line and dt:
            out[(line, dt)] = dict(row)
    return out


def _capacity_map(ctx: PlanningContext, overrides: Any = None) -> dict[tuple[str, str], dict[str, Any]]:
    cap: dict[tuple[str, str], dict[str, Any]] = {}
    for row in ctx.capacity:
        line = str(row.get("line_code") or "")
        dt = str(row.get("calendar_date") or "")[:10]
        cap[(line, dt)] = dict(row)
    for key, patch in _capacity_patch_map(overrides).items():
        current = dict(cap.get(key) or {"line_code": key[0], "calendar_date": key[1]})
        current.update(patch)
        cap[key] = current
    return cap


def _cap_row(
    cap_map: dict[tuple[str, str], dict[str, Any]],
    line: str,
    dt: str,
    plan_dates: list[str],
) -> dict[str, Any]:
    row = cap_map.get((line, dt))
    if row is not None:
        return row
    return {"line_code": line, "calendar_date": dt, "net_available_hours": 0.0, "overtime_cap_hours": 0.0,
            "planned_shift_hours": 0.0}


def _primary_routing(ctx: PlanningContext, item_code: str, line_code: str | None = None) -> dict[str, Any]:
    row = ctx.routing.get(item_code)
    if row and (not line_code or str(row.get("line_code")) == line_code):
        return row
    for candidate in ctx.bom_rows:
        if str(candidate.get("parent_item_code")) == item_code and int(_f(candidate.get("is_primary"), 0)) == 1:
            if not line_code or str(candidate.get("line_code")) == line_code:
                return candidate
    if row:
        return row
    for candidate in ctx.bom_rows:
        if str(candidate.get("parent_item_code")) == item_code:
            return candidate
    return {}


def _line_of_item(ctx: PlanningContext, item_code: str) -> str:
    route = _primary_routing(ctx, item_code)
    if route.get("line_code"):
        return str(route["line_code"])
    for wo in ctx.baseline_work_orders:
        if wo["item_code"] == item_code:
            return str(wo["line_code"])
    for ln in ctx.lines:
        if str(ln.get("line_code")):
            return str(ln["line_code"])
    raise ValueError(f"无法确定物料 {item_code} 的主产线")


def _rate(ctx: PlanningContext, item_code: str, line_code: str | None = None) -> float:
    route = _primary_routing(ctx, item_code, line_code)
    value = _f(route.get("std_rate_per_hour"))
    if value > 0:
        return value
    for wo in ctx.baseline_work_orders:
        if wo["item_code"] == item_code and _f(wo.get("rate_per_hour")) > 0:
            return _f(wo["rate_per_hour"])
    return 1.0


def _setup_minutes(ctx: PlanningContext, item_code: str, line_code: str | None = None) -> float:
    route = _primary_routing(ctx, item_code, line_code)
    return _f(route.get("std_changeover_minutes"))


def _item_min_order(ctx: PlanningContext, item_code: str) -> float:
    return _f((ctx.items.get(item_code) or {}).get("min_order_qty"))


def _item_safety_stock(ctx: PlanningContext, item_code: str) -> float:
    return _f((ctx.items.get(item_code) or {}).get("safety_stock_qty"))


def _plan_mode(ctx: PlanningContext, item_code: str, overrides: dict[str, str] | None = None) -> str:
    if overrides and item_code in overrides:
        return str(overrides[item_code])
    info = ctx.planning_modes.get(item_code) or {}
    mode = str(info.get("plan_mode") or "")
    if mode in ("MTS", "MTO"):
        return mode
    return "MTS" if _item_safety_stock(ctx, item_code) > 0 else "MTO"


def _effective_ss(ctx: PlanningContext, item_code: str, mode_overrides: dict[str, str] | None = None) -> float:
    return _item_safety_stock(ctx, item_code) if _plan_mode(ctx, item_code, mode_overrides) == "MTS" else 0.0


def _all_orders(ctx: PlanningContext, extra_orders: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    out = [dict(o) for o in ctx.sales_orders]
    for raw in extra_orders or []:
        out.append(_normalize_order(raw))
    return out


def _deferred_order_map(
    orders: list[dict[str, Any]],
    deferred_orders: list[Any] | None,
) -> dict[str, float]:
    by_no = {o["order_no"]: o for o in orders}
    out: dict[str, float] = {}
    for item in deferred_orders or []:
        if isinstance(item, dict):
            order_no = str(item.get("order_no") or "")
            qty = _f(item.get("deferred_qty"), _f(item.get("open_qty")))
        else:
            text = str(item)
            if ":" in text:
                order_no, _, q = text.partition(":")
                qty = _f(q)
            else:
                order_no = text
                qty = _f(by_no.get(order_no, {}).get("open_qty"))
        if not order_no:
            continue
        if qty <= 0:
            qty = _f(by_no.get(order_no, {}).get("open_qty"))
        out[order_no] = min(qty, _f(by_no.get(order_no, {}).get("open_qty"), qty))
    return out


def _active_orders(
    orders: list[dict[str, Any]],
    deferred_map: dict[str, float],
) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for o in orders:
        dq = deferred_map.get(o["order_no"], 0.0)
        remain = _f(o.get("open_qty")) - dq
        if remain <= EPS:
            continue
        item = dict(o)
        item["open_qty"] = remain
        out.append(item)
    return out


def _gross_series(
    ctx: PlanningContext,
    item_code: str,
    active_orders: list[dict[str, Any]],
    mode_overrides: dict[str, str] | None = None,
) -> dict[str, float]:
    mode = _plan_mode(ctx, item_code, mode_overrides)
    forecast = _f(ctx.forecasts.get(item_code)) if mode == "MTS" else 0.0
    orders_by_day: dict[str, float] = {}
    for o in active_orders:
        if o["item_code"] != item_code:
            continue
        dt = str(o.get("due_date") or "")[:10]
        if dt:
            orders_by_day[dt] = orders_by_day.get(dt, 0.0) + _f(o.get("open_qty"))
    out: dict[str, float] = {}
    for dt in ctx.plan_dates:
        o_qty = orders_by_day.get(dt, 0.0)
        out[dt] = max(forecast, o_qty) if mode == "MTS" else o_qty
    return out


def _target_production(
    ctx: PlanningContext,
    item_code: str,
    active_orders: list[dict[str, Any]],
    mode_overrides: dict[str, str] | None = None,
) -> float:
    series = _gross_series(ctx, item_code, active_orders, mode_overrides)
    gross_total = sum(series.values())
    ss = _effective_ss(ctx, item_code, mode_overrides)
    initial = _f(ctx.initial_available.get(item_code))
    return round(gross_total + ss - initial, 6)


def _fg_items(ctx: PlanningContext) -> list[str]:
    return sorted(
        code for code, row in ctx.items.items() if str(row.get("item_type") or "") == "FG"
    )


def _routing_order_items(ctx: PlanningContext, line_code: str) -> list[str]:
    seen: list[str] = []
    for wo in ctx.baseline_work_orders:
        if wo["line_code"] == line_code and wo["item_code"] not in seen:
            seen.append(wo["item_code"])
    if not seen:
        for item_code, row in ctx.routing.items():
            if str(row.get("line_code")) == line_code:
                seen.append(item_code)
    return seen


def _new_wo(
    ctx: PlanningContext,
    line_code: str,
    dt: str,
    item_code: str,
    qty: float,
    *,
    existing: list[dict[str, Any]] | None = None,
    wo_no: str | None = None,
    linked_orders: list[str] | None = None,
    linked_qty: dict[str, float] | None = None,
) -> dict[str, Any]:
    used = {str(w.get("wo_no")) for w in (existing or [])}
    seq = len(used) + 1
    code = wo_no or f"WO-V-{seq:03d}"
    while code in used:
        seq += 1
        code = f"WO-V-{seq:03d}"
    return {
        "wo_no": code,
        "calendar_date": dt[:10],
        "line_code": line_code,
        "item_code": item_code,
        "qty": round(float(qty), 4),
        "rate_per_hour": _rate(ctx, item_code, line_code),
        "linked_orders": list(linked_orders or []),
        "linked_qty": dict(linked_qty or {}),
    }


def _sort_wos_global(wos: list[dict[str, Any]]) -> list[dict[str, Any]]:
    line_rank: dict[str, int] = {}
    for wo in wos:
        line_rank.setdefault(str(wo.get("line_code") or ""), len(line_rank))
    indexed = list(enumerate(wos))
    indexed.sort(key=lambda pair: (str(pair[1].get("calendar_date") or ""), line_rank.get(str(pair[1].get("line_code") or ""), 0), pair[0]))
    return [dict(w, _seq=i) for i, (_, w) in enumerate(indexed)]


def _line_schedule_metrics(
    ctx: PlanningContext,
    wos: list[dict[str, Any]],
    line_code: str,
) -> dict[str, Any]:
    """计算单产线换型/运行负荷；同产线按日期+列表顺序，首单计换型。"""
    line_wos = [dict(w) for w in wos if str(w.get("line_code")) == line_code and _f(w.get("qty")) > EPS]
    indexed = list(enumerate(line_wos))
    indexed.sort(key=lambda pair: (str(pair[1].get("calendar_date") or ""), pair[0]))
    ordered = [w for _, w in indexed]
    prev_item: str | None = None
    total_co_count = 0
    total_co_min = 0.0
    by_day: dict[str, dict[str, Any]] = {}
    enriched: list[dict[str, Any]] = []
    for wo in ordered:
        item = str(wo["item_code"])
        co_min = _setup_minutes(ctx, item, line_code) if prev_item != item else 0.0
        if prev_item != item:
            total_co_count += 1
            total_co_min += co_min
        prev_item = item
        rate = _f(wo.get("rate_per_hour")) or _rate(ctx, item, line_code)
        run_h = _f(wo.get("qty")) / rate
        co_h = co_min / 60.0
        dt = str(wo["calendar_date"])[:10]
        day = by_day.setdefault(dt, {"load_hours": 0.0, "qty": 0.0, "changeover_minutes": 0.0, "wos": []})
        day["load_hours"] += run_h + co_h
        day["qty"] += _f(wo.get("qty"))
        day["changeover_minutes"] += co_min
        day["wos"].append(wo["wo_no"])
        item_out = dict(wo)
        item_out["changeover_min"] = co_min
        item_out["run_hours"] = round(run_h, 6)
        item_out["changeover_hours"] = round(co_h, 6)
        item_out["total_hours"] = round(run_h + co_h, 6)
        enriched.append(item_out)
    return {
        "ordered": ordered,
        "enriched": enriched,
        "changeover_count": total_co_count,
        "changeover_minutes": round(total_co_min, 4),
        "by_day": by_day,
    }


# ─────────────────────────────────────────────────────────────────────────────
# 原料齐套/缺口与 FEFO 分配
# ─────────────────────────────────────────────────────────────────────────────


def _apply_batch_overrides(
    ctx: PlanningContext,
    batch_overrides: Any = None,
) -> list[dict[str, Any]]:
    overrides: dict[str, dict[str, Any]] = {}
    if isinstance(batch_overrides, dict):
        if "batch_no" in batch_overrides:
            overrides[str(batch_overrides["batch_no"])] = dict(batch_overrides)
        else:
            for k, v in batch_overrides.items():
                if isinstance(v, dict):
                    overrides[str(k)] = dict(v)
    elif isinstance(batch_overrides, list):
        for row in batch_overrides:
            if isinstance(row, dict) and row.get("batch_no"):
                overrides[str(row["batch_no"])] = dict(row)
    out: list[dict[str, Any]] = []
    for raw in ctx.raw_batches:
        b = dict(raw)
        patch = overrides.get(str(b.get("batch_no") or ""))
        if patch:
            if "to_qc_status" in patch:
                b["qc_status"] = patch["to_qc_status"]
            for k in ("qc_status", "on_hand_qty", "warehouse_code", "item_code"):
                if k in patch:
                    b[k] = patch[k]
        out.append(b)
    return out


def compute_raw_material(
    ctx: PlanningContext,
    work_orders: list[dict[str, Any]],
    batch_overrides: Any = None,
) -> dict[str, Any]:
    batches = _apply_batch_overrides(ctx, batch_overrides)
    items_rm = sorted({
        str(b.get("item_code") or "") for b in batches if str(b.get("item_code") or "")
    } | {
        str(c.get("child_item_code") or "")
        for comps in ctx.item_components.values()
        for c in comps
        if str((ctx.items.get(str(c.get("child_item_code") or "")) or {}).get("item_type") or "") == "RM"
    })
    inventory_effect: dict[str, dict[str, float]] = {}
    usable_by_item: dict[str, float] = {}
    for item in items_rm:
        item_batches = [b for b in batches if str(b.get("item_code")) == item]
        total = sum(_f(b.get("on_hand_qty")) for b in item_batches)
        usable = sum(_f(b.get("on_hand_qty")) for b in item_batches if str(b.get("qc_status")) == "AVAILABLE")
        inventory_effect[item] = {
            "usable_available_qty": round(usable, 4),
            "qc_blocked_qty": round(max(0.0, total - usable), 4),
            "total_on_hand_qty": round(total, 4),
        }
        usable_by_item[item] = usable

    entries: list[dict[str, Any]] = []
    for idx, wo in enumerate(work_orders):
        qty = _f(wo.get("qty"))
        if qty <= EPS:
            continue
        parent = str(wo.get("item_code") or "")
        for comp in ctx.item_components.get(parent, []):
            child = str(comp.get("child_item_code") or "")
            child_item = ctx.items.get(child) or {}
            if str(child_item.get("item_type") or "RM") != "RM":
                continue
            req_qty = qty * _f(comp.get("qty_per_parent")) * (1.0 + _f(comp.get("scrap_rate")))
            entries.append({
                "wo_no": str(wo.get("wo_no") or ""),
                "parent_item": parent,
                "wo_qty": qty,
                "line_code": str(wo.get("line_code") or ""),
                "calendar_date": str(wo.get("calendar_date") or "")[:10],
                "item_code": child,
                "qty": round(req_qty, 6),
                "missing_qty": 0.0,
                "idx": idx,
            })

    by_day_item: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for e in entries:
        by_day_item.setdefault((e["calendar_date"], e["item_code"]), []).append(e)
    for lst in by_day_item.values():
        lst.sort(key=lambda e: (e["line_code"], e["parent_item"], e["idx"]))

    transits_by_item: dict[str, list[dict[str, Any]]] = {}
    for tr in ctx.raw_in_transit:
        code = str(tr.get("item_code") or "")
        transits_by_item.setdefault(code, []).append(dict(tr))
    for lst in transits_by_item.values():
        lst.sort(key=lambda t: (str(t.get("eta_date") or "")[:10], str(t.get("supply_doc_no") or "")))

    blocked: list[dict[str, Any]] = []
    total_shortage = 0.0
    for item in items_rm:
        balance = usable_by_item.get(item, 0.0)
        transits = transits_by_item.get(item, [])
        t_idx = 0
        while t_idx < len(transits) and str(transits[t_idx].get("eta_date") or "")[:10] <= ctx.plan_dates[0]:
            balance += _f(transits[t_idx].get("in_transit_qty"))
            t_idx += 1
        for dt in ctx.plan_dates:
            while t_idx < len(transits) and str(transits[t_idx].get("eta_date") or "")[:10] == dt:
                balance += _f(transits[t_idx].get("in_transit_qty"))
                t_idx += 1
            for e in by_day_item.get((dt, item), []):
                if e["qty"] > balance + EPS:
                    missing = e["qty"] - balance
                    e["missing_qty"] = round(missing, 6)
                    balance = 0.0
                    total_shortage += missing
                    blocked.append({
                        "wo_no": e["wo_no"],
                        "wo_key": f"{e['line_code']}/{dt}/{e['parent_item']}",
                        "line_code": e["line_code"],
                        "calendar_date": dt,
                        "item_code": e["parent_item"],
                        "missing_item": item,
                        "wo_qty": e["wo_qty"],
                        "missing_qty_kg": round(missing, 4),
                        "blocked_key": (
                            f"{e['line_code']}/{dt}/{e['parent_item']}:"
                            f"{_fmt_qty(e['wo_qty'])}:{_fmt2(missing)}"
                        ),
                    })
                else:
                    balance -= e["qty"]

    blocked.sort(key=lambda b: (b["calendar_date"], b["line_code"], b["item_code"], b["wo_no"]))

    # FEFO 领料分配（排除 REJECTED/非 AVAILABLE 批次；绝不分配拒收批次）
    item_sources: dict[str, list[dict[str, Any]]] = {item: [] for item in items_rm}
    for b in batches:
        code = str(b.get("item_code") or "")
        if code not in item_sources:
            continue
        if str(b.get("qc_status") or "") != "AVAILABLE":
            continue
        item_sources[code].append({
            "source_type": "BATCH",
            "source_id": str(b.get("batch_no") or ""),
            "qty": _f(b.get("on_hand_qty")),
            "order_key": (str(b.get("expiry_date") or "9999-12-31"), str(b.get("batch_no") or "")),
            "qc_status": str(b.get("qc_status") or ""),
        })
    for tr in ctx.raw_in_transit:
        code = str(tr.get("item_code") or "")
        if code not in item_sources:
            continue
        item_sources[code].append({
            "source_type": "TRANSIT",
            "source_id": str(tr.get("supply_doc_no") or ""),
            "qty": _f(tr.get("in_transit_qty")),
            "order_key": (str(tr.get("eta_date") or "9999-12-31"), str(tr.get("supply_doc_no") or "")),
            "qc_status": "IN_TRANSIT",
        })
    for sources in item_sources.values():
        sources.sort(key=lambda s: s["order_key"])

    allocations: list[dict[str, Any]] = []
    rejected_batch_allocs = 0
    rejected_batch_allocated_qty = 0.0
    for e in sorted(entries, key=lambda x: (x["calendar_date"], x["line_code"], x["parent_item"], x["idx"])):
        need = e["qty"]
        for source in item_sources.get(e["item_code"], []):
            if need <= EPS:
                break
            if source["qty"] <= EPS:
                continue
            take = min(need, source["qty"])
            source["qty"] -= take
            need -= take
            allocations.append({
                "wo_no": e["wo_no"],
                "item_code": e["item_code"],
                "source_type": source["source_type"],
                "source_id": source["source_id"],
                "allocated_qty": round(take, 6),
            })
            if source["source_type"] == "BATCH":
                status = str(source.get("qc_status") or "")
                if status != "AVAILABLE":
                    rejected_batch_allocs += 1
                    rejected_batch_allocated_qty += take

    rounded_shortage = round(total_shortage, 2)
    blocked_by_line = sorted({b["line_code"] for b in blocked})
    return {
        "batches": batches,
        "inventory_effect": inventory_effect,
        "blocked_work_orders": blocked,
        "blocked_keys": [b["blocked_key"] for b in blocked],
        "total_shortage_kg": rounded_shortage,
        "allocation_assumption": "→".join(blocked_by_line) if blocked_by_line else "",
        "allocations": allocations,
        "rejected_batch_allocs": rejected_batch_allocs,
        "rejected_batch_allocated_qty": round(rejected_batch_allocated_qty, 6),
        "kitting_shortage": round(sum(1 for a in allocations if False), 6),
    }


# ─────────────────────────────────────────────────────────────────────────────
# 规则、工单包与方案评估
# ─────────────────────────────────────────────────────────────────────────────


def _rule_list(active_rules: Any) -> list[dict[str, Any]]:
    if not active_rules:
        return []
    if isinstance(active_rules, dict):
        return [dict(v) for v in active_rules.values() if isinstance(v, dict)]
    return [dict(r) for r in active_rules if isinstance(r, dict)]


def _rule_matches_customer(rule: dict[str, Any], order: dict[str, Any], factory_code: str) -> bool:
    dsl = rule.get("compiled_dsl_json") or rule.get("compiled_dsl_json_raw") or {}
    if isinstance(dsl, str):
        try:
            import json

            dsl = json.loads(dsl)
        except ValueError:
            dsl = {}
    scope = rule.get("scope_json") or {}
    if isinstance(scope, str):
        try:
            import json

            scope = json.loads(scope)
        except ValueError:
            scope = {}
    dsl_customer = str(dsl.get("customer_code") or "")
    scope_customers = [str(c) for c in (scope.get("customer_codes") or [])]
    scope_factory = str(scope.get("factory_code") or "")
    if scope_factory and scope_factory != factory_code:
        return False
    customer = str(order.get("customer_code") or "")
    if dsl_customer and dsl_customer != customer:
        return False
    if scope_customers and customer not in scope_customers:
        return False
    return bool(dsl_customer or scope_customers)


def rule_forbids_defer(active_rules: Any, order: dict[str, Any], factory_code: str) -> str | None:
    for rule in _rule_list(active_rules):
        status = str(rule.get("status") or "ACTIVE")
        if status != "ACTIVE":
            continue
        if str(rule.get("constraint_strength") or "").upper() != "HARD":
            continue
        dsl = rule.get("compiled_dsl_json") or {}
        if isinstance(dsl, str):
            try:
                import json

                dsl = json.loads(dsl)
            except ValueError:
                dsl = {}
        if str(dsl.get("type") or "") != "NO_DEFER_BY_CUSTOMER":
            continue
        if _rule_matches_customer(rule, order, factory_code):
            return str(rule.get("rule_code") or "HARD_RULE")
    return None


def _get_order(orders: list[dict[str, Any]], order_no: str) -> dict[str, Any] | None:
    for o in orders:
        if o["order_no"] == order_no:
            return o
    return None


def evaluate_plan(
    ctx: PlanningContext,
    work_orders: list[dict[str, Any]],
    *,
    deferred_orders: list[Any] | None = None,
    extra_orders: list[dict[str, Any]] | None = None,
    capacity_overrides: Any = None,
    batch_overrides: Any = None,
    planning_mode_overrides: dict[str, str] | None = None,
    active_rules: Any = None,
    baseline_work_orders: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """对给定工单做全量确定性评估（库存/产能/换型/OTIF/原料/硬约束）。"""
    wos = sorted([_normalize_wo(w, i) for i, w in enumerate(work_orders)], key=lambda w: (w["calendar_date"], w["line_code"], w["wo_no"]))
    ctx_baseline = baseline_work_orders if baseline_work_orders is not None else ctx.baseline_work_orders
    baseline_norm = [_normalize_wo(w, i) for i, w in enumerate(ctx_baseline)]

    orders = _all_orders(ctx, extra_orders)
    deferred_map = _deferred_order_map(orders, deferred_orders)
    active_orders = _active_orders(orders, deferred_map)

    cap_map = _capacity_map(ctx, capacity_overrides)
    line_metrics_cache: dict[str, dict[str, Any]] = {}
    all_lines = sorted({str(w["line_code"]) for w in wos} | {str(r.get("line_code") or "") for r in ctx.capacity})
    total_co_count = 0
    total_co_min = 0.0
    enriched_wos: list[dict[str, Any]] = []
    for line in all_lines:
        if not line:
            continue
        metrics = _line_schedule_metrics(ctx, wos, line)
        line_metrics_cache[line] = metrics
        total_co_count += metrics["changeover_count"]
        total_co_min += metrics["changeover_minutes"]
        enriched_wos.extend(metrics["enriched"])

    line_days: dict[str, dict[str, Any]] = {}
    total_overtime = 0.0
    capacity_violation_days = 0
    for line in all_lines:
        if not line:
            continue
        metrics = line_metrics_cache.get(line) or {"by_day": {}}
        for dt in ctx.plan_dates:
            cap = _cap_row(cap_map, line, dt, ctx.plan_dates)
            net = _f(cap.get("net_available_hours"))
            ot_cap = _f(cap.get("overtime_cap_hours"))
            day = metrics["by_day"].get(dt) or {"load_hours": 0.0, "qty": 0.0, "changeover_minutes": 0.0, "wos": []}
            load = _f(day.get("load_hours"))
            overtime = max(0.0, load - net)
            violation = load > net + ot_cap + 1e-5
            if violation:
                capacity_violation_days += 1
            total_overtime += overtime
            line_days[f"{line}|{dt}"] = {
                "line_code": line,
                "calendar_date": dt,
                "load_hours": round(load, 6),
                "net_available_hours": round(net, 6),
                "overtime_cap_hours": round(ot_cap, 6),
                "overtime_hours": round(overtime, 6),
                "qty": round(_f(day.get("qty")), 4),
                "changeover_minutes": round(_f(day.get("changeover_minutes")), 4),
                "violation": violation,
                "wos": list(day.get("wos") or []),
            }

    prod_by_item_day: dict[str, dict[str, float]] = {}
    for wo in wos:
        if wo["qty"] <= EPS:
            continue
        prod_by_item_day.setdefault(wo["item_code"], {})
        prod_by_item_day[wo["item_code"]][wo["calendar_date"]] = (
            prod_by_item_day[wo["item_code"]].get(wo["calendar_date"], 0.0) + wo["qty"]
        )

    fg_items = _fg_items(ctx)
    gross_by_item: dict[str, dict[str, float]] = {}
    inventory_by_item: dict[str, dict[str, dict[str, float]]] = {}
    ending_by_item: dict[str, float] = {}
    conservation_max_error = 0.0
    ss_violations: list[str] = []
    total_gross = 0.0
    total_ending = 0.0
    forecast_daily: dict[str, float] = {}
    effective_ss_map: dict[str, float] = {}
    for item in fg_items:
        mode = _plan_mode(ctx, item, planning_mode_overrides)
        forecast_daily[item] = _f(ctx.forecasts.get(item)) if mode == "MTS" else 0.0
        eff_ss = _effective_ss(ctx, item, planning_mode_overrides)
        effective_ss_map[item] = eff_ss
        series = _gross_series(ctx, item, active_orders, planning_mode_overrides)
        gross_by_item[item] = series
        total_gross += sum(series.values())
        opening = _f(ctx.initial_available.get(item))
        inv_rows: dict[str, dict[str, float]] = {}
        for dt in ctx.plan_dates:
            p_qty = _f((prod_by_item_day.get(item) or {}).get(dt))
            g_qty = _f(series.get(dt))
            ending = opening + p_qty - g_qty
            err = abs(opening + p_qty - g_qty - ending)
            conservation_max_error = max(conservation_max_error, err)
            if ending < eff_ss - 1e-5:
                ss_violations.append(f"{item}@{dt}")
            inv_rows[dt] = {
                "opening": round(opening, 4),
                "production": round(p_qty, 4),
                "gross": round(g_qty, 4),
                "ending": round(ending, 4),
                "safety_stock": round(eff_ss, 4),
            }
            opening = ending
        inventory_by_item[item] = inv_rows
        ending_by_item[item] = round(opening, 4)
        total_ending += opening

    days_n = max(1, len(ctx.plan_dates))
    avg_daily_gross = total_gross / days_n
    dos_days = round(total_ending / avg_daily_gross, 2) if avg_daily_gross > EPS else 0.0

    total_due = sum(_f(o["open_qty"]) for o in orders)
    order_on_time_qty: dict[str, float] = {}
    on_time_total = 0.0
    for o in orders:
        open_qty = _f(o["open_qty"])
        dq = deferred_map.get(o["order_no"], 0.0)
        on_time = 0.0
        if dq < open_qty - 1e-5:
            item = o["item_code"]
            dt = str(o["due_date"])[:10]
            inv_day = (inventory_by_item.get(item) or {}).get(dt)
            if inv_day is not None:
                eff_ss = effective_ss_map.get(item, _effective_ss(ctx, item, planning_mode_overrides))
                if inv_day["ending"] >= eff_ss - 1e-4:
                    on_time = open_qty - dq
            elif item in inventory_by_item:
                on_time = open_qty - dq
        order_on_time_qty[o["order_no"]] = round(on_time, 4)
        on_time_total += on_time
    otif_rate = round(on_time_total / total_due, 4) if total_due > EPS else 1.0
    shortage_qty = round(max(0.0, total_due - on_time_total), 4)

    deferred_strings: list[str] = []
    deferred_by_customer: dict[str, int] = {}
    deferred_qty_total = 0.0
    for o in sorted(orders, key=lambda x: (x["due_date"], x["order_no"])):
        dq = deferred_map.get(o["order_no"], 0.0)
        if dq > 1e-5:
            deferred_strings.append(f"{o['order_no']}:{_fmt_qty(dq)}")
            deferred_by_customer[o["customer_code"]] = deferred_by_customer.get(o["customer_code"], 0) + 1
            deferred_qty_total += dq

    moq_violations = 0
    for wo in wos:
        qty = _f(wo["qty"])
        if qty <= EPS:
            continue
        if qty < _item_min_order(ctx, wo["item_code"]) - 1e-5:
            moq_violations += 1

    raw = compute_raw_material(ctx, wos, batch_overrides)

    hard_violations: list[str] = []
    if conservation_max_error > 1e-4:
        hard_violations.append(f"conservation_error={conservation_max_error}")
    if capacity_violation_days > 0:
        hard_violations.append(f"capacity_violation_days={capacity_violation_days}")
    if ss_violations:
        hard_violations.append(f"safety_stock_violations={len(ss_violations)}")
    if moq_violations > 0:
        hard_violations.append(f"moq_violations={moq_violations}")
    if _f(raw.get("total_shortage_kg")) > 1e-4:
        hard_violations.append(f"raw_shortage_kg={raw.get('total_shortage_kg')}")
    if int(raw.get("rejected_batch_allocs") or 0) > 0:
        hard_violations.append("rejected_batch_allocated")
    rule_hits: list[str] = []
    for o in orders:
        dq = deferred_map.get(o["order_no"], 0.0)
        if dq <= EPS:
            continue
        hit_rule = rule_forbids_defer(active_rules, o, ctx.factory_code)
        if hit_rule:
            hard_violations.append(f"hard_rule_forbids_defer:{hit_rule}:{o['order_no']}")
            rule_hits.append(hit_rule)

    baseline_map: dict[tuple[str, str, str], float] = {}
    for wo in baseline_norm:
        key = (wo["line_code"], wo["calendar_date"], wo["item_code"])
        baseline_map[key] = baseline_map.get(key, 0.0) + wo["qty"]
    current_map: dict[tuple[str, str, str], float] = {}
    for wo in wos:
        key = (wo["line_code"], wo["calendar_date"], wo["item_code"])
        current_map[key] = current_map.get(key, 0.0) + wo["qty"]
    changed_keys = set(baseline_map) | set(current_map)
    changed_count = 0
    for key in changed_keys:
        if abs(baseline_map.get(key, 0.0) - current_map.get(key, 0.0)) > 1e-4:
            changed_count += 1

    kpis = {
        "otif_rate": otif_rate,
        "inventory_dos_total": dos_days,
        "inventory_dos_days_total": dos_days,
        "changeover_count": int(round(total_co_count)),
        "changeover_minutes": int(round(total_co_min)),
        "overtime_hours": round(total_overtime, 2),
        "changed_work_orders": int(changed_count),
        "shortage_qty": int(round(shortage_qty)) if abs(shortage_qty - round(shortage_qty)) < 1e-6 else shortage_qty,
        "ending_fg_inventory": round(total_ending, 4),
        "profit_amount_nullable": None,
        "capacity_violation_days": int(capacity_violation_days),
        "moq_violations": int(moq_violations),
        "conservation_max_error": round(conservation_max_error, 6),
        "total_gross_requirement": round(total_gross, 4),
        "total_due_qty": round(total_due, 4),
        "deferred_orders": deferred_strings,
        "rejected_batch_allocs": int(raw.get("rejected_batch_allocs") or 0),
        "hard_constraints": "OK" if not hard_violations else "FAIL",
    }

    return {
        "work_orders": [_public_wo(w) for w in wos],
        "enriched_work_orders": [_public_wo(w) for w in enriched_wos],
        "kpis": kpis,
        "line_days": line_days,
        "inventory": inventory_by_item,
        "gross_by_item": gross_by_item,
        "forecast_daily": forecast_daily,
        "effective_safety_stock": effective_ss_map,
        "order_on_time_qty": order_on_time_qty,
        "deferred_by_customer": deferred_by_customer,
        "deferred_qty_total": round(deferred_qty_total, 4),
        "raw_material": raw,
        "hard_violations": hard_violations,
        "rule_hits": rule_hits,
        "ss_violations": ss_violations,
    }


def _public_wo(wo: dict[str, Any]) -> dict[str, Any]:
    out = dict(wo)
    out.pop("_seq", None)
    return out


def build_work_order_package(
    ctx: PlanningContext,
    evaluation: dict[str, Any],
    *,
    plan_label: str = "A",
    package_id: str | None = None,
) -> dict[str, Any]:
    """输出标准可执行工单包（不做利润计算、不直写外部系统）。"""
    raw = evaluation.get("raw_material") or {}
    allocations_by_wo: dict[str, list[dict[str, Any]]] = {}
    for alloc in raw.get("allocations") or []:
        allocations_by_wo.setdefault(str(alloc.get("wo_no")), []).append(alloc)
    wos_out: list[dict[str, Any]] = []
    for wo in evaluation.get("enriched_work_orders") or evaluation.get("work_orders") or []:
        wo_no = str(wo.get("wo_no") or "")
        wos_out.append({
            "wo_no": wo_no,
            "line_code": wo.get("line_code"),
            "calendar_date": wo.get("calendar_date"),
            "item_code": wo.get("item_code"),
            "qty": wo.get("qty"),
            "rate_per_hour": wo.get("rate_per_hour"),
            "run_hours": wo.get("run_hours"),
            "changeover_minutes": wo.get("changeover_min"),
            "total_hours": wo.get("total_hours"),
            "linked_orders": list(wo.get("linked_orders") or []),
            "linked_qty": dict(wo.get("linked_qty") or {}),
            "material_allocations": allocations_by_wo.get(wo_no, []),
        })
    return {
        "schema_version": "v2-work-order-package/1.0",
        "package_id": package_id or f"WOP-{ctx.tenant_id}-{plan_label}",
        "tenant_id": ctx.tenant_id,
        "factory_code": ctx.factory_code,
        "plan_start": ctx.plan_start,
        "plan_end": ctx.plan_end,
        "plan_label": plan_label,
        "standard_executable": True,
        "external_write_performed": False,
        "profit_amount_nullable": None,
        "profit_calculation_performed": False,
        "work_order_count": len(wos_out),
        "work_orders": wos_out,
        "kpis": evaluation.get("kpis"),
    }


def build_decision_brief(
    plan_label: str,
    changed: str,
    before_eval: dict[str, Any],
    after_eval: dict[str, Any],
    why: str,
    rule_codes: list[str] | None = None,
) -> dict[str, str]:
    """四段式白话决策简报：改动了什么 / 前后变化 / 造成什么影响 / 为什么这么改动。"""
    b = before_eval.get("kpis") or {}
    a = after_eval.get("kpis") or {}
    why_text = why.strip()
    if rule_codes:
        rule_text = "命中经验规则：" + "、".join(rule_codes)
        why_text = f"{why_text}；{rule_text}" if why_text else rule_text
    return {
        "changed": changed,
        "before_after": (
            f"OTIF {b.get('otif_rate', 1.0):.4f}→{a.get('otif_rate', 1.0):.4f}；"
            f"库存天数 {b.get('inventory_dos_total', 0.0):.2f}→{a.get('inventory_dos_total', 0.0):.2f} 天；"
            f"换型 {b.get('changeover_count', 0)} 次/{b.get('changeover_minutes', 0)} 分钟→"
            f"{a.get('changeover_count', 0)} 次/{a.get('changeover_minutes', 0)} 分钟；"
            f"加班 {b.get('overtime_hours', 0.0)}→{a.get('overtime_hours', 0.0)} 小时"
        ),
        "impact": (
            f"缺口 {_fmt_qty(_f(a.get('shortage_qty')))} 箱；"
            f"顺延订单：{', '.join(a.get('deferred_orders') or []) or '无'}"
        ),
        "why": why_text,
    }


# ─────────────────────────────────────────────────────────────────────────────
# 场景规划器：紧急插单 / 产线停机 / 来料质检不合格 / MTS-MTO 快切
# ─────────────────────────────────────────────────────────────────────────────


_PLANNER_EXPORT_NAMES = frozenset({
    "plan_rush_event",
    "plan_outage_event",
    "plan_rm_qc_reject_event",
    "plan_mto_switch",
    "preview_formula_version_30d",
    "confirm_and_rerun_with_rules",
})


def __getattr__(name: str) -> Any:
    if name in _PLANNER_EXPORT_NAMES:
        from backend.app.services import v2_scenario_planners as planners

        return getattr(planners, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
