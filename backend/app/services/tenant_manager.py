"""Wave P4 多租户生命周期与隔离管理服务（Leaf Domain Service）。

- SQLite 模式：每租户独立数据库文件 `<base_dir>/tenants/<slug>.db`，使用 Online Backup API 安全克隆沙盘；
- PostgreSQL 16 模式：Schema-per-Tenant (`CREATE SCHEMA IF NOT EXISTS tenant_<slug>`)；
- 严格校验租户标识正则（防 SQL 注入与路径穿越），禁止删除默认主租户 `default`。
"""

from __future__ import annotations

import logging
import sqlite3
from pathlib import Path
from typing import Any

from backend.app.config import get_settings
from backend.app.core import industry_packs
from backend.app.db.adapter import get_dialect, is_readonly_conn, table_exists
from backend.app.db.connection import db_session, init_db, now_iso
from backend.app.db.tenant_context import (
    pg_tenant_schema_name,
    resolve_tenant_sqlite_path,
    validate_tenant_slug,
)

_LOG = logging.getLogger(__name__)


def _ensure_registry_write(conn: Any) -> None:
    if is_readonly_conn(conn):
        return
    from backend.app.db.migrations import ensure_v15_6_wave_p4_schema

    ensure_v15_6_wave_p4_schema(conn)


def _default_tenant_entry() -> dict[str, Any]:
    return {
        "tenant_slug": "default",
        "display_name": "默认主工作空间",
        "industry_pack_id": "fmcg_food",
        "tenant_type": "production",
        "parent_tenant": "",
        "status": "active",
        "is_default": True,
        "storage_label": "primary",
        "created_by": "系统",
        "created_at": "",
        "updated_at": "",
    }


def _row_to_tenant(row: Any, dialect: str) -> dict[str, Any]:
    slug = str(row["tenant_slug"])
    storage_label = pg_tenant_schema_name(slug) if dialect == "postgresql" else f"tenants/{slug}.db"
    return {
        "tenant_slug": slug,
        "display_name": str(row["display_name"]),
        "industry_pack_id": str(row["industry_pack_id"] or "discrete_mfg"),
        "tenant_type": str(row["tenant_type"] or "production"),
        "parent_tenant": str(row["parent_tenant"] or ""),
        "status": str(row["status"] or "active"),
        "is_default": False,
        "storage_label": storage_label,
        "created_by": str(row["created_by"] or "系统"),
        "created_at": str(row["created_at"] or ""),
        "updated_at": str(row["updated_at"] or ""),
    }


def list_tenants(conn: Any) -> list[dict[str, Any]]:
    """列出默认主租户及全部已注册租户（只读安全）。"""
    dialect = get_dialect(conn)
    items: list[dict[str, Any]] = [_default_tenant_entry()]
    if not table_exists(conn, "tenants_registry"):
        return items
    rows = conn.execute(
        """
        SELECT tenant_slug, display_name, industry_pack_id, tenant_type, parent_tenant,
               status, created_by, created_at, updated_at
        FROM tenants_registry
        ORDER BY created_at DESC, tenant_slug ASC
        """
    ).fetchall()
    for r in rows:
        items.append(_row_to_tenant(r, dialect))
    return items


def _resolve_valid_pack_id(conn: Any, pack_id: str) -> str:
    all_packs = industry_packs.get_all_packs(conn)
    pid = (pack_id or "").strip() or "discrete_mfg"
    if pid in all_packs:
        return pid
    return "discrete_mfg" if "discrete_mfg" in all_packs else next(iter(all_packs.keys()), pid)


