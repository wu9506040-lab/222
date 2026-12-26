"""企业级扩展子路由：回滚快照、多级 BOM 请购、RBAC 登录切换、ERP/MES 连接器、五大 AI 产品化场景。"""

from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, Depends, File, Form, Query, UploadFile
from fastapi.responses import Response
from pydantic import BaseModel

from backend.app.api.auth_guard import (
    ROLE_ALL_OPERATORS,
    ROLE_SOP_WRITE,
    require_authenticated,
    require_authenticated_in_production,
    require_demo_quick_switch_enabled,
    require_roles,
    resolve_request_user,
)
from backend.app.api.deps import UploadTooLargeError, err, ok, read_upload_bytes_limited, validate_upload_bytes
from backend.app.config import get_settings
from backend.app.db import security
from backend.app.db.connection import db_read_session, db_session
from backend.app.services import (
    autonomy_and_docs,
    connectors,
    data_hub,
    decision_options,
    demand_orchestrator,
    enterprise_kb_bridge,
    executive_sandbox,
    explainability,
    job_runner,
    kb_engine,
    notifications,
    onboarding_wizard,
    order_feasibility,
    retrieval,
    root_cause,
    snapshots,
    simulator,
    sop,
    sop_briefing,
    tracing,
)

router = APIRouter()
_LOG = logging.getLogger(__name__)


class SnapshotRollbackReq(BaseModel):
    actor: str = "计划主管"


class RoleSwitchReq(BaseModel):
    username: str


class LoginReq(BaseModel):
    username: str
    password: str


class CreateUserReq(BaseModel):
    username: str
    password: str
    display_name: str = ""
    role: str = "需求计划员"
    must_change_password: bool = True


class UpdateUserReq(BaseModel):
    display_name: str | None = None
    role: str | None = None
    is_active: bool | None = None


class ChangePasswordReq(BaseModel):
    old_password: str
    new_password: str


class ConnectorPullReq(BaseModel):
    dry_run: bool = True
    mock_payload: dict[str, Any] | None = None
    actor: str = "数据管理员"


class ConnectorUpsertReq(BaseModel):
    connector_id: str | None = None
    name: str
    system_type: str = "ERP Webhook"
    direction: str = "push"
    endpoint_url: str
    auth_header: str = ""
    auth_token: str = ""
    token: str = ""
    auth_header_enc: str = ""
    target_table: str = "active_aps_schedule"
    schedule_cron: str = "manual"
    is_enabled: bool = True
    actor: str = "数据管理员"


class ConnectorSyncReq(BaseModel):
    dry_run: bool = True
    actor: str = "数据管理员"


class OrderFeasibilityTextReq(BaseModel):
    raw_text: str = ""
    sku_id: str | None = None
    qty: float | None = None
    due_date: str | None = None


class SandboxSimulateReq(BaseModel):
    demand_growth_pct: float = 0.0
    target_category: str = "all"
    extra_shift_lines: list[str] = []
    drop_tail_skus: int = 0
    outsource_ratio_pct: float = 0.0
    factory: str = "all"
    focus_month: str | None = None
    horizon_days: int | None = None
    actor: str = "管理层"


class DecisionOptionApplyReq(BaseModel):
    option_id: str
    factory: str = "all"
    actor: str = "管理层"


class AlertRulesUpdateReq(BaseModel):
    load_warn_pct: float | None = None
    inventory_min_days: float | None = None
    forecast_drift_pct: float | None = None
    notify_material_shortage: bool | None = None
    notify_data_anomaly: bool | None = None
    actor: str = "管理员"


class NotificationStateReq(BaseModel):
    notif_key: str | None = None
    status: str = "read"
    mark_all: bool = False
    factory: str = "all"


class OnboardingApplyReq(BaseModel):
    enterprise_name: str = ""
    as_of_date: str = ""
    industry_pack_id: str = ""
    industry: str = ""
    base_uom: str = ""
    box_ratio: int = 1
    cip_minutes: int = 0
    daily_ot_cap_h: float = 2.0
    return_mode: str = "flag_isolate"
    autonomy_mode: str = "exception_auto"
    run_initial_plan: bool = False
    current_step: int = 6
    actor: str = "AI实施顾问"


@router.get("/demo-pack/status", dependencies=[Depends(require_authenticated_in_production)])
def demo_pack_status_api() -> dict[str, Any]:
    from backend.app.services import demo_pack

    with db_read_session() as conn:
        return ok(demo_pack.get_demo_pack_status(conn))


@router.post("/demo-pack/install")
def demo_pack_install_api(
    user: dict[str, Any] = Depends(require_roles("管理层", "数据管理员")),
) -> Any:
    if get_settings().platform_env == "production" and not (
        __import__("os").environ.get("ALLOW_DEMO_PACK_INSTALL", "").strip().lower() == "true"
    ):
        return err("DEMO_PACK_DISABLED", "生产环境默认禁止安装演示账套（需显式 ALLOW_DEMO_PACK_INSTALL=true）", 403)
    from backend.app.services import demo_pack

    actor = str(user.get("display_name") or user.get("username") or "管理层")
    with db_session() as conn:
        return ok(demo_pack.install_demo_pack(conn, actor=actor))


