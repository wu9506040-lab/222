"""PostgreSQL + SQLite 双引擎数据库适配层：透明方言转译、连接池管理与统一 Connection 契约。"""

from __future__ import annotations

import logging

import contextlib
import re
import sqlite3
import threading
import uuid
import zlib

_logger = logging.getLogger(__name__)
from collections.abc import Iterator
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

_CN_TZ = timezone(timedelta(hours=8))


def now_iso() -> str:
    return datetime.now(_CN_TZ).strftime("%Y-%m-%d %H:%M:%S")

_PG_POOL_LOCK = threading.Lock()
_PG_POOLS: dict[str, Any] = {}
_SCHEMA_META_CACHE: dict[str, dict[str, Any]] | None = None


def is_pg_dsn(dsn: str | None) -> bool:
    s = (dsn or "").strip().lower()
    return s.startswith("postgresql://") or s.startswith("postgres://")


def get_dialect(conn: Any) -> str:
    return getattr(conn, "dialect", "sqlite")


def list_tables(conn: Any) -> list[str]:
    """跨方言列出当前库所有业务表名（PostgreSQL 查 information_schema.tables，SQLite 查 sqlite_master）。"""
    if get_dialect(conn) == "postgresql":
        rows = conn.execute(
            "SELECT table_name AS name FROM information_schema.tables "
            "WHERE table_schema = 'public' AND table_type = 'BASE TABLE' ORDER BY table_name"
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
        ).fetchall()
    return [str(r["name"] if isinstance(r, dict) or hasattr(r, "keys") else r[0]) for r in rows]


def table_exists(conn: Any, table_name: str) -> bool:
    """跨方言判断指定表是否存在（PostgreSQL 查 information_schema.tables，SQLite 查 sqlite_master）。"""
    tbl = (table_name or "").strip()
    if not tbl:
        return False
    if get_dialect(conn) == "postgresql":
        row = conn.execute(
            "SELECT 1 FROM information_schema.tables WHERE table_schema = 'public' AND table_name = ?",
            (tbl.lower(),),
        ).fetchone()
    else:
        row = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name = ?",
            (tbl,),
        ).fetchone()
    return row is not None


def table_columns(conn: Any, table_name: str) -> list[str]:
    """跨方言列出指定表的全部列名。"""
    tbl = (table_name or "").strip()
    if not tbl or not re.match(r"^[a-zA-Z_][a-zA-Z0-9_]*$", tbl):
        return []
    if get_dialect(conn) == "postgresql":
        rows = conn.execute(
            "SELECT column_name AS name FROM information_schema.columns "
            "WHERE table_schema = 'public' AND table_name = ? ORDER BY ordinal_position",
            (tbl.lower(),),
        ).fetchall()
    else:
        rows = conn.execute(f"PRAGMA table_info({tbl})").fetchall()
    return [str(r["name"] if isinstance(r, dict) or hasattr(r, "keys") else r[1]) for r in rows]


def column_exists(conn: Any, table_name: str, col_name: str) -> bool:
    """跨方言判断指定表是否包含指定列。"""
    target = (col_name or "").strip().lower()
    if not target:
        return False
    return any(c.lower() == target for c in table_columns(conn, table_name))


