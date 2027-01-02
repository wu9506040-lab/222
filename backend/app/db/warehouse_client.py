"""SCM v2 统一数仓只读客户端：双模 `doris | local` 适配层（P1-1）。

设计红线（RFC ADR-01 / ADR-02 / §4.1 / §8）：
- `SCM_DATA_SOURCE=doris`：通过 MySQL 协议连接 Apache Doris FE，物理只读、SQL 白名单校验、
  强制 `tenant_id` 过滤；连接失败直接抛错，绝不回退到本地黄金夹具或老演示库。
- `SCM_DATA_SOURCE=local`：从 `backend/tests/v2_golden/fixtures/` 加载黄金 CSV 到内存 SQLite
   只读库，供离线开发与 P1 自动对账使用；黄金夹具仅限测试路径，不进入生产 doris 模式。
- 所有查询必须显式传入 `tenant_id` 且在 SQL 中带 `tenant_id = ?` / `%s` 过滤；缺省直接拒绝。
"""

from __future__ import annotations

import csv
import logging
import os
import re
import sqlite3
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Sequence

from backend.app.config import PROJECT_ROOT, Settings, get_settings

logger = logging.getLogger(__name__)

DEFAULT_MAX_ROWS = 10000
HARD_MAX_ROWS = 100000
DEFAULT_LOCAL_FIXTURES_DIR = PROJECT_ROOT / "backend" / "tests" / "v2_golden" / "fixtures"

LOCAL_TABLE_FILES: dict[str, str] = {
    "dwd_scm_item_master": "dwd_scm_item_master.csv",
    "dwd_scm_bom_routing": "dwd_scm_bom_routing.csv",
    "dwd_scm_sales_order": "dwd_scm_sales_order.csv",
    "dwd_scm_shipment_daily": "dwd_scm_shipment_daily.csv",
    "dwd_scm_inventory_batch": "dwd_scm_inventory_batch.csv",
    "dwd_scm_supply_in_transit": "dwd_scm_supply_in_transit.csv",
    "dwd_scm_exception_event": "dwd_scm_exception_event.csv",
    "dws_scm_inventory_available": "dws_scm_inventory_available.csv",
    "dws_scm_line_capacity_daily": "dws_scm_line_capacity_daily.csv",
}
SEMANTIC_VIEWS: frozenset[str] = frozenset({
    "v_sem_net_requirement_input",
    "v_sem_kpi_comparison_base",
})
ALLOWED_WAREHOUSE_OBJECTS: frozenset[str] = frozenset(LOCAL_TABLE_FILES) | SEMANTIC_VIEWS

_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_BLOCK_COMMENT_RE = re.compile(r"/\*.*?\*/", re.S)
_LINE_COMMENT_RE = re.compile(r"--[^\n]*")
_FORBIDDEN_SQL_RE = re.compile(
    r"\b(INSERT|UPDATE|DELETE|REPLACE|MERGE|CREATE|ALTER|DROP|TRUNCATE|RENAME|GRANT|REVOKE|"
    r"LOAD|EXPORT|IMPORT|CALL|EXEC|EXECUTE|SET|USE|LOCK|UNLOCK|ATTACH|DETACH|PRAGMA|VACUUM|"
    r"REINDEX|ANALYZE|OUTFILE|DUMPFILE|LOAD_FILE)\b",
    re.I,
)
_TENANT_PREDICATE_RE = re.compile(
    r"\btenant_id\s*=\s*(?:\?|%s|'([^']*)'|\"([^\"]*)\")",
    re.I,
)
_TABLE_REF_RE = re.compile(r"\b(?:FROM|JOIN)\s+([A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)?)", re.I)
_CTE_RE = re.compile(r"(?:\bWITH\b|,)\s*([A-Za-z_][A-Za-z0-9_]*)\s+AS\s*\(", re.I)


class WarehouseError(RuntimeError):
    """数仓客户端异常基类。"""