@router.post("/demo-pack/uninstall")
def demo_pack_uninstall_api(
    user: dict[str, Any] = Depends(require_roles("管理层", "数据管理员")),
) -> Any:
    if get_settings().platform_env == "production" and not (
        __import__("os").environ.get("ALLOW_DEMO_PACK_INSTALL", "").strip().lower() == "true"
    ):
        return err("DEMO_PACK_DISABLED", "生产环境默认禁止卸载重置账套（需显式 ALLOW_DEMO_PACK_INSTALL=true）", 403)
    from backend.app.services import demo_pack

    actor = str(user.get("display_name") or user.get("username") or "管理层")
    with db_session() as conn:
        return ok(demo_pack.uninstall_demo_pack(conn, actor=actor))


@router.get("/demo-pack/export")
def demo_pack_export_api(
    download: int = Query(default=0),
    _user: dict[str, Any] = Depends(require_authenticated),
) -> Any:
    from backend.app.services import demo_pack

    with db_read_session() as conn:
        if download:
            blob = demo_pack.snapshot_bytes(conn)
            return Response(
                content=blob,
                media_type="application/json",
                headers={"Content-Disposition": 'attachment; filename="enterprise_snapshot.json"'},
            )
        return ok(demo_pack.export_enterprise_snapshot(conn))


@router.get("/ops/snapshots")
def list_snapshots_api(
    domain: str = Query(default="all"),
    limit: int = Query(default=20, ge=1, le=60),
    _user: dict[str, Any] = Depends(require_authenticated),
) -> dict[str, Any]:
    with db_session() as conn:
        return ok({"items": snapshots.list_snapshots(conn, domain=domain, limit=limit)})


@router.post("/ops/snapshots/{snapshot_id}/rollback")
def rollback_snapshot_api(
    snapshot_id: str,
    body: SnapshotRollbackReq,
    _user: dict[str, Any] = Depends(require_roles("管理层", "数据管理员", "需求计划员", "排程主管")),
) -> Any:
    try:
        with db_session() as conn:
            return ok(snapshots.rollback_snapshot(conn, snapshot_id=snapshot_id, actor=body.actor))
    except ValueError as exc:
        return err("ROLLBACK_ERROR", str(exc), 422)


@router.get("/sop/procurement")
def sop_procurement_api(
    version: str | None = Query(default=None),
    factory: str = Query(default="all"),
) -> dict[str, Any]:
    with db_session() as conn:
        return ok(sop.generate_procurement_requisitions(conn, version=version, factory=factory))


@router.get("/auth/users")
def auth_list_users_api(
    _user: dict[str, Any] = Depends(require_authenticated),
) -> dict[str, Any]:
    with db_read_session() as conn:
        return ok({"users": security.list_local_users(conn)})


@router.post("/auth/users")
def auth_create_user_api(
    body: CreateUserReq,
    user: dict[str, Any] = Depends(require_roles("管理层")),
) -> Any:
    try:
        with db_session() as conn:
            return ok(
                security.create_local_user(
                    conn,
                    username=body.username,
                    password=body.password,
                    display_name=body.display_name,
                    role=body.role,
                    must_change_password=body.must_change_password,
                    actor=str(user.get("display_name") or "管理层"),
                )
            )
    except ValueError as exc:
        return err("AUTH_USER_ERROR", str(exc), 422)


@router.patch("/auth/users/{user_id}")
def auth_update_user_api(
    user_id: str,
    body: UpdateUserReq,
    user: dict[str, Any] = Depends(require_roles("管理层")),
) -> Any:
    try:
        with db_session() as conn:
            return ok(
                security.update_local_user(
                    conn,
                    user_id,
                    display_name=body.display_name,
                    role=body.role,
                    is_active=body.is_active,
                    actor=str(user.get("display_name") or "管理层"),
                )
            )
    except ValueError as exc:
        return err("AUTH_USER_ERROR", str(exc), 422)


@router.delete("/auth/users/{user_id}")
def auth_delete_user_api(
    user_id: str,
    user: dict[str, Any] = Depends(require_roles("管理层")),
) -> Any:
    try:
        with db_session() as conn:
            return ok(security.deactivate_local_user(conn, user_id, actor=str(user.get("display_name") or "管理层")))
    except ValueError as exc:
        return err("AUTH_USER_ERROR", str(exc), 422)


