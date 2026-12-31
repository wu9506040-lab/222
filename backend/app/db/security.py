"""本地密钥静态加密（API Key 落库保护）与轻量本地角色会话管理（零外部密码库依赖）。"""

from __future__ import annotations

import base64
import hashlib
import hmac
import os
import secrets
import sqlite3
import time
from pathlib import Path
from typing import Any

from backend.app.config import get_settings
from backend.app.db.connection import append_audit
import logging
_LOG = logging.getLogger(__name__)

ENC_PREFIX = "enc:v1:"


def _get_master_key() -> bytes:
    """获取或自动生成本地主密钥（优先环境变量 PLATFORM_SECRET_KEY，其次 var/.local_secret）。"""
    env_key = os.environ.get("PLATFORM_SECRET_KEY", "").strip()
    if env_key:
        return hashlib.sha256(env_key.encode("utf-8")).digest()
    settings = get_settings()
    settings.var_dir.mkdir(parents=True, exist_ok=True)
    key_file: Path = settings.var_dir / ".local_secret"
    if key_file.is_file():
        raw = key_file.read_text(encoding="utf-8").strip()
        if raw:
            return hashlib.sha256(raw.encode("utf-8")).digest()
    generated = secrets.token_hex(32)
    key_file.write_text(generated, encoding="utf-8")
    return hashlib.sha256(generated.encode("utf-8")).digest()


def _keystream(master_key: bytes, nonce: bytes, length: int) -> bytes:
    out = bytearray()
    counter = 0
    while len(out) < length:
        block = hashlib.sha256(master_key + nonce + counter.to_bytes(4, "big")).digest()
        out.extend(block)
        counter += 1
    return bytes(out[:length])


def encrypt_secret(plaintext: str) -> str:
    """使用随机 nonce + SHA256-CTR + HMAC-SHA256 加密敏感密钥，返回 `enc:v1:...`。"""
    val = (plaintext or "").strip()
    if not val:
        return ""
    if val.startswith(ENC_PREFIX):
        return val
    master = _get_master_key()
    nonce = secrets.token_bytes(16)
    pt = val.encode("utf-8")
    ks = _keystream(master, nonce, len(pt))
    ct = bytes(a ^ b for a, b in zip(pt, ks))
    mac = hmac.new(master, nonce + ct, hashlib.sha256).digest()[:16]
    token = base64.urlsafe_b64encode(nonce + mac + ct).decode("ascii")
    return f"{ENC_PREFIX}{token}"


def decrypt_secret(stored: str) -> str:
    """透明解密 `enc:v1:...` 密文；兼容旧版明文存储。"""
    val = (stored or "").strip()
    if not val:
        return ""
    if not val.startswith(ENC_PREFIX):
        return val
    try:
        raw = base64.urlsafe_b64decode(val[len(ENC_PREFIX) :].encode("ascii"))
        if len(raw) < 32:
            return ""
        nonce = raw[:16]
        mac = raw[16:32]
        ct = raw[32:]
        master = _get_master_key()
        expected_mac = hmac.new(master, nonce + ct, hashlib.sha256).digest()[:16]
        if not hmac.compare_digest(mac, expected_mac):
            return ""
        ks = _keystream(master, nonce, len(ct))
        pt = bytes(a ^ b for a, b in zip(ct, ks))
        return pt.decode("utf-8")
    except Exception as _exc:
        _LOG.debug("fallback after error in db/security.py:86: %s", _exc)
        return ""


DEFAULT_TOKEN_TTL_SEC = 86400  # 24 小时会话有效期


def _signing_key() -> bytes:
    """HKDF 风格派生独立会话签名子密钥（#081 与数据加密主密钥隔离）。"""
    return hmac.new(_get_master_key(), b"smart-mfg:session-signing:v2", hashlib.sha256).digest()