def _load_schema_table_meta() -> dict[str, dict[str, Any]]:
    """从 schema.sql 解析每张表的有序字段与冲突主键/唯一键，用于将 INSERT OR REPLACE 精准转译为 PG ON CONFLICT DO UPDATE。"""
    global _SCHEMA_META_CACHE
    if _SCHEMA_META_CACHE is not None:
        return _SCHEMA_META_CACHE

    schema_path = Path(__file__).resolve().parent / "schema.sql"
    meta: dict[str, dict[str, Any]] = {}
    if not schema_path.is_file():
        _SCHEMA_META_CACHE = meta
        return meta

    text = schema_path.read_text(encoding="utf-8")
    for m in re.finditer(
        r"CREATE\s+TABLE\s+IF\s+NOT\s+EXISTS\s+([a-zA-Z0-9_]+)\s*\((.*?)\);",
        text,
        re.IGNORECASE | re.DOTALL,
    ):
        tbl = m.group(1).lower()
        body = m.group(2)
        cols: list[str] = []
        pk_cols: list[str] = []
        uniq_cols: list[str] = []
        auto_pk = False
        for raw_ln in body.splitlines():
            ln = re.sub(r"--.*$", "", raw_ln).strip().rstrip(",")
            if not ln:
                continue
            low_ln = ln.lower()
            m_pk = re.match(r"primary\s+key\s*\(([^)]+)\)", ln, re.IGNORECASE)
            if m_pk:
                pk_cols = [c.strip().strip('"`') for c in m_pk.group(1).split(",") if c.strip()]
                continue
            m_uq = re.match(r"unique\s*\(([^)]+)\)", ln, re.IGNORECASE)
            if m_uq:
                if not uniq_cols:
                    uniq_cols = [c.strip().strip('"`') for c in m_uq.group(1).split(",") if c.strip()]
                continue
            if low_ln.startswith(("foreign ", "check ", "constraint ")):
                continue
            col_name = ln.split()[0].strip('"`')
            if not col_name or not re.match(r"^[a-zA-Z_][a-zA-Z0-9_]*$", col_name):
                continue
            cols.append(col_name)
            if "primary key" in low_ln:
                pk_cols = [col_name]
                if "autoincrement" in low_ln:
                    auto_pk = True
        conflict = uniq_cols if (auto_pk and uniq_cols) else (pk_cols or uniq_cols)
        meta[tbl] = {"columns": cols, "conflict": conflict, "auto_pk": auto_pk}

    _SCHEMA_META_CACHE = meta
    return meta


def _translate_insert_or_replace(sql: str) -> str:
    """将 SQLite 的 INSERT OR REPLACE 精准转译为标准 PostgreSQL INSERT ... ON CONFLICT (...) DO UPDATE SET ...。"""
    m = re.match(
        r"^\s*INSERT\s+OR\s+REPLACE\s+INTO\s+([a-zA-Z0-9_]+)\s*(\(([^)]*)\))?\s*(VALUES\b.*)$",
        sql.strip().rstrip(";"),
        re.IGNORECASE | re.DOTALL,
    )
    if not m:
        return sql
    tbl = m.group(1)
    col_group = m.group(3)
    values_part = m.group(4)
    meta = _load_schema_table_meta().get(tbl.lower())
    if not meta or not meta.get("conflict"):
        return re.sub(r"(?i)^INSERT\s+OR\s+REPLACE\s+INTO\b", "INSERT INTO", sql, count=1)

    if col_group is not None:
        cols = [c.strip().strip('"`') for c in col_group.split(",") if c.strip()]
        col_clause = f" ({', '.join(cols)})"
    else:
        cols = list(meta["columns"])
        col_clause = f" ({', '.join(cols)})" if cols else ""

    conflict_cols = [c for c in meta["conflict"] if c in cols] or list(meta["conflict"])
    update_cols = [c for c in cols if c not in conflict_cols]
    if update_cols:
        set_clause = ", ".join(f"{c} = EXCLUDED.{c}" for c in update_cols)
        on_conflict = f" ON CONFLICT ({', '.join(conflict_cols)}) DO UPDATE SET {set_clause}"
    else:
        on_conflict = f" ON CONFLICT ({', '.join(conflict_cols)}) DO NOTHING"
    return f"INSERT INTO {tbl}{col_clause} {values_part}{on_conflict}"


def _replace_qmarks_outside_quotes(sql: str) -> str:
    """将 SQL 中单引号字符串之外的 ? 占位符安全替换为 PostgreSQL 的 %s。"""
    out: list[str] = []
    in_single = False
    i = 0
    n = len(sql)
    while i < n:
        ch = sql[i]
        if ch == "'":
            if in_single and i + 1 < n and sql[i + 1] == "'":
                out.append("''")
                i += 2
                continue
            in_single = not in_single
            out.append(ch)
        elif ch == "?" and not in_single:
            out.append("%s")
        elif ch == "%" and not in_single:
            out.append("%%")
        else:
            out.append(ch)
        i += 1
    return "".join(out)


