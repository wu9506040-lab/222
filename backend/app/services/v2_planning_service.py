"""SCM v2 计划执行面服务（P2-1）：基线排程存取 + 快切/异常三方案/工单包编排。

本模块只做确定性编排，不包含任何演示租户/工厂/客户默认值；实际计划窗口由只读数仓最新发运日推导。
"""
from __future__ import annotations

import copy
import json
import logging
import uuid
from datetime import date, timedelta
from typing import Any

from backend.app.db import warehouse_client
from backend.app.db.adapter import get_dialect
from backend.app.db.connection import now_iso
from backend.app.services import v2_control_plane as cp_svc
from backend.app.services import v2_experience_rules as rule_svc
from backend.app.services import v2_planning_engine as engine
from backend.app.services.v2_planning_stages import build_planning_stages
from backend.app.services.v2_schema import ensure_v2_control_plane_schema, parse_json_value
from backend.app.services.v2_time import today_utc8_iso, validate_iso_date

PLAN_DAYS = 14
HISTORY_DAYS = 30
PLAN_LABELS = {"A": "保交期", "B": "控成本换型", "C": "平衡推荐"}
logger = logging.getLogger(__name__)
_BASELINE_COLUMNS = (
    "tenant_id, factory_code, wo_no, calendar_date, line_code, item_code, "
    "qty, rate_per_hour, linked_orders_json, linked_qty_json"
)
_SNAPSHOT_COLUMNS = (
    "snapshot_id, tenant_id, factory_code, plan_type, plan_label, kpis_json, "
    "work_orders_json, package_json, confirmed_by, confirmed_at"
)
_MAX_BASELINE_ROWS = 5000


class PlanningServiceError(ValueError):
    pass


class SnapshotNotFoundError(PlanningServiceError):
    pass


