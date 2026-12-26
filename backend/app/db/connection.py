"""SQLite 数据中台连接管理：统一 WAL、RowFactory 与事务上下文。"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from backend.app.config import get_settings
from backend.app.db.adapter import get_dialect, is_pg_dsn, now_iso, open_pg_connection

SCHEMA_PATH = Path(__file__).resolve().parent / "schema.sql"
SCHEMA_PG_PATH = Path(__file__).resolve().parent / "schema_pg.sql"


def get_connection(db_path: Path | str | None = None) -> Any:
    """自动路由数据库连接：配置 DATABASE_URL=postgresql:// 时使用 PG 连接池，否则使用 SQLite WAL。"""
    settings = get_settings()
    if db_path is None and is_pg_dsn(settings.database_url):
        return open_pg_connection(settings.database_url)
    target = Path(db_path) if db_path is not None else settings.db_path
    target.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(target), timeout=30.0, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=15000")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute("PRAGMA foreign_keys=ON")
    from backend.app.db.cache import register_conn_db_key

    register_conn_db_key(conn, str(target.resolve()))
    return conn


def init_db(db_path: Path | str | None = None) -> Path:
    from backend.app.db.migrations import run_migrations

    settings = get_settings()
    target = Path(db_path) if db_path is not None else settings.db_path
    conn = get_connection(db_path)
    try:
        if get_dialect(conn) == "postgresql" and SCHEMA_PG_PATH.is_file():
            conn.executescript(SCHEMA_PG_PATH.read_text(encoding="utf-8"))
        else:
            conn.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
        run_migrations(conn)
        conn.commit()
    finally:
        conn.close()
    return target


@contextmanager
def db_session(db_path: Path | str | None = None) -> Iterator[Any]:
    from backend.app.db.cache import bump_write_version, unregister_conn_db_key

    conn = get_connection(db_path)
    before_changes = conn.total_changes
    try:
        yield conn
        conn.commit()
        if conn.total_changes > before_changes:
            bump_write_version(conn)
    except Exception:
        conn.rollback()
        raise
    finally:
        unregister_conn_db_key(conn)
        conn.close()


def get_read_connection(db_path: Path | str | None = None) -> Any:
    """物理只读数据库连接：SQLite 强制 PRAGMA query_only=ON；PG 强制只读事务。

    用于所有 GET 读接口围栏验证与正式只读查询，确保读路径绝不可能偷写业务表。
    """
    conn = get_connection(db_path)
    if get_dialect(conn) == "postgresql":
        try:
            conn.execute("SET TRANSACTION READ ONLY")
        except Exception:
            pass
    else:
        conn.execute("PRAGMA query_only=ON")
    return conn


@contextmanager
def db_cache_write_session(db_path: Path | str | None = None) -> Iterator[Any]:
    """仅写外部缓存表（如 weather_cache）的轻量事务：提交但不递增全局业务写版本号，避免清光全站读缓存。"""
    from backend.app.db.cache import unregister_conn_db_key

    conn = get_connection(db_path)
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        unregister_conn_db_key(conn)
        conn.close()


@contextmanager
def db_read_session(db_path: Path | str | None = None) -> Iterator[Any]:
    from backend.app.db.cache import unregister_conn_db_key

    conn = get_read_connection(db_path)
    try:
        yield conn
    finally:
        unregister_conn_db_key(conn)
        conn.close()


def get_as_of_date(conn: Any, fallback: str | None = None) -> str:
    """全站唯一计划基准日读取函数：优先读 enterprise_config.as_of_date（带版本号轻量缓存），其次环境变量/今日。"""
    from backend.app.db.cache import cached_fast

    def _load() -> str:
        try:
            row = conn.execute("SELECT as_of_date FROM enterprise_config WHERE id = 1").fetchone()
            if row and str(row["as_of_date"] or "").strip():
                return str(row["as_of_date"])[:10]
        except Exception:
            pass
        return ""

    found = cached_fast(conn, "as_of_date", (), _load)
    if found:
        return found
    if fallback:
        return str(fallback)[:10]
    env_d = get_settings().default_as_of_date
    if env_d:
        return env_d
    return date.today().isoformat()


def resolve_plan_week_start(conn: Any) -> date:
    """全站唯一计划周起始日（周一）解析：基于 get_as_of_date 计算，解析失败回退今日所在周一。"""
    raw = get_as_of_date(conn)
    try:
        d = date.fromisoformat(str(raw)[:10])
    except ValueError:
        d = date.today()
    return d - timedelta(days=d.weekday())


def is_seeded(conn: sqlite3.Connection) -> bool:
    row = conn.execute("SELECT COUNT(*) AS cnt FROM skus").fetchone()
    return bool(row and int(row["cnt"]) > 0)


def append_audit(
    conn: sqlite3.Connection,
    *,
    actor: str,
    action_type: str,
    target_obj: str,
    before_val: str = "",
    after_val: str = "",
    approval_status: str = "已生效",
    notes: str = "",
) -> None:
    conn.execute(
        """
        INSERT INTO audit_logs (logged_at, actor, action_type, target_obj, before_val, after_val, approval_status, notes)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (now_iso(), actor, action_type, target_obj, before_val, after_val, approval_status, notes),
    )
