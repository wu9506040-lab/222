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
import json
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
from backend.app.services.v2_time import validate_iso_date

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
    constraints_5m1e: dict[str, Any] = field(default_factory=dict)
    shifts_calendar: dict[str, Any] = field(default_factory=dict)
    bom_warnings: list[str] = field(default_factory=list)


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
    plan_start_iso = validate_iso_date(plan_start, "plan_start", allow_none=False) or plan_start
    plan_end_iso = validate_iso_date(plan_end, "plan_end", allow_none=False) or plan_end
    snapshot_iso = validate_iso_date(snapshot_date, "snapshot_date", allow_none=False) or snapshot_date
    snap = date.fromisoformat(snapshot_iso)
    resolved_history_end = (
        date.fromisoformat(validate_iso_date(history_end, "history_end", allow_none=False) or history_end)
        if history_end
        else snap
    )
    resolved_history_start = (
        date.fromisoformat(validate_iso_date(history_start, "history_start", allow_none=False) or history_start)
        if history_start
        else resolved_history_end - timedelta(days=29)
    )
    if resolved_history_start > resolved_history_end:
        raise ValueError("history_start 不能晚于 history_end")
    plan_start = plan_start_iso
    plan_end = plan_end_iso
    snapshot_date = snapshot_iso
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
    bom_warnings: list[str] = []
    safe_components: dict[str, list[dict[str, Any]]] = {}
    for parent, comps in item_components.items():
        clean: list[dict[str, Any]] = []
        for comp in comps:
            row = dict(comp)
            qpf = _f(row.get("qty_per_parent"))
            scrap = _f(row.get("scrap_rate"))
            child_code = str(row.get("child_item_code") or "")
            if qpf <= EPS:
                bom_warnings.append(f"BOM 单耗非法已忽略：{parent}->{child_code} qty_per_parent={row.get('qty_per_parent')!r}")
                continue
            if scrap < 0:
                bom_warnings.append(f"BOM 损耗率 <0 已收敛为 0：{parent}->{child_code} scrap_rate={row.get('scrap_rate')!r}")
                scrap = 0.0
            elif scrap >= 1:
                bom_warnings.append(f"BOM 损耗率 >=1 已收敛为 0.9999：{parent}->{child_code} scrap_rate={row.get('scrap_rate')!r}")
                scrap = 0.9999
            row["qty_per_parent"] = qpf
            row["scrap_rate"] = scrap
            clean.append(row)
        clean.sort(key=lambda c: str(c.get("child_item_code") or ""))
        safe_components[parent] = clean
    item_components = safe_components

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
    constraints_5m1e: dict[str, Any] = {}
    shifts_calendar: dict[str, Any] = {}
    if conn is not None:
        lines = cp_svc.get_lines(conn, tenant_id, effective_on=plan_start)
        constraints_5m1e = cp_svc.get_constraints_5m1e(conn, tenant_id, effective_on=plan_start)
        shifts_calendar = cp_svc.get_shifts_calendar(conn, tenant_id, effective_on=plan_start)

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
        constraints_5m1e=constraints_5m1e,
        shifts_calendar=shifts_calendar,
        bom_warnings=bom_warnings,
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


def _derating_factor_for_line(ctx: PlanningContext, line_code: str) -> float:
    """读取 5M1E「机」维度的设备降额系数 derating_factor（缺省 1.0）。"""
    payload = ctx.constraints_5m1e or {}
    candidates: list[Any] = []
    for key in ("machine", "equipment", "machines"):
        block = payload.get(key)
        if isinstance(block, dict):
            candidates.append(block)
            for sub_key in ("derating_factor", "by_line", "line_derating"):
                sub = block.get(sub_key)
                if isinstance(sub, dict):
                    value = sub.get(line_code, sub.get("default"))
                    if value is not None:
                        try:
                            factor = float(value)
                        except (TypeError, ValueError):
                            factor = 1.0
                        return max(0.0, min(1.0, factor))
    top = payload.get("derating_factor")
    if isinstance(top, dict):
        value = top.get(line_code, top.get("default"))
        if value is not None:
            try:
                return max(0.0, min(1.0, float(value)))
            except (TypeError, ValueError):
                return 1.0
    elif top is not None:
        try:
            return max(0.0, min(1.0, float(top)))
        except (TypeError, ValueError):
            return 1.0
    for block in candidates:
        value = block.get("derating_factor")
        if isinstance(value, (int, float)):
            return max(0.0, min(1.0, float(value)))
        if isinstance(value, dict):
            raw = value.get(line_code, value.get("default"))
            if raw is not None:
                try:
                    return max(0.0, min(1.0, float(raw)))
                except (TypeError, ValueError):
                    return 1.0
    return 1.0