class WarehouseConfigError(WarehouseError):
    """配置非法或缺少 Doris 驱动。"""


class WarehouseConnectionError(WarehouseError):
    """Apache Doris 连接失败（绝不回退本地数据）。"""


class WarehouseWriteBlockedError(WarehouseError):
    """只读数仓禁止任何写操作/DDL/多语句。"""


class WarehouseTenantRequiredError(WarehouseError):
    """缺少 tenant_id 或 SQL 未带 tenant_id 过滤。"""


class WarehouseObjectNotAllowedError(WarehouseError):
    """查询了白名单之外的数仓对象（含旧演示表）。"""


class WarehouseObjectUnavailableError(WarehouseError):
    """local 模式没有对应的黄金夹具表/视图。"""


class WarehouseQueryError(WarehouseError):
    """查询执行失败。"""


def normalize_data_source(mode: str | None = None) -> str:
    raw = (mode if mode is not None else get_settings().scm_data_source) or ""
    normalized = str(raw).strip().lower()
    if normalized not in ("doris", "local"):
        raise WarehouseConfigError(f"SCM_DATA_SOURCE 必须为 'doris' 或 'local'，当前: {raw!r}")
    return normalized


def is_doris_mode() -> bool:
    return normalize_data_source() == "doris"


def _strip_sql_comments(sql: str) -> str:
    cleaned = _BLOCK_COMMENT_RE.sub(" ", sql)
    return _LINE_COMMENT_RE.sub(" ", cleaned)


def _validate_readonly_sql(sql: str) -> str:
    if not isinstance(sql, str) or not sql.strip():
        raise WarehouseQueryError("SQL 不能为空")
    cleaned = _strip_sql_comments(sql).strip()
    if cleaned.endswith(";"):
        cleaned = cleaned[:-1].strip()
    if ";" in cleaned:
        raise WarehouseWriteBlockedError("禁止一次执行多条 SQL 语句")
    if not re.match(r"^(SELECT|WITH)\b", cleaned, re.I):
        raise WarehouseWriteBlockedError("数仓只允许 SELECT/WITH 只读查询，禁止写入/DDL/管理语句")
    if _FORBIDDEN_SQL_RE.search(cleaned):
        raise WarehouseWriteBlockedError("数仓只读保护：SQL 命中禁止关键字（写操作/DDL/导出/会话修改）")
    return cleaned


def _validate_ident(name: str, label: str = "identifier") -> str:
    cleaned = str(name or "").strip()
    if not _IDENT_RE.match(cleaned):
        raise WarehouseQueryError(f"非法 {label}: {name!r}")
    return cleaned


def _extract_warehouse_tables(sql: str) -> list[str]:
    ctes = {m.group(1).lower() for m in _CTE_RE.finditer(sql)}
    tables: list[str] = []
    for m in _TABLE_REF_RE.finditer(sql):
        name = m.group(1).split(".")[-1].lower()
        if name in ctes:
            continue
        tables.append(name)
    return tables


def _validate_warehouse_objects(sql: str) -> list[str]:
    tables = _extract_warehouse_tables(sql)
    if not tables:
        raise WarehouseQueryError("数仓查询必须明确引用允许的 DWD/DWS 表或语义视图")
    for table in tables:
        if table not in ALLOWED_WAREHOUSE_OBJECTS:
            raise WarehouseObjectNotAllowedError(
                f"对象 {table!r} 不在 SCM v2 数仓白名单内（只允许 7 DWD + 2 DWS + 2 语义视图）"
            )
    return tables