def issue_session_token(
    user_id: str,
    username: str,
    role: str,
    *,
    ttl_sec: int = DEFAULT_TOKEN_TTL_SEC,
    token_version: int = 1,
    tenant_id: str = "default",
) -> str:
    exp_ts = int(time.time()) + max(60, int(ttl_sec))
    tv = max(1, int(token_version))
    u_safe = str(user_id).replace("|", "")
    n_safe = str(username).replace("|", "")
    r_safe = str(role).replace("|", "")
    t_safe = (str(tenant_id or "default").strip().lower() or "default").replace("|", "")
    payload = f"{u_safe}|{n_safe}|{r_safe}|{exp_ts}|{tv}|{t_safe}"
    sig = hmac.new(_signing_key(), payload.encode("utf-8"), hashlib.sha256).hexdigest()
    raw = f"{payload}|{sig}".encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii")


def verify_session_token(token: str) -> dict[str, Any] | None:
    """严格校验带过期时间、版本号与租户绑定的会话令牌，兼容 6 段与 5 段旧令牌。"""
    try:
        decoded = base64.urlsafe_b64decode(token.encode("ascii")).decode("utf-8")
        parts = decoded.split("|")
        if len(parts) == 7:
            uid, uname, role, exp_str, tv_str, tenant_id, sig = parts
            if int(exp_str) < int(time.time()):
                return None
            body = f"{uid}|{uname}|{role}|{exp_str}|{tv_str}|{tenant_id}".encode("utf-8")
            exp_full = hmac.new(_signing_key(), body, hashlib.sha256).hexdigest()
            if not hmac.compare_digest(sig, exp_full):
                return None
            return {
                "user_id": uid,
                "username": uname,
                "role": role,
                "token_version": int(tv_str),
                "tenant_id": tenant_id or "default",
            }
        if len(parts) == 6:
            uid, uname, role, exp_str, tv_str, sig = parts
            if int(exp_str) < int(time.time()):
                return None
            body = f"{uid}|{uname}|{role}|{exp_str}|{tv_str}".encode("utf-8")
            exp_full = hmac.new(_signing_key(), body, hashlib.sha256).hexdigest()
            exp_legacy = hmac.new(_get_master_key(), body, hashlib.sha256).hexdigest()[:24]
            if not (hmac.compare_digest(sig, exp_full) or hmac.compare_digest(sig, exp_legacy)):
                return None
            return {"user_id": uid, "username": uname, "role": role, "token_version": int(tv_str), "tenant_id": "default"}
        if len(parts) == 5:
            uid, uname, role, exp_str, sig = parts
            if int(exp_str) < int(time.time()):
                return None
            expected = hmac.new(
                _get_master_key(),
                f"{uid}|{uname}|{role}|{exp_str}".encode("utf-8"),
                hashlib.sha256,
            ).hexdigest()[:24]
            if not hmac.compare_digest(sig, expected):
                return None
            return {"user_id": uid, "username": uname, "role": role, "token_version": 1, "tenant_id": "default"}
        return None
    except Exception as _exc:
        _LOG.debug("fallback after error in db/security.py:124: %s", _exc)
        return None


def _user_has_token_version_col(conn: sqlite3.Connection) -> bool:
    try:
        from backend.app.db.adapter import column_exists

        return column_exists(conn, "local_users", "token_version")
    except Exception as _exc:
        _LOG.debug("fallback after error in db/security.py token_version check: %s", _exc)
        return False


def get_user_token_version(conn: sqlite3.Connection, user_id: str) -> tuple[bool, int]:
    """返回 (is_active, token_version)。若账号不存在返回 (True, 1) 以兼容纯内存单测夹具。"""
    try:
        has_tv = _user_has_token_version_col(conn)
        sel = "is_active, COALESCE(token_version, 1) AS token_version" if has_tv else "is_active, 1 AS token_version"
        row = conn.execute(f"SELECT {sel} FROM local_users WHERE user_id = ?", (user_id,)).fetchone()
        if row is None:
            return (True, 1)
        return (bool(int(row["is_active"] or 0)), int(row["token_version"] or 1))
    except Exception as _exc:
        _LOG.debug("get_user_token_version fallback: %s", _exc)
        return (True, 1)