def translate_sql_for_pg(sql: str) -> str:
    """将 SQLite 常用语法平滑转译为标准 PostgreSQL 16 语法（含 INSERT OR REPLACE、GROUP_CONCAT、PRAGMA）。"""
    s = sql.strip()
    low = s.lower()

    # PRAGMA 兼容转译
    if low.startswith("pragma "):
        m_ti = re.match(r"pragma\s+table_info\(\s*([a-zA-Z0-9_]+)\s*\)", s, re.IGNORECASE)
        if m_ti:
            tbl = m_ti.group(1)
            return (
                "SELECT column_name AS name FROM information_schema.columns "
                f"WHERE table_schema = 'public' AND table_name = '{tbl}'"
            )
        return "SELECT 1"

    # INSERT OR REPLACE -> INSERT ... ON CONFLICT(...) DO UPDATE SET ...
    if re.match(r"insert\s+or\s+replace\s+into\b", s, re.IGNORECASE):
        s = _translate_insert_or_replace(s)

    # INSERT OR IGNORE -> INSERT ... ON CONFLICT DO NOTHING
    if re.match(r"insert\s+or\s+ignore\s+into\b", s, re.IGNORECASE):
        s = re.sub(r"(?i)^insert\s+or\s+ignore\s+into\b", "INSERT INTO", s, count=1)
        if "on conflict" not in s.lower():
            s = s.rstrip(";") + " ON CONFLICT DO NOTHING"

    # GROUP_CONCAT(DISTINCT col) / GROUP_CONCAT(col) -> STRING_AGG(...)
    s = re.sub(
        r"(?i)\bGROUP_CONCAT\s*\(\s*DISTINCT\s+([^)]+)\)",
        r"STRING_AGG(DISTINCT (\1)::text, ',')",
        s,
    )
    s = re.sub(
        r"(?i)\bGROUP_CONCAT\s*\(\s*([^,)]+)\s*\)",
        r"STRING_AGG((\1)::text, ',')",
        s,
    )

    # ALTER TABLE ... ADD COLUMN -> ADD COLUMN IF NOT EXISTS
    s = re.sub(
        r"(?i)\bADD\s+COLUMN\s+(?!IF\s+NOT\s+EXISTS\b)",
        "ADD COLUMN IF NOT EXISTS ",
        s,
    )

    # DDL 类型兼容
    s = re.sub(r"(?i)\bINTEGER\s+PRIMARY\s+KEY\s+AUTOINCREMENT\b", "SERIAL PRIMARY KEY", s)
    s = re.sub(r"(?i)\bAUTOINCREMENT\b", "", s)
    s = re.sub(r"(?i)\bdatetime\s*\(\s*'now'\s*\)", "CURRENT_TIMESTAMP", s)

    return _replace_qmarks_outside_quotes(s)


def _get_pg_pool(dsn: str) -> Any:
    with _PG_POOL_LOCK:
        pool = _PG_POOLS.get(dsn)
        if pool is not None:
            return pool
        from psycopg.rows import dict_row  # type: ignore
        from psycopg_pool import ConnectionPool  # type: ignore

        pool = ConnectionPool(
            conninfo=dsn,
            min_size=2,
            max_size=20,
            kwargs={"row_factory": dict_row, "autocommit": False},
            open=True,
        )
        _PG_POOLS[dsn] = pool
        return pool


class PgCompatConnection:
    """将 psycopg3 连接包装为与 sqlite3.Connection 100% 兼容的统一接口。"""

    dialect = "postgresql"

    def __init__(self, raw_conn: Any, pool: Any | None = None) -> None:
        self._conn = raw_conn
        self._pool = pool
        self._total_changes = 0

    @property
    def total_changes(self) -> int:
        return self._total_changes

    @property
    def in_transaction(self) -> bool:
        try:
            from psycopg.pq import TransactionStatus  # type: ignore

            return self._conn.info.transaction_status in (
                TransactionStatus.INTRANS,
                TransactionStatus.INERROR,
            )
        except Exception:
            return False

    def execute(self, sql: str, params: tuple[Any, ...] | list[Any] = ()) -> Any:
        pg_sql = translate_sql_for_pg(sql)
        cur = self._conn.cursor()
        if params:
            cur.execute(pg_sql, tuple(params))
        else:
            cur.execute(pg_sql)
        verb = pg_sql.lstrip().split(" ", 1)[0].upper() if pg_sql.strip() else ""
        if verb in ("INSERT", "UPDATE", "DELETE", "CREATE", "ALTER", "DROP"):
            self._total_changes += max(1, cur.rowcount or 0)
        return cur

    def executescript(self, sql_script: str) -> None:
        # 按分号切分 DDL 脚本（忽略注释行）
        lines = [ln for ln in sql_script.splitlines() if not ln.strip().startswith("--")]
        cleaned = "\n".join(lines)
        for stmt in cleaned.split(";"):
            st = stmt.strip()
            if not st:
                continue
            self.execute(st)

    def commit(self) -> None:
        self._conn.commit()

    def rollback(self) -> None:
        self._conn.rollback()

    def close(self) -> None:
        # 归还连接池前强制清理未提交/出错事务，杜绝脏连接污染连接池
        if self.in_transaction:
            try:
                self._conn.rollback()
            except Exception as exc:
                _logger.warning("PgCompatConnection.close rollback failed: %s", exc)
        if self._pool is not None:
            self._pool.putconn(self._conn)
        else:
            self._conn.close()


