"""企业配置中心、核心参数、产线班次换线与 LLM 配置路由。"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field

from backend.app.agent import llm_client
from backend.app.api.auth_guard import (
    ROLE_DATA_OR_DEMAND,
    ROLE_DATA_WRITE,
    require_authenticated,
    require_authenticated_in_production,
    require_roles,
)
from backend.app.api.deps import err, ok
from backend.app.api.routers._common import ConfigDecisionReq
from backend.app.db.connection import db_read_session, db_session
from backend.app.services import (
    config_center,
    core_loop,
    forecasting,
    governance,
)

router = APIRouter()


class ConfigOpenReq(BaseModel):
    mode: str = "immediate"
    actor: str = "计划经理"


class ConfigRulesUpdateReq(BaseModel):
    updates: dict[str, Any] = Field(default_factory=dict)
    mode: str = "immediate"  # immediate 立即生效 / pending 提交变更单审批
    actor: str = "计划经理"
    note: str = ""


class ConfigUnitsReq(BaseModel):
    base_unit: str = "箱"
    conversions: list[dict[str, Any]] = Field(default_factory=list)
    actor: str = "数据管理员"


class ConfigChangeReq(BaseModel):
    kind: str = "policy"
    patch: dict[str, Any] | None = None
    payload: dict[str, Any] | None = None
    scenario: str = ""
    scope: str = ""
    actor: str = "计划经理"
    note: str = ""
    kpi_preview: dict[str, Any] = Field(default_factory=dict)


class ConfigQuarantineFixReq(BaseModel):
    fields: dict[str, Any] = Field(default_factory=dict)
    actor: str = "数据管理员"


class ConfigSnapshotReq(BaseModel):
    action_label: str = "手动安全快照"
    target_ref: str = "配置与排障中心"
    actor: str = "企业管理员"


class ConfigSkuLineRateReq(BaseModel):
    sku_id: str
    line_code: str
    net_rate: float | None = None
    eff_factor: float | None = None
    sku_maturity_factor: float | None = None
    manual_rate_override: bool | None = None
    is_primary: bool | None = None
    is_enabled: bool = True
    actor: str = "工艺工程师"


class ConfigProcessUpdateReq(BaseModel):
    default_rate: float | None = None
    process_eff_factor: float | None = None
    notes: str | None = None
    actor: str = "工艺工程师"


@router.get("/config-center/processes", dependencies=[Depends(require_authenticated_in_production)])
def config_center_processes() -> dict[str, Any]:
    with db_session() as conn:
        mat = config_center.get_sku_line_rate_matrix(conn)
        return ok({"processes": mat["processes"], "process_line_compat": mat["process_line_compat"]})


@router.put("/config-center/processes/{process_code}")
def config_center_update_process(
    process_code: str,
    body: ConfigProcessUpdateReq,
    _user: dict[str, Any] = Depends(require_roles("管理层", "排程主管", "数据管理员")),
) -> Any:
    try:
        with db_session() as conn:
            return ok(
                config_center.update_process_efficiency(
                    conn,
                    process_code=process_code,
                    default_rate=body.default_rate,
                    process_eff_factor=body.process_eff_factor,
                    notes=body.notes,
                    actor=body.actor or str(_user.get("display_name") or "工艺工程师"),
                )
            )
    except ValueError as exc:
        return err("CONFIG_PROCESS_ERROR", str(exc), 422)


@router.get("/config-center/sku-line-rates", dependencies=[Depends(require_authenticated_in_production)])
def config_center_list_sku_line_rates(
    line_code: str | None = Query(default=None),
    sku_id: str | None = Query(default=None),
) -> dict[str, Any]:
    with db_session() as conn:
        return ok(config_center.get_sku_line_rate_matrix(conn, line_code=line_code, sku_id=sku_id))


@router.put("/config-center/sku-line-rates")
def config_center_upsert_sku_line_rate(
    body: ConfigSkuLineRateReq,
    _user: dict[str, Any] = Depends(require_roles("管理层", "排程主管", "数据管理员")),
) -> Any:
    try:
        with db_session() as conn:
            return ok(
                config_center.upsert_sku_line_rate(
                    conn,
                    sku_id=body.sku_id,
                    line_code=body.line_code,
                    net_rate=body.net_rate,
                    eff_factor=body.eff_factor,
                    sku_maturity_factor=body.sku_maturity_factor,
                    manual_rate_override=body.manual_rate_override,
                    is_primary=body.is_primary,
                    is_enabled=body.is_enabled,
                    actor=body.actor or str(_user.get("display_name") or "工艺工程师"),
                )
            )
    except ValueError as exc:
        return err("CONFIG_SKU_LINE_RATE_ERROR", str(exc), 422)


@router.get("/config-center/bootstrap", dependencies=[Depends(require_authenticated_in_production)])
def config_center_bootstrap() -> dict[str, Any]:
    with db_read_session() as conn:
        return ok(config_center.get_config_center_bootstrap(conn))


@router.post("/config-center/rules")
@router.put("/config-center/rules")
def config_center_update_rules(
    body: ConfigRulesUpdateReq,
    _user: dict[str, Any] = Depends(require_roles("管理层", "数据管理员", "需求计划员", "排程主管")),
) -> Any:
    try:
        with db_session() as conn:
            from backend.app.services import planning_policy

            if not body.updates:
                return err("CONFIG_RULES_EMPTY", "未提供任何规则变更", 422)
            if body.mode == "pending":
                cr = config_center.create_config_change_request(
                    conn, kind="policy", patch=body.updates, scenario=body.note or "计划规则变更",
                    actor=body.actor, note=body.note,
                )
                return ok({"mode": "pending", "change_request": cr, "policy": planning_policy.get_shared_policy(conn)["policy"]})
            before = planning_policy.get_shared_policy(conn)["policy"]
            updated = planning_policy._coerce_policy_patch(before, dict(body.updates))
            diff = config_center.policy_diff(before, updated)
            if not diff:
                return err("CONFIG_RULES_NOOP", "没有检测到任何规则差异", 422)
            res = planning_policy.update_shared_policy(conn, patch=dict(body.updates), actor=body.actor)
            return ok({"mode": "immediate", "policy": res["policy"], "diff": diff, "change_request": None})
    except ValueError as exc:
        return err("CONFIG_RULES_ERROR", str(exc), 422)


@router.post("/config-center/rules/apply-preset")
def config_center_apply_preset(
    body: ConfigOpenReq,
    _user: dict[str, Any] = Depends(require_roles("管理层", "数据管理员", "需求计划员", "排程主管")),
) -> Any:
    """唯一开箱预设：一键帮填默认规则值（写入同一份单源规则，可逐项微调）。"""
    try:
        with db_session() as conn:
            from backend.app.services import planning_policy

            default_pol = dict(planning_policy.INDUSTRY_TEMPLATES["fmcg_standard"]["values"])
            patch = {k: v for k, v in default_pol.items() if k not in ("template_code", "template_name")}
            if body.mode == "pending":
                cr = config_center.create_config_change_request(
                    conn, kind="policy", patch=patch, scenario="一键回填开箱默认规则", actor=body.actor, note=body.actor,
                )
                return ok({"mode": "pending", "change_request": cr})
            before = planning_policy.get_shared_policy(conn)["policy"]
            updated = planning_policy._coerce_policy_patch(before, patch)
            diff = config_center.policy_diff(before, updated)
            res = planning_policy.update_shared_policy(conn, patch=patch, actor=body.actor)
            return ok({"mode": "immediate", "policy": res["policy"], "diff": diff, "template": planning_policy.INDUSTRY_TEMPLATES["fmcg_standard"]["template_name"]})
    except ValueError as exc:
        return err("CONFIG_PRESET_ERROR", str(exc), 422)


@router.get("/config-center/units", dependencies=[Depends(require_authenticated_in_production)])
def config_center_list_units() -> dict[str, Any]:
    with db_session() as conn:
        return ok({"items": config_center.list_sku_units(conn)})


@router.get("/config-center/units/{sku_id}", dependencies=[Depends(require_authenticated_in_production)])
def config_center_get_units(sku_id: str) -> dict[str, Any]:
    with db_session() as conn:
        items = config_center.list_sku_units(conn, sku_id=sku_id)
        if not items:
            return err("CONFIG_UNIT_NOT_FOUND", f"未找到 SKU：{sku_id}", 404)
        return ok(items[0])


@router.put("/config-center/units/{sku_id}")
def config_center_save_units(
    sku_id: str,
    body: ConfigUnitsReq,
    _user: dict[str, Any] = Depends(require_roles("管理层", "数据管理员", "需求计划员")),
) -> Any:
    try:
        with db_session() as conn:
            res = config_center.upsert_sku_units(
                conn, sku_id=sku_id, base_unit=body.base_unit, conversions=body.conversions, actor=body.actor,
            )
            return ok(res)
    except ValueError as exc:
        return err("CONFIG_UNIT_ERROR", str(exc), 422)


@router.post("/config-center/lines")
@router.put("/config-center/lines/{line_code}")
def config_center_save_line(
    body: dict[str, Any],
    line_code: str | None = None,
    _user: dict[str, Any] = Depends(require_roles("管理层", "排程主管", "数据管理员")),
) -> Any:
    payload = dict(body or {})
    if line_code:
        payload["line_code"] = line_code
    try:
        with db_session() as conn:
            return ok(config_center.save_production_line(conn, payload, actor=str(payload.get("actor") or "排程主管")))
    except ValueError as exc:
        return err("CONFIG_LINE_ERROR", str(exc), 422)


@router.delete("/config-center/lines/{line_code}")
def config_center_disable_line(
    line_code: str,
    actor: str = Query(default="排程主管"),
    _user: dict[str, Any] = Depends(require_roles("管理层", "排程主管", "数据管理员")),
) -> Any:
    try:
        with db_session() as conn:
            return ok(config_center.save_production_line(conn, {"line_code": line_code, "status": "停用"}, actor=actor))
    except ValueError as exc:
        return err("CONFIG_LINE_ERROR", str(exc), 422)


@router.post("/config-center/shifts")
def config_center_save_shift(
    body: dict[str, Any],
    _user: dict[str, Any] = Depends(require_roles("管理层", "排程主管", "数据管理员")),
) -> Any:
    try:
        with db_session() as conn:
            return ok(config_center.save_shift_item(conn, body, actor=str(body.get("actor") or "排程主管")))
    except ValueError as exc:
        return err("CONFIG_SHIFT_ERROR", str(exc), 422)


@router.delete("/config-center/shifts/{item_id}")
def config_center_delete_shift(
    item_id: int,
    actor: str = Query(default="排程主管"),
    _user: dict[str, Any] = Depends(require_roles("管理层", "排程主管", "数据管理员")),
) -> Any:
    try:
        with db_session() as conn:
            return ok(config_center.delete_shift_item(conn, item_id, actor=actor))
    except ValueError as exc:
        return err("CONFIG_SHIFT_ERROR", str(exc), 422)


@router.post("/config-center/downtime")
def config_center_save_downtime(
    body: dict[str, Any],
    _user: dict[str, Any] = Depends(require_roles("管理层", "排程主管", "数据管理员")),
) -> Any:
    try:
        with db_session() as conn:
            return ok(config_center.save_downtime(conn, body, actor=str(body.get("actor") or "排程主管")))
    except ValueError as exc:
        return err("CONFIG_DOWNTIME_ERROR", str(exc), 422)


@router.delete("/config-center/downtime/{downtime_id}")
def config_center_delete_downtime(
    downtime_id: int,
    actor: str = Query(default="排程主管"),
    _user: dict[str, Any] = Depends(require_roles("管理层", "排程主管", "数据管理员")),
) -> Any:
    try:
        with db_session() as conn:
            return ok(config_center.delete_downtime_row(conn, downtime_id, actor=actor))
    except ValueError as exc:
        return err("CONFIG_DOWNTIME_ERROR", str(exc), 422)


@router.post("/config-center/changeover")
def config_center_save_changeover(
    body: dict[str, Any],
    _user: dict[str, Any] = Depends(require_roles("管理层", "排程主管", "数据管理员")),
) -> Any:
    try:
        with db_session() as conn:
            return ok(config_center.save_changeover_matrix(conn, body, actor=str(body.get("actor") or "工艺工程师")))
    except ValueError as exc:
        return err("CONFIG_CHANGEOVER_ERROR", str(exc), 422)


@router.post("/config-center/customer-rules")
def config_center_save_customer_rule(
    body: dict[str, Any],
    _user: dict[str, Any] = Depends(require_roles("管理层", "数据管理员", "需求计划员")),
) -> Any:
    try:
        with db_session() as conn:
            return ok(core_loop.upsert_customer_rule(conn, body, actor=str(body.get("actor") or "计划经理")))
    except ValueError as exc:
        return err("CONFIG_CUSTOMER_RULE_ERROR", str(exc), 422)


@router.get("/config-center/quarantine", dependencies=[Depends(require_authenticated_in_production)])
def config_center_quarantine(status: str | None = Query(default=None)) -> dict[str, Any]:
    with db_session() as conn:
        return ok(config_center.list_quarantine(conn, status=status))


@router.post("/config-center/quarantine/{item_id}/fix")
def config_center_quarantine_fix(
    item_id: str,
    body: ConfigQuarantineFixReq,
    _user: dict[str, Any] = Depends(require_roles("管理层", "数据管理员", "需求计划员")),
) -> Any:
    try:
        with db_session() as conn:
            return ok(config_center.fix_quarantine_item(conn, item_id=item_id, fields=body.fields, actor=body.actor))
    except ValueError as exc:
        return err("CONFIG_QUARANTINE_FIX_ERROR", str(exc), 422)


@router.post("/config-center/quarantine/{item_id}/ignore")
def config_center_quarantine_ignore(
    item_id: str,
    body: ConfigDecisionReq | None = None,
    _user: dict[str, Any] = Depends(require_roles("管理层", "数据管理员", "需求计划员")),
) -> Any:
    try:
        actor = (body.actor if body else "数据管理员") or "数据管理员"
        with db_session() as conn:
            return ok(config_center.ignore_quarantine_item(conn, item_id, actor=actor))
    except ValueError as exc:
        return err("CONFIG_QUARANTINE_IGNORE_ERROR", str(exc), 422)


@router.get("/config-center/change-requests")
def config_center_change_requests(
    limit: int = Query(default=30, ge=1, le=100),
    _user: dict[str, Any] = Depends(require_authenticated),
) -> dict[str, Any]:
    with db_session() as conn:
        return ok(config_center.list_change_requests(conn, limit=limit))


@router.post("/config-center/change-requests")
def config_center_create_change_request(
    body: ConfigChangeReq,
    _user: dict[str, Any] = Depends(require_roles("管理层", "数据管理员", "需求计划员", "排程主管")),
) -> Any:
    try:
        with db_session() as conn:
            return ok(config_center.create_config_change_request(
                conn, kind=body.kind, patch=body.patch, payload=body.payload,
                scenario=body.scenario, scope=body.scope, actor=body.actor, note=body.note,
                kpi_preview=body.kpi_preview,
            ))
    except ValueError as exc:
        return err("CONFIG_CHANGE_REQUEST_ERROR", str(exc), 422)


@router.post("/config-center/change-requests/{cr_no}/approve")
def config_center_approve_change_request(
    cr_no: str,
    body: ConfigDecisionReq | None = None,
    _user: dict[str, Any] = Depends(require_roles("管理层", "数据管理员")),
) -> Any:
    try:
        actor = (body.actor if body else "企业管理员") or "企业管理员"
        with db_session() as conn:
            return ok(config_center.approve_change_request(conn, cr_no, actor=actor))
    except ValueError as exc:
        return err("CONFIG_CHANGE_APPROVE_ERROR", str(exc), 422)


@router.post("/config-center/change-requests/{cr_no}/reject")
def config_center_reject_change_request(
    cr_no: str,
    body: ConfigDecisionReq | None = None,
    _user: dict[str, Any] = Depends(require_roles("管理层", "数据管理员")),
) -> Any:
    try:
        actor = (body.actor if body else "企业管理员") or "企业管理员"
        reason = (body.reason if body else "") or ""
        with db_session() as conn:
            return ok(config_center.reject_change_request(conn, cr_no, actor=actor, reason=reason))
    except ValueError as exc:
        return err("CONFIG_CHANGE_REJECT_ERROR", str(exc), 422)


@router.post("/config-center/snapshots")
def config_center_create_snapshot(
    body: ConfigSnapshotReq,
    _user: dict[str, Any] = Depends(require_roles("管理层", "数据管理员", "需求计划员", "排程主管")),
) -> Any:
    try:
        with db_session() as conn:
            from backend.app.services import snapshots as snap_service

            snap_id = snap_service.create_snapshot(
                conn, domain="config", action_label=body.action_label, target_ref=body.target_ref, actor=body.actor,
            )
            return ok({"snapshot_id": snap_id, "domain": "config", "status": "可回滚"})
    except ValueError as exc:
        return err("CONFIG_SNAPSHOT_ERROR", str(exc), 422)


@router.delete("/config-center/customer-rules/{rule_id}")
def delete_config_customer_rule(
    rule_id: str,
    actor: str = Query(default="品控"),
    _user: dict[str, Any] = Depends(require_roles("管理层", "数据管理员", "排程主管", "计划主管")),
) -> Any:
    try:
        with db_session() as conn:
            return ok(config_center.delete_customer_rule(conn, rule_id, actor=actor))
    except ValueError as exc:
        return err("CUSTOMER_RULE_DELETE_ERROR", str(exc), 422)


class EventCalendarUpsertReq(BaseModel):
    event_id: str | None = None
    event_name: str
    event_type: str = "custom"
    start_date: str | None = None
    end_date: str | None = None
    uplift_pct: float = 0.0
    dip_pct: float = 0.0
    lead_weeks: int = 3
    tail_weeks: int = 1
    categories: list[str] | str | None = None
    is_enabled: bool = True
    notes: str = ""
    actor: str = "计划员"


class OneScreenSaveReq(BaseModel):
    card_id: str
    updates: dict[str, Any] = Field(default_factory=dict)
    preview_branch: bool = False
    actor: str = "管理员"


class RestoreDefaultsReq(BaseModel):
    pack_id: str | None = None
    actor: str = "管理员"


@router.get("/event-calendar")
def list_event_calendar_api() -> dict[str, Any]:
    from backend.app.services import safety_stock_engine

    with db_session() as conn:
        return ok({"items": safety_stock_engine.list_event_calendar(conn)})


@router.post("/event-calendar")
def create_event_calendar_api(
    body: EventCalendarUpsertReq,
    _user: dict[str, Any] = Depends(require_roles("管理层", "数据管理员", "需求计划员")),
) -> Any:
    from backend.app.services import safety_stock_engine

    try:
        with db_session() as conn:
            return ok(safety_stock_engine.upsert_event_calendar(conn, body.model_dump(), actor=body.actor))
    except ValueError as exc:
        return err("EVENT_CALENDAR_ERROR", str(exc), 422)


@router.put("/event-calendar/{event_id}")
def update_event_calendar_api(
    event_id: str,
    body: EventCalendarUpsertReq,
    _user: dict[str, Any] = Depends(require_roles("管理层", "数据管理员", "需求计划员")),
) -> Any:
    from backend.app.services import safety_stock_engine

    try:
        payload = body.model_dump()
        payload["event_id"] = event_id
        with db_session() as conn:
            return ok(safety_stock_engine.upsert_event_calendar(conn, payload, actor=body.actor))
    except ValueError as exc:
        return err("EVENT_CALENDAR_ERROR", str(exc), 422)


@router.delete("/event-calendar/{event_id}")
def delete_event_calendar_api(
    event_id: str,
    actor: str = Query(default="计划员"),
    _user: dict[str, Any] = Depends(require_roles("管理层", "数据管理员", "需求计划员")),
) -> Any:
    from backend.app.services import safety_stock_engine

    try:
        with db_session() as conn:
            return ok(safety_stock_engine.delete_event_calendar(conn, event_id, actor=actor))
    except ValueError as exc:
        return err("EVENT_CALENDAR_DELETE_ERROR", str(exc), 404)


@router.get("/config/effective-constraints", dependencies=[Depends(require_authenticated_in_production)])
def get_effective_constraints_api(factory: str = Query(default="all")) -> dict[str, Any]:
    from backend.app.services import feature_registry

    with db_session() as conn:
        return ok(feature_registry.get_effective_constraints(conn, factory=factory))


@router.get("/config/one-screen", dependencies=[Depends(require_authenticated_in_production)])
def get_one_screen_config_api() -> dict[str, Any]:
    from backend.app.services import one_screen_config

    with db_session() as conn:
        return ok(one_screen_config.get_one_screen_config(conn))


@router.post("/config/one-screen/save")
def save_one_screen_config_api(
    body: OneScreenSaveReq,
    _user: dict[str, Any] = Depends(require_roles("管理层", "数据管理员", "需求计划员", "排程主管")),
) -> Any:
    from backend.app.services import one_screen_config

    try:
        with db_session() as conn:
            return ok(
                one_screen_config.save_one_screen_card(
                    conn,
                    card_id=body.card_id,
                    updates=body.updates,
                    actor=body.actor,
                    preview_branch=body.preview_branch,
                )
            )
    except ValueError as exc:
        return err("ONE_SCREEN_SAVE_ERROR", str(exc), 422)


@router.post("/config/one-screen/restore-defaults")
def restore_one_screen_defaults_api(
    body: RestoreDefaultsReq,
    _user: dict[str, Any] = Depends(require_roles("管理层", "数据管理员")),
) -> dict[str, Any]:
    from backend.app.services import one_screen_config

    with db_session() as conn:
        return ok(one_screen_config.restore_industry_defaults(conn, pack_id=body.pack_id, actor=body.actor))