@router.post("/auth/change-password")
def auth_change_password_api(
    body: ChangePasswordReq,
    user: dict[str, Any] = Depends(require_roles(*ROLE_ALL_OPERATORS)),
) -> Any:
    try:
        with db_session() as conn:
            return ok(
                security.change_user_password(
                    conn,
                    username=str(user.get("username") or ""),
                    old_password=body.old_password,
                    new_password=body.new_password,
                    actor=str(user.get("display_name") or "用户"),
                )
            )
    except ValueError as exc:
        return err("AUTH_PASSWORD_ERROR", str(exc), 422)


@router.post("/connectors/{connector_id}/pull")
def connector_pull_api(
    connector_id: str,
    body: ConnectorPullReq,
    user: dict[str, Any] = Depends(require_roles("管理层", "数据管理员")),
) -> Any:
    try:
        with db_session() as conn:
            return ok(
                connectors.pull_from_connector(
                    conn,
                    connector_id,
                    dry_run=body.dry_run,
                    mock_payload=body.mock_payload,
                    actor=str(user.get("display_name") or body.actor),
                )
            )
    except ValueError as exc:
        return err("CONNECTOR_PULL_ERROR", str(exc), 422)


@router.get("/auth/me")
def auth_me_api(user: dict[str, Any] = Depends(resolve_request_user)) -> dict[str, Any]:
    return ok(user)


@router.post("/auth/login")
def auth_login_api(body: LoginReq) -> Any:
    try:
        with db_session() as conn:
            return ok(security.login_local_user(conn, username=body.username, password=body.password))
    except ValueError as exc:
        return err("AUTH_LOGIN_ERROR", str(exc), 401)


@router.post("/auth/switch")
def auth_switch_user_api(
    body: RoleSwitchReq,
    _guard: None = Depends(require_demo_quick_switch_enabled),
) -> Any:
    settings = get_settings()
    if not (settings.demo_quick_switch and settings.demo_mode and settings.platform_env != "production"):
        return err("AUTH_SWITCH_DISABLED", "免密角色切换已关闭，请使用账号密码登录", 403)
    try:
        with db_session() as conn:
            return ok(security.switch_local_user(conn, username=body.username))
    except ValueError as exc:
        return err("AUTH_SWITCH_ERROR", str(exc), 404)


# --- B3: 外部 ERP / MES 双向连接器 ---

@router.get("/connectors")
def list_connectors_api(
    _user: dict[str, Any] = Depends(require_authenticated),
) -> dict[str, Any]:
    with db_session() as conn:
        return ok(connectors.list_connectors(conn))


@router.post("/connectors")
def upsert_connector_api(
    body: ConnectorUpsertReq,
    _user: dict[str, Any] = Depends(require_roles("管理层", "数据管理员")),
) -> Any:
    try:
        with db_session() as conn:
            return ok(
                connectors.upsert_connector(
                    conn,
                    connector_id=body.connector_id,
                    name=body.name,
                    system_type=body.system_type,
                    direction=body.direction,
                    endpoint_url=body.endpoint_url,
                    auth_header=body.auth_header or body.auth_token or body.token or body.auth_header_enc,
                    target_table=body.target_table,
                    schedule_cron=body.schedule_cron,
                    is_enabled=body.is_enabled,
                    actor=body.actor,
                )
            )
    except ValueError as exc:
        return err("CONNECTOR_ERROR", str(exc), 422)


@router.post("/connectors/{connector_id}/sync")
def sync_connector_api(
    connector_id: str,
    body: ConnectorSyncReq,
    _user: dict[str, Any] = Depends(require_roles("管理层", "数据管理员", "排程主管")),
) -> Any:
    try:
        with db_session() as conn:
            return ok(connectors.sync_connector(conn, connector_id=connector_id, dry_run=body.dry_run, actor=body.actor))
    except ValueError as exc:
        return err("CONNECTOR_SYNC_ERROR", str(exc), 422)


# --- C1: 截图 / PDF / 文本急单 10 秒可行性秒答 ---

@router.post("/aps/urgent/feasibility-check")
def urgent_feasibility_text_api(
    body: OrderFeasibilityTextReq,
    _user: dict[str, Any] = Depends(require_roles(*ROLE_SOP_WRITE)),
) -> Any:
    try:
        with db_session() as conn:
            return ok(
                order_feasibility.evaluate_order_feasibility(
                    conn,
                    raw_text=body.raw_text,
                    sku_id_override=body.sku_id,
                    qty_override=body.qty,
                    due_date_override=body.due_date,
                )
            )
    except ValueError as exc:
        return err("FEASIBILITY_ERROR", str(exc), 422)


@router.post("/aps/urgent/feasibility-file")
async def urgent_feasibility_file_api(
    file: UploadFile = File(...),
    hint_text: str = Form(default=""),
    _user: dict[str, Any] = Depends(require_roles(*ROLE_SOP_WRITE)),
) -> Any:
    try:
        content = await read_upload_bytes_limited(file)
        with db_session() as conn:
            return ok(
                order_feasibility.evaluate_order_feasibility(
                    conn,
                    raw_text=hint_text,
                    filename=file.filename or "order.pdf",
                    content_bytes=content,
                )
            )
    except UploadTooLargeError as exc:
        return err("UPLOAD_TOO_LARGE", str(exc), 413)
    except ValueError as exc:
        return err("FEASIBILITY_FILE_ERROR", str(exc), 422)


