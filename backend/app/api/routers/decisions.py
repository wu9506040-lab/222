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
from backend.app.db.connection import db_cache_write_session, db_read_session, db_session
from backend.app.services import autonomy_and_docs, industry_intel, weather

router = APIRouter()

class WeatherRefreshReq(BaseModel):
    factory: str = "all"
    via_branch: bool = True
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
        ctx = db_cache_write_session() if force else db_read_session()
        with ctx as conn:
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
        ctx = db_cache_write_session() if force else db_read_session()
        with ctx as conn:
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
        ctx = db_cache_write_session() if force else db_read_session()
        with ctx as conn:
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
