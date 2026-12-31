"""APS 排产总览、重算优化、急单插单、派工单与编排诊断路由。"""

from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, Depends, Query
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from backend.app.api.auth_guard import (
    trusted_actor_name,
    ROLE_APS_WRITE,
    ROLE_SOP_WRITE,
    require_authenticated_in_production,
    require_roles,
)
from backend.app.api.deps import err, ok
from backend.app.api.routers._common import _ensure_plan_version_writable, _call_with_supported_kwargs, ApsOperatorUpdateReq, ApsPlaybookSaveReq, ApsOrchestrateRunReq, ApsDraftReviewReq
from backend.app.db.connection import db_read_session, db_session
from backend.app.services import aps, aps_orchestrator, core_loop

_LOG = logging.getLogger(__name__)
router = APIRouter()

class ApsPlanSelectReq(BaseModel):
    plan_id: str
    actor: str = "排程员"


class UrgentSimReq(BaseModel):
    sku_id: str
    qty: float
    due_date: str


class UrgentCommitReq(BaseModel):
    sku_id: str
    qty: float
    due_date: str
    option_id: str = "W1"
    actor: str = "排程员"


class ApsLearnRuleReq(BaseModel):
    rule_type: str
    from_line_code: str = ""
    to_line_code: str = ""
    sku_id: str = ""
    sku_name: str = ""
    line_code: str = ""
    buffer_hours: float = 2.0
    note_text: str = ""
    actor: str = "排程主管"


class ApsToggleRuleReq(BaseModel):
    enabled: bool
    actor: str = "排程主管"


class ApsActionReq(BaseModel):
    factory: str = "all"
    horizon_days: int = 14
    mode: str = "keep_locked"
    actor: str = "排程员"


class ApsApplyRecommendationReq(BaseModel):
    rec_id: str
    factory: str = "all"
    actor: str = "排程主管"
    horizon_days: int = 14


class LoadProfileToggleRequest(BaseModel):
    enable: bool = True
    preview_only: bool = False
    actor: str = "计划员"


@router.get("/aps/overview")
def aps_overview(
    factory: str = Query(default="all"),
    plan_id: str | None = Query(default=None),
    allow_overtime: bool | None = Query(default=None),
    optimize_changeover: bool | None = Query(default=None),
    enforce_freeze: bool | None = Query(default=None),
    horizon_days: int = Query(default=14, ge=3, le=60),
    start_date: str | None = Query(default=None),
    end_date: str | None = Query(default=None),
) -> dict[str, Any]:
    with db_read_session() as conn:
        eff_plan_id = plan_id
        eff_ot = allow_overtime
        if horizon_days >= 14:
            if eff_plan_id is None:
                ent_row = conn.execute("SELECT active_aps_plan FROM enterprise_config WHERE id = 1").fetchone()
                eff_plan_id = str(ent_row["active_aps_plan"]).strip() if (ent_row and ent_row["active_aps_plan"]) else "方案C"
        from backend.app.services import metrics_registry

        raw = _call_with_supported_kwargs(
            aps.get_aps_overview,
            conn,
            factory=factory,
            plan_id=eff_plan_id,
            allow_overtime=eff_ot,
            optimize_changeover=optimize_changeover,
            enforce_freeze=enforce_freeze,
            horizon_days=horizon_days,
            start_date=start_date,
            end_date=end_date,
        )
        payload = dict(raw) if isinstance(raw, dict) else {"data": raw}
        payload["meta"] = metrics_registry.build_response_meta(conn, trace_prefix="aps")
        return ok(payload)


@router.post("/aps/recommendations/apply")
def aps_apply_recommendation(
    body: ApsApplyRecommendationReq,
    _user: dict[str, Any] = Depends(require_roles(*ROLE_APS_WRITE)),
) -> Any:
    try:
        with db_session() as conn:
            return ok(
                aps.apply_aps_recommendation(
                    conn,
                    rec_id=body.rec_id,
                    factory=body.factory,
                    actor=trusted_actor_name(_user),
                    horizon_days=body.horizon_days,
                )
            )
    except ValueError as exc:
        return err("APS_RECOMMENDATION_APPLY_ERROR", str(exc), 422)


@router.get("/aps/regenerate-preview")
def aps_regenerate_preview(
    factory: str = Query(default="all"),
    horizon_days: int = Query(default=14, ge=3, le=90),
) -> dict[str, Any]:
    with db_session() as conn:
        return ok(aps.get_regenerate_preview(conn, factory=factory, horizon_days=horizon_days))


