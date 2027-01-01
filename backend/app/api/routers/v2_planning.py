"""SCM v2 执行面 API（P2-1）：/api/v1/v2/planning/*。

- 读上下文与基线指标；
- MTS/MTO 一键切换（写控制面版本，RBAC + trusted_actor_name）；
- 3 类异常触发 A/B/C 三方案 + 四段式白话简报；
- 标准可执行工单包导出。
"""
from __future__ import annotations

import logging
from typing import Any, Literal

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field

from backend.app.api.auth_guard import (
    ROLE_APS_WRITE,
    require_authenticated_in_production,
    require_roles,
    trusted_actor_name,
)
from backend.app.api.deps import err, ok, warehouse_unavailable_response
from backend.app.db.connection import db_session
from backend.app.db.warehouse_client import WarehouseError
from backend.app.services import (
    v2_business_dictionary as dict_svc,
    v2_control_plane as cp_svc,
    v2_experience_rules as rule_svc,
    v2_planning_engine as engine,
    v2_planning_service as svc,
)

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/v2/planning", tags=["v2-planning"])


class BaselineImportReq(BaseModel):
    tenant_id: str
    factory_code: str
    work_orders: list[dict[str, Any]] = Field(default_factory=list)


class ModeSwitchReq(BaseModel):
    tenant_id: str
    factory_code: str
    item_code: str
    plan_mode: Literal["MTS", "MTO"]
    effective_from: str | None = None
    change_summary: str = ""
    payload_json: dict[str, Any] | None = None
    snapshot_date: str | None = None
    plan_start: str | None = None
    plan_end: str | None = None
    baseline_work_orders: list[dict[str, Any]] | None = None


class ExceptionTriggerReq(BaseModel):
    tenant_id: str
    factory_code: str
    event_type: Literal["RUSH_ORDER", "LINE_OUTAGE", "RM_QC_REJECT"]
    event_id: str | None = None
    event_time: str | None = None
    item_code: str | None = None
    line_code: str | None = None
    batch_no: str | None = None
    order_no: str | None = None
    affected_qty: float | None = None
    due_date: str | None = None
    customer_code: str | None = None
    customer_tier: str | None = None
    priority_level: int | None = None
    outage_start_time: str | None = None
    outage_end_time: str | None = None
    outage_start: str | None = None
    outage_end: str | None = None
    start_date: str | None = None
    end_date: str | None = None
    warehouse_code: str | None = None
    raw_description: str = ""
    source_channel: str = "UI"
    snapshot_date: str | None = None
    plan_start: str | None = None
    plan_end: str | None = None
    baseline_work_orders: list[dict[str, Any]] | None = None
    plan_label: Literal["A", "B", "C"] | None = None


@router.get("/scopes", dependencies=[Depends(require_authenticated_in_production)])
def list_planning_scopes(
    _user: dict[str, Any] | None = Depends(require_authenticated_in_production),
) -> Any:
    """返回当前可用租户/工厂范围，供前端动态选择；无可用配置时返回空列表，不伪造演示账套。"""
    try:
        tenant_hint = str((_user or {}).get("tenant_id") or "").strip() or None
        with db_session() as conn:
            scopes = svc.list_available_scopes(conn, user_tenant_id=tenant_hint)
        return ok({"scopes": scopes, "count": len(scopes)})
    except WarehouseError as exc:
        logger.warning("planning scopes warehouse unavailable: %s", exc)
        return warehouse_unavailable_response(exc)
    except (svc.PlanningServiceError, cp_svc.ControlPlaneError, ValueError) as exc:
        return err("PLANNING_SCOPE_ERROR", str(exc), 422)


