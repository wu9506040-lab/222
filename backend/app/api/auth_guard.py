"""基于角色的细粒度权限守卫（RBAC）：严格校验 X-Platform-Token 与岗位白名单，未登录返 401、越权返 403 并记审计。"""

from __future__ import annotations

from typing import Any, Callable

import os

from fastapi import Header, HTTPException, Request

from backend.app.config import get_settings
from backend.app.db import security
from backend.app.db.connection import append_audit, db_session
import logging
_LOG = logging.getLogger(__name__)
_AUDIT_WRITE_FAILURES = 0

# 9 大岗位页面访问范围与能力说明（A14/A17：细化查看/编辑/审批/配置，补齐销售/采购/仓管/车间/高管只读）
ROLE_ALLOWED_ROUTES: dict[str, list[str]] = {
    "管理层": ["/", "/ops", "/demand", "/sop", "/mps", "/aps", "/inventory", "/execution", "/decisions", "/workspace", "/review", "/config", "/governance", "/v2", "/v2/config"],
    "需求计划员": ["/", "/ops", "/demand", "/sop", "/mps", "/aps", "/inventory", "/decisions", "/workspace", "/review", "/config", "/governance", "/v2", "/v2/config"],
    "排程主管": ["/", "/ops", "/demand", "/sop", "/mps", "/aps", "/inventory", "/execution", "/decisions", "/workspace", "/review", "/governance", "/v2", "/v2/config"],
    "数据管理员": ["/", "/ops", "/inventory", "/decisions", "/workspace", "/review", "/config", "/governance", "/v2", "/v2/config"],
    "销售专员": ["/", "/demand", "/execution", "/decisions", "/workspace", "/review", "/v2", "/v2/config"],
    "采购专员": ["/", "/sop", "/inventory", "/execution", "/decisions", "/workspace", "/review", "/v2", "/v2/config"],
    "仓库管理员": ["/", "/inventory", "/execution", "/decisions", "/workspace", "/review", "/v2", "/v2/config"],
    "车间班长": ["/", "/aps", "/execution", "/decisions", "/workspace", "/review", "/v2", "/v2/config"],
    "高管只读": ["/", "/demand", "/sop", "/mps", "/aps", "/inventory", "/execution", "/decisions", "/workspace", "/review", "/v2", "/v2/config"],
}

