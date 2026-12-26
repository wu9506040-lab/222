"""驾驶舱、平台元信息、运营总览与能力包路由。"""

from __future__ import annotations

import os
from typing import Any

from fastapi import APIRouter, Depends, File, Query, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel

from backend.app.agent import llm_client
from backend.app.api.auth_guard import (
    ROLE_ADMIN,
    ROLE_ALL_OPERATORS,
    ROLE_DATA_WRITE,
    ROLE_SOP_WRITE,
    require_authenticated_in_production,
    require_roles,
)
from backend.app.api.deps import UploadTooLargeError, err, ok, read_upload_bytes_limited
from backend.app.api.routers._common import _validate_date_range, _validate_factory
from backend.app.config import get_settings
from backend.app.db.connection import append_audit, db_read_session, db_session
from backend.app.services import (
    cockpit,
    exporter,
    governance,
    importer,
    proactive,
    profiles,
)

router = APIRouter()

class ExperienceRouteReq(BaseModel):
    experience_text: str
    actor: str = "计划主管"


class ReviewActReq(BaseModel):
    action: str
    conclusion: str = ""
    write_kb_rule: bool = True
    actor: str = "计划主管"


class RuleToggleReq(BaseModel):
    status: str
    actor: str = "计划主管"


@router.get("/meta/context")
def meta_context() -> dict[str, Any]:
    with db_read_session() as conn:
        ent = conn.execute("SELECT * FROM enterprise_config WHERE id = 1").fetchone()
        factories = [dict(r) for r in conn.execute("SELECT factory_code, factory_name FROM factories ORDER BY factory_code").fetchall()]
        versions = [dict(r) for r in conn.execute("SELECT version, batch_id, status, published_at FROM forecast_versions ORDER BY published_at DESC").fetchall()]
        pending_reviews = int(conn.execute("SELECT COUNT(*) c FROM review_todos WHERE status='待审核'").fetchone()["c"])
        pending_events = int(conn.execute("SELECT COUNT(*) c FROM demand_events WHERE status='待审核'").fetchone()["c"])
        unseen_profiles = int(
            conn.execute(
                """
                SELECT COUNT(*) c FROM sku_profiles p
                JOIN (SELECT profile_id, MAX(profile_version) mv FROM sku_profiles GROUP BY profile_id) l
                ON l.profile_id = p.profile_id AND l.mv = p.profile_version
                WHERE p.review_status = 'unseen'
                """
            ).fetchone()["c"]
        )
        llm_cfg = llm_client.get_effective_llm_config(conn)
        from backend.app.services import planning_policy as _pp_meta
        _mp = _pp_meta.get_shared_policy(conn)["policy"]
        return ok({
            "enterprise": dict(ent) if ent else {},
            "factories": factories,
            "versions": versions,
            "badges": {
                "pending_reviews": pending_reviews,
                "pending_events": pending_events,
                "unseen_profiles": unseen_profiles,
            },
            "policy_ui": {
                "aps_edit_mode": str(_mp.get("aps_edit_mode") or "protected_with_override"),
                "freeze_mode": str(_mp.get("freeze_mode") or "hybrid"),
                "allow_freeze_gap_insert": bool(_mp.get("allow_freeze_gap_insert", False)),
                "sandbox_auto_navigate_aps": bool(_mp.get("sandbox_auto_navigate_aps", True)),
                "default_regenerate_mode": str(_mp.get("default_regenerate_mode") or "keep_locked"),
                "enable_ss_borrow_pool": bool(_mp.get("enable_ss_borrow_pool", True)),
                "enable_shelf_life_control": bool(_mp.get("enable_shelf_life_control", True)),
                "changeover_mode": str(_mp.get("changeover_mode") or "allergen_cip"),
                "hold_stage_label": str(_mp.get("hold_stage_label") or "冷却/质检静置"),
                "primary_unit": str(_mp.get("primary_unit") or "箱"),
                "warehouse_mode": str(_mp.get("warehouse_mode") or "auto"),
                "template_code": str(_mp.get("template_code") or "fmcg_standard"),
                "template_name": str(_mp.get("template_name") or "食品快消标准模板（默认）"),
            },
            "llm_configured": llm_cfg.configured,
            "llm_model": llm_cfg.model if llm_cfg.configured else "local-tool-planner-v1",
        })


@router.get("/cockpit/overview")
def cockpit_overview(
    version: str | None = Query(default=None),
    factory: str = Query(default="all"),
    category: str = Query(default="all"),
    mode: str = Query(default="adj"),
    horizon_weeks: int = Query(default=12, ge=4, le=104),
    start_date: str | None = Query(default=None),
    end_date: str | None = Query(default=None),
) -> Any:
    if (bad := _validate_date_range(start_date, end_date)) is not None:
        return bad
    with db_read_session() as conn:
        if (bad_f := _validate_factory(conn, factory)) is not None:
            return bad_f
        from backend.app.db.cache import cached_read

        res = cached_read(
            conn,
            "cockpit_overview",
            (version or "", factory, category, mode, horizon_weeks, start_date or "", end_date or ""),
            lambda: cockpit.get_cockpit_overview(
                conn,
                version=version,
                factory=factory,
                category=category,
                mode=mode,
                horizon_weeks=horizon_weeks,
                start_date=start_date,
                end_date=end_date,
            ),
            ttl_sec=300.0,
        )
        from backend.app.services import metrics_registry

        payload = dict(cockpit.clip_cockpit_range(res, start_date, end_date))
        payload["meta"] = metrics_registry.build_response_meta(conn, trace_prefix="cockpit")
        return ok(payload)