def ensure_planning_store_schema(conn: Any) -> None:
    ensure_v2_control_plane_schema(conn)
    pg = get_dialect(conn) == "postgresql"
    try:
        if pg:
            row = conn.execute(
                "SELECT COUNT(*) AS c FROM information_schema.tables "
                "WHERE table_schema = current_schema() AND table_name IN (?, ?)",
                ("scm_baseline_work_orders", "scm_plan_snapshots"),
            ).fetchone()
        else:
            row = conn.execute(
                "SELECT COUNT(*) AS c FROM sqlite_master WHERE type = 'table' "
                "AND name IN (?, ?)",
                ("scm_baseline_work_orders", "scm_plan_snapshots"),
            ).fetchone()
        if row is not None and int(row[0] if not isinstance(row, dict) else row["c"]) == 2:
            return
    except Exception as exc:
        logger.debug("v2 planning store metadata probe failed: %s", exc)
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS scm_baseline_work_orders (
            tenant_id TEXT NOT NULL,
            factory_code TEXT NOT NULL,
            wo_no TEXT NOT NULL,
            calendar_date TEXT NOT NULL,
            line_code TEXT NOT NULL,
            item_code TEXT NOT NULL,
            qty REAL NOT NULL,
            rate_per_hour REAL NOT NULL,
            linked_orders_json TEXT NOT NULL DEFAULT '[]',
            linked_qty_json TEXT NOT NULL DEFAULT '{}',
            PRIMARY KEY (tenant_id, factory_code, wo_no)
        )
        """
    )
    json_type = "JSONB" if pg else "TEXT"
    ts_type = "TIMESTAMPTZ" if pg else "TEXT"
    now_default = "DEFAULT NOW()" if pg else "DEFAULT ''"
    conn.execute(
        f"""
        CREATE TABLE IF NOT EXISTS scm_plan_snapshots (
            snapshot_id TEXT PRIMARY KEY,
            tenant_id TEXT NOT NULL,
            factory_code TEXT NOT NULL,
            plan_type TEXT NOT NULL CHECK (plan_type IN ('BASELINE','EXCEPTION')),
            plan_label TEXT NOT NULL,
            kpis_json {json_type} NOT NULL,
            work_orders_json {json_type} NOT NULL,
            package_json {json_type} NOT NULL,
            confirmed_by TEXT NOT NULL,
            confirmed_at {ts_type} NOT NULL {now_default}
        )
        """
    )


def save_baseline_work_orders(
    conn: Any,
    tenant_id: str,
    factory_code: str,
    work_orders: list[dict[str, Any]],
) -> int:
    ensure_planning_store_schema(conn)
    if not work_orders:
        raise PlanningServiceError("基线工单不能为空")
    conn.execute(
        "DELETE FROM scm_baseline_work_orders WHERE tenant_id = ? AND factory_code = ?",
        (str(tenant_id), str(factory_code)),
    )
    count = 0
    for raw in work_orders:
        wo_no = str(raw.get("wo_no") or "").strip()
        item_code = str(raw.get("item_code") or raw.get("sku") or "").strip()
        line_code = str(raw.get("line_code") or "").strip()
        dt = str(raw.get("calendar_date") or raw.get("date") or "")[:10]
        if not (wo_no and item_code and line_code and dt):
            raise PlanningServiceError("基线工单缺少 wo_no/calendar_date/line_code/item_code")
        conn.execute(
            "INSERT INTO scm_baseline_work_orders "
            "(tenant_id, factory_code, wo_no, calendar_date, line_code, item_code, qty, rate_per_hour, "
            "linked_orders_json, linked_qty_json) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                str(tenant_id),
                str(factory_code),
                wo_no,
                dt,
                line_code,
                item_code,
                float(raw.get("qty") or 0),
                float(raw.get("rate_per_hour") or 0),
                json.dumps(list(raw.get("linked_orders") or []), ensure_ascii=False),
                json.dumps(dict(raw.get("linked_qty") or {}), ensure_ascii=False),
            ),
        )
        count += 1
    return count


def list_available_scopes(conn: Any, *, user_tenant_id: str | None = None) -> list[dict[str, str]]:
    """动态发现可用的租户 × 工厂范围：PG 基线/控制面 + 数仓主数据；不写死任何演示账套或工厂。

    user_tenant_id 为登录令牌绑定的业务租户时，只返回该租户范围，杜绝跨租户枚举。
    """
    ensure_planning_store_schema(conn)
    bound_tenant = None
    if user_tenant_id is not None:
        raw_hint = str(user_tenant_id).strip()
        if raw_hint and raw_hint.lower() not in ("default", "*", "platform", "global"):
            bound_tenant = raw_hint
    tenant_set: set[str] = set()
    pairs: set[tuple[str, str]] = set()
    if bound_tenant:
        base_rows = conn.execute(
            "SELECT DISTINCT tenant_id, factory_code FROM scm_baseline_work_orders "
            "WHERE tenant_id = ? AND factory_code <> '' ORDER BY tenant_id, factory_code LIMIT 500",
            (bound_tenant,),
        ).fetchall()
    else:
        base_rows = conn.execute(
            "SELECT DISTINCT tenant_id, factory_code FROM scm_baseline_work_orders "
            "WHERE tenant_id <> '' AND factory_code <> '' ORDER BY tenant_id, factory_code LIMIT 500"
        ).fetchall()
    for row in base_rows:
        tenant = str(row["tenant_id"] or "").strip()
        factory = str(row["factory_code"] or "").strip()
        if tenant and factory:
            pairs.add((tenant, factory))
            tenant_set.add(tenant)
    for table in ("cfg_control_plane_versions", "cfg_business_dictionary", "ai_experience_rules"):
        if bound_tenant:
            rows = conn.execute(
                f"SELECT DISTINCT tenant_id FROM {table} WHERE tenant_id = ? LIMIT 500",
                (bound_tenant,),
            ).fetchall()
        else:
            rows = conn.execute(
                f"SELECT DISTINCT tenant_id FROM {table} WHERE tenant_id IS NOT NULL AND tenant_id <> '' LIMIT 500"
            ).fetchall()
        for row in rows:
            tenant = str(row["tenant_id"] or "").strip()
            if tenant:
                tenant_set.add(tenant)
    if bound_tenant:
        tenant_set = {bound_tenant}
        pairs = {pair for pair in pairs if pair[0] == bound_tenant}
    client = warehouse_client.get_warehouse_client()
    for tenant in sorted(tenant_set):
        rows = client.query(
            "SELECT DISTINCT default_factory_code AS factory_code FROM dwd_scm_item_master "
            "WHERE tenant_id = ? AND default_factory_code IS NOT NULL AND default_factory_code <> ''",
            (tenant,),
            tenant_id=tenant,
        )
        for row in rows:
            factory = str(row.get("factory_code") or "").strip()
            if factory:
                pairs.add((tenant, factory))
    if bound_tenant:
        pairs = {pair for pair in pairs if pair[0] == bound_tenant}
    return [
        {"tenant_id": tenant, "factory_code": factory, "label": f"{tenant} / {factory}"}
        for tenant, factory in sorted(pairs)
    ]


def load_baseline_work_orders(conn: Any, tenant_id: str, factory_code: str) -> list[dict[str, Any]]:
    ensure_planning_store_schema(conn)
    rows = conn.execute(
        f"SELECT {_BASELINE_COLUMNS} FROM scm_baseline_work_orders WHERE tenant_id = ? AND factory_code = ? "
        "ORDER BY calendar_date ASC, line_code ASC, wo_no ASC LIMIT ?",
        (str(tenant_id), str(factory_code), _MAX_BASELINE_ROWS),
    ).fetchall()
    out: list[dict[str, Any]] = []
    for row in rows:
        r = dict(row)
        out.append({
            "wo_no": r["wo_no"],
            "calendar_date": str(r["calendar_date"])[:10],
            "line_code": r["line_code"],
            "item_code": r["item_code"],
            "qty": float(r["qty"]),
            "rate_per_hour": float(r["rate_per_hour"]),
            "linked_orders": parse_json_value(r.get("linked_orders_json"), []),
            "linked_qty": parse_json_value(r.get("linked_qty_json"), {}),
        })
    return out


def resolve_plan_window(
    tenant_id: str,
    factory_code: str,
    *,
    snapshot_date: str | None = None,
    plan_start: str | None = None,
    plan_end: str | None = None,
) -> dict[str, str]:
    """缺省窗口由数仓最新发运日推导（不写死黄金日期）：快照=最新发运日，计划期=次日起 14 天。"""
    try:
        snap_raw = validate_iso_date(snapshot_date, "snapshot_date") if snapshot_date is not None and str(snapshot_date).strip() else None
        start_raw = validate_iso_date(plan_start, "plan_start") if plan_start is not None and str(plan_start).strip() else None
        end_raw = validate_iso_date(plan_end, "plan_end") if plan_end is not None and str(plan_end).strip() else None
    except ValueError as exc:
        raise PlanningServiceError(str(exc)) from exc
    if snap_raw:
        snap = date.fromisoformat(snap_raw)
    else:
        client = warehouse_client.get_warehouse_client()
        row = client.fetch_one(
            "SELECT MAX(ship_date) AS max_ship_date FROM dwd_scm_shipment_daily "
            "WHERE tenant_id = ? AND factory_code = ?",
            (str(tenant_id), str(factory_code)),
            tenant_id=str(tenant_id),
        )
        max_ship = (row or {}).get("max_ship_date")
        if max_ship:
            try:
                parsed_max = validate_iso_date(str(max_ship), "max_ship_date", allow_none=False)
            except ValueError as exc:
                raise PlanningServiceError(f"数仓最新发运日格式非法: {max_ship!r}") from exc
            snap = date.fromisoformat(parsed_max or today_utc8_iso())
        else:
            snap = date.fromisoformat(today_utc8_iso())
    start = date.fromisoformat(start_raw) if start_raw else snap + timedelta(days=1)
    end = date.fromisoformat(end_raw) if end_raw else start + timedelta(days=PLAN_DAYS - 1)
    if end < start:
        raise PlanningServiceError("plan_end 不能早于 plan_start")
    history_start = snap - timedelta(days=HISTORY_DAYS - 1)
    return {
        "snapshot_date": snap.isoformat(),
        "plan_start": start.isoformat(),
        "plan_end": end.isoformat(),
        "history_start": history_start.isoformat(),
        "history_end": snap.isoformat(),
    }


def _baseline_for_request(
    conn: Any,
    tenant_id: str,
    factory_code: str,
    baseline_work_orders: list[dict[str, Any]] | None,
) -> list[dict[str, Any]]:
    if baseline_work_orders is not None:
        return [dict(w) for w in baseline_work_orders]
    return load_baseline_work_orders(conn, tenant_id, factory_code)


def build_request_context(
    conn: Any,
    tenant_id: str,
    factory_code: str,
    *,
    snapshot_date: str | None = None,
    plan_start: str | None = None,
    plan_end: str | None = None,
    baseline_work_orders: list[dict[str, Any]] | None = None,
) -> tuple[engine.PlanningContext, dict[str, str]]:
    window = resolve_plan_window(
        tenant_id,
        factory_code,
        snapshot_date=snapshot_date,
        plan_start=plan_start,
        plan_end=plan_end,
    )
    baseline = _baseline_for_request(conn, tenant_id, factory_code, baseline_work_orders)
    ctx = engine.build_planning_context(
        tenant_id,
        factory_code,
        window["plan_start"],
        window["plan_end"],
        window["snapshot_date"],
        history_start=window["history_start"],
        history_end=window["history_end"],
        conn=conn,
        baseline_work_orders=baseline,
    )
    return ctx, window


def _active_planning_payload(conn: Any, tenant_id: str, effective_on: str) -> dict[str, Any]:
    active = cp_svc.get_active_control_plane(conn, tenant_id, "PLANNING_MODE", effective_on=effective_on)
    payload = (active or {}).get("payload_json") if active else None
    if isinstance(payload, dict):
        return dict(payload)
    return {"default_plan_mode": "MTS", "sku_overrides": {}}


def switch_planning_mode(
    conn: Any,
    tenant_id: str,
    factory_code: str,
    item_code: str,
    plan_mode: str,
    *,
    effective_from: str | None = None,
    change_summary: str = "",
    payload_json: dict[str, Any] | None = None,
    snapshot_date: str | None = None,
    plan_start: str | None = None,
    plan_end: str | None = None,
    baseline_work_orders: list[dict[str, Any]] | None = None,
    actor: str = "system",
) -> dict[str, Any]:
    if plan_mode not in ("MTS", "MTO"):
        raise PlanningServiceError("plan_mode 仅支持 MTS 或 MTO")
    ctx, window = build_request_context(
        conn,
        tenant_id,
        factory_code,
        snapshot_date=snapshot_date,
        plan_start=plan_start,
        plan_end=plan_end,
        baseline_work_orders=baseline_work_orders,
    )
    if item_code not in ctx.items:
        raise PlanningServiceError(f"当前租户/工厂暂无可切换物料主数据: {item_code}")
    if effective_from is not None and str(effective_from).strip():
        try:
            eff = validate_iso_date(str(effective_from), "effective_from", allow_none=False) or window["plan_start"]
        except ValueError as exc:
            raise PlanningServiceError(str(exc)) from exc
    else:
        eff = window["plan_start"]
    payload = _active_planning_payload(conn, tenant_id, window["plan_start"])
    if isinstance(payload_json, dict):
        payload.update(payload_json)
    overrides = dict(payload.get("sku_overrides") or {})
    overrides[str(item_code)] = plan_mode
    payload["sku_overrides"] = overrides
    payload.setdefault("default_plan_mode", "MTS")
    version = cp_svc.create_control_plane_version(
        conn,
        tenant_id,
        "PLANNING_MODE",
        payload,
        effective_from=eff,
        status="ACTIVE",
        change_summary=change_summary or f"执行面一键切换 {item_code} -> {plan_mode}",
        created_by=actor,
    )
    planning_result = engine.plan_mto_switch(ctx, conn, str(item_code), effective_on=eff)
    return {
        "version": version,
        "window": window,
        "item_code": str(item_code),
        "requested_mode": plan_mode,
        "planning_result": planning_result,
        "actor": actor,
    }


def _event_payload(req: dict[str, Any], event_type: str) -> tuple[dict[str, Any], dict[str, Any]]:
    """返回 (engine_event, 调用扩展参数)。"""
    base_time = str(req.get("event_time") or f"{req.get('_plan_start', '')} 00:00:00")
    event: dict[str, Any] = {
        "tenant_id": req["tenant_id"],
        "event_id": str(req.get("event_id") or f"EV-{event_type}"),
        "event_type": event_type,
        "event_time": base_time,
        "factory_code": req["factory_code"],
        "line_code": req.get("line_code"),
        "item_code": req.get("item_code"),
        "batch_or_order_no": req.get("order_no") or req.get("batch_no"),
        "affected_qty": req.get("affected_qty"),
        "outage_start_time": req.get("outage_start_time"),
        "outage_end_time": req.get("outage_end_time"),
        "source_channel": req.get("source_channel") or "UI",
        "raw_description": req.get("raw_description") or "",
    }
    extra: dict[str, Any] = {}
    if event_type == "RUSH_ORDER":
        if not req.get("item_code") or req.get("affected_qty") in (None, "") or not req.get("due_date"):
            raise PlanningServiceError("紧急插单缺少 item_code / affected_qty / due_date")
        try:
            due_iso = validate_iso_date(str(req["due_date"]), "due_date", allow_none=False) or ""
        except ValueError as exc:
            raise PlanningServiceError(str(exc)) from exc
        order_no = str(req.get("order_no") or f"RUSH-{due_iso}")
        event["batch_or_order_no"] = order_no
        extra["extra_order"] = {
            "tenant_id": req["tenant_id"],
            "order_no": order_no,
            "order_line_no": 1,
            "customer_code": req.get("customer_code") or "",
            "customer_tier": req.get("customer_tier") or "A",
            "factory_code": req["factory_code"],
            "warehouse_code": req.get("warehouse_code") or "",
            "item_code": req["item_code"],
            "order_qty": float(req.get("affected_qty")),
            "shipped_qty": 0.0,
            "open_qty": float(req.get("affected_qty")),
            "due_date": due_iso,
            "is_rush_order": 1,
            "priority_level": int(req.get("priority_level") or 1),
            "order_status": "OPEN",
        }
    elif event_type == "LINE_OUTAGE":
        if not req.get("line_code"):
            raise PlanningServiceError("产线停机异常缺少 line_code")
        start = req.get("outage_start_time") or req.get("outage_start") or req.get("start_date")
        end = req.get("outage_end_time") or req.get("outage_end") or req.get("end_date")
        if not start:
            raise PlanningServiceError("产线停机异常缺少 outage_start_time/start_date")
        try:
            start_d = validate_iso_date(str(start)[:10], "outage_start_time", allow_none=False) or ""
            end_d = validate_iso_date(str(end or start)[:10], "outage_end_time", allow_none=False) or ""
        except ValueError as exc:
            raise PlanningServiceError(str(exc)) from exc
        if end_d < start_d:
            raise PlanningServiceError("outage_end_time 不能早于 outage_start_time")
        mode = str(req.get("disruption_mode") or "FULL_OUTAGE").strip().upper()
        if mode not in ("FULL_OUTAGE", "DERATING"):
            raise PlanningServiceError("disruption_mode 仅支持 FULL_OUTAGE 或 DERATING")
        ratio_raw = req.get("capacity_ratio")
        if mode == "FULL_OUTAGE":
            ratio = 0.0
        else:
            try:
                ratio = float(ratio_raw) if ratio_raw not in (None, "") else 0.5
            except (TypeError, ValueError) as exc:
                raise PlanningServiceError("capacity_ratio 必须为 0~1 之间的数字") from exc
            if ratio <= 0 or ratio > 1:
                raise PlanningServiceError("capacity_ratio 必须大于 0 且不超过 1")
            ratio = round(ratio, 4)
        event["outage_start_time"] = f"{start_d} 00:00:00"
        event["outage_end_time"] = f"{end_d} 23:59:59"
        event["disruption_mode"] = mode
        event["capacity_ratio"] = ratio
        extra["outage_start"] = start_d
        extra["outage_end"] = end_d
        extra["disruption_mode"] = mode
        extra["capacity_ratio"] = ratio
    elif event_type == "RM_QC_REJECT":
        if not req.get("item_code") or not req.get("batch_no"):
            raise PlanningServiceError("来料质检异常缺少 item_code / batch_no")
        event["batch_or_order_no"] = str(req.get("batch_no"))
        extra["batch_no"] = str(req.get("batch_no"))
    else:
        raise PlanningServiceError(f"不支持的 event_type: {event_type}")
    return event, extra


def _serialize_plan(ctx: engine.PlanningContext, label: str, evaluation: dict[str, Any]) -> dict[str, Any]:
    package = engine.build_work_order_package(ctx, evaluation, plan_label=label)
    fin = dict(evaluation.get("financials") or {})
    return {
        "label": label,
        "name": PLAN_LABELS.get(label, label),
        "hard_constraints": (evaluation.get("kpis") or {}).get("hard_constraints"),
        "kpis": dict(evaluation.get("kpis") or {}),
        "brief": dict(evaluation.get("brief") or {}),
        "deferred_orders": list((evaluation.get("kpis") or {}).get("deferred_orders") or []),
        "work_order_package": package,
        "financials": fin,
        "estimated_net_profit": evaluation.get("estimated_net_profit", fin.get("estimated_net_profit")),
        "profit_delta": evaluation.get("profit_delta", fin.get("profit_delta")),
        "operational_cost_delta": evaluation.get("operational_cost_delta", fin.get("operational_cost_delta")),
        "profit_mode": evaluation.get("profit_mode", fin.get("profit_mode")),
        "applied_rules": list(evaluation.get("applied_rules") or []),
        "soft_penalty_score": evaluation.get("soft_penalty_score", 0.0),
        "soft_rule_hits": list(evaluation.get("soft_rule_hits") or []),
        "five_m_one_e": evaluation.get("five_m_one_e") or {},
        "five_m_one_e_warnings": list(evaluation.get("five_m_one_e_warnings") or []),
        "unscheduled_qty": evaluation.get("unscheduled_qty", 0.0),
        "capacity_shortage": evaluation.get("capacity_shortage", 0.0),
        "capacity_shortage_hours": evaluation.get("capacity_shortage_hours", 0.0),
        "scheduling_suggestions": list(evaluation.get("scheduling_suggestions") or []),
        "partial_fulfillment": bool(evaluation.get("partial_fulfillment", False)),
        "disruption_mode": evaluation.get("disruption_mode"),
        "capacity_ratio": evaluation.get("capacity_ratio"),
        "outage_output_qty": evaluation.get("outage_output_qty"),
        "outage_window_load": evaluation.get("outage_window_load"),
        "derating_impact": evaluation.get("derating_impact"),
        "no_affected_work_orders": evaluation.get("no_affected_work_orders"),
        "status": evaluation.get("status"),
    }


def execute_exception_plan(
    conn: Any,
    req: dict[str, Any],
    *,
    actor: str = "system",
) -> dict[str, Any]:
    tenant_id = str(req.get("tenant_id") or "")
    factory_code = str(req.get("factory_code") or "")
    if not tenant_id or not factory_code:
        raise PlanningServiceError("tenant_id 与 factory_code 必填")
    event_type = str(req.get("event_type") or "").upper()
    ctx, window = build_request_context(
        conn,
        tenant_id,
        factory_code,
        snapshot_date=req.get("snapshot_date"),
        plan_start=req.get("plan_start"),
        plan_end=req.get("plan_end"),
        baseline_work_orders=req.get("baseline_work_orders"),
    )
    if not ctx.baseline_work_orders:
        raise PlanningServiceError("当前租户/工厂未导入基线排程工单，无法生成异常三方案")
    if not any(str(item.get("item_type") or "") == "FG" for item in ctx.items.values()):
        raise PlanningServiceError("当前租户/工厂暂无可排产成品主数据，无法生成异常三方案")
    req = dict(req)
    req["_plan_start"] = window["plan_start"]
    event, extra = _event_payload(req, event_type)
    active_rules = rule_svc.get_active_rules_for_context(
        conn, tenant_id, factory_code=factory_code, customer_code=req.get("customer_code")
    )

    if event_type == "RUSH_ORDER":
        result = engine.plan_rush_event(
            ctx, event, extra["extra_order"], active_rules=active_rules
        )
    elif event_type == "LINE_OUTAGE":
        start_d = date.fromisoformat(extra["outage_start"])
        end_d = date.fromisoformat(extra["outage_end"])
        mode = str(extra.get("disruption_mode") or "FULL_OUTAGE").upper()
        ratio = float(extra.get("capacity_ratio") or 0.0)
        cap_base = engine._capacity_map(ctx)
        overrides: list[dict[str, Any]] = []
        cur = start_d
        while cur <= end_d:
            dt = cur.isoformat()
            row = dict(cap_base.get((event["line_code"], dt)) or {})
            if mode == "DERATING":
                # 求解器按 capacity_ratio 统一折减可用产能与节拍；这里只传原值与模式元数据
                row.update({
                    "line_code": event["line_code"],
                    "calendar_date": dt,
                    "net_available_hours": float(row.get("net_available_hours") or 0.0),
                    "overtime_cap_hours": float(row.get("overtime_cap_hours") or 0.0),
                    "planned_shift_hours": float(row.get("planned_shift_hours") or 0.0),
                    "downtime_deduct_hours": float(row.get("downtime_deduct_hours") or 0.0),
                    "disruption_mode": mode,
                    "capacity_ratio": ratio,
                })
            else:
                row.update({
                    "line_code": event["line_code"],
                    "calendar_date": dt,
                    "net_available_hours": 0.0,
                    "overtime_cap_hours": 0.0,
                })
                row.setdefault("planned_shift_hours", 0.0)
                row.setdefault("downtime_deduct_hours", 0.0)
            overrides.append(row)
            cur += timedelta(days=1)
        result = engine.plan_outage_event(
            ctx, event, overrides, active_rules=active_rules
        )
    else:
        batch_overrides: dict[str, Any] = {
            "batch_no": extra["batch_no"],
            "to_qc_status": "REJECTED",
        }
        if req.get("affected_qty") not in (None, ""):
            batch_overrides["on_hand_qty"] = float(req["affected_qty"])
        result = engine.plan_rm_qc_reject_event(
            ctx, event, batch_overrides, active_rules=active_rules
        )

    plans_raw = result.get("plans") or {}
    plans_out = {
        label: _serialize_plan(ctx, label, plans_raw[label])
        for label in ("A", "B", "C")
        if label in plans_raw
    }
    briefs_ok = all(
        all(str((p.get("brief") or {}).get(k) or "").strip() for k in ("changed", "before_after", "impact", "why"))
        for p in plans_out.values()
    )
    response: dict[str, Any] = {
        "event_type": event_type,
        "parsed_event": result.get("parsed_event") or event,
        "window": window,
        "plans": plans_out,
        "recommended_plan": "C",
        "all_plans_hard_constraints_ok": all(
            p.get("hard_constraints") == "OK" for p in plans_out.values()
        ),
        "briefs_four_parts_complete": briefs_ok,
        "triggered_by": actor,
        "plan_window": {"plan_start": window["plan_start"], "plan_end": window["plan_end"]},
    }
    if event_type == "LINE_OUTAGE":
        response["outage_window"] = result.get("outage_window")
        response["outage_window_output_and_load"] = result.get("outage_window_output_and_load")
        response["disruption_mode"] = result.get("disruption_mode") or event.get("disruption_mode")
        response["capacity_ratio"] = result.get("capacity_ratio", event.get("capacity_ratio"))
        response["no_affected_work_orders"] = bool(result.get("no_affected_work_orders"))
        if result.get("derating_impact") is not None:
            response["derating_impact"] = result.get("derating_impact")
    if event_type == "RM_QC_REJECT":
        response["rejected_batch"] = result.get("rejected_batch")
        response["inventory_effect"] = result.get("inventory_effect")
        response["pre_replan_blocked"] = result.get("pre_replan_blocked")
        response["status"] = result.get("status") or "REPLAN_REQUIRED"
        response["message"] = result.get("message") or ""
        if result.get("inventory_surplus_report") is not None:
            response["inventory_surplus_report"] = result.get("inventory_surplus_report")
    return response


def export_work_order_package(
    conn: Any,
    req: dict[str, Any],
    plan_label: str,
    *,
    actor: str = "system",
) -> dict[str, Any]:
    label = str(plan_label or "").upper()
    if label not in ("A", "B", "C"):
        raise PlanningServiceError("plan_label 仅支持 A/B/C")
    response = execute_exception_plan(conn, req, actor=actor)
    plan = (response.get("plans") or {}).get(label)
    if not plan:
        raise PlanningServiceError(f"方案 {label} 不存在")
    package = dict(plan["work_order_package"])
    package["exported_by"] = actor
    package["event_type"] = response["event_type"]
    package["recommended_plan"] = response.get("recommended_plan")
    return package


def build_stages_for_request(
    conn: Any,
    tenant_id: str,
    factory_code: str,
    *,
    snapshot_date: str | None = None,
    plan_start: str | None = None,
    plan_end: str | None = None,
    baseline_work_orders: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """标准四阶段可追溯输出（基线/当前 MTS-MTO 模式，全部由确定性引擎计算）。"""
    ctx, window = build_request_context(
        conn,
        tenant_id,
        factory_code,
        snapshot_date=snapshot_date,
        plan_start=plan_start,
        plan_end=plan_end,
        baseline_work_orders=baseline_work_orders,
    )
    active_rules = rule_svc.get_active_rules_for_context(conn, tenant_id, factory_code=factory_code)
    evaluation = engine.evaluate_plan(
        ctx, ctx.baseline_work_orders, active_rules=active_rules
    ) if ctx.baseline_work_orders else engine.evaluate_plan(ctx, [])
    return build_planning_stages(ctx, evaluation, window=window, plan_type="BASELINE")


def confirm_plan_snapshot(
    conn: Any,
    req: dict[str, Any],
    *,
    actor: str = "system",
) -> dict[str, Any]:
    """确认并锁定当前标准基线或异常选中方案为不可变快照（供后续原样导出工单包）。"""
    ensure_planning_store_schema(conn)
    tenant_id = str(req.get("tenant_id") or "").strip()
    factory_code = str(req.get("factory_code") or "").strip()
    if not tenant_id or not factory_code:
        raise PlanningServiceError("tenant_id 与 factory_code 必填")
    plan_type = str(req.get("plan_type") or "BASELINE").strip().upper()
    if plan_type not in ("BASELINE", "EXCEPTION"):
        raise PlanningServiceError("plan_type 仅支持 BASELINE 或 EXCEPTION")
    if plan_type == "BASELINE":
        ctx, window = build_request_context(
            conn,
            tenant_id,
            factory_code,
            snapshot_date=req.get("snapshot_date"),
            plan_start=req.get("plan_start"),
            plan_end=req.get("plan_end"),
            baseline_work_orders=req.get("baseline_work_orders"),
        )
        if not ctx.baseline_work_orders:
            raise PlanningServiceError("当前租户/工厂未导入基线排程工单，无法锁定基线快照")
        active_rules = rule_svc.get_active_rules_for_context(conn, tenant_id, factory_code=factory_code)
        evaluation = engine.evaluate_plan(ctx, ctx.baseline_work_orders, active_rules=active_rules)
        package = engine.build_work_order_package(ctx, evaluation, plan_label="BASELINE")
        kpis = dict(evaluation.get("kpis") or {})
        label = "BASELINE"
        meta: dict[str, Any] = {
            "package": package,
            "plan_type": "BASELINE",
            "plan_label": label,
            "event_type": None,
            "recommended_plan": None,
            "parsed_event": None,
            "window": window,
            "brief": None,
            "financials": evaluation.get("financials"),
            "applied_rules": evaluation.get("applied_rules") or [],
        }
    else:
        req2 = {k: v for k, v in req.items() if k not in ("plan_type", "event")}
        nested_event = req.get("event")
        if isinstance(nested_event, dict):
            merged = dict(nested_event)
            for k, v in req2.items():
                if v is not None and k not in merged:
                    merged[k] = v
            req2 = merged
        label = str(req2.get("plan_label") or "C").strip().upper()
        if label not in ("A", "B", "C"):
            raise PlanningServiceError("异常方案 plan_label 仅支持 A/B/C")
        req2["plan_label"] = label
        response = execute_exception_plan(conn, req2, actor=actor)
        plan = (response.get("plans") or {}).get(label)
        if not plan:
            raise PlanningServiceError(f"方案 {label} 不存在，无法锁定快照")
        package = copy.deepcopy(plan.get("work_order_package") or {})
        kpis = copy.deepcopy(plan.get("kpis") or {})
        window = response.get("window") or {}
        meta = {
            "package": package,
            "plan_type": "EXCEPTION",
            "plan_label": label,
            "event_type": response.get("event_type"),
            "recommended_plan": response.get("recommended_plan"),
            "parsed_event": response.get("parsed_event"),
            "window": window,
            "brief": copy.deepcopy(plan.get("brief")),
            "financials": copy.deepcopy(plan.get("financials")),
            "applied_rules": copy.deepcopy(plan.get("applied_rules") or []),
            "outage_window": response.get("outage_window"),
            "status": response.get("status"),
            "disruption_mode": response.get("disruption_mode"),
            "capacity_ratio": response.get("capacity_ratio"),
        }
    snapshot_id = f"SNP-{uuid.uuid4().hex[:20].upper()}"
    confirmed_at = now_iso()
    work_orders = copy.deepcopy(package.get("work_orders") or [])
    conn.execute(
        """
        INSERT INTO scm_plan_snapshots
        (snapshot_id, tenant_id, factory_code, plan_type, plan_label, kpis_json, work_orders_json,
         package_json, confirmed_by, confirmed_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            snapshot_id,
            tenant_id,
            factory_code,
            plan_type,
            label,
            json.dumps(kpis, ensure_ascii=False),
            json.dumps(work_orders, ensure_ascii=False),
            json.dumps(meta, ensure_ascii=False),
            actor,
            confirmed_at,
        ),
    )
    return {
        "snapshot_id": snapshot_id,
        "tenant_id": tenant_id,
        "factory_code": factory_code,
        "plan_type": plan_type,
        "plan_label": label,
        "kpis": kpis,
        "work_order_count": len(work_orders),
        "work_order_package": package,
        "confirmed_by": actor,
        "confirmed_at": confirmed_at,
        "locked": True,
        "window": window,
    }