def create_tenant(
    conn: Any,
    slug: str,
    display_name: str,
    industry_pack_id: str = "discrete_mfg",
    *,
    actor: str = "系统",
    base_db_path: Path | None = None,
) -> dict[str, Any]:
    """创建新租户并初始化独立存储（SQLite 独立库或 PG16 独立 Schema）。"""
    _ensure_registry_write(conn)
    clean = validate_tenant_slug(slug)
    name = (display_name or "").strip()
    if not name:
        raise ValueError("租户显示名称不能为空")

    exists = conn.execute(
        "SELECT 1 FROM tenants_registry WHERE tenant_slug = ?",
        (clean,),
    ).fetchone()
    if exists:
        raise ValueError(f"租户「{clean}」已存在")

    valid_pack = _resolve_valid_pack_id(conn, industry_pack_id)
    dialect = get_dialect(conn)
    ts = now_iso()

    if dialect == "postgresql":
        conn.execute(f"CREATE SCHEMA IF NOT EXISTS {pg_tenant_schema_name(clean)}")
    else:
        anchor_db = base_db_path if base_db_path is not None else get_settings().db_path
        t_path = resolve_tenant_sqlite_path(anchor_db, clean)
        t_path.parent.mkdir(parents=True, exist_ok=True)
        init_db(t_path)
        with db_session(t_path) as t_conn:
            try:
                industry_packs.switch_industry_pack(t_conn, valid_pack, actor=actor)
            except Exception as exc:
                _LOG.debug("tenant pack apply skipped for %s/%s: %s", clean, valid_pack, exc)

    conn.execute(
        """
        INSERT INTO tenants_registry
        (tenant_slug, display_name, industry_pack_id, tenant_type, parent_tenant, status, created_by, created_at, updated_at)
        VALUES (?, ?, ?, 'production', '', 'active', ?, ?, ?)
        """,
        (clean, name, valid_pack, actor, ts, ts),
    )
    row = conn.execute(
        """
        SELECT tenant_slug, display_name, industry_pack_id, tenant_type, parent_tenant,
               status, created_by, created_at, updated_at
        FROM tenants_registry WHERE tenant_slug = ?
        """,
        (clean,),
    ).fetchone()
    return _row_to_tenant(row, dialect)


def clone_tenant_sandbox(
    conn: Any,
    source_slug: str,
    target_slug: str,
    *,
    display_name: str = "",
    actor: str = "系统",
    base_db_path: Path | None = None,
) -> dict[str, Any]:
    """将源租户（含 default）安全克隆为独立沙盘租户。"""
    _ensure_registry_write(conn)
    src_clean = (source_slug or "").strip().lower()
    tgt_clean = validate_tenant_slug(target_slug)
    if tgt_clean == src_clean:
        raise ValueError("目标沙盘标识不能与源租户相同")

    dup = conn.execute(
        "SELECT 1 FROM tenants_registry WHERE tenant_slug = ?",
        (tgt_clean,),
    ).fetchone()
    if dup:
        raise ValueError(f"目标租户「{tgt_clean}」已存在")

    if src_clean == "default":
        src_pack = "fmcg_food"
        src_name = "默认主工作空间"
    else:
        src_clean = validate_tenant_slug(src_clean)
        src_row = conn.execute(
            "SELECT display_name, industry_pack_id FROM tenants_registry WHERE tenant_slug = ?",
            (src_clean,),
        ).fetchone()
        if not src_row:
            raise ValueError(f"源租户「{src_clean}」不存在")
        src_pack = str(src_row["industry_pack_id"] or "discrete_mfg")
        src_name = str(src_row["display_name"] or src_clean)

    dialect = get_dialect(conn)
    if dialect == "postgresql":
        conn.execute(f"CREATE SCHEMA IF NOT EXISTS {pg_tenant_schema_name(tgt_clean)}")
    else:
        anchor_db = Path(base_db_path if base_db_path is not None else get_settings().db_path).resolve()
        src_path = anchor_db if src_clean == "default" else resolve_tenant_sqlite_path(anchor_db, src_clean)
        if not src_path.is_file():
            raise ValueError(f"源租户数据库文件不存在：{src_clean}")
        tgt_path = resolve_tenant_sqlite_path(anchor_db, tgt_clean)
        tgt_path.parent.mkdir(parents=True, exist_ok=True)
        src_conn = sqlite3.connect(str(src_path), timeout=30.0)
        dst_conn = sqlite3.connect(str(tgt_path), timeout=30.0)
        try:
            src_conn.backup(dst_conn)
            dst_conn.commit()
        finally:
            dst_conn.close()
            src_conn.close()

    ts = now_iso()
    final_name = (display_name or "").strip() or f"{src_name} (沙盘)"
    conn.execute(
        """
        INSERT INTO tenants_registry
        (tenant_slug, display_name, industry_pack_id, tenant_type, parent_tenant, status, created_by, created_at, updated_at)
        VALUES (?, ?, ?, 'sandbox', ?, 'active', ?, ?, ?)
        """,
        (tgt_clean, final_name, src_pack, src_clean, actor, ts, ts),
    )
    row = conn.execute(
        """
        SELECT tenant_slug, display_name, industry_pack_id, tenant_type, parent_tenant,
               status, created_by, created_at, updated_at
        FROM tenants_registry WHERE tenant_slug = ?
        """,
        (tgt_clean,),
    ).fetchone()
    return _row_to_tenant(row, dialect)