# --- C2: 每周 S&OP 会前决策简报 + Word (.docx) 导出 ---

@router.get("/sop/briefing")
def sop_briefing_api(
    factory: str = Query(default="all"),
    focus_month: str | None = Query(default=None),
) -> dict[str, Any]:
    with db_session() as conn:
        return ok(sop_briefing.generate_sop_briefing(conn, factory=factory, focus_month=focus_month))


@router.get("/sop/briefing/export", dependencies=[Depends(require_authenticated_in_production)])
def sop_briefing_export_api(
    factory: str = Query(default="all"),
    focus_month: str | None = Query(default=None),
) -> Response:
    with db_session() as conn:
        brief = sop_briefing.generate_sop_briefing(conn, factory=factory, focus_month=focus_month)
        docx_bytes = sop_briefing.build_briefing_docx_bytes(brief)
    resolved_m = str(brief.get("focus_month") or focus_month or "current")
    return Response(
        content=docx_bytes,
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        headers={"Content-Disposition": f'attachment; filename="SOP_Briefing_{resolved_m}.docx"'},
    )


# --- C3: 计划失真体检官 ---

@router.get("/ops/root-cause-audit", dependencies=[Depends(require_authenticated_in_production)])
def root_cause_audit_api(factory: str = Query(default="all")) -> dict[str, Any]:
    with db_session() as conn:
        return ok(root_cause.audit_plan_distortion(conn, factory=factory))


# --- C4: 经营推演分支（沙箱试算 + 元信息 + 安全合回主线） ---

@router.get("/cockpit/sandbox/meta")
def executive_sandbox_meta_api(factory: str = Query(default="all")) -> dict[str, Any]:
    with db_session() as conn:
        return ok(executive_sandbox.get_sandbox_meta(conn, factory=factory))


@router.post("/cockpit/sandbox/simulate")
def executive_sandbox_api(
    body: SandboxSimulateReq,
    _user: dict[str, Any] = Depends(require_roles(*ROLE_ALL_OPERATORS)),
) -> dict[str, Any]:
    with db_session() as conn:
        return ok(
            executive_sandbox.run_executive_sandbox(
                conn,
                demand_growth_pct=body.demand_growth_pct,
                target_category=body.target_category,
                extra_shift_lines=body.extra_shift_lines,
                drop_tail_skus=body.drop_tail_skus,
                outsource_ratio_pct=body.outsource_ratio_pct,
                factory=body.factory,
                focus_month=body.focus_month,
                horizon_days=body.horizon_days,
            )
        )


@router.post("/cockpit/sandbox/apply")
def executive_sandbox_apply_api(
    body: SandboxSimulateReq,
    _user: dict[str, Any] = Depends(require_roles("管理层", "排程主管", "需求计划员")),
) -> dict[str, Any]:
    with db_session() as conn:
        return ok(
            executive_sandbox.apply_sandbox_to_mainline(
                conn,
                demand_growth_pct=body.demand_growth_pct,
                target_category=body.target_category,
                extra_shift_lines=body.extra_shift_lines,
                drop_tail_skus=body.drop_tail_skus,
                outsource_ratio_pct=body.outsource_ratio_pct,
                factory=body.factory,
                focus_month=body.focus_month,
                horizon_days=body.horizon_days,
                actor=body.actor,
            )
        )


# --- 主线多方案决策引擎 ---

@router.get("/cockpit/decision-options")
def decision_options_api(
    factory: str = Query(default="all"),
    version: str | None = Query(default=None),
    focus_month: str | None = Query(default=None),
) -> dict[str, Any]:
    with db_session() as conn:
        return ok(
            decision_options.get_mainline_decision_options(
                conn,
                factory=factory,
                version=version,
                focus_month=focus_month,
            )
        )


@router.post("/cockpit/decision-options/apply")
def apply_decision_option_api(
    body: DecisionOptionApplyReq,
    _user: dict[str, Any] = Depends(require_roles("管理层", "排程主管")),
) -> Any:
    try:
        with db_session() as conn:
            return ok(
                decision_options.apply_decision_option(
                    conn,
                    option_id=body.option_id,
                    factory=body.factory,
                    actor=body.actor,
                )
            )
    except ValueError as exc:
        return err("DECISION_OPTION_ERROR", str(exc), 422)


# --- 统一白盒归因追溯 ---