def get_plan_snapshot(conn: Any, snapshot_id: str) -> dict[str, Any]:
    ensure_planning_store_schema(conn)
    row = conn.execute(
        f"SELECT {_SNAPSHOT_COLUMNS} FROM scm_plan_snapshots WHERE snapshot_id = ? LIMIT 1",
        (str(snapshot_id),),
    ).fetchone()
    if not row:
        raise SnapshotNotFoundError(f"计划快照不存在: {snapshot_id}")
    d = dict(row)
    d["kpis_json"] = parse_json_value(d.get("kpis_json"), {})
    d["work_orders_json"] = parse_json_value(d.get("work_orders_json"), [])
    d["package_json"] = parse_json_value(d.get("package_json"), {})
    return d


def list_plan_snapshots(
    conn: Any, tenant_id: str, factory_code: str | None = None, *, limit: int = 200
) -> list[dict[str, Any]]:
    ensure_planning_store_schema(conn)
    sql = (
        f"SELECT {_SNAPSHOT_COLUMNS} FROM scm_plan_snapshots WHERE tenant_id = ?"
    )
    params: list[Any] = [str(tenant_id)]
    if factory_code:
        sql += " AND factory_code = ?"
        params.append(str(factory_code))
    sql += " ORDER BY confirmed_at DESC LIMIT ?"
    params.append(max(1, min(int(limit), 1000)))
    out: list[dict[str, Any]] = []
    for row in conn.execute(sql, tuple(params)).fetchall():
        d = dict(row)
        d["kpis_json"] = parse_json_value(d.get("kpis_json"), {})
        d["work_orders_json"] = parse_json_value(d.get("work_orders_json"), [])
        d["package_json"] = parse_json_value(d.get("package_json"), {})
        out.append(d)
    return out