@router.post("/aps/recompute")
def aps_recompute_v3(
    body: ApsActionReq,
    _user: dict[str, Any] = Depends(require_roles("管理层", "排程主管")),
) -> Any:
    try:
        actor_name = trusted_actor_name(_user)
        with db_session() as conn:
            from fastapi.responses import JSONResponse
            from backend.app.services import review_and_readiness

            gate = review_and_readiness.check_schedule_readiness(conn, factory=body.factory)
            if not gate["ready"]:
                missing_txt = "；".join(b["label"] for b in gate["blockers"])
                return JSONResponse(
                    status_code=422,
                    content={
                        "code": "SCHEDULE_NOT_READY",
                        "data": gate,
                        "message": f"排产前就绪检查未通过：{missing_txt}",
                    },
                )
            _ensure_plan_version_writable(conn, "aps")
            res = aps.recompute_aps_v3(
                conn,
                factory=body.factory,
                horizon_days=body.horizon_days,
                mode=body.mode,
                actor=actor_name,
            )
            try:
                from backend.app.services import collaboration_hub

                collaboration_hub.emit_plan_change_notice(
                    conn,
                    event_type="排程重算",
                    target_obj=f"APS-{body.factory}",
                    summary=f"{actor_name} 已执行排程重算（{body.horizon_days}天 · {body.mode}）",
                    detail="请排程、车间、仓库岗位核查最新工单时间与备料变化并确认已读回执。",
                    target_roles=["排程主管", "车间班长", "仓库管理员", "管理层"],
                    route="/aps",
                    creator=actor_name,
                )
            except Exception as _notice_exc:
                import logging

                logging.getLogger(__name__).debug("aps recompute notice skipped: %s", _notice_exc)
            return ok(res)
    except ValueError as exc:
        return err("APS_RECOMPUTE_ERROR", str(exc), 422)


@router.post("/aps/optimize-sequence")
def aps_optimize_sequence_v3(
    body: ApsActionReq,
    _user: dict[str, Any] = Depends(require_roles("管理层", "排程主管")),
) -> Any:
    try:
        with db_session() as conn:
            from fastapi.responses import JSONResponse
            from backend.app.services import review_and_readiness

            gate = review_and_readiness.check_schedule_readiness(conn, factory=body.factory)
            if not gate["ready"]:
                missing_txt = "；".join(b["label"] for b in gate["blockers"])
                return JSONResponse(
                    status_code=422,
                    content={
                        "code": "SCHEDULE_NOT_READY",
                        "data": gate,
                        "message": f"排产前就绪检查未通过：{missing_txt}",
                    },
                )
            _ensure_plan_version_writable(conn, "aps")
            return ok(
                aps.optimize_changeover_sequence(
                    conn,
                    factory=body.factory,
                    horizon_days=body.horizon_days,
                    actor=trusted_actor_name(_user),
                )
            )
    except ValueError as exc:
        return err("APS_OPTIMIZE_ERROR", str(exc), 422)


@router.post("/aps/sync-mes")
def aps_sync_mes_v3(
    body: ApsActionReq,
    _user: dict[str, Any] = Depends(require_roles("管理层", "排程主管")),
) -> dict[str, Any]:
    with db_session() as conn:
        return ok(
            aps.sync_aps_to_mes(
                conn,
                factory=body.factory,
                actor=trusted_actor_name(_user),
            )
        )


@router.get("/aps/dispatch-sheet")
def aps_dispatch_sheet(
    factory: str = Query(default="all"),
    target_date: str = Query(default="all"),
    line_code: str = Query(default="all"),
) -> dict[str, Any]:
    from backend.app.services import aps_closed_loop

    with db_session() as conn:
        return ok(
            aps_closed_loop.get_dispatch_sheet(
                conn,
                factory=factory,
                target_date=target_date,
                line_code=line_code,
            )
        )


@router.get("/aps/dispatch-sheet/export", dependencies=[Depends(require_authenticated_in_production)])
def aps_dispatch_sheet_export(
    factory: str = Query(default="all"),
    target_date: str = Query(default="all"),
    line_code: str = Query(default="all"),
) -> Any:
    from urllib.parse import quote
    from fastapi.responses import Response
    from backend.app.services import aps_closed_loop

    with db_session() as conn:
        xlsx_bytes, filename = aps_closed_loop.export_dispatch_sheet_xlsx(
            conn,
            factory=factory,
            target_date=target_date,
            line_code=line_code,
        )
    encoded = quote(filename)
    return Response(
        content=xlsx_bytes,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{encoded}"},
    )


@router.get("/aps/food-economics")
def api_aps_food_economics(factory: str = "all") -> dict[str, Any]:
    from backend.app.services import alt_bom as alt_bom_svc

    with db_session() as conn:
        aps_ov = aps.get_aps_overview(conn, factory=factory, plan_id="方案C", horizon_days=14)
        alt_res = alt_bom_svc.evaluate_alt_bom_options(conn, factory=factory)
        tou_res = alt_bom_svc.compute_tou_energy_bill(aps_ov, conn=conn)
    return ok({"alt_bom": alt_res, "tou_energy": tou_res})