@router.get("/context", dependencies=[Depends(require_authenticated_in_production)])
def get_planning_context(
    tenant_id: str = Query(...),
    factory_code: str = Query(...),
    snapshot_date: str | None = Query(default=None),
    plan_start: str | None = Query(default=None),
    plan_end: str | None = Query(default=None),
) -> Any:
    try:
        with db_session() as conn:
            ctx, window = svc.build_request_context(
                conn,
                tenant_id,
                factory_code,
                snapshot_date=snapshot_date,
                plan_start=plan_start,
                plan_end=plan_end,
            )
            baseline_eval = (
                engine.evaluate_plan(ctx, ctx.baseline_work_orders)
                if ctx.baseline_work_orders
                else None
            )
            dictionary = dict_svc.get_effective_dictionary_for_display(conn, tenant_id)
            rules = rule_svc.list_experience_rules(conn, tenant_id)
            versions = cp_svc.list_control_plane_versions(conn, tenant_id)
            fg_items = [
                {
                    "item_code": code,
                    "item_name": str(row.get("item_name") or code),
                    "category_code": row.get("category_code"),
                    "safety_stock_qty": float(row.get("safety_stock_qty") or 0),
                    "min_order_qty": float(row.get("min_order_qty") or 0),
                    "plan_mode": (ctx.planning_modes.get(code) or {}).get("plan_mode"),
                }
                for code, row in sorted(ctx.items.items())
                if str(row.get("item_type") or "") == "FG"
            ]
            line_codes = sorted({
                str(r.get("line_code")) for r in ctx.bom_rows if r.get("line_code")
            } | {str(w.get("line_code")) for w in ctx.baseline_work_orders if w.get("line_code")})
            raw_items = [
                {
                    "item_code": code,
                    "item_name": str(row.get("item_name") or code),
                    "shelf_life_days": row.get("shelf_life_days"),
                }
                for code, row in sorted(ctx.items.items())
                if str(row.get("item_type") or "") == "RM"
            ]
            raw_batches = [
                {
                    "batch_no": str(b.get("batch_no") or ""),
                    "item_code": str(b.get("item_code") or ""),
                    "on_hand_qty": float(b.get("on_hand_qty") or 0),
                    "qc_status": str(b.get("qc_status") or ""),
                }
                for b in ctx.raw_batches
            ]
            return ok({
                "tenant_id": tenant_id,
                "factory_code": factory_code,
                "window": window,
                "data_available": bool(ctx.items or ctx.baseline_work_orders),
                "message": "" if (ctx.items or ctx.baseline_work_orders) else "当前租户/工厂暂无可排程事实数据（数仓为空且未配置基线工单）",
                "baseline_work_order_count": len(ctx.baseline_work_orders),
                "baseline_kpi": dict((baseline_eval or {}).get("kpis") or {}) if baseline_eval else None,
                "items": fg_items,
                "raw_items": raw_items,
                "raw_batches": raw_batches,
                "lines": line_codes,
                "planning_modes": {
                    code: {
                        "plan_mode": (info or {}).get("plan_mode"),
                        "forecast_weight": (info or {}).get("forecast_weight"),
                        "version_no": (info or {}).get("version_no"),
                    }
                    for code, info in sorted(ctx.planning_modes.items())
                },
                "exception_templates": [
                    {
                        "event_type": "RUSH_ORDER",
                        "label": "紧急插单",
                        "hint": "客户临时追加订单，要求提前或插队交付",
                    },
                    {
                        "event_type": "LINE_OUTAGE",
                        "label": "产线停机缺人",
                        "hint": "设备故障或人员短缺导致产线在指定日期无法生产",
                    },
                    {
                        "event_type": "RM_QC_REJECT",
                        "label": "来料质检不合格",
                        "hint": "原料批次检验不合格被冻结，需重排并保证不分配该批次",
                    },
                ],
                "dictionary": dictionary,
                "rules": rules,
                "control_plane_versions": versions,
            })
    except WarehouseError as exc:
        logger.warning("planning context warehouse unavailable: %s", exc)
        return warehouse_unavailable_response(exc)
    except (svc.PlanningServiceError, cp_svc.ControlPlaneError, ValueError) as exc:
        return err("PLANNING_CONTEXT_ERROR", str(exc), 422)


@router.post("/baseline")
def import_planning_baseline(
    body: BaselineImportReq,
    _user: dict[str, Any] = Depends(require_roles(*ROLE_APS_WRITE)),
) -> Any:
    try:
        actor = trusted_actor_name(_user)
        with db_session() as conn:
            count = svc.save_baseline_work_orders(
                conn, body.tenant_id, body.factory_code, body.work_orders
            )
            return ok({
                "tenant_id": body.tenant_id,
                "factory_code": body.factory_code,
                "saved_work_order_count": count,
                "imported_by": actor,
            })
    except svc.PlanningServiceError as exc:
        return err("PLANNING_BASELINE_ERROR", str(exc), 422)


@router.post("/mode-switch")
def switch_planning_mode(
    body: ModeSwitchReq,
    _user: dict[str, Any] = Depends(require_roles(*ROLE_APS_WRITE)),
) -> Any:
    try:
        actor = trusted_actor_name(_user)
        with db_session() as conn:
            result = svc.switch_planning_mode(
                conn,
                body.tenant_id,
                body.factory_code,
                body.item_code,
                body.plan_mode,
                effective_from=body.effective_from,
                change_summary=body.change_summary,
                payload_json=body.payload_json,
                snapshot_date=body.snapshot_date,
                plan_start=body.plan_start,
                plan_end=body.plan_end,
                baseline_work_orders=body.baseline_work_orders,
                actor=actor,
            )
            return ok(result)
    except WarehouseError as exc:
        logger.warning("planning mode-switch warehouse unavailable: %s", exc)
        return warehouse_unavailable_response(exc)
    except (svc.PlanningServiceError, cp_svc.ControlPlaneError, ValueError) as exc:
        return err("PLANNING_MODE_SWITCH_ERROR", str(exc), 422)


@router.post("/exception")
def trigger_planning_exception(
    body: ExceptionTriggerReq,
    _user: dict[str, Any] = Depends(require_roles(*ROLE_APS_WRITE)),
) -> Any:
    try:
        actor = trusted_actor_name(_user)
        with db_session() as conn:
            result = svc.execute_exception_plan(conn, body.model_dump(), actor=actor)
            return ok(result)
    except WarehouseError as exc:
        logger.warning("planning exception warehouse unavailable: %s", exc)
        return warehouse_unavailable_response(exc)
    except (svc.PlanningServiceError, cp_svc.ControlPlaneError, ValueError) as exc:
        return err("PLANNING_EXCEPTION_ERROR", str(exc), 422)


@router.post("/exception/export")
def export_planning_package(
    body: ExceptionTriggerReq,
    _user: dict[str, Any] = Depends(require_roles(*ROLE_APS_WRITE)),
) -> Any:
    try:
        actor = trusted_actor_name(_user)
        with db_session() as conn:
            package = svc.export_work_order_package(
                conn,
                body.model_dump(),
                body.plan_label or "C",
                actor=actor,
            )
            return ok(package)
    except WarehouseError as exc:
        logger.warning("planning export warehouse unavailable: %s", exc)
        return warehouse_unavailable_response(exc)
    except (svc.PlanningServiceError, cp_svc.ControlPlaneError, ValueError) as exc:
        return err("PLANNING_EXPORT_ERROR", str(exc), 422)
