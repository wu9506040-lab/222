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
    assert_tenant_access,
    bound_tenant_id,
    require_roles,
    resolve_v2_read_user,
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
from backend.app.services.v2_time import validate_iso_date

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/v2/planning", tags=["v2-planning"])


def _check_date(value: str | None, field_name: str) -> None:
    try:
        validate_iso_date(value, field_name)
    except ValueError as exc:
        raise svc.PlanningServiceError(str(exc)) from exc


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
    event_type: Literal["RUSH_ORDER", "LINE_OUTAGE", "RM_QC_REJECT"] | None = None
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
    disruption_mode: Literal["FULL_OUTAGE", "DERATING"] | None = None
    capacity_ratio: float | None = Field(default=None, gt=0, le=1)
    plan_label: Literal["A", "B", "C"] | None = None
    snapshot_id: str | None = None


class ConfirmPlanReq(BaseModel):
    tenant_id: str
    factory_code: str
    plan_type: Literal["BASELINE", "EXCEPTION"] = "BASELINE"
    plan_label: Literal["A", "B", "C"] | None = None
    event_type: Literal["RUSH_ORDER", "LINE_OUTAGE", "RM_QC_REJECT"] | None = None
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
    disruption_mode: Literal["FULL_OUTAGE", "DERATING"] | None = None
    capacity_ratio: float | None = Field(default=None, gt=0, le=1)
    warehouse_code: str | None = None
    raw_description: str = ""
    source_channel: str = "UI"
    snapshot_date: str | None = None
    plan_start: str | None = None
    plan_end: str | None = None
    baseline_work_orders: list[dict[str, Any]] | None = None
    event: dict[str, Any] | None = None


@router.get("/scopes")
def list_planning_scopes(
    _user: dict[str, Any] | None = Depends(resolve_v2_read_user),
) -> Any:
    """返回当前可用租户/工厂范围，供前端动态选择；无可用配置时返回空列表，不伪造演示账套。"""
    try:
        tenant_hint = bound_tenant_id(_user)
        with db_session() as conn:
            scopes = svc.list_available_scopes(conn, user_tenant_id=tenant_hint)
        return ok({"scopes": scopes, "count": len(scopes)})
    except WarehouseError as exc:
        logger.warning("planning scopes warehouse unavailable: %s", exc)
        return warehouse_unavailable_response(exc)
    except (svc.PlanningServiceError, cp_svc.ControlPlaneError, ValueError) as exc:
        return err("PLANNING_SCOPE_ERROR", str(exc), 422)


@router.get("/context")
def get_planning_context(
    tenant_id: str = Query(...),
    factory_code: str = Query(...),
    snapshot_date: str | None = Query(default=None),
    plan_start: str | None = Query(default=None),
    plan_end: str | None = Query(default=None),
    _user: dict[str, Any] | None = Depends(resolve_v2_read_user),
) -> Any:
    try:
        assert_tenant_access(_user, tenant_id)
        _check_date(snapshot_date, "snapshot_date")
        _check_date(plan_start, "plan_start")
        _check_date(plan_end, "plan_end")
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
                    "base_uom": str(row.get("base_uom") or row.get("unit") or ""),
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
                    "base_uom": str(row.get("base_uom") or row.get("unit") or ""),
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
                    "expiry_date": str(b.get("expiry_date") or ""),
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
                "baseline_financials": dict((baseline_eval or {}).get("financials") or {}) if baseline_eval else None,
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


@router.get("/stages")
def get_planning_stages(
    tenant_id: str = Query(...),
    factory_code: str = Query(...),
    snapshot_date: str | None = Query(default=None),
    plan_start: str | None = Query(default=None),
    plan_end: str | None = Query(default=None),
    _user: dict[str, Any] | None = Depends(resolve_v2_read_user),
) -> Any:
    """标准四阶段可追溯输出：需求来源 → 净需求 → MPS 主计划 → APS 排程。"""
    try:
        assert_tenant_access(_user, tenant_id)
        _check_date(snapshot_date, "snapshot_date")
        _check_date(plan_start, "plan_start")
        _check_date(plan_end, "plan_end")
        with db_session() as conn:
            data = svc.build_stages_for_request(
                conn,
                tenant_id,
                factory_code,
                snapshot_date=snapshot_date,
                plan_start=plan_start,
                plan_end=plan_end,
            )
            return ok(data)
    except WarehouseError as exc:
        logger.warning("planning stages warehouse unavailable: %s", exc)
        return warehouse_unavailable_response(exc)
    except (svc.PlanningServiceError, cp_svc.ControlPlaneError, ValueError) as exc:
        return err("PLANNING_STAGES_ERROR", str(exc), 422)


