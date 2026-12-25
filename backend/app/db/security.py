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
    except Exception:
        return ""


DEFAULT_TOKEN_TTL_SEC = 86400  # 24 小时会话有效期


def issue_session_token(user_id: str, username: str, role: str, *, ttl_sec: int = DEFAULT_TOKEN_TTL_SEC) -> str:
    exp_ts = int(time.time()) + max(60, int(ttl_sec))
    payload = f"{user_id}|{username}|{role}|{exp_ts}"
    sig = hmac.new(_get_master_key(), payload.encode("utf-8"), hashlib.sha256).hexdigest()[:24]
    raw = f"{payload}|{sig}".encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii")


def verify_session_token(token: str) -> dict[str, str] | None:
    try:
        decoded = base64.urlsafe_b64decode(token.encode("ascii")).decode("utf-8")
        parts = decoded.split("|")
        if len(parts) == 5:
            uid, uname, role, exp_str, sig = parts
            if int(exp_str) < int(time.time()):
                return None
            expected = hmac.new(_get_master_key(), f"{uid}|{uname}|{role}|{exp_str}".encode("utf-8"), hashlib.sha256).hexdigest()[:24]
            if not hmac.compare_digest(sig, expected):
                return None
            return {"user_id": uid, "username": uname, "role": role}
        # 向后兼容旧版 4 段 Token
        if len(parts) == 4:
            uid, uname, role, sig = parts
            expected = hmac.new(_get_master_key(), f"{uid}|{uname}|{role}".encode("utf-8"), hashlib.sha256).hexdigest()[:24]
            if not hmac.compare_digest(sig, expected):
                return None
            return {"user_id": uid, "username": uname, "role": role}
        return None
    except Exception:
        return None


