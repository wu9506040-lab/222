"""基于角色的细粒度权限守卫（RBAC）：严格校验 X-Platform-Token 与岗位白名单，未登录返 401、越权返 403 并记审计。"""

from __future__ import annotations

from typing import Any, Callable

from fastapi import Header, HTTPException

from backend.app.config import get_settings
from backend.app.db import security
from backend.app.db.connection import append_audit, db_session

# 4 大岗位页面访问范围与能力说明（/governance 为双层治理中心）
ROLE_ALLOWED_ROUTES: dict[str, list[str]] = {
    "管理层": ["/", "/ops", "/demand", "/sop", "/aps", "/execution", "/config", "/governance"],
    "需求计划员": ["/", "/ops", "/demand", "/sop", "/config", "/governance"],
    "排程主管": ["/", "/ops", "/sop", "/aps", "/execution", "/config", "/governance"],
    "数据管理员": ["/", "/ops", "/config", "/demand", "/governance"],
}

# 统一业务域写操作角色矩阵（杜绝裸奔接口与散落硬编码角色名）
ROLE_ADMIN: tuple[str, ...] = ("管理层",)
ROLE_DEMAND_WRITE: tuple[str, ...] = ("管理层", "需求计划员")
ROLE_SOP_WRITE: tuple[str, ...] = ("管理层", "需求计划员", "排程主管")
ROLE_APS_WRITE: tuple[str, ...] = ("管理层", "排程主管")
ROLE_EXEC_WRITE: tuple[str, ...] = ("管理层", "排程主管")
ROLE_DATA_WRITE: tuple[str, ...] = ("管理层", "数据管理员")
ROLE_DATA_OR_DEMAND: tuple[str, ...] = ("管理层", "数据管理员", "需求计划员")
ROLE_ALL_OPERATORS: tuple[str, ...] = ("管理层", "需求计划员", "排程主管", "数据管理员")


def resolve_request_user(
    x_platform_token: str | None = Header(default=None),
    authorization: str | None = Header(default=None),
) -> dict[str, Any]:
    """解析请求头中的签名会话令牌（兼容 X-Platform-Token 与 Authorization: Bearer）。

    安全铁律：未携带令牌绝不静默提权为管理员。默认配置下一律 401；仅当显式开启
    演示访客开关（allow_demo_auth）且处于本地开发环境时，才返回未认证访客身份
    （authenticated=False）。无效/过期令牌继续 401。
    """
    raw_token = ""
    if authorization and authorization.lower().startswith("bearer "):
        raw_token = authorization[7:].strip()
    if not raw_token:
        raw_token = (x_platform_token or "").strip()

    if not raw_token:
        settings = get_settings()
        if settings.allow_demo_auth and settings.platform_env == "development":
            return {
                "user_id": "GUEST",
                "username": "guest",
                "display_name": "未登录访客",
                "role": "访客",
                "allowed_routes": ["/"],
                "authenticated": False,
            }
        raise HTTPException(status_code=401, detail="未登录或缺少有效的 X-Platform-Token 登录凭证")
    verified = security.verify_session_token(raw_token)
    if not verified:
        raise HTTPException(status_code=401, detail="会话令牌无效或已过期，请重新登录或切换角色")
    role = verified["role"]
    return {
        **verified,
        "allowed_routes": ROLE_ALLOWED_ROUTES.get(role, ["/"]),
        "authenticated": True,
    }


def require_authenticated(
    x_platform_token: str | None = Header(default=None),
    authorization: str | None = Header(default=None),
) -> dict[str, Any]:
    """强制已登录依赖：未认证（含演示访客）一律 401，认证通过则返回用户身份。"""
    user = resolve_request_user(x_platform_token=x_platform_token, authorization=authorization)
    if not user.get("authenticated"):
        raise HTTPException(status_code=401, detail="未登录或缺少有效的 X-Platform-Token 登录凭证")
    return user


def require_authenticated_in_production(
    x_platform_token: str | None = Header(default=None),
    authorization: str | None = Header(default=None),
) -> dict[str, Any] | None:
    """生产态强鉴权依赖：PLATFORM_ENV=production 时强制校验登录令牌（401），开发/演示态放行免阻。"""
    if get_settings().platform_env != "production":
        return None
    return require_authenticated(x_platform_token=x_platform_token, authorization=authorization)


def require_demo_quick_switch_enabled() -> None:
    """免密角色切换开关守卫：仅 demo_quick_switch + demo_mode 同时开启且非生产环境放行，否则 403。"""
    settings = get_settings()
    if settings.demo_quick_switch and settings.demo_mode and settings.platform_env != "production":
        return
    raise HTTPException(status_code=403, detail="免密角色切换已关闭，请使用账号密码登录")


def require_roles(*allowed_roles: str) -> Callable[..., dict[str, Any]]:
    """FastAPI 依赖工厂：未登录严格返回 401，已登录但角色越权严格返回 403 并写入审计日志。"""
    allowed_set = set(allowed_roles)

    def _checker(
        x_platform_token: str | None = Header(default=None),
        authorization: str | None = Header(default=None),
    ) -> dict[str, Any]:
        user = resolve_request_user(x_platform_token=x_platform_token, authorization=authorization)
        if not user.get("authenticated"):
            raise HTTPException(
                status_code=401,
                detail="未登录或缺少有效的 X-Platform-Token 登录凭证，受限写操作已拦截",
            )
        if user["role"] not in allowed_set:
            try:
                with db_session() as conn:
                    append_audit(
                        conn,
                        actor=f"{user['username']}({user['role']})",
                        action_type="RBAC越权拦截",
                        target_obj=",".join(sorted(allowed_set)),
                        before_val=user["role"],
                        after_val="403 FORBIDDEN",
                        approval_status="已拦截",
                        notes=f"当前角色「{user['role']}」无权执行此受限操作",
                    )
            except Exception:
                pass
            raise HTTPException(
                status_code=403,
                detail=f"权限不足：当前身份为「{user['role']}」，此操作仅限「{' / '.join(allowed_roles)}」执行",
            )
        return user

    return _checker