@router.post("/aps/plans/select")
def aps_select_plan(
    body: ApsPlanSelectReq,
    _user: dict[str, Any] = Depends(require_roles(*ROLE_APS_WRITE)),
) -> Any:
    try:
        with db_session() as conn:
            return ok(aps.select_aps_plan(conn, body.plan_id, actor=trusted_actor_name(_user)))
    except ValueError as exc:
        return err("APS_PLAN_ERROR", str(exc), 422)


@router.post("/aps/urgent/simulate")
def aps_urgent_simulate(
    body: UrgentSimReq,
    _user: dict[str, Any] = Depends(require_roles(*ROLE_SOP_WRITE)),
) -> Any:
    try:
        with db_session() as conn:
            return ok(aps.simulate_urgent_order(conn, sku_id=body.sku_id, qty=body.qty, due_date=body.due_date))
    except ValueError as exc:
        return err("URGENT_SIM_ERROR", str(exc), 422)


@router.post("/aps/urgent/commit")
def aps_urgent_commit(
    body: UrgentCommitReq,
    _user: dict[str, Any] = Depends(require_roles(*ROLE_APS_WRITE)),
) -> Any:
    try:
        with db_session() as conn:
            return ok(
                aps.commit_urgent_order(
                    conn,
                    sku_id=body.sku_id,
                    qty=body.qty,
                    due_date=body.due_date,
                    option_id=body.option_id,
                    actor=trusted_actor_name(_user),
                )
            )
    except ValueError as exc:
        return err("URGENT_COMMIT_ERROR", str(exc), 422)


@router.get("/aps/diagnostics")
def aps_workbench_diagnostics(factory: str = Query(default="all")) -> dict[str, Any]:
    with db_read_session() as conn:
        res = aps_orchestrator.get_aps_workbench_diagnostics(conn, factory=factory)
        return ok(res)


@router.post("/aps/rules/learn")
def aps_learn_manual_rule(
    body: ApsLearnRuleReq,
    _user: dict[str, Any] = Depends(require_roles("管理层", "排程主管")),
) -> Any:
    try:
        with db_session() as conn:
            return ok(
                aps_orchestrator.learn_manual_scheduling_rule(
                    conn,
                    rule_type=body.rule_type,
                    from_line_code=body.from_line_code,
                    to_line_code=body.to_line_code,
                    sku_id=body.sku_id,
                    sku_name=body.sku_name,
                    line_code=body.line_code,
                    buffer_hours=body.buffer_hours,
                    note_text=body.note_text,
                    actor=trusted_actor_name(_user),
                )
            )
    except ValueError as exc:
        return err("APS_LEARN_RULE_ERROR", str(exc), 422)


@router.put("/aps/rules/{rule_id}")
def aps_toggle_factory_rule(
    rule_id: str,
    body: ApsToggleRuleReq,
    _user: dict[str, Any] = Depends(require_roles("管理层", "排程主管")),
) -> Any:
    try:
        with db_session() as conn:
            return ok(
                aps_orchestrator.toggle_aps_factory_rule(
                    conn,
                    rule_id=rule_id,
                    enabled=body.enabled,
                    actor=trusted_actor_name(_user),
                )
            )
    except ValueError as exc:
        return err("APS_TOGGLE_RULE_ERROR", str(exc), 422)


@router.get("/aps/orchestration/studio")
def aps_orchestration_studio(factory: str = Query(default="all")) -> dict[str, Any]:
    with db_session() as conn:
        return ok(aps_orchestrator.get_orchestration_studio(conn, factory=factory))


@router.put("/aps/orchestration/operators/{op_id}")
def aps_orchestration_update_operator(
    op_id: str,
    body: ApsOperatorUpdateReq,
    _user: dict[str, Any] = Depends(require_roles(*ROLE_APS_WRITE)),
) -> Any:
    try:
        with db_session() as conn:
            return ok(
                aps_orchestrator.update_operator(
                    conn,
                    op_id=op_id,
                    is_enabled=body.is_enabled,
                    seq_order=body.seq_order,
                    params=body.params,
                    actor=trusted_actor_name(_user),
                )
            )
    except ValueError as exc:
        return err("APS_OPERATOR_ERROR", str(exc), 422)


@router.post("/aps/orchestration/playbooks")
def aps_orchestration_save_playbook(
    body: ApsPlaybookSaveReq,
    _user: dict[str, Any] = Depends(require_roles(*ROLE_APS_WRITE)),
) -> Any:
    try:
        with db_session() as conn:
            return ok(
                aps_orchestrator.save_playbook(
                    conn,
                    name=body.name,
                    description=body.description,
                    operator_overrides=body.operator_overrides,
                    actor=trusted_actor_name(_user),
                )
            )
    except ValueError as exc:
        return err("APS_PLAYBOOK_ERROR", str(exc), 422)