def _env_window_deduction(ctx: PlanningContext, line_code: str, dt: str) -> float:
    """读取 5M1E「环」维度预留槽位 env_windows/限电时段，返回该产线当日应扣减工时。"""
    payload = ctx.constraints_5m1e or {}
    env_block = payload.get("environment") if isinstance(payload.get("environment"), dict) else {}
    windows = payload.get("env_windows") or env_block.get("env_windows") or env_block.get("windows") or []
    if not isinstance(windows, list):
        return 0.0
    deduction = 0.0
    for win in windows:
        if not isinstance(win, dict):
            continue
        wline = str(win.get("line_code") or win.get("line") or "ALL").strip()
        if wline.upper() not in ("ALL", "*", "全部") and wline != line_code:
            continue
        start = str(win.get("start_date") or win.get("date") or win.get("start") or "")[:10]
        end = str(win.get("end_date") or win.get("date") or win.get("end") or start)[:10]
        if not start or not end or not (start <= dt <= end):
            continue
        deduction += max(0.0, _f(win.get("deduct_hours", win.get("deduct"))))
    return round(deduction, 6)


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
    if ctx.constraints_5m1e:
        for (line, dt), row in cap.items():
            factor = _derating_factor_for_line(ctx, line)
            if abs(factor - 1.0) > 1e-9:
                for col in ("net_available_hours", "overtime_cap_hours", "planned_shift_hours"):
                    row[col] = round(max(0.0, _f(row.get(col)) * factor), 6)
                row["derating_factor"] = factor
            env_deduct = _env_window_deduction(ctx, line, dt)
            if env_deduct > EPS:
                row["env_deduct_hours"] = env_deduct
                row["net_available_hours"] = round(max(0.0, _f(row.get("net_available_hours")) - env_deduct), 6)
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
    expired_pre_plan_total = 0.0
    pre_expired_details: list[dict[str, Any]] = []
    pre_expired_batch_ids: set[str] = set()
    for item in items_rm:
        item_batches = [b for b in batches if str(b.get("item_code")) == item]
        total = sum(_f(b.get("on_hand_qty")) for b in item_batches)
        usable = 0.0
        expired_blocked = 0.0
        for b in item_batches:
            if str(b.get("qc_status")) != "AVAILABLE":
                continue
            exp_raw = str(b.get("expiry_date") or "").strip()
            exp_ok = True
            if exp_raw:
                try:
                    exp_ok = date.fromisoformat(exp_raw[:10]).isoformat() >= ctx.plan_start
                except ValueError:
                    exp_ok = False
            if exp_ok:
                usable += _f(b.get("on_hand_qty"))
            else:
                qty_exp = _f(b.get("on_hand_qty"))
                expired_blocked += qty_exp
                batch_no = str(b.get("batch_no") or "")
                pre_expired_batch_ids.add(batch_no)
                pre_expired_details.append({
                    "wo_no": "",
                    "item_code": item,
                    "batch_no": batch_no,
                    "expiry_date": exp_raw,
                    "work_order_date": ctx.plan_start,
                    "expired_blocked_qty": round(qty_exp, 6),
                    "reason": "EXPIRED_BEFORE_PLAN_START",
                })
        expired_pre_plan_total += expired_blocked
        effect_row = {
            "usable_available_qty": round(usable, 4),
            "qc_blocked_qty": round(max(0.0, total - usable - expired_blocked), 4),
            "total_on_hand_qty": round(total, 4),
        }
        if expired_blocked > EPS:
            effect_row["expired_blocked_qty"] = round(expired_blocked, 4)
        inventory_effect[item] = effect_row
        usable_by_item[item] = usable

    entries: list[dict[str, Any]] = []
    bom_level_rows: dict[tuple[int, str, str], dict[str, Any]] = {}
    bom_warnings: list[str] = list(ctx.bom_warnings)

    def _explode(
        root_item: str,
        parent_item: str,
        base_qty: float,
        *,
        calendar_date: str,
        line_code: str,
        wo_no: str,
        wo_qty: float,
        idx: int,
        level: int,
        path: tuple[str, ...],
    ) -> None:
        for raw_comp in ctx.item_components.get(parent_item, []) or []:
            if not isinstance(raw_comp, dict):
                continue
            child = str(raw_comp.get("child_item_code") or "").strip()
            if not child:
                continue
            qpf = _f(raw_comp.get("qty_per_parent"))
            scrap = _f(raw_comp.get("scrap_rate"))
            if qpf <= EPS:
                bom_warnings.append(
                    f"BOM 单耗非法已忽略：{parent_item}->{child} qty_per_parent={raw_comp.get('qty_per_parent')!r}"
                )
                continue
            if scrap < 0:
                bom_warnings.append(
                    f"BOM 损耗率 <0 已收敛为 0：{parent_item}->{child} scrap_rate={raw_comp.get('scrap_rate')!r}"
                )
                scrap = 0.0
            elif scrap >= 1:
                bom_warnings.append(
                    f"BOM 损耗率 >=1 已收敛为 0.9999：{parent_item}->{child} scrap_rate={raw_comp.get('scrap_rate')!r}"
                )
                scrap = 0.9999
            req_qty = round(base_qty * qpf * (1.0 + scrap), 6)
            child_item = ctx.items.get(child) or {}
            child_type = str(child_item.get("item_type") or "").upper()
            child_path = "→".join((*path, child))
            if child in path or child == root_item:
                bom_warnings.append(f"BOM 环路已阻断：{child_path}")
                continue
            level_row = bom_level_rows.setdefault(
                (level, parent_item, child),
                {
                    "level": level,
                    "parent_item": parent_item,
                    "child_item": child,
                    "item_type": child_type or "RM",
                    "bom_path": child_path,
                    "gross_requirement": 0.0,
                    "source_wo_count": 0,
                },
            )
            level_row["gross_requirement"] = round(_f(level_row["gross_requirement"]) + req_qty, 6)
            level_row["source_wo_count"] = int(level_row["source_wo_count"]) + 1
            has_children = bool(ctx.item_components.get(child))
            if child_type in ("SFG", "FG") or (has_children and child_type != "RM"):
                _explode(
                    root_item,
                    child,
                    req_qty,
                    calendar_date=calendar_date,
                    line_code=line_code,
                    wo_no=wo_no,
                    wo_qty=wo_qty,
                    idx=idx,
                    level=level + 1,
                    path=(*path, child),
                )
                continue
            if child_type == "RM" or not has_children:
                entries.append({
                    "wo_no": wo_no,
                    "parent_item": root_item,
                    "bom_parent_item": parent_item,
                    "wo_qty": wo_qty,
                    "line_code": line_code,
                    "calendar_date": calendar_date,
                    "item_code": child,
                    "qty": req_qty,
                    "missing_qty": 0.0,
                    "idx": idx,
                    "bom_level": level,
                    "bom_path": child_path,
                })
                continue
            bom_warnings.append(f"BOM 中间件 {child} 未配置子件且非原料，已跳过：{child_path}")

    for idx, wo in enumerate(work_orders):
        qty = _f(wo.get("qty"))
        if qty <= EPS:
            continue
        root_item = str(wo.get("item_code") or "")
        _explode(
            root_item,
            root_item,
            qty,
            calendar_date=str(wo.get("calendar_date") or "")[:10],
            line_code=str(wo.get("line_code") or ""),
            wo_no=str(wo.get("wo_no") or ""),
            wo_qty=qty,
            idx=idx,
            level=1,
            path=(root_item,),
        )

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

    # FEFO 领料分配（排除 REJECTED/非 AVAILABLE 批次；绝不分配拒收批次；过期批次与未到货在途不得提前分配）
    item_sources: dict[str, list[dict[str, Any]]] = {item: [] for item in items_rm}
    for b in batches:
        code = str(b.get("item_code") or "")
        if code not in item_sources:
            continue
        if str(b.get("qc_status") or "") != "AVAILABLE":
            continue
        if str(b.get("batch_no") or "") in pre_expired_batch_ids:
            continue
        item_sources[code].append({
            "source_type": "BATCH",
            "source_id": str(b.get("batch_no") or ""),
            "qty": _f(b.get("on_hand_qty")),
            "order_key": (str(b.get("expiry_date") or "9999-12-31"), str(b.get("batch_no") or "")),
            "qc_status": str(b.get("qc_status") or ""),
            "expiry_date": str(b.get("expiry_date") or "").strip(),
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
            "eta_date": str(tr.get("eta_date") or "")[:10],
        })
    for sources in item_sources.values():
        sources.sort(key=lambda s: s["order_key"])

    allocations: list[dict[str, Any]] = []
    rejected_batch_allocs = 0
    rejected_batch_allocated_qty = 0.0
    expired_skipped_allocations: list[dict[str, Any]] = list(pre_expired_details)
    expired_seen_sources: set[str] = set()
    expired_skipped_qty_total = 0.0
    future_transit_skipped: list[dict[str, Any]] = []
    allocation_shortage_total = 0.0
    allocation_shortage_by_item: dict[str, float] = {}
    for e in sorted(entries, key=lambda x: (x["calendar_date"], x["line_code"], x["parent_item"], x["idx"])):
        need = e["qty"]
        entry_dt = e["calendar_date"]
        for source in item_sources.get(e["item_code"], []):
            if need <= EPS:
                break
            if source["qty"] <= EPS:
                continue
            if source["source_type"] == "BATCH":
                expiry = str(source.get("expiry_date") or "")
                if expiry:
                    try:
                        expiry_ok = date.fromisoformat(expiry[:10]).isoformat() >= max(entry_dt, ctx.plan_start)
                    except ValueError:
                        expiry_ok = False
                    if not expiry_ok:
                        source_key = f"BATCH:{e['item_code']}:{source['source_id']}"
                        if source_key not in expired_seen_sources:
                            expired_seen_sources.add(source_key)
                            skipped_qty = round(float(source["qty"]), 6)
                            expired_skipped_qty_total += skipped_qty
                            expired_skipped_allocations.append({
                                "wo_no": e["wo_no"],
                                "item_code": e["item_code"],
                                "batch_no": source["source_id"],
                                "expiry_date": expiry,
                                "work_order_date": entry_dt,
                                "expired_blocked_qty": skipped_qty,
                            })
                        continue
            elif source["source_type"] == "TRANSIT":
                eta = str(source.get("eta_date") or "")[:10]
                if eta and eta > entry_dt:
                    if len(future_transit_skipped) < 200:
                        future_transit_skipped.append({
                            "wo_no": e["wo_no"],
                            "item_code": e["item_code"],
                            "supply_doc_no": source["source_id"],
                            "eta_date": eta,
                            "work_order_date": entry_dt,
                            "available_qty": round(float(source["qty"]), 6),
                        })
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
        if need > EPS:
            allocation_shortage_total += need
            allocation_shortage_by_item[e["item_code"]] = allocation_shortage_by_item.get(e["item_code"], 0.0) + need

    raw_required_by_item: dict[str, float] = {}
    for e in entries:
        raw_required_by_item[e["item_code"]] = raw_required_by_item.get(e["item_code"], 0.0) + _f(e["qty"])
    transit_by_item: dict[str, float] = {}
    for tr in ctx.raw_in_transit:
        code = str(tr.get("item_code") or "")
        transit_by_item[code] = transit_by_item.get(code, 0.0) + _f(tr.get("in_transit_qty"))
    kitting_shortage_by_item: dict[str, float] = {}
    for item, required in sorted(raw_required_by_item.items()):
        supply_total = usable_by_item.get(item, 0.0) + transit_by_item.get(item, 0.0)
        shortage = max(0.0, required - supply_total)
        if shortage > EPS:
            kitting_shortage_by_item[item] = round(shortage, 4)
    levels = sorted(bom_level_rows.values(), key=lambda r: (int(r["level"]), str(r["parent_item"]), str(r["child_item"])))

    rounded_shortage = round(total_shortage, 2)
    blocked_by_line = sorted({b["line_code"] for b in blocked})
    expired_blocked_qty_total = round(expired_pre_plan_total + expired_skipped_qty_total, 4)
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
        "kitting_shortage": round(allocation_shortage_total, 6),
        "kitting_shortage_by_item": kitting_shortage_by_item,
        "expired_blocked_qty": expired_blocked_qty_total,
        "expired_blocked_by_item": {
            item: round(_f((info or {}).get("expired_blocked_qty")), 4)
            for item, info in inventory_effect.items()
            if _f((info or {}).get("expired_blocked_qty")) > EPS
        },
        "expired_skipped_allocations": expired_skipped_allocations,
        "future_transit_skipped": future_transit_skipped,
        "allocation_shortage_by_item": {
            k: round(v, 4) for k, v in sorted(allocation_shortage_by_item.items())
        },
        "bom_explosion": {
            "levels": levels,
            "raw_net_requirements": {k: round(v, 6) for k, v in sorted(raw_required_by_item.items())},
            "kitting_shortage_by_item": kitting_shortage_by_item,
            "kitting_shortage_total": round(sum(kitting_shortage_by_item.values()), 4),
            "warnings": list(dict.fromkeys(bom_warnings)),
        },
        "bom_warnings": list(dict.fromkeys(bom_warnings)),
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


