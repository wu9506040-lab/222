"""SCM v2 计划执行面服务（P2-1）：基线排程存取 + 快切/异常三方案/工单包编排。

本模块只做确定性编排，不包含任何演示租户/工厂/客户默认值；实际计划窗口由只读数仓最新发运日推导。
"""
from __future__ import annotations

import json
import logging
from datetime import date, timedelta
from typing import Any

from backend.app.db import warehouse_client
from backend.app.services import v2_control_plane as cp_svc
from backend.app.services import v2_experience_rules as rule_svc
from backend.app.services import v2_planning_engine as engine
from backend.app.services.v2_schema import ensure_v2_control_plane_schema, parse_json_value
from backend.app.services.v2_time import today_utc8_iso

PLAN_DAYS = 14
HISTORY_DAYS = 30
PLAN_LABELS = {"A": "保交期", "B": "控成本换型", "C": "平衡推荐"}
logger = logging.getLogger(__name__)


class PlanningServiceError(ValueError):
    pass


def ensure_planning_store_schema(conn: Any) -> None:
    ensure_v2_control_plane_schema(conn)
    try:
        row = conn.execute(
            "SELECT COUNT(*) AS c FROM sqlite_master WHERE type = 'table' AND name = 'scm_baseline_work_orders'"
        ).fetchone()
        if row is not None and int(row[0] if not isinstance(row, dict) else row["c"]) == 1:
            return
    except Exception as exc:
        logger.debug("v2 baseline table metadata probe failed: %s", exc)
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
    """动态发现可用的租户 × 工厂范围：PG 基线/控制面 + 数仓主数据；不写死任何演示账套或工厂。"""
    ensure_planning_store_schema(conn)
    tenant_set: set[str] = set()
    pairs: set[tuple[str, str]] = set()
    base_rows = conn.execute(
        "SELECT DISTINCT tenant_id, factory_code FROM scm_baseline_work_orders "
        "WHERE tenant_id <> '' AND factory_code <> '' ORDER BY tenant_id, factory_code"
    ).fetchall()
    for row in base_rows:
        tenant = str(row["tenant_id"] or "").strip()
        factory = str(row["factory_code"] or "").strip()
        if tenant and factory:
            pairs.add((tenant, factory))
            tenant_set.add(tenant)
    for table in ("cfg_control_plane_versions", "cfg_business_dictionary", "ai_experience_rules"):
        rows = conn.execute(
            f"SELECT DISTINCT tenant_id FROM {table} WHERE tenant_id IS NOT NULL AND tenant_id <> ''"
        ).fetchall()
        for row in rows:
            tenant = str(row["tenant_id"] or "").strip()
            if tenant:
                tenant_set.add(tenant)
    if user_tenant_id:
        tenant_hint = str(user_tenant_id).strip()
        if tenant_hint:
            tenant_set.add(tenant_hint)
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
    return [
        {"tenant_id": tenant, "factory_code": factory, "label": f"{tenant} / {factory}"}
        for tenant, factory in sorted(pairs)
    ]


def load_baseline_work_orders(conn: Any, tenant_id: str, factory_code: str) -> list[dict[str, Any]]:
    ensure_planning_store_schema(conn)
    rows = conn.execute(
        "SELECT * FROM scm_baseline_work_orders WHERE tenant_id = ? AND factory_code = ? "
        "ORDER BY calendar_date ASC, line_code ASC, wo_no ASC",
        (str(tenant_id), str(factory_code)),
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
    if snapshot_date:
        snap = date.fromisoformat(str(snapshot_date)[:10])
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
            snap = date.fromisoformat(str(max_ship)[:10])
        else:
            snap = date.fromisoformat(today_utc8_iso())
    start = date.fromisoformat(str(plan_start)[:10]) if plan_start else snap + timedelta(days=1)
    end = date.fromisoformat(str(plan_end)[:10]) if plan_end else start + timedelta(days=PLAN_DAYS - 1)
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
    eff = str(effective_from or window["plan_start"])[:10]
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
        order_no = str(req.get("order_no") or f"RUSH-{req.get('due_date')}")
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
            "due_date": str(req["due_date"])[:10],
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
        start_d = str(start)[:10]
        end_d = str(end or start)[:10]
        event["outage_start_time"] = f"{start_d} 00:00:00"
        event["outage_end_time"] = f"{end_d} 23:59:59"
        extra["outage_start"] = start_d
        extra["outage_end"] = end_d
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
    return {
        "label": label,
        "name": PLAN_LABELS.get(label, label),
        "hard_constraints": (evaluation.get("kpis") or {}).get("hard_constraints"),
        "kpis": dict(evaluation.get("kpis") or {}),
        "brief": dict(evaluation.get("brief") or {}),
        "deferred_orders": list((evaluation.get("kpis") or {}).get("deferred_orders") or []),
        "work_order_package": package,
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
        cap_base = engine._capacity_map(ctx)
        overrides: list[dict[str, Any]] = []
        cur = start_d
        while cur <= end_d:
            dt = cur.isoformat()
            row = dict(cap_base.get((event["line_code"], dt)) or {})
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
    if event_type == "RM_QC_REJECT":
        response["rejected_batch"] = result.get("rejected_batch")
        response["inventory_effect"] = result.get("inventory_effect")
        response["pre_replan_blocked"] = result.get("pre_replan_blocked")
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