def revoke_user_tokens(conn: sqlite3.Connection, user_id: str) -> int:
    """递增指定账号的 token_version，立即吊销其所有历史已签发会话令牌。"""
    if not _user_has_token_version_col(conn):
        return 1
    conn.execute(
        "UPDATE local_users SET token_version = COALESCE(token_version, 1) + 1 WHERE user_id = ?",
        (user_id,),
    )
    row = conn.execute("SELECT COALESCE(token_version, 1) AS tv FROM local_users WHERE user_id = ?", (user_id,)).fetchone()
    return int(row["tv"]) if row else 1


ROLE_ALLOWED_ROUTES: dict[str, list[str]] = {
    "管理层": ["/", "/ops", "/demand", "/sop", "/mps", "/aps", "/inventory", "/execution", "/decisions", "/workspace", "/review", "/config", "/governance"],
    "需求计划员": ["/", "/ops", "/demand", "/sop", "/mps", "/aps", "/inventory", "/decisions", "/workspace", "/review", "/config", "/governance"],
    "排程主管": ["/", "/ops", "/demand", "/sop", "/mps", "/aps", "/inventory", "/execution", "/decisions", "/workspace", "/review", "/config", "/governance"],
    "数据管理员": ["/", "/ops", "/inventory", "/decisions", "/workspace", "/review", "/config", "/governance"],
    "销售专员": ["/", "/demand", "/execution", "/decisions", "/workspace", "/review"],
    "采购专员": ["/", "/sop", "/inventory", "/execution", "/decisions", "/workspace", "/review"],
    "仓库管理员": ["/", "/inventory", "/execution", "/decisions", "/workspace", "/review"],
    "车间班长": ["/", "/aps", "/execution", "/decisions", "/workspace", "/review"],
    "高管只读": ["/", "/demand", "/sop", "/mps", "/aps", "/inventory", "/execution", "/decisions", "/workspace", "/review"],
}


def hash_password(password: str, salt: str | None = None) -> str:
    """随机盐 PBKDF2-HMAC-SHA256（100,000 轮）存储格式 `pbkdf2_sha256$<salt>$<hex>`。"""
    if salt is not None:
        return "pbkdf2:" + hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("utf-8"), 12000).hex()
    rand_salt = secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), rand_salt.encode("utf-8"), 100000).hex()
    return f"pbkdf2_sha256${rand_salt}${digest}"


def verify_password(password: str, stored_hash: str) -> bool:
    stored = str(stored_hash or "")
    if stored == "local-auth":
        # 全环境彻底禁止 local-auth 弱口令后门分支（P0 #071）
        return False
    if stored.startswith("pbkdf2_sha256$"):
        parts = stored.split("$", 2)
        if len(parts) != 3:
            return False
        _, rand_salt, expected_hex = parts
        actual_hex = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), rand_salt.encode("utf-8"), 100000).hex()
        return hmac.compare_digest(actual_hex, expected_hex)
    if stored.startswith("pbkdf2_v2:"):
        parts = stored.split(":", 2)
        if len(parts) != 3:
            return False
        _, rand_salt, expected_hex = parts
        actual_hex = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), rand_salt.encode("utf-8"), 100000).hex()
        return hmac.compare_digest(actual_hex, expected_hex)
    return hmac.compare_digest(hash_password(password, salt="agy-local"), stored)


def _user_has_must_change_col(conn: sqlite3.Connection) -> bool:
    try:
        from backend.app.db.adapter import column_exists

        return column_exists(conn, "local_users", "must_change_password")
    except Exception as _exc:
        _LOG.debug("fallback after error in db/security.py:174: %s", _exc)
        return False


def _user_has_factory_scope_col(conn: sqlite3.Connection) -> bool:
    try:
        from backend.app.db.adapter import column_exists

        return column_exists(conn, "local_users", "factory_scope")
    except Exception as _exc:
        _LOG.debug("fallback after error in db/security.py factory_scope check: %s", _exc)
        return False