@router.post("/baseline")
def import_planning_baseline(
    body: BaselineImportReq,
    _user: dict[str, Any] = Depends(require_roles(*ROLE_APS_WRITE)),
) -> Any:
    try:
        assert_tenant_access(_user, body.tenant_id)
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
        assert_tenant_access(_user, body.tenant_id)
        _check_date(body.effective_from, "effective_from")
        _check_date(body.snapshot_date, "snapshot_date")
        _check_date(body.plan_start, "plan_start")
        _check_date(body.plan_end, "plan_end")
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
        assert_tenant_access(_user, body.tenant_id)
        if not body.event_type:
            raise svc.PlanningServiceError("event_type 必填")
        _check_date(body.snapshot_date, "snapshot_date")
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
        assert_tenant_access(_user, body.tenant_id)
        _check_date(body.snapshot_date, "snapshot_date")
        _check_date(body.plan_start, "plan_start")
        _check_date(body.plan_end, "plan_end")
        if body.event_type == "RUSH_ORDER":
            _check_date(body.due_date, "due_date")
        actor = trusted_actor_name(_user)
        with db_session() as conn:
            if body.snapshot_id:
                row = svc.get_plan_snapshot(conn, body.snapshot_id)
                assert_tenant_access(_user, row.get("tenant_id"))
                package = svc.export_snapshot_package(conn, body.snapshot_id, actor=actor)
                return ok(package)
            if not body.event_type:
                raise svc.PlanningServiceError("未提供 snapshot_id 时必须提供 event_type")
            package = svc.export_work_order_package(
                conn,
                body.model_dump(),
                body.plan_label or "C",
                actor=actor,
            )
            return ok(package)
    except svc.SnapshotNotFoundError as exc:
        return err("PLANNING_SNAPSHOT_NOT_FOUND", str(exc), 404)
    except WarehouseError as exc:
        logger.warning("planning export warehouse unavailable: %s", exc)
        return warehouse_unavailable_response(exc)
    except (svc.PlanningServiceError, cp_svc.ControlPlaneError, ValueError) as exc:
        return err("PLANNING_EXPORT_ERROR", str(exc), 422)


@router.post("/confirm")
def confirm_plan_snapshot(
    body: ConfirmPlanReq,
    _user: dict[str, Any] = Depends(require_roles(*ROLE_APS_WRITE)),
) -> Any:
    """确认本次标准基线或异常选中方案并锁定快照（后续导出不重跑求解器）。"""
    try:
        assert_tenant_access(_user, body.tenant_id)
        _check_date(body.snapshot_date, "snapshot_date")
        _check_date(body.plan_start, "plan_start")
        _check_date(body.plan_end, "plan_end")
        actor = trusted_actor_name(_user)
        with db_session() as conn:
            summary = svc.confirm_plan_snapshot(conn, body.model_dump(), actor=actor)
            return ok(summary)
    except WarehouseError as exc:
        logger.warning("planning confirm warehouse unavailable: %s", exc)
        return warehouse_unavailable_response(exc)
    except (svc.PlanningServiceError, cp_svc.ControlPlaneError, ValueError) as exc:
        return err("PLANNING_CONFIRM_ERROR", str(exc), 422)


@router.get("/snapshots/{snapshot_id}/export")
def export_locked_snapshot(
    snapshot_id: str,
    _user: dict[str, Any] | None = Depends(resolve_v2_read_user),
) -> Any:
    """按锁定快照原样导出 ERP/MES 标准工单包，绝不重算漂移。"""
    try:
        actor = trusted_actor_name(_user)
        with db_session() as conn:
            row = svc.get_plan_snapshot(conn, snapshot_id)
            assert_tenant_access(_user, row.get("tenant_id"))
            package = svc.export_snapshot_package(conn, snapshot_id, actor=actor)
            return ok(package)
    except svc.SnapshotNotFoundError as exc:
        return err("PLANNING_SNAPSHOT_NOT_FOUND", str(exc), 404)
    except WarehouseError as exc:
        logger.warning("planning snapshot export warehouse unavailable: %s", exc)
        return warehouse_unavailable_response(exc)
    except (svc.PlanningServiceError, cp_svc.ControlPlaneError, ValueError) as exc:
        return err("PLANNING_SNAPSHOT_EXPORT_ERROR", str(exc), 422)