def open_pg_connection(dsn: str) -> PgCompatConnection:
    pool = _get_pg_pool(dsn)
    raw = pool.getconn()
    return PgCompatConnection(raw, pool=pool)


def safe_execute_optional(conn: Any, sql: str, params: tuple[Any, ...] | list[Any] = ()) -> Any | None:
    """在双引擎下安全执行可选探测查询：PG 使用 SAVEPOINT 防止单条探针失败令外层事务进入 INERROR。"""
    if get_dialect(conn) == "postgresql":
        sp = f"sp_opt_{uuid.uuid4().hex[:8]}"
        try:
            conn.execute(f"SAVEPOINT {sp}")
            cur = conn.execute(sql, params)
            conn.execute(f"RELEASE SAVEPOINT {sp}")
            return cur
        except Exception:
            try:
                conn.execute(f"ROLLBACK TO SAVEPOINT {sp}")
                conn.execute(f"RELEASE SAVEPOINT {sp}")
            except Exception as exc:
                _logger.warning("safe_execute_optional rollback to savepoint %s failed: %s", sp, exc)
            return None
    try:
        return conn.execute(sql, params)
    except Exception:
        return None


def _stable_lock_key(lock_name: str) -> int:
    """跨进程确定性 32 位锁键（替代随机加盐的内置 hash()）。"""
    return int(zlib.crc32(lock_name.encode("utf-8")) & 0x7FFFFFFF)


def acquire_distributed_lock(conn: Any, lock_name: str, ttl_seconds: int = 120) -> bool:
    """多 Worker 安全的分布式锁：PostgreSQL 走事务级 pg_try_advisory_xact_lock（自动释放不泄漏），SQLite 走原子租约表。"""
    if get_dialect(conn) == "postgresql":
        lock_key = _stable_lock_key(lock_name)
        row = conn.execute("SELECT pg_try_advisory_xact_lock(?) AS ok", (lock_key,)).fetchone()
        return bool(row and row["ok"])
    # SQLite 租约兜底（使用 system_kv 表）
    import time

    now_ts = int(time.time())
    exp_ts = now_ts + max(10, ttl_seconds)
    k = f"lock:{lock_name}"
    try:
        row = conn.execute("SELECT val FROM system_kv WHERE k = ?", (k,)).fetchone()
        if row and int(row["val"] or 0) > now_ts:
            return False
        conn.execute(
            "INSERT INTO system_kv (k, val, updated_at) VALUES (?, ?, ?) ON CONFLICT(k) DO UPDATE SET val=excluded.val, updated_at=excluded.updated_at",
            (k, str(exp_ts), str(now_ts)),
        )
        return True
    except Exception as exc:
        _logger.warning("acquire_distributed_lock fallback for %s failed: %s", lock_name, exc)
        return True


@contextlib.contextmanager
def bootstrap_lock(conn: Any, lock_name: str = "platform_bootstrap") -> Iterator[None]:
    """多 Worker 启动期互斥锁：PG 使用阻塞式 pg_advisory_lock 确保首次建库/Seed 仅由单个 Worker 执行，其余 Worker 等待就绪。"""
    if get_dialect(conn) == "postgresql":
        lock_key = _stable_lock_key(lock_name)
        conn.execute("SELECT pg_advisory_lock(?)", (lock_key,))
        try:
            yield
        finally:
            try:
                conn.execute("SELECT pg_advisory_unlock(?)", (lock_key,))
            except Exception as exc:
                _logger.warning("bootstrap_lock unlock failed for %s: %s", lock_name, exc)
    else:
        yield