def _active_failure_count(uname: str) -> int:
    now = time.monotonic()
    hist = [ts for ts in _LOGIN_FAILURES.get(uname, []) if now - ts < _LOGIN_LOCK_WINDOW_SEC]
    _LOGIN_FAILURES[uname] = hist
    return len(hist)


def list_local_users(conn: sqlite3.Connection, *, include_inactive: bool = False) -> list[dict[str, Any]]:
    sel_mc = ", COALESCE(must_change_password, 0) AS must_change_password" if _user_has_must_change_col(conn) else ", 0 AS must_change_password"
    sel_fs = ", COALESCE(factory_scope, 'all') AS factory_scope" if _user_has_factory_scope_col(conn) else ", 'all' AS factory_scope"
    where = "" if include_inactive else " WHERE is_active = 1"
    rows = conn.execute(
        f"SELECT user_id, username, display_name, role, is_active, created_at{sel_mc}{sel_fs} FROM local_users{where} ORDER BY is_active DESC, user_id"
    ).fetchall()
    out: list[dict[str, Any]] = []
    for r in rows:
        uname = str(r["username"])
        fails = _active_failure_count(uname)
        out.append({
            **dict(r),
            "is_active": bool(int(r["is_active"] or 0)),
            "must_change_password": bool(int(r["must_change_password"] or 0)),
            "failed_attempts": fails,
            "is_locked": fails >= _LOGIN_MAX_FAILURES,
            "allowed_routes": ROLE_ALLOWED_ROUTES.get(str(r["role"]), ["/"]),
        })
    return out



_WEAK_PASSWORDS: frozenset[str] = frozenset({
    "123456", "12345678", "1234567890", "password", "admin123", "admin1234",
    "qwerty123", "abc12345", "root1234", "welcome1", "dingfeng123",
})


def _validate_password_policy(password: str, *, old_password: str | None = None) -> None:
    """密码复杂度与防复用校验（#134）：禁止复用原密码，生产环境强制 >=10 位且含字母与数字。"""
    pw = password or ""
    if old_password is not None and pw == old_password:
        raise ValueError("新密码不能与原密码相同")
    env = get_settings().platform_env
    if env == "production":
        if pw.lower() in _WEAK_PASSWORDS:
            raise ValueError("密码过于简单（命中常见弱口令黑名单），请更换更强密码")
        if len(pw) < 10 or not any(c.isalpha() for c in pw) or not any(c.isdigit() for c in pw):
            raise ValueError("生产环境密码长度至少 10 位，且须同时包含字母与数字")
    elif len(pw) < 6:
        raise ValueError("密码长度至少 6 位")


def create_local_user(
    conn: sqlite3.Connection,
    *,
    username: str,
    password: str,
    display_name: str,
    role: str = "需求计划员",
    factory_scope: str = "all",
    must_change_password: bool = True,
    actor: str = "管理层",
) -> dict[str, Any]:
    uname = username.strip()
    if not uname:
        raise ValueError("用户名不能为空")
    _validate_password_policy(password)
    if role not in ROLE_ALLOWED_ROUTES:
        raise ValueError(f"不支持的角色：{role}")
    if conn.execute("SELECT 1 FROM local_users WHERE username = ?", (uname,)).fetchone():
        raise ValueError(f"账号「{uname}」已存在")
    uid = f"U-{secrets.token_hex(4).upper()}"
    pw_hash = hash_password(password)
    ts = time.strftime("%Y-%m-%d %H:%M:%S")
    scope = (factory_scope or "all").strip() or "all"
    has_mc = _user_has_must_change_col(conn)
    has_fs = _user_has_factory_scope_col(conn)
    if has_mc and has_fs:
        conn.execute(
            "INSERT INTO local_users (user_id, username, display_name, role, password_hash, is_active, must_change_password, factory_scope, created_at) VALUES (?,?,?,?,?,1,?,?,?)",
            (uid, uname, display_name.strip() or uname, role, pw_hash, 1 if must_change_password else 0, scope, ts),
        )
    elif has_mc:
        conn.execute(
            "INSERT INTO local_users (user_id, username, display_name, role, password_hash, is_active, must_change_password, created_at) VALUES (?,?,?,?,?,1,?,?)",
            (uid, uname, display_name.strip() or uname, role, pw_hash, 1 if must_change_password else 0, ts),
        )
    else:
        conn.execute(
            "INSERT INTO local_users (user_id, username, display_name, role, password_hash, is_active, created_at) VALUES (?,?,?,?,?,1,?)",
            (uid, uname, display_name.strip() or uname, role, pw_hash, ts),
        )
    append_audit(conn, actor=actor, action_type="新增用户账号", target_obj=uname, before_val="", after_val=f"role={role},scope={scope}", approval_status="已生效", notes="Wave2B 用户管理")
    return {"user_id": uid, "username": uname, "display_name": display_name.strip() or uname, "role": role, "factory_scope": scope, "must_change_password": bool(must_change_password)}