@router.get("/metrics/snapshot")
def get_metrics_snapshot_api(
    factory: str = Query(default="all"),
    category: str = Query(default="all"),
    horizon_weeks: int = Query(default=8, ge=4, le=52),
    version_id: str | None = Query(default=None),
) -> Any:
    from backend.app.services import metrics_registry

    with db_session() as conn:
        if (bad_f := _validate_factory(conn, factory)) is not None:
            return bad_f
        metrics = metrics_registry.compute_all(
            conn,
            factory=factory,
            category=category,
            horizon_weeks=horizon_weeks,
            version_id=version_id,
        )
        return ok({
            "metrics": metrics,
            "meta": metrics_registry.build_response_meta(conn, version_id=version_id, trace_prefix="metrics"),
        })


@router.get("/cockpit/proactive-packs")
def cockpit_proactive_packs(factory: str = Query(default="all")) -> dict[str, Any]:
    with db_session() as conn:
        return ok(proactive.scan_proactive_decision_packs(conn, factory=factory))


@router.get("/ops/roi-dashboard")
def ops_roi_dashboard(factory: str = Query(default="all")) -> dict[str, Any]:
    with db_session() as conn:
        return ok(proactive.get_ai_value_roi_dashboard(conn, factory=factory))


@router.post("/ops/experience/route")
def ops_experience_route(
    body: ExperienceRouteReq,
    _user: dict[str, Any] = Depends(require_roles(*ROLE_ALL_OPERATORS)),
) -> Any:
    try:
        with db_session() as conn:
            return ok(proactive.route_unified_experience(conn, experience_text=body.experience_text, actor=body.actor))
    except ValueError as exc:
        return err("EXPERIENCE_ROUTE_ERROR", str(exc), 422)


@router.get("/planning/clocks-status")
def planning_clocks_status() -> dict[str, Any]:
    from backend.app.services import planning_clocks

    with db_session() as conn:
        return ok(planning_clocks.get_clock_policies(conn))


@router.get("/ops/overview")
def ops_overview() -> dict[str, Any]:
    with db_session() as conn:
        return ok(governance.get_ops_overview(conn))


@router.post("/ops/reviews/{todo_id}/act")
def ops_review_act(
    todo_id: str,
    body: ReviewActReq,
    _user: dict[str, Any] = Depends(require_roles(*ROLE_SOP_WRITE)),
) -> Any:
    try:
        with db_session() as conn:
            return ok(
                governance.act_on_review_todo(
                    conn,
                    todo_id=todo_id,
                    action=body.action,
                    conclusion=body.conclusion,
                    write_kb_rule=body.write_kb_rule,
                    actor=body.actor,
                )
            )
    except ValueError as exc:
        return err("REVIEW_ACT_ERROR", str(exc), 422)


@router.patch("/ops/knowledge-rules/{rule_id}")
def ops_rule_toggle(
    rule_id: str,
    body: RuleToggleReq,
    _user: dict[str, Any] = Depends(require_roles("管理层", "数据管理员", "排程主管", "需求计划员")),
) -> Any:
    try:
        with db_session() as conn:
            return ok(governance.toggle_knowledge_rule(conn, rule_id=rule_id, status=body.status, actor=body.actor))
    except ValueError as exc:
        return err("RULE_TOGGLE_ERROR", str(exc), 422)


@router.post("/ops/inbox/clear")
def ops_inbox_clear(
    user: dict[str, Any] = Depends(require_roles("管理层", "计划主管")),
) -> dict[str, Any]:
    """一键归档当前收件箱中的待处理演示事件与追问，进入清爽空白收件箱（不改动任何业务主数据）。"""
    from backend.app.db.connection import append_audit, now_iso

    with db_session() as conn:
        ts = now_iso()
        actor = str(user.get("display_name") or user.get("username") or "管理员")
        c1 = conn.execute(
            "UPDATE review_todos SET status='已忽略', handler=?, handled_at=?, conclusion='批量归档清空收件箱' WHERE status='待审核'",
            (actor, ts),
        ).rowcount
        c2 = conn.execute(
            "UPDATE ai_clarifications SET status='已忽略', answered_at=? WHERE status='待回答'",
            (ts,),
        ).rowcount
        append_audit(
            conn,
            actor=actor,
            action_type="清空待办收件箱",
            target_obj="inbox",
            before_val=f"待审核 {c1} / 待澄清 {c2}",
            after_val="已全部归档",
            notes="用户主动清空待办收件箱以进入清爽工作态",
        )
        return ok({"cleared_reviews": int(c1 or 0), "cleared_clarifications": int(c2 or 0)})