# 统一业务域写操作角色矩阵（杜绝裸奔接口与散落硬编码角色名）
ROLE_ADMIN: tuple[str, ...] = ("管理层",)
ROLE_DEMAND_WRITE: tuple[str, ...] = ("管理层", "需求计划员")
ROLE_SOP_WRITE: tuple[str, ...] = ("管理层", "需求计划员", "排程主管")
ROLE_APS_WRITE: tuple[str, ...] = ("管理层", "排程主管")
ROLE_EXEC_WRITE: tuple[str, ...] = ("管理层", "排程主管")
ROLE_SALES_WRITE: tuple[str, ...] = ("管理层", "需求计划员", "销售专员")
ROLE_PROCUREMENT_WRITE: tuple[str, ...] = ("管理层", "数据管理员", "采购专员")
ROLE_WAREHOUSE_WRITE: tuple[str, ...] = ("管理层", "排程主管", "仓库管理员")
ROLE_SHOPFLOOR_WRITE: tuple[str, ...] = ("管理层", "排程主管", "车间班长")
ROLE_DATA_WRITE: tuple[str, ...] = ("管理层", "数据管理员")
ROLE_DATA_OR_DEMAND: tuple[str, ...] = ("管理层", "数据管理员", "需求计划员")
ROLE_COLLAB_ALL: tuple[str, ...] = (
    "管理层", "需求计划员", "排程主管", "数据管理员",
    "销售专员", "采购专员", "仓库管理员", "车间班长",
)
ROLE_ALL_OPERATORS: tuple[str, ...] = ROLE_COLLAB_ALL
ROLE_ALL_AUTHENTICATED: tuple[str, ...] = (*ROLE_COLLAB_ALL, "高管只读")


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
    # 校验服务端 token_version 与账号启用状态（改密/禁用/登出后旧令牌立即失效）
    display_name = str(verified.get("display_name") or verified.get("username") or "")
    try:
        from backend.app.db.connection import get_read_connection

        with get_read_connection() as conn:
            active, current_tv = security.get_user_token_version(conn, str(verified["user_id"]))
            if not active:
                raise HTTPException(status_code=401, detail="账号已被禁用，会话已失效")
            tok_tv = int(verified.get("token_version", 1))
            if tok_tv < current_tv:
                raise HTTPException(status_code=401, detail="会话令牌已被吊销（改密或登出），请重新登录")
            try:
                dn_row = conn.execute(
                    "SELECT display_name FROM local_users WHERE user_id = ?",
                    (str(verified["user_id"]),),
                ).fetchone()
                if dn_row and dn_row["display_name"]:
                    display_name = str(dn_row["display_name"])
            except Exception as _dn_exc:
                _LOG.debug("display_name lookup skipped: %s", _dn_exc)
    except HTTPException:
        raise
    except Exception as _exc:
        _LOG.debug("token_version db check skipped: %s", _exc)
    role = str(verified["role"])
    return {
        **verified,
        "display_name": display_name,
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


def resolve_v2_read_user(
    x_platform_token: str | None = Header(default=None),
    authorization: str | None = Header(default=None),
) -> dict[str, Any] | None:
    """v2 读接口身份解析：生产态强制登录；开发态只要携带令牌也严格验签，便于多租户隔离测试。"""
    if get_settings().platform_env == "production" or (x_platform_token or authorization):
        return require_authenticated(x_platform_token=x_platform_token, authorization=authorization)
    return None


def bound_tenant_id(user: dict[str, Any] | None) -> str | None:
    """返回令牌绑定的业务租户；default/*/空表示平台级全局身份（仅用于本地初始化/超管上下文）。"""
    if not user:
        return None
    raw = str(user.get("tenant_id") or "").strip()
    if not raw or raw.lower() in ("default", "*", "platform", "global"):
        return None
    return raw


def assert_tenant_access(user: dict[str, Any] | None, tenant_id: str | None) -> None:
    """多租户越权硬门禁：令牌绑定租户与请求租户不一致时直接 403，禁止跨租户读写。"""
    bound = bound_tenant_id(user)
    if not bound:
        return
    requested = str(tenant_id or "").strip()
    if requested != bound:
        raise HTTPException(
            status_code=403,
            detail=f"无权访问租户「{requested or '-'}」：当前登录身份仅绑定租户「{bound}」",
        )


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
            except Exception as _exc:
                global _AUDIT_WRITE_FAILURES
                _AUDIT_WRITE_FAILURES += 1
                _LOG.warning(
                    "RBAC 越权拦截审计落库失败 (count=%d, user_id=%s, role=%s): %s",
                    _AUDIT_WRITE_FAILURES,
                    user.get("user_id", ""),
                    user.get("role", ""),
                    _exc,
                )
            raise HTTPException(
                status_code=403,
                detail=f"权限不足：当前身份为「{user['role']}」，此操作仅限「{' / '.join(allowed_roles)}」执行",
            )
        return user

    return _checker


# 公开接口白名单（仅登录、演示角色切换与健康探针免全局鉴权；其余 /api/v1/* 生产态全部强制登录）
PUBLIC_API_PATHS: frozenset[str] = frozenset({
    "/api/v1/health",
    "/api/v1/auth/login",
    "/api/v1/auth/switch",
})


def trusted_actor_name(user: dict[str, Any] | None) -> str:
    """从已验签会话令牌提取可信审计操作人，服务端强制忽略前端请求体传入的 body.actor（P0 #074）。"""
    if not user:
        return "system"
    dname = str(user.get("display_name") or "").strip()
    uname = str(user.get("username") or "").strip()
    role = str(user.get("role") or "").strip()
    if dname and uname and dname != uname:
        return f"{dname}({uname})"
    if uname and role:
        return f"{uname}({role})"
    return dname or uname or role or "system"


def require_global_api_auth(
    request: Request,
    x_platform_token: str | None = Header(default=None),
    authorization: str | None = Header(default=None),
) -> dict[str, Any] | None:
    """全局 /api/v1 默认鉴权门禁（P0 #072）：
    生产环境（PLATFORM_ENV=production）或显式开启 AUTH_ENFORCE_READ=1 时，
    除显式公开白名单外的所有只读与写接口均强制校验会话令牌（未登录返 401）。
    """
    path = request.url.path.rstrip("/") or "/"
    if path in PUBLIC_API_PATHS:
        return None
    if request.method == "GET" and path.startswith("/api/v1/executive/share/"):
        return None
    settings = get_settings()
    enforce = settings.platform_env == "production" or os.getenv("AUTH_ENFORCE_READ", "").strip().lower() in (
        "1",
        "true",
        "yes",
        "on",
    )
    if not enforce:
        return None
    return require_authenticated(x_platform_token=x_platform_token, authorization=authorization)