def export_snapshot_package(
    conn: Any,
    snapshot_id: str,
    *,
    actor: str = "system",
    tenant_id: str | None = None,
) -> dict[str, Any]:
    """按锁定快照原样导出标准工单包：绝不重跑求解器，确保交付物与确认时完全一致。"""
    row = get_plan_snapshot(conn, snapshot_id)
    if tenant_id is not None and str(tenant_id) != str(row.get("tenant_id")):
        raise SnapshotNotFoundError(f"计划快照不存在或不属于当前租户: {snapshot_id}")
    meta = row.get("package_json") or {}
    package = copy.deepcopy(meta.get("package") or {})
    package["snapshot_id"] = row["snapshot_id"]
    package["locked_at"] = row["confirmed_at"]
    package["confirmed_by"] = row["confirmed_by"]
    package["plan_type"] = row["plan_type"]
    package["plan_label"] = row["plan_label"]
    package["exported_by"] = actor
    package["event_type"] = meta.get("event_type")
    package["recommended_plan"] = meta.get("recommended_plan")
    package["selected_plan_label"] = row["plan_label"]
    package["source_snapshot_export"] = True
    if meta.get("financials") is not None and package.get("financials") is None:
        package["financials"] = copy.deepcopy(meta.get("financials"))
    if meta.get("brief") is not None:
        package["brief"] = copy.deepcopy(meta.get("brief"))
    if meta.get("outage_window") is not None:
        package["outage_window"] = copy.deepcopy(meta.get("outage_window"))
    if meta.get("status") is not None:
        package["status"] = meta.get("status")
    return package