@router.get("/explain/forecast")
def explain_forecast_api(
    sku_id: str | None = Query(default=None),
    category: str | None = Query(default=None),
    week_start: str | None = Query(default=None),
    version: str | None = Query(default=None),
    factory: str = Query(default="all"),
) -> dict[str, Any]:
    with db_session() as conn:
        return ok(
            explainability.explain_forecast(
                conn,
                sku_id=sku_id,
                category=category,
                week_start=week_start,
                version=version,
                factory=factory,
            )
        )


@router.get("/explain/schedule")
def explain_schedule_api(
    mo_id: str | None = Query(default=None),
    line_code: str | None = Query(default=None),
    factory: str = Query(default="all"),
) -> Any:
    try:
        with db_session() as conn:
            return ok(
                explainability.explain_schedule(
                    conn,
                    mo_id=mo_id,
                    line_code=line_code,
                    factory=factory,
                )
            )
    except ValueError as exc:
        return err("EXPLAIN_SCHEDULE_ERROR", str(exc), 404)


# --- 统一异常提醒规则与消息通知总线 ---

@router.get("/notifications")
def list_notifications_api(
    factory: str = Query(default="all"),
    include_dismissed: bool = Query(default=False),
) -> dict[str, Any]:
    from backend.app.db.cache import cached_read

    with db_session() as conn:
        res = cached_read(
            conn,
            "notifications",
            (factory, bool(include_dismissed)),
            lambda: notifications.list_notifications(conn, factory=factory, include_dismissed=include_dismissed),
            ttl_sec=30.0,
        )
        return ok(res)


@router.post("/notifications/state")
def update_notification_state_api(
    body: NotificationStateReq,
    _user: dict[str, Any] = Depends(require_roles(*ROLE_ALL_OPERATORS)),
) -> dict[str, Any]:
    from backend.app.db.cache import bump_write_version

    with db_session() as conn:
        res = notifications.mark_notification(
            conn,
            notif_key=body.notif_key,
            status=body.status,
            mark_all=body.mark_all,
            factory=body.factory,
        )
        bump_write_version(conn)
        return ok(res)


@router.get("/config/alert-rules", dependencies=[Depends(require_authenticated_in_production)])
def get_alert_rules_api() -> dict[str, Any]:
    with db_session() as conn:
        return ok(notifications.get_alert_rules(conn))


@router.put("/config/alert-rules")
def update_alert_rules_api(
    body: AlertRulesUpdateReq,
    _user: dict[str, Any] = Depends(require_roles("管理层", "数据管理员", "排程主管", "需求计划员")),
) -> dict[str, Any]:
    with db_session() as conn:
        return ok(
            notifications.update_alert_rules(
                conn,
                load_warn_pct=body.load_warn_pct,
                inventory_min_days=body.inventory_min_days,
                forecast_drift_pct=body.forecast_drift_pct,
                notify_material_shortage=body.notify_material_shortage,
                notify_data_anomaly=body.notify_data_anomaly,
                actor=body.actor,
            )
        )


# --- C5: 3 天上线对话式 AI 实施顾问向导 ---

@router.get("/onboarding/state")
def onboarding_state_api() -> dict[str, Any]:
    with db_read_session() as conn:
        return ok(onboarding_wizard.get_onboarding_wizard_state(conn))


@router.get("/connectors/outbox")
def list_connectors_outbox_api(
    limit: int = Query(default=30, ge=1, le=200),
    _user: dict[str, Any] = Depends(require_authenticated),
) -> dict[str, Any]:
    with db_session() as conn:
        return ok({"items": connectors.list_outbox(conn, limit=limit)})


@router.get("/jobs")
def list_async_jobs_api(
    limit: int = Query(default=20, ge=1, le=100),
    _user: dict[str, Any] = Depends(require_authenticated),
) -> dict[str, Any]:
    with db_session() as conn:
        return ok({"items": job_runner.list_jobs(conn, limit=limit)})


@router.get("/jobs/{job_id}")
def get_async_job_api(
    job_id: str,
    _user: dict[str, Any] = Depends(require_authenticated),
) -> Any:
    with db_session() as conn:
        job = job_runner.get_job(conn, job_id)
        if job is None:
            return err("JOB_NOT_FOUND", f"未找到异步任务：{job_id}", 404)
        return ok(job)


@router.post("/jobs/auto-plan")
def submit_async_auto_plan_api(
    factory: str = Query(default="all"),
    user: dict[str, Any] = Depends(require_roles("管理层", "计划主管")),
) -> dict[str, Any]:
    """异步提交全链路智能计划（防中大厂 500~2,000 SKU 同步阻塞 HTTP）。"""
    actor = str(user.get("display_name") or "计划主管")

    def _work(report):
        report(25, "正在执行 12 步数据体检与清洗…")
        with db_session() as conn:
            res = autonomy_and_docs.run_full_chain_auto_plan(
                conn,
                factory=factory,
                trigger_source="异步任务引擎",
                actor=actor,
            )
        report(92, "全链路计算完毕，正在落库与刷新缓存…")
        return res

    job = job_runner.submit_job(
        job_type="full_chain_auto_plan",
        title=f"全链路智能计划（工厂={factory}）",
        actor=actor,
        payload={"factory": factory},
        worker_fn=_work,
    )
    return ok(job)