@router.post("/aps/orchestration/run")
def aps_orchestration_run(
    body: ApsOrchestrateRunReq,
    _user: dict[str, Any] = Depends(require_roles(*ROLE_APS_WRITE)),
) -> Any:
    try:
        with db_session() as conn:
            return ok(
                aps_orchestrator.run_ai_aps_orchestration(
                    conn,
                    playbook_id=body.playbook_id,
                    user_intent=body.user_intent,
                    factory=body.factory,
                    horizon_days=body.horizon_days,
                    start_date=body.start_date,
                    actor=trusted_actor_name(_user),
                )
            )
    except ValueError as exc:
        return err("APS_ORCHESTRATE_ERROR", str(exc), 422)


@router.post("/aps/orchestration/drafts/{draft_id}/review")
def aps_orchestration_review_draft(
    draft_id: str,
    body: ApsDraftReviewReq,
    _user: dict[str, Any] = Depends(require_roles("管理层", "排程主管")),
) -> Any:
    try:
        with db_session() as conn:
            return ok(
                aps_orchestrator.review_aps_draft(
                    conn,
                    draft_id=draft_id,
                    decision=body.decision,
                    feedback_text=body.feedback_text,
                    save_as_kb_rule=body.save_as_kb_rule,
                    reorchestrate=body.reorchestrate,
                    actor=trusted_actor_name(_user),
                )
            )
    except ValueError as exc:
        return err("APS_DRAFT_REVIEW_ERROR", str(exc), 422)


@router.get("/aps/executable-plan")
def aps_executable_plan(
    factory: str = Query(default="all"),
    horizon_days: int = Query(default=14, ge=3, le=90),
    start_date: str | None = Query(default=None),
) -> Any:
    try:
        with db_session() as conn:
            return ok(core_loop.build_executable_plan(conn, factory=factory, horizon_days=horizon_days, start_date=start_date))
    except ValueError as exc:
        return err("EXEC_PLAN_ERROR", str(exc), 422)


@router.get("/aps/executable-plan/export", dependencies=[Depends(require_authenticated_in_production)])
def aps_executable_plan_export(
    factory: str = Query(default="all"),
    horizon_days: int = Query(default=14, ge=3, le=90),
    start_date: str | None = Query(default=None),
) -> Any:
    from urllib.parse import quote

    try:
        with db_session() as conn:
            data, fname = core_loop.export_executable_plan_xlsx(conn, factory=factory, horizon_days=horizon_days, start_date=start_date)
        return StreamingResponse(
            iter([data]),
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(fname)}"},
        )
    except ValueError as exc:
        return err("EXEC_PLAN_EXPORT_ERROR", str(exc), 422)


@router.get("/aps/work-orders/{mo_id}/pegging-trace")
def aps_work_order_pegging_trace(
    mo_id: str,
    factory: str = Query(default="all"),
    horizon_days: int = Query(default=14, ge=3, le=60),
) -> dict[str, Any]:
    with db_session() as conn:
        data = aps.get_work_order_pegging_trace(conn, mo_id, factory=factory, horizon_days=horizon_days)
    return ok(data)


@router.get("/aps/load-profile")
def api_get_load_profile() -> dict[str, Any]:
    try:
        from app.services.aps_enterprise_constraints import get_load_profile_status
    except ImportError:
        from backend.app.services.aps_enterprise_constraints import get_load_profile_status
    with db_session() as conn:
        return ok(get_load_profile_status(conn))


@router.post("/aps/load-profile/toggle")
def api_toggle_load_profile(
    req: LoadProfileToggleRequest,
    _user: dict[str, Any] = Depends(require_roles(*ROLE_APS_WRITE)),
) -> dict[str, Any]:
    try:
        from app.services.aps_enterprise_constraints import preview_peak_stress_branch, toggle_peak_stress_mode
    except ImportError:
        from backend.app.services.aps_enterprise_constraints import preview_peak_stress_branch, toggle_peak_stress_mode
    with db_session() as conn:
        if req.enable and req.preview_only:
            res = preview_peak_stress_branch(conn, actor=trusted_actor_name(_user))
            return ok(res, "已生成旺季满载压测预览分支（正式库工单未修改）")
        res = toggle_peak_stress_mode(conn, enable=req.enable, actor=trusted_actor_name(_user))
        try:
            from app.db.cache import bump_write_version as _bwv
        except ImportError:
            from backend.app.db.cache import bump_write_version as _bwv
        _bwv(conn)
        return ok(res, "已切换至旺季满载实战模式 (85%-95%)" if req.enable else "已 100% 无损还原至常态基线")
