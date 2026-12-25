"""天气/行业情报、共享策略、版本发布回滚与自治/规则文档路由。"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, Depends, File, Query, UploadFile
from pydantic import BaseModel, Field

from backend.app.api.auth_guard import (
    ROLE_ADMIN,
    ROLE_ALL_OPERATORS,
    ROLE_DATA_WRITE,
    ROLE_SOP_WRITE,
    require_roles,
)
from backend.app.api.deps import UploadTooLargeError, err, ok, read_upload_bytes_limited
from backend.app.db.connection import db_session
from backend.app.services import autonomy_and_docs, industry_intel, weather

router = APIRouter()

class AutonomyPolicyReq(BaseModel):
    autonomy_mode: str | None = None
    auto_clean_low_risk: bool | None = None
    max_demand_total_delta_pct: float | None = None
    max_aps_ot_cost_increase: float | None = None
    auto_adopt_clean_factors: bool | None = None
    auto_merge_delay_minutes: int | None = None
    auto_merge_clock_mode: str | None = None
    auto_merge_work_start: str | None = None
    auto_merge_work_end: str | None = None
    auto_merge_risk_ceiling: str | None = None
    revert_window_hours: int | None = None
    max_auto_merges_per_day: int | None = None
    trust_window_days: int | None = None
    trust_min_samples: int | None = None
    trust_adoption_threshold: float | None = None
    actor: str = "管理员"


class AutonomyRuleReq(BaseModel):
    max_demand_delta_pct: float | None = None
    max_ot_cost_increase: float | None = None
    max_inventory_value_delta: float | None = None
    max_waste_cost_delta: float | None = None
    owner_role: str | None = None
    delegate_role: str | None = None
    enabled: bool | None = None
    actor: str = "管理员"


class BranchComputeReq(BaseModel):
    kind: str
    payload: dict[str, Any] = {}
    parent_branch_id: str = "main"
    source: str = "planner"
    owner_role: str | None = None
    precision: str = "fast"
    title: str | None = None
    trigger_reason: str = ""
    actor: str = "计划主管"


class BranchForkReq(BaseModel):
    patch_payload: dict[str, Any] = {}
    precision: str = "fast"
    actor: str = "计划主管"


class WeatherRefreshReq(BaseModel):
    factory: str = "all"
    via_branch: bool = True
    actor: str = "计划主管"


class BranchMergeReq(BaseModel):
    expected_base_version_id: str | None = None
    chosen_option: str = ""
    actor: str = "计划主管"


class BranchRejectReq(BaseModel):
    reason: str = ""
    actor: str = "计划主管"


class BranchPauseReq(BaseModel):
    paused: bool = True
    actor: str = "计划主管"


class OutcomeRateReq(BaseModel):
    rating: str = "符合预期"
    note: str = ""
    actor: str = "计划主管"


class ClarificationAnswerReq(BaseModel):
    answer_value: str = ""
    ignore: bool = False
    actor: str = "计划主管"


class AutoPlanScheduleReq(BaseModel):
    is_enabled: bool | None = None
    cadence: str | None = None
    run_weekday: int | None = None
    run_time: str | None = None
    run_times_json: list[str] | str | None = None
    run_weekdays_json: list[int] | str | None = None
    timezone: str | None = None
    interval_hours: int | None = None
    factory: str | None = None
    notify_mode: str | None = None
    notify_time: str | None = None
    quiet_hours_start: str | None = None
    quiet_hours_end: str | None = None
    notify_channels_json: list[str] | str | None = None
    remind_before_auto_merge_minutes: int | None = None
    escalate_after_minutes: int | None = None
    escalate_target_role: str | None = None
    actor: str = "计划主管"


class AutoPlanRunReq(BaseModel):
    factory: str = "all"
    trigger_source: str = "手动一键"
    actor: str = "计划主管"


class RuleDocTextReq(BaseModel):
    filename: str = "企业规则制度.md"
    raw_text: str
    auto_apply: bool = False
    actor: str = "计划主管"


class SharedPolicyUpdateReq(BaseModel):
    patch: dict[str, Any] = Field(default_factory=dict)
    updates: dict[str, Any] = Field(default_factory=dict)
    actor: str = "企业管理员"


class SharedPolicyTemplateReq(BaseModel):
    template_code: str
    actor: str = "企业管理员"


@router.get("/weather/current")
def weather_current(
    location: str = "",
    factory: str = "all",
    force: bool = False,
) -> Any:
    try:
        with db_session() as conn:
            return ok(weather.current_weather(conn, location=location, factory=factory, force=force))
    except ValueError as exc:
        return err("WEATHER_QUERY_ERROR", str(exc), 422)


@router.get("/weather/query")
def weather_query(
    location: str = "",
    start_date: str = "",
    end_date: str = "",
    factory: str = "all",
    force: bool = False,
) -> Any:
    try:
        with db_session() as conn:
            return ok(
                weather.query_weather(
                    conn,
                    location=location,
                    start_date=start_date or None,
                    end_date=end_date or None,
                    factory=factory,
                    force=force,
                )
            )
    except ValueError as exc:
        return err("WEATHER_QUERY_ERROR", str(exc), 422)


@router.get("/weather/business-context")
def weather_business_context(factory: str = "all", force: bool = False) -> Any:
    try:
        with db_session() as conn:
            return ok(weather.get_business_context(conn, factory=factory, force=force))
    except ValueError as exc:
        return err("WEATHER_CONTEXT_ERROR", str(exc), 422)


@router.post("/weather/refresh")
def weather_refresh(
    body: WeatherRefreshReq | None = None,
    factory: str = "all",
    via_branch: bool = True,
    _user: dict[str, Any] = Depends(require_roles(*ROLE_ALL_OPERATORS)),
) -> Any:
    eff_fac = (body.factory if body else factory) or "all"
    eff_via_branch = body.via_branch if body is not None else via_branch
    eff_actor = (body.actor if body else None) or str(_user.get("display_name") or "计划主管")
    try:
        with db_session() as conn:
            if eff_via_branch:
                from backend.app.services import plan_branch

                ctx = weather.get_business_context(conn, factory=eff_fac, force=False)
                cur = weather.current_weather(conn, factory=eff_fac, force=False)
                br = plan_branch.create_and_compute(
                    conn,
                    kind="event_upsert",
                    payload={"source_type": "weather", "factory": eff_fac},
                    source="weather",
                    actor=eff_actor,
                    precision="fast",
                    trigger_reason="刷新实时天气信号并预览对未来周需求/安全库存影响（主分支未改动）",
                )
                return ok({
                    "via_branch": True,
                    "main_untouched": True,
                    "branch_id": br["branch_id"],
                    "branch": br,
                    "impact": br["impact"],
                    "business_context": ctx,
                    "current": cur,
                })
            ctx = weather.get_business_context(conn, factory=eff_fac, force=True)
            cur = weather.current_weather(conn, factory=eff_fac, force=True)
            return ok({"via_branch": False, "business_context": ctx, "current": cur})
    except ValueError as exc:
        return err("WEATHER_REFRESH_ERROR", str(exc), 422)


@router.get("/intel/feed")
def intel_feed(
    force: bool = False,
    category: str = "",
    risk: str = "",
    limit: int = 40,
) -> Any:
    from backend.app.db.cache import cached_read

    try:
        with db_session() as conn:
            if force:
                return ok(industry_intel.get_feed(conn, force=True, category=category, risk=risk, limit=limit))
            res = cached_read(
                conn,
                "intel_feed",
                (category, risk, int(limit)),
                lambda: industry_intel.get_feed(conn, force=False, category=category, risk=risk, limit=limit),
                ttl_sec=60.0,
            )
            return ok(res)
    except ValueError as exc:
        return err("INTEL_FEED_ERROR", str(exc), 422)
    except Exception as exc:
        import logging
        logging.getLogger(__name__).warning("intel_feed degraded fallback: %s", exc)
        return ok({
            "items": [],
            "counts": {"red": 0, "orange": 0, "yellow": 0},
            "source_status": "degraded",
            "source_note": "行业情报缓存繁忙，已自动降级",
        })


@router.post("/intel/refresh")
def intel_refresh(_user: dict[str, Any] = Depends(require_roles(*ROLE_ALL_OPERATORS))) -> Any:
    from backend.app.db.cache import bump_write_version

    try:
        with db_session() as conn:
            industry_intel.refresh_intel(conn, force=True)
            bump_write_version(conn)
            return ok(industry_intel.get_feed(conn, force=False))
    except ValueError as exc:
        return err("INTEL_REFRESH_ERROR", str(exc), 422)


@router.get("/policies/shared")
def get_shared_policy_api() -> dict[str, Any]:
    from backend.app.services import planning_policy

    with db_session() as conn:
        return ok(planning_policy.get_shared_policy(conn))


@router.put("/policies/shared")
def update_shared_policy_api(
    body: SharedPolicyUpdateReq,
    _user: dict[str, Any] = Depends(require_roles(*ROLE_DATA_WRITE)),
) -> Any:
    from backend.app.services import planning_policy

    try:
        merged_patch = {**(body.updates or {}), **(body.patch or {})}
        with db_session() as conn:
            return ok(planning_policy.update_shared_policy(conn, patch=merged_patch, actor=body.actor))
    except ValueError as exc:
        return err("POLICY_UPDATE_ERROR", str(exc), 422)


@router.post("/policies/shared/apply-template")
def apply_shared_policy_template_api(
    body: SharedPolicyTemplateReq,
    _user: dict[str, Any] = Depends(require_roles(*ROLE_DATA_WRITE)),
) -> Any:
    from backend.app.services import planning_policy

    try:
        with db_session() as conn:
            return ok(
                planning_policy.apply_industry_template(
                    conn,
                    template_code=body.template_code,
                    actor=body.actor,
                )
            )
    except ValueError as exc:
        return err("POLICY_TEMPLATE_ERROR", str(exc), 422)


@router.get("/autonomy/policy")
def get_autonomy_policy_api() -> dict[str, Any]:
    with db_session() as conn:
        return ok(autonomy_and_docs.get_autonomy_policy(conn))


@router.put("/autonomy/policy")
def update_autonomy_policy_api(
    body: AutonomyPolicyReq,
    _user: dict[str, Any] = Depends(require_roles(*ROLE_ADMIN)),
) -> dict[str, Any]:
    with db_session() as conn:
        return ok(
            autonomy_and_docs.update_autonomy_policy(
                conn,
                autonomy_mode=body.autonomy_mode,
                auto_clean_low_risk=body.auto_clean_low_risk,
                max_demand_total_delta_pct=body.max_demand_total_delta_pct,
                max_aps_ot_cost_increase=body.max_aps_ot_cost_increase,
                auto_adopt_clean_factors=body.auto_adopt_clean_factors,
                auto_merge_delay_minutes=body.auto_merge_delay_minutes,
                auto_merge_clock_mode=body.auto_merge_clock_mode,
                auto_merge_work_start=body.auto_merge_work_start,
                auto_merge_work_end=body.auto_merge_work_end,
                auto_merge_risk_ceiling=body.auto_merge_risk_ceiling,
                revert_window_hours=body.revert_window_hours,
                max_auto_merges_per_day=body.max_auto_merges_per_day,
                trust_window_days=body.trust_window_days,
                trust_min_samples=body.trust_min_samples,
                trust_adoption_threshold=body.trust_adoption_threshold,
                actor=body.actor,
            )
        )


@router.get("/autonomy/rules")
def list_autonomy_rules_api() -> dict[str, Any]:
    with db_session() as conn:
        return ok({"items": autonomy_and_docs.list_autonomy_rules(conn)})


@router.put("/autonomy/rules/{decision_type}")
def update_autonomy_rule_api(
    decision_type: str,
    body: AutonomyRuleReq,
    _user: dict[str, Any] = Depends(require_roles(*ROLE_ADMIN)),
) -> Any:
    try:
        with db_session() as conn:
            return ok(
                autonomy_and_docs.update_autonomy_rule(
                    conn,
                    decision_type,
                    max_demand_delta_pct=body.max_demand_delta_pct,
                    max_ot_cost_increase=body.max_ot_cost_increase,
                    max_inventory_value_delta=body.max_inventory_value_delta,
                    max_waste_cost_delta=body.max_waste_cost_delta,
                    owner_role=body.owner_role,
                    delegate_role=body.delegate_role,
                    enabled=body.enabled,
                    actor=body.actor,
                )
            )
    except ValueError as exc:
        return err("AUTONOMY_RULE_ERROR", str(exc), 422)


@router.get("/autonomy/trust")
def get_autonomy_trust_api() -> dict[str, Any]:
    from backend.app.services import plan_branch

    with db_session() as conn:
        return ok(plan_branch.get_trust_summary(conn))


@router.get("/autonomy/zone-summary")
def get_autonomy_zone_summary_api(
    factory: str = Query(default="all"),
    days: int = Query(default=7, ge=1, le=30),
) -> dict[str, Any]:
    from backend.app.services import autonomy_and_docs

    with db_session() as conn:
        return ok(autonomy_and_docs.get_autonomy_zone_summary(conn, factory=factory, days=days))


@router.post("/autonomy/run-green-sweep")
def run_green_zone_sweep_api(
    body: dict[str, Any] | None = None,
    _user: dict[str, Any] = Depends(require_roles(*ROLE_ALL_OPERATORS)),
) -> Any:
    from backend.app.services import autonomy_and_docs

    p = body or {}
    with db_session() as conn:
        return ok(
            autonomy_and_docs.run_green_zone_auto_sweep(
                conn,
                factory=str(p.get("factory") or "all"),
                actor=str(p.get("actor") or _user.get("display_name") or "分级自治引擎"),
            )
        )


@router.post("/autonomy/outcomes/{outcome_id}/rate")
def rate_outcome_api(
    outcome_id: str,
    body: OutcomeRateReq,
    _user: dict[str, Any] = Depends(require_roles(*ROLE_ALL_OPERATORS)),
) -> Any:
    from backend.app.services import plan_branch

    try:
        with db_session() as conn:
            return ok(plan_branch.rate_decision_outcome(conn, outcome_id, rating=body.rating, note=body.note, actor=body.actor))
    except ValueError as exc:
        return err("OUTCOME_RATE_ERROR", str(exc), 404)


@router.get("/plan-branches")
def list_plan_branches_api(
    status: str = Query(default="all"),
    owner_role: str = Query(default="all"),
    limit: int = Query(default=30, ge=1, le=200),
) -> dict[str, Any]:
    from backend.app.services import plan_branch

    with db_session() as conn:
        return ok({"items": plan_branch.list_branches(conn, status=status, owner_role=owner_role, limit=limit)})


@router.get("/plan-branches/badge")
def plan_branches_badge_api(owner_role: str = Query(default="all")) -> dict[str, Any]:
    from backend.app.services import plan_branch

    with db_session() as conn:
        return ok(plan_branch.get_pending_badge_count(conn, owner_role=owner_role))


@router.get("/plan-branches/reverse-capacity-options")
def reverse_capacity_options_api(
    factory: str = Query(default="all"),
    demand_scale_pct: float = Query(default=0.0, ge=-80.0, le=200.0),
) -> dict[str, Any]:
    from backend.app.services import plan_branch

    with db_session() as conn:
        return ok(plan_branch.build_reverse_capacity_options(conn, factory=factory, demand_scale_pct=demand_scale_pct))


@router.post("/plan-branches/compute")
def compute_plan_branch_api(
    body: BranchComputeReq,
    _user: dict[str, Any] = Depends(require_roles(*ROLE_ALL_OPERATORS)),
) -> Any:
    from backend.app.services import plan_branch

    try:
        with db_session() as conn:
            br = plan_branch.create_and_compute(
                conn,
                kind=body.kind,
                payload=body.payload,
                parent_branch_id=body.parent_branch_id,
                source=body.source,
                owner_role=body.owner_role,
                actor=body.actor,
                precision=body.precision,
                title=body.title,
                trigger_reason=body.trigger_reason,
            )
            return ok(br)
    except ValueError as exc:
        return err("BRANCH_COMPUTE_ERROR", str(exc), 422)


@router.post("/plan-branches/{branch_id}/fork")
def fork_plan_branch_api(
    branch_id: str,
    body: BranchForkReq,
    _user: dict[str, Any] = Depends(require_roles(*ROLE_ALL_OPERATORS)),
) -> Any:
    from backend.app.services import plan_branch

    try:
        with db_session() as conn:
            return ok(
                plan_branch.fork_branch(
                    conn,
                    branch_id,
                    body.patch_payload,
                    actor=body.actor,
                    precision=body.precision,
                )
            )
    except ValueError as exc:
        return err("BRANCH_FORK_ERROR", str(exc), 422)


@router.get("/plan-branches/{branch_id}")
def get_plan_branch_api(branch_id: str) -> Any:
    from backend.app.services import plan_branch

    with db_session() as conn:
        br = plan_branch.get_branch(conn, branch_id)
        if not br:
            return err("BRANCH_NOT_FOUND", f"未找到计划分支：{branch_id}", 404)
        return ok(br)


@router.post("/plan-branches/{branch_id}/merge")
def merge_plan_branch_api(
    branch_id: str,
    body: BranchMergeReq,
    _user: dict[str, Any] = Depends(require_roles(*ROLE_ALL_OPERATORS)),
) -> Any:
    from backend.app.services import plan_branch

    try:
        with db_session() as conn:
            return ok(
                plan_branch.merge_branch(
                    conn,
                    branch_id,
                    expected_base_version_id=body.expected_base_version_id,
                    chosen_option=body.chosen_option,
                    actor=body.actor,
                    auto=False,
                )
            )
    except plan_branch.BranchConflictError as exc:
        return err("BRANCH_CONFLICT", str(exc), 409)
    except ValueError as exc:
        return err("BRANCH_MERGE_ERROR", str(exc), 422)


@router.post("/plan-branches/{branch_id}/reject")
def reject_plan_branch_api(
    branch_id: str,
    body: BranchRejectReq,
    _user: dict[str, Any] = Depends(require_roles(*ROLE_ALL_OPERATORS)),
) -> Any:
    from backend.app.services import plan_branch

    try:
        with db_session() as conn:
            return ok(plan_branch.reject_branch(conn, branch_id, reason=body.reason, actor=body.actor))
    except ValueError as exc:
        return err("BRANCH_REJECT_ERROR", str(exc), 422)


@router.post("/plan-branches/{branch_id}/revert")
def revert_plan_branch_api(
    branch_id: str,
    body: BranchRejectReq,
    _user: dict[str, Any] = Depends(require_roles(*ROLE_ALL_OPERATORS)),
) -> Any:
    from backend.app.services import plan_branch

    try:
        with db_session() as conn:
            return ok(plan_branch.revert_branch(conn, branch_id, actor=body.actor))
    except ValueError as exc:
        return err("BRANCH_REVERT_ERROR", str(exc), 422)


@router.post("/plan-branches/{branch_id}/pause-auto-merge")
def pause_plan_branch_auto_merge_api(
    branch_id: str,
    body: BranchPauseReq,
    _user: dict[str, Any] = Depends(require_roles(*ROLE_ALL_OPERATORS)),
) -> Any:
    from backend.app.services import plan_branch

    try:
        with db_session() as conn:
            return ok(plan_branch.pause_branch_auto_merge(conn, branch_id, paused=body.paused, actor=body.actor))
    except ValueError as exc:
        return err("BRANCH_PAUSE_ERROR", str(exc), 422)


@router.get("/clarifications")
def list_clarifications_api(
    owner_role: str = Query(default="all"),
    status: str = Query(default="待回答"),
) -> dict[str, Any]:
    with db_session() as conn:
        return ok({
            "items": autonomy_and_docs.list_clarifications(conn, owner_role=owner_role, status=status),
            "roles": list(autonomy_and_docs.ROLE_OPTIONS),
        })


@router.post("/clarifications/{clarification_id}/answer")
def answer_clarification_api(
    clarification_id: str,
    body: ClarificationAnswerReq,
    _user: dict[str, Any] = Depends(require_roles(*ROLE_ALL_OPERATORS)),
) -> Any:
    try:
        with db_session() as conn:
            return ok(
                autonomy_and_docs.answer_clarification(
                    conn,
                    clarification_id=clarification_id,
                    answer_value=body.answer_value,
                    ignore=body.ignore,
                    actor=body.actor,
                )
            )
    except ValueError as exc:
        return err("CLARIFICATION_ERROR", str(exc), 422)


@router.get("/auto-plan/schedule")
def get_auto_plan_schedule_api() -> dict[str, Any]:
    with db_session() as conn:
        return ok(autonomy_and_docs.get_auto_plan_schedule(conn))


@router.put("/auto-plan/schedule")
def update_auto_plan_schedule_api(
    body: AutoPlanScheduleReq,
    _user: dict[str, Any] = Depends(require_roles("管理层", "排程主管", "需求计划员")),
) -> dict[str, Any]:
    with db_session() as conn:
        return ok(
            autonomy_and_docs.update_auto_plan_schedule(
                conn,
                is_enabled=body.is_enabled,
                cadence=body.cadence,
                run_weekday=body.run_weekday,
                run_time=body.run_time,
                run_times_json=body.run_times_json,
                run_weekdays_json=body.run_weekdays_json,
                timezone=body.timezone,
                interval_hours=body.interval_hours,
                factory=body.factory,
                notify_mode=body.notify_mode,
                notify_time=body.notify_time,
                quiet_hours_start=body.quiet_hours_start,
                quiet_hours_end=body.quiet_hours_end,
                notify_channels_json=body.notify_channels_json,
                remind_before_auto_merge_minutes=body.remind_before_auto_merge_minutes,
                escalate_after_minutes=body.escalate_after_minutes,
                escalate_target_role=body.escalate_target_role,
                actor=body.actor,
            )
        )


@router.post("/auto-plan/run")
def run_auto_plan_api(
    body: AutoPlanRunReq,
    _user: dict[str, Any] = Depends(require_roles("管理层", "排程主管", "需求计划员")),
) -> dict[str, Any]:
    with db_session() as conn:
        return ok(
            autonomy_and_docs.run_full_chain_auto_plan(
                conn,
                factory=body.factory,
                trigger_source=body.trigger_source,
                actor=body.actor,
            )
        )


@router.get("/rule-docs/imports")
def list_rule_docs_api() -> dict[str, Any]:
    with db_session() as conn:
        return ok(autonomy_and_docs.list_rule_doc_imports(conn))


@router.post("/rule-docs/parse-text")
def parse_rule_doc_text_api(
    body: RuleDocTextReq,
    _user: dict[str, Any] = Depends(require_roles(*ROLE_DATA_WRITE)),
) -> Any:
    try:
        with db_session() as conn:
            return ok(
                autonomy_and_docs.parse_rule_document(
                    conn,
                    filename=body.filename,
                    raw_text=body.raw_text,
                    auto_apply=body.auto_apply,
                    actor=body.actor,
                )
            )
    except ValueError as exc:
        return err("RULE_DOC_ERROR", str(exc), 422)


@router.post("/rule-docs/parse-file")
async def parse_rule_doc_file_api(
    file: UploadFile = File(...),
    auto_apply: bool = Query(default=False),
    _user: dict[str, Any] = Depends(require_roles(*ROLE_DATA_WRITE)),
) -> Any:
    try:
        content = await read_upload_bytes_limited(file)
        with db_session() as conn:
            return ok(
                autonomy_and_docs.parse_rule_document(
                    conn,
                    filename=file.filename or "规则文档.txt",
                    content_bytes=content,
                    auto_apply=auto_apply,
                )
            )
    except UploadTooLargeError as exc:
        return err("UPLOAD_TOO_LARGE", str(exc), 413)
    except ValueError as exc:
        return err("RULE_DOC_FILE_ERROR", str(exc), 422)


@router.post("/rule-docs/{import_id}/apply")
def apply_rule_doc_api(
    import_id: str,
    _user: dict[str, Any] = Depends(require_roles(*ROLE_DATA_WRITE)),
) -> Any:
    try:
        with db_session() as conn:
            return ok(autonomy_and_docs.apply_rule_doc_import(conn, import_id=import_id))
    except ValueError as exc:
        return err("RULE_DOC_APPLY_ERROR", str(exc), 422)


@router.post("/traces/{trace_id}/feedback")
def post_trace_feedback(
    trace_id: str,
    body: dict[str, Any],
    _user: dict[str, Any] = Depends(require_roles(*ROLE_ALL_OPERATORS)),
) -> Any:
    try:
        from backend.app.services import tracing as tracing_svc

        with db_session() as conn:
            return ok(
                tracing_svc.save_trace_feedback(
                    conn,
                    trace_id,
                    rating=str(body.get("rating") or ""),
                    comment=str(body.get("comment") or ""),
                    actor=str(body.get("actor") or _user.get("display_name") or "计划员"),
                )
            )
    except ValueError as exc:
        return err("TRACE_FEEDBACK_ERROR", str(exc), 422)


@router.get("/versions")
def api_v142_list_versions(domain: str = Query(default="aps")) -> Any:
    from backend.app.services import plan_versions as pv_svc

    try:
        with db_session() as conn:
            return ok({"domain": domain, "versions": pv_svc.list_versions(conn, domain=domain)})
    except ValueError as exc:
        return err("VERSION_LIST_ERROR", str(exc), 400)


@router.post("/versions/publish")
def api_v142_publish_version(
    body: dict[str, Any] = Body(default_factory=dict),
    user: dict[str, Any] = Depends(require_roles(*ROLE_SOP_WRITE)),
) -> Any:
    from backend.app.services import plan_versions as pv_svc

    try:
        with db_session() as conn:
            ver = pv_svc.publish_version(
                conn,
                domain=str(body.get("domain") or "aps"),
                version_tag=str(body["version_tag"]) if body.get("version_tag") else None,
                freeze=bool(body.get("freeze", False)),
                notes=str(body.get("notes") or ""),
                actor=str(user.get("display_name") or "计划主管"),
            )
            return ok({"version": ver, "versions": pv_svc.list_versions(conn, domain=str(body.get("domain") or "aps"))})
    except ValueError as exc:
        return err("VERSION_PUBLISH_ERROR", str(exc), 400)


@router.get("/versions/diff")
def api_v142_diff_versions(
    base_id: str = Query(...),
    target_id: str = Query(...),
) -> Any:
    from backend.app.services import plan_versions as pv_svc

    try:
        with db_session() as conn:
            return ok(pv_svc.diff_versions(conn, base_id=base_id, target_id=target_id))
    except ValueError as exc:
        return err("VERSION_DIFF_ERROR", str(exc), 400)


@router.post("/versions/{version_id}/rollback")
def api_v142_rollback_version(
    version_id: str,
    user: dict[str, Any] = Depends(require_roles(*ROLE_SOP_WRITE)),
) -> Any:
    from backend.app.services import plan_versions as pv_svc
    from backend.app.db.cache import bump_write_version

    try:
        with db_session() as conn:
            res = pv_svc.rollback_version(
                conn,
                version_id=version_id,
                actor=str(user.get("display_name") or "计划主管"),
            )
            bump_write_version(conn)
            return ok({**res, "versions": pv_svc.list_versions(conn, domain=res["domain"])})
    except ValueError as exc:
        return err("VERSION_ROLLBACK_ERROR", str(exc), 400)


@router.get("/trace")
def get_calc_trace_api(
    ref: str | None = Query(default=None),
    node_type: str | None = Query(default=None),
    node_id: str | None = Query(default=None),
    version_id: str = Query(default="main"),
    factory: str = Query(default="all"),
) -> Any:
    """WP-06 白盒计算链统一查询入口（8 类节点）。"""
    from backend.app.services import calc_trace

    try:
        with db_session() as conn:
            return ok(
                calc_trace.resolve_trace(
                    conn,
                    ref=ref,
                    node_type=node_type,
                    node_id=node_id,
                    version_id=version_id,
                    factory=factory,
                )
            )
    except ValueError as exc:
        return err("TRACE_NODE_ERROR", str(exc), 422)