@router.post("/jobs/demand-recompute")
def submit_async_demand_api(
    factory: str = Query(default="all"),
    playbook_id: str | None = Query(default=None),
    user: dict[str, Any] = Depends(require_roles("管理层", "计划主管", "需求计划员")),
) -> dict[str, Any]:
    """异步提交高精度多模型需求预测重算。"""
    actor = str(user.get("display_name") or "需求计划员")

    def _work(report):
        report(30, "正在执行滚动回测、多模型竞赛与层级调和…")
        with db_session() as conn:
            res = demand_orchestrator.run_ai_demand_orchestration(
                conn,
                playbook_id=playbook_id,
                factory=factory,
                actor=actor,
            )
        report(95, "预测草案生成完毕，正在保存影子对比…")
        return {"draft_id": res.get("draft_id"), "shadow_diff": res.get("shadow_diff")}

    job = job_runner.submit_job(
        job_type="demand_orchestration",
        title=f"高精度需求预测重算（工厂={factory}）",
        actor=actor,
        payload={"factory": factory, "playbook_id": playbook_id},
        worker_fn=_work,
    )
    return ok(job)


class MdmUpsertReq(BaseModel):
    entity_type: str = "sku"
    internal_id: str
    external_system: str
    external_code: str
    external_name: str = ""


@router.get("/kb/conflicts")
def kb_conflicts_api(
    _user: dict[str, Any] = Depends(require_authenticated),
) -> dict[str, Any]:
    with db_session() as conn:
        items = kb_engine.detect_rule_conflicts(conn)
        return ok({"conflict_count": len(items), "conflicts": items})


@router.get("/data-hub/overview")
def data_hub_overview_api(
    _user: dict[str, Any] = Depends(require_authenticated),
) -> dict[str, Any]:
    with db_session() as conn:
        return ok(data_hub.get_data_hub_overview(conn))


@router.post("/data-hub/mdm")
def data_hub_upsert_mdm_api(
    body: MdmUpsertReq,
    _user: dict[str, Any] = Depends(require_roles("管理层", "数据管理员", "计划主管")),
) -> dict[str, Any]:
    with db_session() as conn:
        return ok(
            data_hub.upsert_mdm_mapping(
                conn,
                entity_type=body.entity_type,
                internal_id=body.internal_id,
                external_system=body.external_system,
                external_code=body.external_code,
                external_name=body.external_name,
            )
        )


@router.get("/search/hybrid")
def hybrid_search_api(
    q: str = Query(..., min_length=1),
    domains: str = Query(default=""),
    top_k: int = Query(default=8, ge=1, le=20),
    _user: dict[str, Any] = Depends(require_authenticated),
) -> dict[str, Any]:
    dom_list = [d.strip() for d in domains.split(",") if d.strip()] or None
    with db_session() as conn:
        return ok(retrieval.hybrid_search(conn, q, domains=dom_list, top_k=top_k))


@router.get("/traces")
def list_traces_api(
    limit: int = Query(default=20, ge=1, le=100),
    _user: dict[str, Any] = Depends(require_authenticated),
) -> dict[str, Any]:
    with db_session() as conn:
        return ok({"items": tracing.list_recent_traces(conn, limit=limit)})


@router.get("/traces/evidence")
def list_evidence_traces_api(
    status: str | None = Query(default=None),
    module: str | None = Query(default=None),
    since: str | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    _user: dict[str, Any] = Depends(require_authenticated),
) -> dict[str, Any]:
    with db_session() as conn:
        return ok(tracing.list_evidence_traces(conn, status=status, module=module, since=since, limit=limit))


@router.get("/traces/{trace_id}/evidence")
def get_trace_evidence_api(
    trace_id: str,
    _user: dict[str, Any] = Depends(require_authenticated),
) -> Any:
    with db_session() as conn:
        ev = tracing.get_trace_evidence(conn, trace_id)
        if ev is None:
            return err("TRACE_NOT_FOUND", f"未找到链路 Trace：{trace_id}", 404)
        return ok(ev)


@router.get("/traces/{trace_id}")
def get_trace_waterfall_api(
    trace_id: str,
    _user: dict[str, Any] = Depends(require_authenticated),
) -> Any:
    with db_session() as conn:
        wf = tracing.get_trace_waterfall(conn, trace_id)
        if wf is None:
            return err("TRACE_NOT_FOUND", f"未找到链路 Trace：{trace_id}", 404)
        return ok(wf)