def delete_tenant(
    conn: Any,
    slug: str,
    *,
    actor: str = "系统",
    base_db_path: Path | None = None,
) -> dict[str, Any]:
    """删除非默认租户并清理其隔离数据库文件。"""
    _ = actor
    _ensure_registry_write(conn)
    raw = (slug or "").strip().lower()
    if raw == "default":
        raise ValueError("默认主租户不可删除")
    clean = validate_tenant_slug(raw)
    row = conn.execute(
        "SELECT 1 FROM tenants_registry WHERE tenant_slug = ?",
        (clean,),
    ).fetchone()
    if not row:
        raise ValueError(f"租户「{clean}」不存在")
    conn.execute("DELETE FROM tenants_registry WHERE tenant_slug = ?", (clean,))

    dialect = get_dialect(conn)
    if dialect != "postgresql":
        anchor_db = base_db_path if base_db_path is not None else get_settings().db_path
        t_path = resolve_tenant_sqlite_path(anchor_db, clean)
        for fp in (
            t_path,
            t_path.with_name(t_path.name + "-wal"),
            t_path.with_name(t_path.name + "-shm"),
        ):
            try:
                if fp.exists():
                    fp.unlink()
            except OSError as exc:
                _LOG.warning("cleanup tenant file %s skipped: %s", fp.name, exc)
    return {"deleted": clean}


def tenant_exists_and_active(conn: Any, slug: str) -> bool:
    """只读校验租户是否已注册且处于活跃状态（未知租户返回 False，严禁落盘建空库）。"""
    raw = (slug or "").strip().lower()
    if not raw or raw == "default":
        return True
    try:
        clean = validate_tenant_slug(raw)
    except ValueError:
        return False
    if not table_exists(conn, "tenants_registry"):
        return False
    row = conn.execute(
        "SELECT status FROM tenants_registry WHERE tenant_slug = ?",
        (clean,),
    ).fetchone()
    return bool(row and str(row["status"] or "active") == "active")