def _parse_json_obj(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return value
    if isinstance(value, str) and value.strip():
        try:
            parsed = json.loads(value)
        except (TypeError, ValueError):
            return {}
        return parsed if isinstance(parsed, dict) else {}
    return {}


def _rule_is_active(rule: dict[str, Any]) -> bool:
    return str(rule.get("status") or "ACTIVE").strip().upper() == "ACTIVE"


def _item_category(ctx: PlanningContext, item_code: str) -> str:
    row = ctx.items.get(item_code) or {}
    return str(row.get("category_code") or row.get("item_category") or "UNSPECIFIED")


def _apply_soft_sequencing(
    ctx: PlanningContext,
    wos: list[dict[str, Any]],
    active_rules: Any,
) -> list[dict[str, Any]]:
    """PREFER_CONSECUTIVE_SAME_CATEGORY 软规则：同日同线同品类优先连产排序。"""
    has_rule = False
    for rule in _rule_list(active_rules):
        if not _rule_is_active(rule):
            continue
        if str(rule.get("constraint_strength") or "").strip().upper() != "SOFT":
            continue
        dsl = _parse_json_obj(rule.get("compiled_dsl_json"))
        if str(dsl.get("type") or "") == "PREFER_CONSECUTIVE_SAME_CATEGORY":
            has_rule = True
            break
    if not has_rule or not wos:
        return wos
    indexed = list(enumerate(wos))
    indexed.sort(
        key=lambda pair: (
            str(pair[1].get("calendar_date") or ""),
            str(pair[1].get("line_code") or ""),
            _item_category(ctx, str(pair[1].get("item_code") or "")),
            pair[0],
        )
    )
    return [w for _, w in indexed]


def _compute_soft_rule_effects(
    ctx: PlanningContext,
    metrics_wos: list[dict[str, Any]],
    orders: list[dict[str, Any]],
    deferred_map: dict[str, float],
    active_rules: Any,
) -> tuple[list[dict[str, Any]], float, list[str]]:
    """把 ACTIVE 规则转成可审计的 applied_rules 命中记录与软惩罚评分。"""
    applied: list[dict[str, Any]] = []
    soft_hits: list[str] = []
    soft_penalty = 0.0
    category_switch_cache: dict[str, int] = {}
    for rule in _rule_list(active_rules):
        if not _rule_is_active(rule):
            continue
        strength = str(rule.get("constraint_strength") or "SOFT").strip().upper()
        weight = int(_f(rule.get("priority_weight"), 50))
        dsl = _parse_json_obj(rule.get("compiled_dsl_json"))
        dsl_type = str(dsl.get("type") or "")
        code = str(rule.get("rule_code") or "RULE")
        entry: dict[str, Any] = {
            "rule_code": code,
            "constraint_strength": strength,
            "priority_weight": weight,
            "dsl_type": dsl_type,
            "hit": False,
            "penalty": 0.0,
            "effect": "",
        }
        if dsl_type == "PREFER_CONSECUTIVE_SAME_CATEGORY" and strength == "SOFT":
            cat_switches = 0
            by_line: dict[str, list[dict[str, Any]]] = {}
            for wo in metrics_wos:
                if _f(wo.get("qty")) > EPS:
                    by_line.setdefault(str(wo.get("line_code") or ""), []).append(wo)
            for line_code, line_wos in by_line.items():
                ordered = sorted(
                    enumerate(line_wos),
                    key=lambda pair: (
                        str(pair[1].get("calendar_date") or ""),
                        _item_category(ctx, str(pair[1].get("item_code") or "")),
                        pair[0],
                    ),
                )
                prev_cat: str | None = None
                for _, wo in ordered:
                    cat = _item_category(ctx, str(wo.get("item_code") or ""))
                    if prev_cat is not None and cat != prev_cat:
                        cat_switches += 1
                    prev_cat = cat
                category_switch_cache[line_code] = cat_switches
            rule_weight = int(_f(dsl.get("soft_penalty_weight"), weight) or weight)
            penalty = round(cat_switches * max(1, rule_weight), 4)
            soft_penalty += penalty
            hit = bool(metrics_wos)
            entry.update({
                "hit": hit,
                "penalty": penalty,
                "category_switch_count": cat_switches,
                "effect": f"同品类优先连产：跨品类切换 {cat_switches} 次 × 权重 {rule_weight} = 软惩罚 {penalty}",
            })
            if hit:
                soft_hits.append(code)
        elif dsl_type == "NO_DEFER_BY_CUSTOMER":
            deferred_qty = 0.0
            hit_orders: list[str] = []
            for order in orders:
                dq = _f(deferred_map.get(order["order_no"], 0.0))
                if dq <= EPS:
                    continue
                if _rule_matches_customer(rule, order, ctx.factory_code):
                    deferred_qty += dq
                    hit_orders.append(order["order_no"])
            if strength == "SOFT":
                penalty = round(deferred_qty * max(1, weight), 4)
                soft_penalty += penalty
                entry.update({
                    "hit": bool(hit_orders),
                    "penalty": penalty,
                    "deferred_qty": round(deferred_qty, 4),
                    "affected_orders": hit_orders,
                    "effect": (
                        f"客户订单不顺延软约束：命中顺延 {round(deferred_qty, 4)} 件 × 权重 {weight}"
                        f" = 软惩罚 {penalty}"
                    ),
                })
                if hit_orders:
                    soft_hits.append(code)
            else:
                entry.update({
                    "hit": bool(hit_orders),
                    "penalty": 0.0,
                    "deferred_qty": round(deferred_qty, 4),
                    "affected_orders": hit_orders,
                    "effect": "人工显式升格 HARD：客户订单禁止顺延（硬约束拦截）",
                })
        else:
            entry.update({"hit": bool(metrics_wos), "effect": f"偏好说明：{dsl.get('text') or code}"})
        applied.append(entry)
    return applied, round(soft_penalty, 4), soft_hits


def _five_m_one_e_summary(
    ctx: PlanningContext,
    *,
    total_overtime: float,
    capacity_violation_days: int,
    raw_material: dict[str, Any],
    moq_violations: int,
) -> tuple[dict[str, Any], list[str]]:
    """汇总 5M1E（人机料法环）关键输入与预警；环境槽位与设备降额会真实作用于求解器。"""
    payload = ctx.constraints_5m1e or {}
    warnings: list[str] = []
    labor = payload.get("labor") or payload.get("workforce") or payload.get("people") or {}
    if not isinstance(labor, dict):
        labor = {}
    max_ot_raw = labor.get("max_overtime_hours", payload.get("max_overtime_hours"))
    max_ot: float | None = None
    if max_ot_raw is not None and str(max_ot_raw).strip() != "":
        try:
            max_ot = float(max_ot_raw)
        except (TypeError, ValueError):
            max_ot = None
    if max_ot is not None and total_overtime > max_ot + 1e-4:
        warnings.append(
            f"人工加班超限预警：排程加班 {round(total_overtime, 2)} 小时超过班组加班上限 {max_ot} 小时"
        )
    line_factors: dict[str, float] = {}
    for ln in {str(v.get("line_code") or "") for v in ctx.capacity if v.get("line_code")}:
        line_factors[ln] = _derating_factor_for_line(ctx, ln)
    derated_lines = {k: v for k, v in line_factors.items() if abs(v - 1.0) > 1e-9}
    material_warnings = list(raw_material.get("bom_warnings") or [])
    if _f(raw_material.get("total_shortage_kg")) > EPS:
        warnings.append(f"原料齐套缺口：{raw_material.get('total_shortage_kg')}（公斤/主单位）")
    if int(raw_material.get("rejected_batch_allocs") or 0) > 0:
        warnings.append("存在拒收批次被错误分配，必须拦截")
    if moq_violations > 0:
        warnings.append(f"法维度 MOQ 预警：{moq_violations} 张工单低于最小起订量")
    if capacity_violation_days > 0:
        warnings.append(f"机维度产能超限预警：{capacity_violation_days} 个产线日超可用产能+加班上限")
    warnings.extend(material_warnings)
    env_windows = payload.get("env_windows") or (
        payload.get("environment", {}).get("env_windows")
        if isinstance(payload.get("environment"), dict)
        else []
    )
    summary = {
        "人_labor": {
            "available_hours": labor.get("available_hours"),
            "on_duty_headcount": labor.get("on_duty_headcount"),
            "max_overtime_hours": max_ot,
            "planned_overtime_hours": round(total_overtime, 2),
            "overtime_exceeded": bool(max_ot is not None and total_overtime > max_ot + 1e-4),
        },
        "机_machine": {
            "derating_factor_default": 1.0,
            "derating_factor_by_line": line_factors,
            "derated_lines": derated_lines,
            "capacity_violation_days": capacity_violation_days,
        },
        "料_material": {
            "bom_levels": len((raw_material.get("bom_explosion") or {}).get("levels") or []),
            "expired_blocked_qty": raw_material.get("expired_blocked_qty", 0.0),
            "shortage_kg": raw_material.get("total_shortage_kg", 0.0),
            "fefo_enabled": bool(payload.get("fefo", True)),
        },
        "法_method": {
            "moq_violations": moq_violations,
            "changeover_standard_source": "control_plane_routing",
        },
        "环_environment": {
            "env_windows": env_windows if isinstance(env_windows, list) else [],
            "reserved_slot": True,
        },
        "warnings": list(dict.fromkeys(warnings)),
    }
    return summary, list(dict.fromkeys(warnings))


def _financial_param_number(payload: dict[str, Any], key: str) -> float | None:
    blocks: list[dict[str, Any]] = [payload]
    for sub in ("financial", "financials", "cost_params", "profit_params", "costing"):
        block = payload.get(sub)
        if isinstance(block, dict):
            blocks.append(block)
    for block in blocks:
        if key in block and block.get(key) is not None and str(block.get(key)).strip() != "":
            try:
                return float(block.get(key))
            except (TypeError, ValueError):
                continue
    return None


def _unit_margin_for_item(ctx: PlanningContext, item_code: str, payload: dict[str, Any]) -> float | None:
    item = ctx.items.get(item_code) or {}
    for key in ("unit_margin", "gross_margin_per_unit", "unit_gross_margin", "margin_per_unit"):
        raw = item.get(key)
        if raw is not None and str(raw).strip() != "":
            try:
                return float(raw)
            except (TypeError, ValueError):
                break
    blocks: list[dict[str, Any]] = [payload]
    for sub in ("financial", "financials", "cost_params", "profit_params", "costing"):
        block = payload.get(sub)
        if isinstance(block, dict):
            blocks.append(block)
    category = _item_category(ctx, item_code)
    for block in blocks:
        for key in ("unit_margin_by_item", "unit_margins", "unit_margin", "gross_margin_per_unit"):
            raw = block.get(key)
            if isinstance(raw, dict):
                for lookup in (item_code, category, "default"):
                    val = raw.get(lookup)
                    if val is not None and str(val).strip() != "":
                        try:
                            return float(val)
                        except (TypeError, ValueError):
                            continue
            elif raw is not None and key in ("unit_margin", "gross_margin_per_unit"):
                try:
                    return float(raw)
                except (TypeError, ValueError):
                    continue
    return None


def _compute_financials(
    ctx: PlanningContext,
    *,
    fg_items: list[str],
    gross_by_item: dict[str, dict[str, float]],
    total_overtime: float,
    total_co_count: float,
    shortage_qty: float,
) -> dict[str, Any]:
    payload = ctx.constraints_5m1e or {}
    ot_rate = _financial_param_number(payload, "overtime_cost_per_hour") or 0.0
    co_cost = _financial_param_number(payload, "changeover_cost_per_event") or 0.0
    shortage_pen = _financial_param_number(payload, "shortage_penalty_per_unit") or 0.0
    cost_rates_configured = any(rate > 0 for rate in (ot_rate, co_cost, shortage_pen))
    overtime_cost = round(total_overtime * ot_rate, 2)
    changeover_cost = round(total_co_count * co_cost, 2)
    shortage_cost = round(shortage_qty * shortage_pen, 2)
    operational_cost = round(overtime_cost + changeover_cost + shortage_cost, 2)
    margin_map: dict[str, float | None] = {item: _unit_margin_for_item(ctx, item, payload) for item in fg_items}
    missing_margin_items = sorted(
        item for item in fg_items
        if sum(_f(v) for v in (gross_by_item.get(item) or {}).values()) > EPS and margin_map.get(item) is None
    )
    gross_margin_total: float | None = None
    if not missing_margin_items and any(v is not None for v in margin_map.values()):
        gross_margin_total = round(
            sum(
                sum(_f(v) for v in (gross_by_item.get(item) or {}).values()) * _f(margin_map.get(item))
                for item in fg_items
            ),
            2,
        )
    elif not missing_margin_items and fg_items and all(v is not None for v in margin_map.values()):
        gross_margin_total = 0.0
    if gross_margin_total is not None:
        estimated_net_profit: float | None = round(gross_margin_total - operational_cost, 2)
        profit_mode = "NET_PROFIT"
    else:
        estimated_net_profit = None
        profit_mode = "COST_PROXY_MISSING_PRICE"
    return {
        "profit_mode": profit_mode,
        "cost_rates_configured": cost_rates_configured,
        "estimated_net_profit": estimated_net_profit,
        "profit_delta": None,
        "operational_cost_delta": operational_cost,
        "operational_cost": operational_cost,
        "overtime_cost": overtime_cost,
        "changeover_cost": changeover_cost,
        "shortage_penalty_cost": shortage_cost,
        "gross_margin_total": gross_margin_total,
        "missing_margin_items": missing_margin_items,
        "params": {
            "overtime_cost_per_hour": ot_rate,
            "changeover_cost_per_event": co_cost,
            "shortage_penalty_per_unit": shortage_pen,
        },
    }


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
    _compute_baseline_delta: bool = True,
) -> dict[str, Any]:
    """对给定工单做全量确定性评估（库存/产能/换型/OTIF/原料/硬约束/软规则/财务成本）。"""
    wos = sorted([_normalize_wo(w, i) for i, w in enumerate(work_orders)], key=lambda w: (w["calendar_date"], w["line_code"], w["wo_no"]))
    ctx_baseline = baseline_work_orders if baseline_work_orders is not None else ctx.baseline_work_orders
    baseline_norm = [_normalize_wo(w, i) for i, w in enumerate(ctx_baseline)]
    metrics_wos = _apply_soft_sequencing(ctx, wos, active_rules)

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
        metrics = _line_schedule_metrics(ctx, metrics_wos, line)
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
        rolling = _f(ctx.initial_available.get(item))
        initial_opening = rolling
        inv_rows: dict[str, dict[str, float]] = {}
        for dt in ctx.plan_dates:
            p_qty = _f((prod_by_item_day.get(item) or {}).get(dt))
            g_qty = _f(series.get(dt))
            day_opening = rolling
            rolling = day_opening + p_qty - g_qty
            inv_rows[dt] = {
                "opening": round(day_opening, 4),
                "production": round(p_qty, 4),
                "gross": round(g_qty, 4),
                "ending": round(rolling, 4),
                "safety_stock": round(eff_ss, 4),
            }
            err_day = abs(day_opening + p_qty - g_qty - rolling)
            conservation_max_error = max(conservation_max_error, err_day)
            if rolling < eff_ss - 1e-5:
                ss_violations.append(f"{item}@{dt}")
        independent_ending = (
            initial_opening
            + sum(_f(v) for v in (prod_by_item_day.get(item) or {}).values())
            - sum(_f(v) for v in series.values())
        )
        conservation_max_error = max(conservation_max_error, abs(independent_ending - rolling))
        inventory_by_item[item] = inv_rows
        ending_by_item[item] = round(rolling, 4)
        total_ending += rolling

    days_n = max(1, len(ctx.plan_dates))
    avg_daily_gross = total_gross / days_n
    dos_days = round(max(0.0, total_ending) / avg_daily_gross, 2) if avg_daily_gross > EPS else 0.0

    plan_date_set = set(ctx.plan_dates)
    in_window_orders = [o for o in orders if str(o.get("due_date") or "")[:10] in plan_date_set]
    out_of_window_orders = [
        {
            "order_no": o["order_no"],
            "due_date": o.get("due_date"),
            "open_qty": round(_f(o.get("open_qty")), 4),
            "reason": "DUE_DATE_OUTSIDE_PLAN_WINDOW",
        }
        for o in orders
        if str(o.get("due_date") or "")[:10] not in plan_date_set
    ]
    total_due = sum(_f(o["open_qty"]) for o in in_window_orders)
    order_on_time_qty: dict[str, float] = {}
    on_time_total = 0.0
    for o in in_window_orders:
        open_qty = _f(o["open_qty"])
        dq = deferred_map.get(o["order_no"], 0.0)
        on_time = 0.0
        if dq < open_qty - 1e-5:
            item = o["item_code"]
            dt = str(o["due_date"])[:10]
            inv_day = (inventory_by_item.get(item) or {}).get(dt)
            if inv_day is not None:
                ending_physical = _f(inv_day.get("ending"))
                gross_today = _f(inv_day.get("gross"))
                remain = open_qty - dq
                if ending_physical >= -1e-4:
                    # 以物理可发库存为准：安全库存违约只记入 ss_violations，不再触发整日 OTIF 悬崖归零
                    on_time = remain
                elif gross_today > EPS:
                    available_physical = max(0.0, ending_physical + gross_today)
                    coverage = max(0.0, min(1.0, available_physical / gross_today))
                    on_time = remain * coverage
                else:
                    on_time = 0.0
            else:
                on_time = 0.0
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

    applied_rules, soft_penalty_score, soft_rule_hits = _compute_soft_rule_effects(
        ctx, metrics_wos, orders, deferred_map, active_rules
    )
    five_summary, five_warnings = _five_m_one_e_summary(
        ctx,
        total_overtime=total_overtime,
        capacity_violation_days=capacity_violation_days,
        raw_material=raw,
        moq_violations=moq_violations,
    )
    financials = _compute_financials(
        ctx,
        fg_items=fg_items,
        gross_by_item=gross_by_item,
        total_overtime=total_overtime,
        total_co_count=total_co_count,
        shortage_qty=shortage_qty,
    )
    baseline_sig = tuple(sorted(
        (str(w["line_code"]), str(w["calendar_date"]), str(w["item_code"]), round(_f(w["qty"]), 4))
        for w in baseline_norm
    ))
    current_sig = tuple(sorted(
        (str(w["line_code"]), str(w["calendar_date"]), str(w["item_code"]), round(_f(w["qty"]), 4))
        for w in wos
    ))
    is_baseline_plan = (
        current_sig == baseline_sig
        and not extra_orders
        and not deferred_orders
        and capacity_overrides is None
        and batch_overrides is None
        and not planning_mode_overrides
    )
    profit_delta: float | None = None
    if financials.get("profit_mode") == "NET_PROFIT":
        if is_baseline_plan:
            profit_delta = 0.0
        elif _compute_baseline_delta:
            base_eval = evaluate_plan(ctx, ctx.baseline_work_orders, _compute_baseline_delta=False)
            base_fin = base_eval.get("financials") or {}
            if (
                base_fin.get("profit_mode") == "NET_PROFIT"
                and base_fin.get("estimated_net_profit") is not None
                and financials.get("estimated_net_profit") is not None
            ):
                profit_delta = round(
                    _f(financials["estimated_net_profit"]) - _f(base_fin["estimated_net_profit"]), 2
                )
            else:
                profit_delta = 0.0
        else:
            profit_delta = 0.0
    if financials.get("profit_mode") != "NET_PROFIT":
        profit_delta = None
    financials["profit_delta"] = profit_delta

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
        "applied_rules": applied_rules,
        "soft_penalty_score": soft_penalty_score,
        "soft_rule_hits": sorted(set(soft_rule_hits)),
        "five_m_one_e": five_summary,
        "five_m_one_e_warnings": five_warnings,
        "financials": financials,
        "estimated_net_profit": financials.get("estimated_net_profit"),
        "profit_delta": financials.get("profit_delta"),
        "operational_cost_delta": financials.get("operational_cost_delta"),
        "profit_mode": financials.get("profit_mode"),
        "out_of_window_orders": out_of_window_orders,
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
        "financials": evaluation.get("financials"),
        "applied_rules": evaluation.get("applied_rules") or [],
        "five_m_one_e_warnings": evaluation.get("five_m_one_e_warnings") or [],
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
            f"缺口 {_fmt_qty(_f(a.get('shortage_qty')))} 件（按物料主单位）；"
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