class ExternalKBUpdateReq(BaseModel):
    name: str | None = None
    protocol: str | None = None
    endpoint_url: str | None = None
    auth_header: str | None = None
    mcp_search_tool: str | None = None
    mcp_changes_tool: str | None = None
    allowed_domains: list[str] | None = None
    min_authority: str | None = None
    fallback_rrf_threshold: float | None = None
    auto_distill_enabled: bool | None = None
    is_enabled: bool | None = None
    actor: str = "数据管理员"


class ExternalKBTestSearchReq(BaseModel):
    query: str
    top_k: int = 4


@router.get("/external-kb/sources")
def list_external_kb_sources_api(
    _user: dict[str, Any] = Depends(require_authenticated),
) -> dict[str, Any]:
    with db_session() as conn:
        return ok(enterprise_kb_bridge.list_external_kb_sources(conn))


@router.put("/external-kb/sources/{source_id}")
def update_external_kb_source_api(
    source_id: str,
    body: ExternalKBUpdateReq,
    _user: dict[str, Any] = Depends(require_roles("管理层", "数据管理员", "计划主管")),
) -> Any:
    try:
        with db_session() as conn:
            return ok(
                enterprise_kb_bridge.update_external_kb_source(
                    conn,
                    source_id=source_id,
                    name=body.name,
                    protocol=body.protocol,
                    endpoint_url=body.endpoint_url,
                    auth_header=body.auth_header,
                    mcp_search_tool=body.mcp_search_tool,
                    mcp_changes_tool=body.mcp_changes_tool,
                    allowed_domains=body.allowed_domains,
                    min_authority=body.min_authority,
                    fallback_rrf_threshold=body.fallback_rrf_threshold,
                    auto_distill_enabled=body.auto_distill_enabled,
                    is_enabled=body.is_enabled,
                    actor=body.actor,
                )
            )
    except ValueError as exc:
        return err("EXTERNAL_KB_UPDATE_ERROR", str(exc), 422)


@router.post("/external-kb/sources/{source_id}/sync-distill")
def sync_distill_external_kb_api(
    source_id: str,
    user: dict[str, Any] = Depends(require_roles("管理层", "数据管理员", "计划主管")),
) -> Any:
    try:
        with db_session() as conn:
            return ok(
                enterprise_kb_bridge.sync_and_distill_external_kb(
                    conn,
                    source_id=source_id,
                    actor=str(user.get("display_name") or "AI自动蒸馏引擎"),
                )
            )
    except Exception as exc:
        return err("EXTERNAL_KB_SYNC_ERROR", str(exc), 422)


@router.post("/external-kb/sources/{source_id}/test-search")
def test_search_external_kb_api(
    source_id: str,
    body: ExternalKBTestSearchReq,
    user: dict[str, Any] = Depends(require_roles(*ROLE_ALL_OPERATORS)),
) -> dict[str, Any]:
    with db_session() as conn:
        return ok(
            enterprise_kb_bridge.federated_search_external_kb(
                conn,
                query=body.query,
                top_k=body.top_k,
                user_role=str(user.get("role") or "计划员"),
                source_id=source_id,
            )
        )


@router.post("/onboarding/apply-answers")
def onboarding_apply_api(
    body: OnboardingApplyReq,
    _user: dict[str, Any] = Depends(require_roles("管理层", "数据管理员")),
) -> dict[str, Any]:
    with db_session() as conn:
        return ok(
            onboarding_wizard.apply_onboarding_answers(
                conn,
                enterprise_name=body.enterprise_name,
                as_of_date=body.as_of_date,
                industry_pack_id=body.industry_pack_id,
                industry=body.industry,
                base_uom=body.base_uom,
                box_ratio=body.box_ratio,
                cip_minutes=body.cip_minutes,
                daily_ot_cap_h=body.daily_ot_cap_h,
                return_mode=body.return_mode,
                autonomy_mode=body.autonomy_mode,
                run_initial_plan=body.run_initial_plan,
                current_step=body.current_step,
                actor=body.actor,
            )
        )


# ============================================================================
# 全局模拟经营：事件分流推演与版本发布
# ============================================================================


class SimRecomputeReq(BaseModel):
    params: dict[str, Any]
    strategies: dict[str, Any] | None = None
    aps_overrides: list[dict[str, Any]] | None = None
    factory: str = "all"
    actor: str = "计划员"
    parsed_by: str = "manual-recompute"


class SimPublishReq(BaseModel):
    publish_demand: bool = False
    demand_version_name: str = ""
    publish_aps: bool = False
    aps_version_name: str = ""
    note: str = ""
    demand_draft: dict[str, Any] | None = None
    aps_draft: dict[str, Any] | None = None
    maint_blocks: list[dict[str, Any]] | None = None
    selected_change_ids: list[str] | None = None
    strategies: dict[str, Any] | None = None
    actor: str = "计划员"