def _validate_tenant_filter(sql: str, tenant_id: str | None) -> str:
    if not isinstance(tenant_id, str) or not tenant_id.strip():
        raise WarehouseTenantRequiredError("数仓查询必须显式传入 tenant_id（多租户隔离红线）")
    tid = tenant_id.strip()
    match = _TENANT_PREDICATE_RE.search(sql)
    if not match:
        raise WarehouseTenantRequiredError("数仓查询 SQL 必须显式包含 `tenant_id = ?`（或 %s / 同值字面量）过滤")
    literal = match.group(1) if match.group(1) is not None else match.group(2)
    if literal is not None and literal != tid:
        raise WarehouseTenantRequiredError(f"tenant_id 字面量 {literal!r} 与请求 tenant_id={tid!r} 不一致")
    return tid


def _convert_placeholders(sql: str, target: str) -> str:
    """在 SQL 引号外把占位符转换为目标方言（sqlite: ?, doris: %s）。"""
    out: list[str] = []
    i = 0
    quote: str | None = None
    n = len(sql)
    while i < n:
        ch = sql[i]
        if quote:
            out.append(ch)
            if ch == quote:
                if i + 1 < n and sql[i + 1] == quote:
                    out.append(sql[i + 1])
                    i += 2
                    continue
                quote = None
            i += 1
            continue
        if ch in ("'", '"', "`"):
            quote = ch
            out.append(ch)
            i += 1
            continue
        if target == "doris" and ch == "?":
            out.append("%s")
            i += 1
            continue
        if target == "sqlite" and ch == "%" and i + 1 < n and sql[i + 1] == "s":
            out.append("?")
            i += 2
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def _normalize_params(params: Sequence[Any] | None) -> tuple[Any, ...]:
    if params is None:
        return ()
    if isinstance(params, (str, bytes)):
        raise WarehouseQueryError("params 必须为序列，不能是字符串")
    return tuple(params)


def _coerce_fixture_value(raw: str) -> Any:
    text = raw.strip()
    if text == "":
        return None
    if re.fullmatch(r"-?\d+", text):
        return int(text)
    if re.fullmatch(r"-?\d+\.\d+", text):
        return float(text)
    return raw


@dataclass(frozen=True)
class DorisConfig:
    host: str = "127.0.0.1"
    port: int = 9030
    user: str = "root"
    password: str = ""
    database: str = "scm_dw"
    connect_timeout: int = 5
    read_timeout: int = 10

    @classmethod
    def from_settings(cls, settings: Settings | None = None) -> "DorisConfig":
        s = settings or get_settings()
        timeout = int(s.doris_query_timeout_sec)
        return cls(
            host=s.doris_host,
            port=int(s.doris_port),
            user=s.doris_user,
            password=s.doris_password,
            database=s.doris_database,
            connect_timeout=min(5, timeout),
            read_timeout=timeout,
        )