ROLE_ALLOWED_ROUTES: dict[str, list[str]] = {
    "管理层": ["/", "/ops", "/demand", "/sop", "/aps", "/execution", "/config", "/governance"],
    "需求计划员": ["/", "/ops", "/demand", "/sop", "/config", "/governance"],
    "排程主管": ["/", "/ops", "/sop", "/aps", "/execution", "/governance"],
    "数据管理员": ["/", "/ops", "/config", "/demand", "/governance"],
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
        # 生产环境严禁 local-auth 明文默认密码分支（WP-D8）
        if get_settings().platform_env == "production":
            return False
        return password in ("123456", "admin123", "local-auth")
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
        cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(local_users)").fetchall()}
        return "must_change_password" in cols
    except Exception:
        return False


def list_local_users(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    sel_extra = ", COALESCE(must_change_password, 0) AS must_change_password" if _user_has_must_change_col(conn) else ", 0 AS must_change_password"
    rows = conn.execute(
        f"SELECT user_id, username, display_name, role, is_active, created_at{sel_extra} FROM local_users WHERE is_active = 1 ORDER BY user_id"
    ).fetchall()
    return [{**dict(r), "allowed_routes": ROLE_ALLOWED_ROUTES.get(str(r["role"]), ["/"])} for r in rows]


def create_local_user(
    conn: sqlite3.Connection,
    *,
    username: str,
    password: str,
    display_name: str,
    role: str = "需求计划员",
    must_change_password: bool = True,
    actor: str = "管理层",
) -> dict[str, Any]:
    uname = username.strip()
    if not uname or len(password or "") < 6:
        raise ValueError("用户名不能为空且密码长度至少 6 位")
    if role not in ROLE_ALLOWED_ROUTES:
        raise ValueError(f"不支持的角色：{role}")
    if conn.execute("SELECT 1 FROM local_users WHERE username = ?", (uname,)).fetchone():
        raise ValueError(f"账号「{uname}」已存在")
    uid = f"U-{secrets.token_hex(4).upper()}"
    pw_hash = hash_password(password)
    ts = time.strftime("%Y-%m-%d %H:%M:%S")
    if _user_has_must_change_col(conn):
        conn.execute(
            "INSERT INTO local_users (user_id, username, display_name, role, password_hash, is_active, must_change_password, created_at) VALUES (?,?,?,?,?,1,?,?)",
            (uid, uname, display_name.strip() or uname, role, pw_hash, 1 if must_change_password else 0, ts),
        )
    else:
        conn.execute(
            "INSERT INTO local_users (user_id, username, display_name, role, password_hash, is_active, created_at) VALUES (?,?,?,?,?,1,?)",
            (uid, uname, display_name.strip() or uname, role, pw_hash, ts),
        )
    append_audit(conn, actor=actor, action_type="新增用户账号", target_obj=uname, before_val="", after_val=f"role={role}", approval_status="已生效", notes="WP-D8 用户管理")
    return {"user_id": uid, "username": uname, "display_name": display_name.strip() or uname, "role": role, "must_change_password": bool(must_change_password)}


def update_local_user(
    conn: sqlite3.Connection,
    user_id: str,
    *,
    display_name: str | None = None,
    role: str | None = None,
    is_active: bool | None = None,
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
    conn.execute(
        "UPDATE local_users SET display_name = ?, role = ?, is_active = ? WHERE user_id = ?",
        (new_name, new_role, new_active, user_id),
    )
    append_audit(conn, actor=actor, action_type="修改用户账号", target_obj=user_id, before_val=str(row["role"]), after_val=f"role={new_role} active={new_active}", approval_status="已生效", notes="WP-D8 用户管理")
    return {"user_id": user_id, "username": str(row["username"]), "display_name": new_name, "role": new_role, "is_active": bool(new_active)}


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
    if len(new_password or "") < 6:
        raise ValueError("新密码长度至少 6 位")
    row = conn.execute("SELECT user_id, username, password_hash FROM local_users WHERE username = ? AND is_active = 1", (username.strip(),)).fetchone()
    if not row or not verify_password(old_password, str(row["password_hash"] or "")):
        raise ValueError("原密码校验失败")
    new_hash = hash_password(new_password)
    if _user_has_must_change_col(conn):
        conn.execute("UPDATE local_users SET password_hash = ?, must_change_password = 0 WHERE user_id = ?", (new_hash, str(row["user_id"])))
    else:
        conn.execute("UPDATE local_users SET password_hash = ? WHERE user_id = ?", (new_hash, str(row["user_id"])))
    append_audit(conn, actor=actor, action_type="修改用户密码", target_obj=username.strip(), before_val="***", after_val="pbkdf2_v2", approval_status="已生效", notes="WP-D8 首登/自助改密")
    return {"changed": True, "username": username.strip(), "must_change_password": False}


def login_local_user(conn: sqlite3.Connection, *, username: str, password: str) -> dict[str, Any]:
    sel_extra = ", COALESCE(must_change_password, 0) AS must_change_password" if _user_has_must_change_col(conn) else ", 0 AS must_change_password"
    row = conn.execute(
        f"SELECT user_id, username, display_name, role, password_hash{sel_extra} FROM local_users WHERE username = ? AND is_active = 1",
        (username.strip(),),
    ).fetchone()
    if row is None or not verify_password(password, str(row["password_hash"] or "")):
        raise ValueError("账号或密码错误")
    role = str(row["role"])
    token = issue_session_token(str(row["user_id"]), str(row["username"]), role)
    append_audit(
        conn,
        actor=str(row["display_name"]),
        action_type="用户密码登录",
        target_obj=f"{row['display_name']} ({role})",
        before_val="",
        after_val=f"role={role}",
        approval_status="已生效",
        notes="标准 RBAC 会话登录",
    )
    return {
        "user_id": str(row["user_id"]),
        "username": str(row["username"]),
        "display_name": str(row["display_name"]),
        "role": role,
        "must_change_password": bool(row["must_change_password"]),
        "allowed_routes": ROLE_ALLOWED_ROUTES.get(role, ["/"]),
        "token": token,
    }


def switch_local_user(conn: sqlite3.Connection, *, username: str) -> dict[str, Any]:
    row = conn.execute(
        "SELECT user_id, username, display_name, role FROM local_users WHERE username = ? AND is_active = 1",
        (username.strip(),),
    ).fetchone()
    if row is None:
        raise ValueError(f"未找到有效本地账号：{username}")
    role = str(row["role"])
    token = issue_session_token(str(row["user_id"]), str(row["username"]), role)
    append_audit(
        conn,
        actor=str(row["display_name"]),
        action_type="切换本地角色会话",
        target_obj=f"{row['display_name']} ({role})",
        before_val="",
        after_val=f"role={role}",
        approval_status="已生效",
        notes="轻量化多角色视角切换",
    )
    return {
        "user_id": str(row["user_id"]),
        "username": str(row["username"]),
        "display_name": str(row["display_name"]),
        "role": role,
        "allowed_routes": ROLE_ALLOWED_ROUTES.get(role, ["/"]),
        "token": token,
    }