@router.post("/sim/parse-and-run")
async def sim_parse_and_run_api(
    text: str = Form(default=""),
    factory: str = Form(default="all"),
    actor: str = Form(default="计划员"),
    files: list[UploadFile] | None = File(default=None),
    _user: dict[str, Any] = Depends(require_roles(*ROLE_ALL_OPERATORS)),
) -> dict[str, Any]:
    """接收一句话（可带附件），分流为工厂侧/插单/市场侧/混合四类事件并做只读推演。"""
    merged_text = text or ""
    file_names: list[str] = []
    file_notes: list[str] = []
    settings = get_settings()
    pending: list[tuple[str, bytes]] = []
    if files:
        for f in files:
            if not f or not f.filename:
                continue
            file_names.append(f.filename)
            try:
                blob = await read_upload_bytes_limited(f, max_mb=settings.max_upload_mb)
                validate_upload_bytes(f.filename, blob, max_mb=settings.max_upload_mb)
            except UploadTooLargeError as exc:
                return err("UPLOAD_TOO_LARGE", str(exc), 413)
            except ValueError as exc:
                return err("UPLOAD_INVALID", str(exc), 400)
            pending.append((f.filename, blob))

    with db_session() as conn:
        for name, blob in pending:
            lower = name.lower()
            if lower.endswith((".csv", ".txt", ".md")):
                try:
                    merged_text += "\n" + blob.decode("utf-8", errors="ignore")[:3000]
                except Exception as exc:
                    _LOG.warning("enterprise upload decode failed for %s: %s", name, exc)
                continue
            if lower.endswith((".xlsx", ".xlsm", ".xls")):
                try:
                    import io as _io

                    import openpyxl

                    wb = openpyxl.load_workbook(_io.BytesIO(blob), data_only=True, read_only=True)
                    sheet_lines: list[str] = []
                    for sname in wb.sheetnames[:3]:
                        ws = wb[sname]
                        for i, row in enumerate(ws.iter_rows(values_only=True)):
                            if i >= 30:
                                break
                            vals = [str(c).strip() for c in row if c is not None and str(c).strip()]
                            if vals:
                                sheet_lines.append(" | ".join(vals))
                    try:
                        wb.close()
                    except Exception as exc:
                        _LOG.warning("enterprise upload workbook close failed for %s: %s", name, exc)
                    if sheet_lines:
                        merged_text += f"\n[表格《{name}》节选]\n" + "\n".join(sheet_lines)
                    else:
                        file_notes.append(f"{name}：表格为空")
                except Exception as exc:  # .xls 旧格式或缺依赖时降级，不阻断推演
                    file_notes.append(f"{name}：表格未解析（{exc}）")
                continue
            if lower.endswith((".pdf", ".png", ".jpg", ".jpeg", ".webp")):
                try:
                    from backend.app.services import multimodal_parser

                    parsed = multimodal_parser.extract_text_from_file(name, blob, conn=conn, hint_text=text or "")
                    extracted = str(parsed.get("text") or "").strip()
                    if extracted:
                        merged_text += f"\n[附件《{name}》解析结果·{parsed.get('mode')}]\n{extracted[:3000]}"
                except Exception as exc:
                    file_notes.append(f"{name}：暂未解析（{exc}）")
                continue
            file_notes.append(f"{name}：暂不支持此格式，仅登记文件名")

        if file_names:
            merged_text += f"\n[附件：{', '.join(file_names)}]"
        if file_notes:
            merged_text += "\n[解析提示：" + "；".join(file_notes) + "]"

        return ok(simulator.parse_and_run(conn, text=merged_text, factory=factory, actor=actor))


@router.post("/sim/recompute")
def sim_recompute_api(
    body: SimRecomputeReq,
    _user: dict[str, Any] = Depends(require_roles(*ROLE_ALL_OPERATORS)),
) -> dict[str, Any]:
    """人工微调推演参数或勾选 3 大策略组合拳后，即时重算 4 步白盒流水与四页业财对比。"""
    with db_session() as conn:
        return ok(
            simulator.recompute(
                conn,
                params=body.params,
                strategies=body.strategies,
                aps_overrides=body.aps_overrides,
                factory=body.factory,
                actor=body.actor,
                parsed_by=body.parsed_by,
            )
        )


@router.post("/sim/publish")
def sim_publish_api(
    body: SimPublishReq,
    _user: dict[str, Any] = Depends(require_roles(*ROLE_SOP_WRITE)),
) -> dict[str, Any]:
    """按人工审查后的改动清单发布生效，并写入版本快照与审计日志。"""
    with db_session() as conn:
        return ok(
            simulator.publish(
                conn,
                publish_demand=body.publish_demand,
                demand_version_name=body.demand_version_name,
                publish_aps=body.publish_aps,
                aps_version_name=body.aps_version_name,
                note=body.note,
                demand_draft=body.demand_draft,
                aps_draft=body.aps_draft,
                maint_blocks=body.maint_blocks,
                selected_change_ids=body.selected_change_ids,
                strategies=body.strategies,
                actor=body.actor,
            )
        )

