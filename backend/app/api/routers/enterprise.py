"""企业级扩展子路由：回滚快照、多级 BOM 请购、RBAC 登录切换、ERP/MES 连接器、五大 AI 产品化场景。"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, File, Form, Header, Query, UploadFile
from fastapi.responses import Response
from pydantic import BaseModel

from backend.app.api.auth_guard import (
    trusted_actor_name,
    ROLE_ALL_AUTHENTICATED,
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
    notifications,
    onboarding_wizard,
    order_feasibility,
    root_cause,
    snapshots,
    sop,
    sop_briefing,
)

router = APIRouter()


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
    factory_scope: str = "all"
    must_change_password: bool = True


class UpdateUserReq(BaseModel):
    display_name: str | None = None
    role: str | None = None
    factory_scope: str | None = None
    is_active: bool | None = None


class ResetUserPasswordReq(BaseModel):
    new_password: str
    must_change_password: bool = True


class ChangePasswordReq(BaseModel):
    old_password: str
    new_password: str


class OrderFeasibilityTextReq(BaseModel):
    raw_text: str = ""
    sku_id: str | None = None
    qty: float | None = None
    due_date: str | None = None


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
    _user: dict[str, Any] = Depends(require_roles("管理层", "数据管理员")),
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
    _user: dict[str, Any] = Depends(require_roles("管理层", "数据管理员")),
) -> Any:
    try:
        with db_session() as conn:
            return ok(snapshots.rollback_snapshot(conn, snapshot_id=snapshot_id, actor=trusted_actor_name(_user)))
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
    include_inactive: bool = Query(default=False),
    user: dict[str, Any] = Depends(require_authenticated),
) -> dict[str, Any]:
    show_inactive = bool(include_inactive) or str(user.get("role") or "") == "管理层"
    with db_read_session() as conn:
        return ok({"users": security.list_local_users(conn, include_inactive=show_inactive)})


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
                    factory_scope=body.factory_scope,
                    must_change_password=body.must_change_password,
                    actor=trusted_actor_name(user),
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
                    factory_scope=body.factory_scope,
                    is_active=body.is_active,
                    actor=trusted_actor_name(user),
                )
            )
    except ValueError as exc:
        return err("AUTH_USER_ERROR", str(exc), 422)


@router.post("/auth/users/{user_id}/unlock")
def auth_unlock_user_api(
    user_id: str,
    user: dict[str, Any] = Depends(require_roles("管理层")),
) -> Any:
    try:
        with db_session() as conn:
            return ok(security.unlock_local_user(conn, user_id, actor=trusted_actor_name(user)))
    except ValueError as exc:
        return err("AUTH_USER_ERROR", str(exc), 422)


@router.post("/auth/users/{user_id}/reset-password")
def auth_reset_user_password_api(
    user_id: str,
    body: ResetUserPasswordReq,
    user: dict[str, Any] = Depends(require_roles("管理层")),
) -> Any:
    try:
        with db_session() as conn:
            return ok(
                security.reset_local_user_password(
                    conn,
                    user_id,
                    new_password=body.new_password,
                    must_change_password=body.must_change_password,
                    actor=trusted_actor_name(user),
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
            return ok(security.deactivate_local_user(conn, user_id, actor=trusted_actor_name(user)))
    except ValueError as exc:
        return err("AUTH_USER_ERROR", str(exc), 422)


@router.post("/auth/change-password")
def auth_change_password_api(
    body: ChangePasswordReq,
    user: dict[str, Any] = Depends(require_roles(*ROLE_ALL_AUTHENTICATED)),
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


@router.post("/auth/logout")
def auth_logout(user: dict[str, Any] = Depends(require_roles(*ROLE_ALL_AUTHENTICATED))) -> dict[str, Any]:
    """显式登出并递增 token_version，立即吊销当前账号所有已签发会话令牌（P0 #070）。"""
    with db_session() as conn:
        new_tv = security.revoke_user_tokens(conn, str(user["user_id"]))
    return {"status": "ok", "data": {"logged_out": True, "token_version": new_tv}}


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
    from backend.app.api.deps import safe_content_disposition
    resolved_m = str(brief.get("focus_month") or focus_month or "current")
    return Response(
        content=docx_bytes,
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        headers={"Content-Disposition": safe_content_disposition(f"SOP_Briefing_{resolved_m}.docx")},
    )


# --- C3: 计划失真体检官 ---

@router.get("/ops/root-cause-audit", dependencies=[Depends(require_authenticated_in_production)])
def root_cause_audit_api(factory: str = Query(default="all")) -> dict[str, Any]:
    with db_session() as conn:
        return ok(root_cause.audit_plan_distortion(conn, factory=factory))


# --- C4: 经营推演分支（沙箱试算 + 元信息 + 安全合回主线） ---

# --- 统一异常提醒规则与消息通知总线 ---

@router.get("/notifications")
def list_notifications_api(
    factory: str = Query(default="all"),
    include_dismissed: bool = Query(default=False),
    x_platform_token: str | None = Header(default=None),
    authorization: str | None = Header(default=None),
) -> dict[str, Any]:
    from backend.app.db.cache import cached_read

    raw_tok = ""
    if authorization and authorization.lower().startswith("bearer "):
        raw_tok = authorization[7:].strip()
    if not raw_tok:
        raw_tok = (x_platform_token or "").strip()
    verified = security.verify_session_token(raw_tok) if raw_tok else None
    uid = str(verified.get("user_id") or "") if verified else ""
    urole = str(verified.get("role") or "") if verified else ""
    uname = str(verified.get("username") or "") if verified else ""

    with db_read_session() as conn:
        if uid:
            res = notifications.list_notifications(
                conn,
                factory=factory,
                include_dismissed=include_dismissed,
                user_id=uid,
                user_role=urole,
                username=uname,
            )
        else:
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
    user: dict[str, Any] = Depends(require_roles(*ROLE_ALL_AUTHENTICATED)),
) -> dict[str, Any]:
    from backend.app.db.cache import bump_write_version

    with db_session() as conn:
        res = notifications.mark_notification(
            conn,
            notif_key=body.notif_key,
            status=body.status,
            mark_all=body.mark_all,
            factory=body.factory,
            user_id=str(user.get("user_id") or ""),
            user_role=str(user.get("role") or ""),
            username=str(user.get("username") or ""),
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
                actor=trusted_actor_name(_user),
            )
        )


# --- C5: 3 天上线对话式 AI 实施顾问向导 ---

@router.get("/onboarding/state")
def onboarding_state_api() -> dict[str, Any]:
    with db_read_session() as conn:
        return ok(onboarding_wizard.get_onboarding_wizard_state(conn))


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
                actor=trusted_actor_name(_user),
            )
        )