def soft_delete_tenant(
    conn: Any,
    slug: str,
    *,
    confirm_slug: str = "",
    actor: str = "系统",
    base_db_path: Path | None = None,
) -> dict[str, Any]:
    """安全软删除非默认租户（A28）：强制校验确认标识 + 自动 Online Backup + 保留可恢复状态。"""
    from backend.app.db.connection import append_audit

    _ensure_registry_write(conn)
    raw = (slug or "").strip().lower()
    if raw == "default":
        raise ValueError("默认主租户不可删除")
    clean = validate_tenant_slug(raw)
    if (confirm_slug or "").strip().lower() != clean:
        raise ValueError(f"删除确认失败：请输入完整租户标识「{clean}」以确认删除")
    row = conn.execute(
        "SELECT status FROM tenants_registry WHERE tenant_slug = ?",
        (clean,),
    ).fetchone()
    if not row:
        raise ValueError(f"租户「{clean}」不存在")
    if str(row["status"] or "") == "soft_deleted":
        raise ValueError(f"租户「{clean}」已在回收站中")

    backup_name = ""
    dialect = get_dialect(conn)
    ts = now_iso()
    ts_tag = ts.replace("-", "").replace(":", "").replace(" ", "_").replace("T", "_")[:15]
    if dialect != "postgresql":
        anchor_db = Path(base_db_path if base_db_path is not None else get_settings().db_path).resolve()
        t_path = resolve_tenant_sqlite_path(anchor_db, clean)
        if t_path.is_file():
            backup_dir = t_path.parent / "_backups"
            backup_dir.mkdir(parents=True, exist_ok=True)
            backup_path = backup_dir / f"{clean}_{ts_tag}.db"
            src_conn = sqlite3.connect(str(t_path), timeout=30.0)
            dst_conn = sqlite3.connect(str(backup_path), timeout=30.0)
            try:
                src_conn.backup(dst_conn)
                dst_conn.commit()
            finally:
                dst_conn.close()
                src_conn.close()
            backup_name = backup_path.name

    conn.execute(
        "UPDATE tenants_registry SET status = 'soft_deleted', updated_at = ? WHERE tenant_slug = ?",
        (ts, clean),
    )
    append_audit(
        conn,
        actor=actor,
        action_type="软删除租户",
        target_obj=clean,
        before_val="active",
        after_val=f"soft_deleted (backup={backup_name or 'pg'})",
        approval_status="已生效",
        notes="支持通过恢复入口找回",
    )
    return {
        "deleted": clean,
        "soft_deleted": True,
        "backup_file": backup_name,
        "recoverable": True,
    }


def restore_tenant(
    conn: Any,
    slug: str,
    *,
    actor: str = "系统",
    base_db_path: Path | None = None,
) -> dict[str, Any]:
    """从回收站恢复软删除租户（若 SQLite 文件缺失则从最新备份恢复）。"""
    from backend.app.db.connection import append_audit

    _ensure_registry_write(conn)
    clean = validate_tenant_slug((slug or "").strip().lower())
    row = conn.execute(
        "SELECT status FROM tenants_registry WHERE tenant_slug = ?",
        (clean,),
    ).fetchone()
    if not row:
        raise ValueError(f"租户「{clean}」不存在")
    if str(row["status"] or "") == "active":
        return {"restored": clean, "status": "active", "already_active": True}

    dialect = get_dialect(conn)
    restored_from = ""
    if dialect != "postgresql":
        anchor_db = Path(base_db_path if base_db_path is not None else get_settings().db_path).resolve()
        t_path = resolve_tenant_sqlite_path(anchor_db, clean)
        if not t_path.is_file():
            backup_dir = t_path.parent / "_backups"
            candidates = sorted(backup_dir.glob(f"{clean}_*.db"), reverse=True) if backup_dir.is_dir() else []
            if candidates:
                src_conn = sqlite3.connect(str(candidates[0]), timeout=30.0)
                dst_conn = sqlite3.connect(str(t_path), timeout=30.0)
                try:
                    src_conn.backup(dst_conn)
                    dst_conn.commit()
                finally:
                    dst_conn.close()
                    src_conn.close()
                restored_from = candidates[0].name

    ts = now_iso()
    conn.execute(
        "UPDATE tenants_registry SET status = 'active', updated_at = ? WHERE tenant_slug = ?",
        (ts, clean),
    )
    append_audit(
        conn,
        actor=actor,
        action_type="恢复已删除租户",
        target_obj=clean,
        before_val="soft_deleted",
        after_val=f"active (restored_from={restored_from or 'existing_db'})",
        approval_status="已生效",
        notes="租户已恢复上线",
    )
    return {"restored": clean, "status": "active", "restored_from": restored_from}