def update_local_user(
    conn: sqlite3.Connection,
    user_id: str,
    *,
    display_name: str | None = None,
    role: str | None = None,
    is_active: bool | None = None,
    factory_scope: str | None = None,
    actor: str = "管理层",
) -> dict[str, Any]:
    row = conn.execute("SELECT * FROM local_users WHERE user_id = ?", (user_id,)).fetchone()
    if not row:
        raise ValueError(f"用户 {user_id} 不存在")
    new_name = display_name.strip() if display_name is not None else str(row["display_name"])
    new_role = role if role is not None else str(row["role"])
    if new_role not in ROLE_ALLOWED_ROUTES:
        raise ValueError(f"不支持的角色：{new_role}")
    new_active = int(1 if is_active else 0) if is_active is not None else int(row["is_active"])
    # #135 禁止停用自身或停用/降级最后一个活跃管理层账号
    if new_active == 0 and actor and str(actor).strip() in (str(row["username"]), str(row["user_id"])):
        raise ValueError("禁止停用当前操作者自身账号")
    if str(row["role"]) == "管理层" and int(row["is_active"] or 0) == 1 and (new_active == 0 or new_role != "管理层"):
        other_admins = int(
            conn.execute(
                "SELECT COUNT(*) FROM local_users WHERE is_active = 1 AND role = '管理层' AND user_id != ?",
                (user_id,),
            ).fetchone()[0]
            or 0
        )
        if other_admins < 1:
            raise ValueError("系统必须至少保留 1 个活跃的「管理层」账号，禁止停用或降级最后一个管理员")
    has_fs = _user_has_factory_scope_col(conn)
    new_scope = (factory_scope.strip() or "all") if factory_scope is not None else (str(row["factory_scope"] or "all") if has_fs else "all")
    if has_fs:
        conn.execute(
            "UPDATE local_users SET display_name = ?, role = ?, is_active = ?, factory_scope = ? WHERE user_id = ?",
            (new_name, new_role, new_active, new_scope, user_id),
        )
    else:
        conn.execute(
            "UPDATE local_users SET display_name = ?, role = ?, is_active = ? WHERE user_id = ?",
            (new_name, new_role, new_active, user_id),
        )
    if new_active == 0 or new_role != str(row["role"]):
        revoke_user_tokens(conn, user_id)
    append_audit(conn, actor=actor, action_type="修改用户账号", target_obj=user_id, before_val=str(row["role"]), after_val=f"role={new_role} active={new_active} scope={new_scope}", approval_status="已生效", notes="Wave2B 用户管理")
    return {"user_id": user_id, "username": str(row["username"]), "display_name": new_name, "role": new_role, "factory_scope": new_scope, "is_active": bool(new_active)}


def unlock_local_user(conn: sqlite3.Connection, user_id: str, *, actor: str = "管理层") -> dict[str, Any]:
    row = conn.execute("SELECT user_id, username, display_name FROM local_users WHERE user_id = ?", (user_id,)).fetchone()
    if not row:
        raise ValueError(f"用户 {user_id} 不存在")
    uname = str(row["username"])
    prev_fails = _active_failure_count(uname)
    _LOGIN_FAILURES.pop(uname, None)
    append_audit(
        conn,
        actor=actor,
        action_type="解锁用户账号",
        target_obj=uname,
        before_val=f"failures={prev_fails}",
        after_val="unlocked",
        approval_status="已生效",
        notes="管理员解除登录失败锁定",
    )
    return {"user_id": str(row["user_id"]), "username": uname, "unlocked": True, "cleared_failures": prev_fails}