@router.post("/ops/import/seed")
def ops_import_seed(
    user: dict[str, Any] = Depends(require_roles("管理层")),
) -> Any:
    if get_settings().platform_env == "production" and os.environ.get("ALLOW_SEED_RESET", "").strip().lower() != "true":
        return err("SEED_RESET_DISABLED", "生产环境默认禁止清空重置演示数据（需显式配置 ALLOW_SEED_RESET=true）", 403)
    from backend.app.services import demo_pack

    with db_session() as conn:
        actor = str(user.get("display_name") or user.get("username") or "管理层")
        res = demo_pack.install_demo_pack(conn, actor=actor)
        append_audit(
            conn,
            actor=actor,
            action_type="演示数据重置",
            target_obj="demo_pack",
            before_val="历史业务表",
            after_val="已幂等卸载并重新安装标准演示账套（审计日志与账号完整保留）",
            approval_status="已生效",
            notes="WP-D2 幂等重置",
        )
        return ok(res)


@router.post("/ops/data-health/repair-factories")
def ops_repair_dirty_factories(
    user: dict[str, Any] = Depends(require_roles("管理层", "数据管理员")),
) -> Any:
    from backend.app.services import data_foundation

    with db_session() as conn:
        actor = str(user.get("display_name") or "数据管理员")
        fixed = data_foundation._cleanup_dirty_factories(conn)
        append_audit(
            conn,
            actor=actor,
            action_type="数据体检修复工厂编码",
            target_obj="factory_code",
            before_val="",
            after_val=str(fixed),
            approval_status="已生效",
            notes="WP-D3 显式人工触发（非启动静默改写）",
        )
        return ok({"fixed": fixed})


@router.post("/ops/import/upload")
async def ops_import_upload(
    file: UploadFile = File(...),
    _user: dict[str, Any] = Depends(require_roles(*ROLE_DATA_WRITE)),
) -> Any:
    try:
        content = await read_upload_bytes_limited(file)
        with db_session() as conn:
            res = importer.import_uploaded_sales_file(conn, file.filename or "upload.csv", content)
            return ok(res)
    except UploadTooLargeError as exc:
        return err("UPLOAD_TOO_LARGE", str(exc), 413)
    except ValueError as exc:
        return err("UPLOAD_IMPORT_ERROR", str(exc), 422)


@router.get("/ops/exports/{report_type}", dependencies=[Depends(require_authenticated_in_production)])
def ops_export_report(
    report_type: str,
    version: str | None = Query(default=None),
    factory: str = Query(default="all"),
) -> Any:
    try:
        with db_session() as conn:
            path, fname = exporter.export_report(conn, report_type, version=version, factory=factory)
        return FileResponse(
            path=str(path),
            filename=fname,
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )
    except ValueError as exc:
        return err("EXPORT_ERROR", str(exc), 422)


@router.get("/platform/capabilities")
def get_platform_capabilities_api() -> Any:
    from backend.app.core import industry_packs

    with db_session() as conn:
        return ok(industry_packs.get_platform_capabilities(conn))


@router.put("/platform/industry-pack")
def put_platform_industry_pack_api(
    body: dict[str, Any],
    _user: dict[str, Any] = Depends(require_roles(*ROLE_ADMIN)),
) -> Any:
    from backend.app.core import industry_packs

    try:
        pack_id = str(body.get("pack_id") or "").strip()
        actor = str(body.get("actor") or _user.get("display_name") or "企业管理员")
        with db_session() as conn:
            return ok(industry_packs.switch_industry_pack(conn, pack_id=pack_id, actor=actor))
    except ValueError as exc:
        return err("INDUSTRY_PACK_ERROR", str(exc), 422)


@router.put("/platform/capabilities")
def put_platform_capabilities_api(
    body: dict[str, Any],
    _user: dict[str, Any] = Depends(require_roles(*ROLE_ADMIN)),
) -> Any:
    from backend.app.core import industry_packs

    try:
        actor = str(body.get("actor") or _user.get("display_name") or "企业管理员")
        with db_session() as conn:
            return ok(
                industry_packs.update_platform_capabilities(
                    conn,
                    capabilities=body.get("capabilities"),
                    uom=body.get("uom") or body.get("uom_overrides"),
                    custom_intel_keywords=body.get("custom_intel_keywords"),
                    actor=actor,
                )
            )
    except ValueError as exc:
        return err("CAPABILITIES_UPDATE_ERROR", str(exc), 422)


@router.get("/cockpit/accountability")
def get_cockpit_accountability_api(factory: str = Query(default="all")) -> Any:
    from backend.app.db.cache import cached_read
    from backend.app.services import accountability, metrics_registry

    with db_session() as conn:
        data = cached_read(
            conn,
            "cockpit_accountability",
            (factory or "all",),
            lambda: accountability.get_accountability_scorecard(conn, factory=factory),
            ttl_sec=180.0,
        )
        payload = dict(data) if isinstance(data, dict) else {"data": data}
        payload["meta"] = metrics_registry.build_response_meta(conn, trace_prefix="accountability")
        return ok(payload)