class _LocalBackend:
    mode = "local"

    def __init__(self, fixture_dir: str | Path | None = None) -> None:
        raw_dir = fixture_dir or os.environ.get("SCM_LOCAL_WAREHOUSE_DIR") or DEFAULT_LOCAL_FIXTURES_DIR
        self.fixture_dir = Path(raw_dir).resolve()
        if not self.fixture_dir.is_dir():
            raise WarehouseConfigError(f"local 黄金夹具目录不存在: {self.fixture_dir}")
        self._conn = sqlite3.connect(":memory:", check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._loaded_tables: set[str] = set()
        try:
            for table, filename in LOCAL_TABLE_FILES.items():
                csv_path = self.fixture_dir / filename
                if not csv_path.is_file():
                    continue
                self._load_csv(table, csv_path)
        finally:
            self._conn.commit()
            self._conn.execute("PRAGMA query_only=ON")

    def _load_csv(self, table: str, csv_path: Path) -> None:
        with csv_path.open(encoding="utf-8-sig", newline="") as fh:
            reader = csv.reader(fh)
            header = next(reader, None)
            if not header:
                return
            cols = [_validate_ident(c, "column") for c in header]
            col_sql = ", ".join(f'"{c}"' for c in cols)
            self._conn.execute(f'CREATE TABLE "{table}" ({col_sql})')
            placeholders = ", ".join("?" for _ in cols)
            rows: list[tuple[Any, ...]] = []
            for raw in reader:
                if not raw:
                    continue
                padded = list(raw) + [""] * (len(cols) - len(raw))
                rows.append(tuple(_coerce_fixture_value(v) for v in padded[: len(cols)]))
            if rows:
                self._conn.executemany(f'INSERT INTO "{table}" VALUES ({placeholders})', rows)
            self._loaded_tables.add(table)

    def query(self, sql: str, params: Sequence[Any], tenant_id: str) -> list[dict[str, Any]]:
        tables = _extract_warehouse_tables(sql)
        for table in tables:
            if table not in self._loaded_tables:
                raise WarehouseObjectUnavailableError(
                    f"local 黄金夹具未提供对象 {table!r}（仅含 9 张 Doris 基线表；不伪造生产数据）"
                )
        adapted = _convert_placeholders(sql, "sqlite")
        try:
            cursor = self._conn.execute(adapted, tuple(params))
            rows = cursor.fetchall()
            capped = rows[:DEFAULT_MAX_ROWS]
            return [dict(r) for r in capped]
        except sqlite3.Error as exc:
            raise WarehouseQueryError(f"local 数仓查询失败: {exc}") from exc

    def ping(self) -> bool:
        return True

    def close(self) -> None:
        try:
            self._conn.close()
        except sqlite3.Error as exc:
            logger.debug("关闭 local 数仓连接时忽略异常: %s", exc)


class _DorisBackend:
    mode = "doris"

    def __init__(self, config: DorisConfig | None = None) -> None:
        self.config = config or DorisConfig.from_settings()

    def _connect(self):
        try:
            import pymysql  # type: ignore[import-not-found]
        except ImportError as exc:
            raise WarehouseConfigError(
                "SCM_DATA_SOURCE=doris 需要 PyMySQL：请执行 pip install 'pymysql>=1.1,<2.0'"
            ) from exc
        try:
            return pymysql.connect(
                host=self.config.host,
                port=self.config.port,
                user=self.config.user,
                password=self.config.password,
                database=self.config.database,
                charset="utf8mb4",
                cursorclass=pymysql.cursors.DictCursor,
                autocommit=True,
                connect_timeout=self.config.connect_timeout,
                read_timeout=self.config.read_timeout,
            )
        except Exception as exc:  # noqa: BLE001
            raise WarehouseConnectionError(
                f"连接 Apache Doris 失败（{self.config.host}:{self.config.port}/{self.config.database}）: {exc}"
            ) from exc

    def query(self, sql: str, params: Sequence[Any], tenant_id: str) -> list[dict[str, Any]]:
        conn = self._connect()
        try:
            adapted = _convert_placeholders(sql, "doris")
            with conn.cursor() as cursor:
                cursor.execute(adapted, tuple(params))
                rows = cursor.fetchall() or []
                return [dict(r) for r in rows[:DEFAULT_MAX_ROWS]]
        except WarehouseError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise WarehouseQueryError(f"Apache Doris 查询失败: {exc}") from exc
        finally:
            try:
                conn.close()
            except Exception as exc:  # noqa: BLE001
                logger.debug("关闭 Doris 连接时忽略异常: %s", exc)

    def ping(self) -> bool:
        conn = self._connect()
        try:
            with conn.cursor() as cursor:
                cursor.execute("SELECT 1 AS ok")
                cursor.fetchone()
            return True
        except Exception as exc:  # noqa: BLE001
            raise WarehouseQueryError(f"Apache Doris ping 失败: {exc}") from exc
        finally:
            try:
                conn.close()
            except Exception as exc:  # noqa: BLE001
                logger.debug("关闭 Doris ping 连接时忽略异常: %s", exc)

    def close(self) -> None:
        return None


class WarehouseClient:
    """统一只读数仓客户端（双模适配：Apache Doris 或本地黄金夹具）。"""

    def __init__(
        self,
        mode: str | None = None,
        *,
        local_dir: str | Path | None = None,
        doris_config: DorisConfig | None = None,
    ) -> None:
        self.mode = normalize_data_source(mode)
        self._backend: _LocalBackend | _DorisBackend
        if self.mode == "doris":
            self._backend = _DorisBackend(doris_config)
        else:
            self._backend = _LocalBackend(local_dir)

    @property
    def read_only(self) -> bool:
        return True

    def query(
        self,
        sql: str,
        params: Sequence[Any] | None = None,
        tenant_id: str | None = None,
    ) -> list[dict[str, Any]]:
        cleaned = _validate_readonly_sql(sql)
        tid = _validate_tenant_filter(cleaned, tenant_id)
        _validate_warehouse_objects(cleaned)
        return self._backend.query(cleaned, _normalize_params(params), tid)

    def fetch_all(
        self,
        sql: str,
        params: Sequence[Any] | None = None,
        tenant_id: str | None = None,
    ) -> list[dict[str, Any]]:
        return self.query(sql, params, tenant_id)

    def fetchall(
        self,
        sql: str,
        params: Sequence[Any] | None = None,
        tenant_id: str | None = None,
    ) -> list[dict[str, Any]]:
        return self.query(sql, params, tenant_id)

    def fetchone(
        self,
        sql: str,
        params: Sequence[Any] | None = None,
        tenant_id: str | None = None,
    ) -> dict[str, Any] | None:
        return self.fetch_one(sql, params, tenant_id)

    def execute(self, *args: Any, **kwargs: Any) -> Any:
        """Doris 数仓只读：显式提供写入口便于调用方得到明确错误而非 AttributeError。"""
        raise WarehouseWriteBlockedError("SCM 数仓客户端为只读适配层，禁止 execute 写入/DDL 操作")

    def fetch_one(
        self,
        sql: str,
        params: Sequence[Any] | None = None,
        tenant_id: str | None = None,
    ) -> dict[str, Any] | None:
        rows = self.query(sql, params, tenant_id)
        return rows[0] if rows else None

    def scalar(
        self,
        sql: str,
        params: Sequence[Any] | None = None,
        tenant_id: str | None = None,
    ) -> Any:
        row = self.fetch_one(sql, params, tenant_id)
        if not row:
            return None
        return next(iter(row.values()))

    def table(
        self,
        table_name: str,
        tenant_id: str | None = None,
        *,
        filters: dict[str, Any] | None = None,
        columns: Sequence[str] | None = None,
        where: str | None = None,
        params: Sequence[Any] | None = None,
        order_by: str | None = None,
        limit: int | None = None,
    ) -> list[dict[str, Any]]:
        """按白名单表名查询，自动注入 `tenant_id = ?` 过滤（推荐 Repository 统一入口）。"""
        table = _validate_ident(table_name, "table").lower()
        if table not in ALLOWED_WAREHOUSE_OBJECTS:
            raise WarehouseObjectNotAllowedError(
                f"对象 {table!r} 不在 SCM v2 数仓白名单内（只允许 7 DWD + 2 DWS + 2 语义视图）"
            )
        if columns is None:
            select_cols = "*"
        else:
            if isinstance(columns, str):
                columns = [columns]
            if not columns:
                raise WarehouseQueryError("columns 不能为空")
            select_cols = ", ".join(_validate_ident(c, "column") for c in columns)
        sql = f"SELECT {select_cols} FROM {table} WHERE tenant_id = ?"
        bind: list[Any] = [tenant_id] if isinstance(tenant_id, str) else [tenant_id]
        if filters:
            for key, value in filters.items():
                col = _validate_ident(key, "filter column")
                sql += f" AND {col} = ?"
                bind.append(value)
        if where:
            where_clean = _strip_sql_comments(str(where)).strip()
            if ";" in where_clean or _FORBIDDEN_SQL_RE.search(where_clean):
                raise WarehouseWriteBlockedError("where 条件含禁止关键字或分号")
            sql += f" AND ({where_clean})"
            bind.extend(_normalize_params(params))
        elif params:
            raise WarehouseQueryError("仅当传入 where 时才允许 params")
        if order_by:
            match = re.match(r"^([A-Za-z_][A-Za-z0-9_]*)(?:\s+(ASC|DESC))?$", order_by.strip(), re.I)
            if not match:
                raise WarehouseQueryError(f"非法 order_by: {order_by!r}")
            direction = (match.group(2) or "ASC").upper()
            sql += f" ORDER BY {match.group(1)} {direction}"
        if limit is None:
            limit = DEFAULT_MAX_ROWS
        if not isinstance(limit, int) or isinstance(limit, bool) or limit <= 0 or limit > HARD_MAX_ROWS:
            raise WarehouseQueryError(f"非法 limit: {limit!r}")
        sql += " LIMIT ?"
        bind.append(limit)
        return self.query(sql, tuple(bind), tenant_id)

    def ping(self) -> bool:
        return bool(self._backend.ping())

    def close(self) -> None:
        self._backend.close()


_CLIENTS: dict[tuple[Any, ...], WarehouseClient] = {}
_CLIENTS_LOCK = threading.Lock()


def reset_warehouse_client_cache() -> None:
    """清空客户端缓存（测试或环境变量切换后调用）。"""
    with _CLIENTS_LOCK:
        for client in _CLIENTS.values():
            try:
                client.close()
            except Exception as exc:  # noqa: BLE001
                logger.debug("清空数仓客户端缓存时忽略关闭异常: %s", exc)
        _CLIENTS.clear()


def get_warehouse_client(
    mode: str | None = None,
    *,
    local_dir: str | Path | None = None,
    use_cache: bool = True,
) -> WarehouseClient:
    """工厂入口：按 SCM_DATA_SOURCE（或显式 mode）返回只读数仓客户端。"""
    settings = get_settings()
    resolved = normalize_data_source(mode if mode is not None else settings.scm_data_source)
    if resolved == "doris":
        cfg = DorisConfig.from_settings(settings)
        key: tuple[Any, ...] = ("doris", cfg.host, cfg.port, cfg.user, cfg.password, cfg.database, cfg.read_timeout)
        if not use_cache:
            return WarehouseClient("doris", doris_config=cfg)
        with _CLIENTS_LOCK:
            client = _CLIENTS.get(key)
            if client is None:
                client = WarehouseClient("doris", doris_config=cfg)
                _CLIENTS[key] = client
            return client
    dir_key = str(Path(local_dir or os.environ.get("SCM_LOCAL_WAREHOUSE_DIR") or DEFAULT_LOCAL_FIXTURES_DIR).resolve())
    key = ("local", dir_key)
    if not use_cache:
        return WarehouseClient("local", local_dir=local_dir)
    with _CLIENTS_LOCK:
        client = _CLIENTS.get(key)
        if client is None:
            client = WarehouseClient("local", local_dir=local_dir)
            _CLIENTS[key] = client
        return client


get_client = get_warehouse_client
clear_warehouse_client_cache = reset_warehouse_client_cache

__all__ = [
    "ALLOWED_WAREHOUSE_OBJECTS",
    "LOCAL_TABLE_FILES",
    "SEMANTIC_VIEWS",
    "DorisConfig",
    "WarehouseClient",
    "WarehouseConfigError",
    "WarehouseConnectionError",
    "WarehouseError",
    "WarehouseObjectNotAllowedError",
    "WarehouseObjectUnavailableError",
    "WarehouseQueryError",
    "WarehouseTenantRequiredError",
    "WarehouseWriteBlockedError",
    "clear_warehouse_client_cache",
    "get_client",
    "get_warehouse_client",
    "is_doris_mode",
    "normalize_data_source",
    "reset_warehouse_client_cache",
]