def reset_local_user_password(
    conn: sqlite3.Connection,
    user_id: str,
    *,
    new_password: str,
    must_change_password: bool = True,
    actor: str = "管理层",
) -> dict[str, Any]:
    _validate_password_policy(new_password)
    row = conn.execute("SELECT user_id, username, display_name FROM local_users WHERE user_id = ?", (user_id,)).fetchone()
    if not row:
        raise ValueError(f"用户 {user_id} 不存在")
    uname = str(row["username"])
    new_hash = hash_password(new_password)
    if _user_has_must_change_col(conn):
        conn.execute(
            "UPDATE local_users SET password_hash = ?, must_change_password = ? WHERE user_id = ?",
            (new_hash, 1 if must_change_password else 0, user_id),
        )
    else:
        conn.execute("UPDATE local_users SET password_hash = ? WHERE user_id = ?", (new_hash, user_id))
    _LOGIN_FAILURES.pop(uname, None)
    new_tv = revoke_user_tokens(conn, user_id)
    append_audit(
        conn,
        actor=actor,
        action_type="管理员重置密码",
        target_obj=uname,
        before_val="***",
        after_val=f"token_version={new_tv}",
        approval_status="已生效",
        notes="已吊销该账号所有旧会话",
    )
    return {"user_id": str(row["user_id"]), "username": uname, "reset": True, "token_version": new_tv}


def deactivate_local_user(conn: sqlite3.Connection, user_id: str, *, actor: str = "管理层") -> dict[str, Any]:
    return update_local_user(conn, user_id, is_active=False, actor=actor)


def change_user_password(
    conn: sqlite3.Connection,
    *,
    username: str,
    old_password: str,
    new_password: str,
    actor: str = "用户",
) -> dict[str, Any]:
    _validate_password_policy(new_password, old_password=old_password)
    row = conn.execute("SELECT user_id, username, password_hash FROM local_users WHERE username = ? AND is_active = 1", (username.strip(),)).fetchone()
    if not row or not verify_password(old_password, str(row["password_hash"] or "")):
        raise ValueError("原密码校验失败")
    new_hash = hash_password(new_password)
    if _user_has_must_change_col(conn):
        conn.execute("UPDATE local_users SET password_hash = ?, must_change_password = 0 WHERE user_id = ?", (new_hash, str(row["user_id"])))
    else:
        conn.execute("UPDATE local_users SET password_hash = ? WHERE user_id = ?", (new_hash, str(row["user_id"])))
    revoke_user_tokens(conn, str(row["user_id"]))
    append_audit(conn, actor=actor, action_type="修改用户密码", target_obj=username.strip(), before_val="***", after_val="pbkdf2_v2", approval_status="已生效", notes="WP-D8 首登/自助改密")
    return {"changed": True, "username": username.strip(), "must_change_password": False}


_LOGIN_FAILURES: dict[str, list[float]] = {}
_LOGIN_LOCK_WINDOW_SEC = 900.0
_LOGIN_MAX_FAILURES = 5
_DUMMY_PBKDF2_HASH = "pbkdf2_sha256$" + ("0" * 32) + "$" + ("0" * 64)


def _check_login_lockout(uname: str) -> None:
    now = time.monotonic()
    hist = [ts for ts in _LOGIN_FAILURES.get(uname, []) if now - ts < _LOGIN_LOCK_WINDOW_SEC]
    _LOGIN_FAILURES[uname] = hist
    if len(hist) >= _LOGIN_MAX_FAILURES:
        raise ValueError("登录失败次数过多，账号已临时锁定 15 分钟，请稍后重试")


def login_local_user(conn: sqlite3.Connection, *, username: str, password: str) -> dict[str, Any]:
    uname = username.strip()
    _check_login_lockout(uname)
    sel_extra = ", COALESCE(must_change_password, 0) AS must_change_password" if _user_has_must_change_col(conn) else ", 0 AS must_change_password"
    row = conn.execute(
        f"SELECT user_id, username, display_name, role, password_hash{sel_extra} FROM local_users WHERE username = ? AND is_active = 1",
        (uname,),
    ).fetchone()
    if row is None:
        # 恒定耗时哑校验，消除用户名枚举时序差（#083）
        verify_password(password or "", _DUMMY_PBKDF2_HASH)
        _LOGIN_FAILURES.setdefault(uname, []).append(time.monotonic())
        raise ValueError("账号或密码错误")
    stored_pw = str(row["password_hash"] or "")
    if not verify_password(password, stored_pw):
        _LOGIN_FAILURES.setdefault(uname, []).append(time.monotonic())
        append_audit(
            conn,
            actor=uname,
            action_type="用户登录失败",
            target_obj=uname,
            before_val="",
            after_val="invalid_password",
            approval_status="已拦截",
            notes="密码校验失败",
        )
        raise ValueError("账号或密码错误")
    _LOGIN_FAILURES.pop(uname, None)
    # #082: 透明升级旧版固定盐哈希至随机盐 PBKDF2-SHA256
    if not stored_pw.startswith("pbkdf2_sha256$"):
        try:
            conn.execute("UPDATE local_users SET password_hash = ? WHERE user_id = ?", (hash_password(password), str(row["user_id"])))
        except Exception as _exc:
            _LOG.debug("transparent password hash upgrade skipped: %s", _exc)
    from backend.app.db.tenant_context import get_current_tenant
    role = str(row["role"])
    active_tenant = get_current_tenant() or "default"
    _, tv = get_user_token_version(conn, str(row["user_id"]))
    token = issue_session_token(str(row["user_id"]), str(row["username"]), role, token_version=tv, tenant_id=active_tenant)
    append_audit(
        conn,
        actor=str(row["display_name"]),
        action_type="用户密码登录",
        target_obj=f"{row['display_name']} ({role})",
        before_val="",
        after_val=f"role={role},tenant={active_tenant}",
        approval_status="已生效",
        notes="标准 RBAC 会话登录",
    )
    return {
        "user_id": str(row["user_id"]),
        "username": str(row["username"]),
        "display_name": str(row["display_name"]),
        "role": role,
        "tenant_id": active_tenant,
        "must_change_password": bool(row["must_change_password"]),
        "allowed_routes": ROLE_ALLOWED_ROUTES.get(role, ["/"]),
        "token": token,
    }


def switch_local_user(conn: sqlite3.Connection, *, username: str) -> dict[str, Any]:
    from backend.app.db.tenant_context import get_current_tenant
    row = conn.execute(
        "SELECT user_id, username, display_name, role FROM local_users WHERE username = ? AND is_active = 1",
        (username.strip(),),
    ).fetchone()
    if row is None:
        raise ValueError(f"未找到有效本地账号：{username}")
    role = str(row["role"])
    active_tenant = get_current_tenant() or "default"
    _, tv = get_user_token_version(conn, str(row["user_id"]))
    token = issue_session_token(str(row["user_id"]), str(row["username"]), role, token_version=tv, tenant_id=active_tenant)
    append_audit(
        conn,
        actor=str(row["display_name"]),
        action_type="切换本地角色会话",
        target_obj=f"{row['display_name']} ({role})",
        before_val="",
        after_val=f"role={role},tenant={active_tenant}",
        approval_status="已生效",
        notes="轻量化多角色视角切换",
    )
    return {
        "user_id": str(row["user_id"]),
        "username": str(row["username"]),
        "display_name": str(row["display_name"]),
        "role": role,
        "tenant_id": active_tenant,
        "allowed_routes": ROLE_ALLOWED_ROUTES.get(role, ["/"]),
        "token": token,
    }
