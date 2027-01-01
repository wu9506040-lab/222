#!/usr/bin/env python3
"""SCM v2 本地 Apache Doris 黄金数据集一键灌数与端到端联调脚本（P3-2）。

能力：
1. 执行 `infra/doris/doris_v2_init_ddl.sql`（7 DWD + 2 DWS + 2 语义视图，1 FE 本地单节点）；
2. 将 `backend/tests/v2_golden/fixtures/*.csv` 9 张黄金事实表灌入 `scm_dw`（按租户/表清空后重灌，可重复执行）；
3. 校验 9 张表行数与 2 个语义视图（`v_sem_net_requirement_input` / `v_sem_kpi_comparison_base`，含 `profit_amount_nullable` 为空槽位）；
4. 以 `SCM_DATA_SOURCE=doris` 调用 `gs_reconciler.py` 跑通 GS-01..GS-07 端到端对账。

用法：
    python infra/doris/load_golden_to_doris.py --dry-run
    python infra/doris/load_golden_to_doris.py
    python infra/doris/load_golden_to_doris.py --skip-e2e

说明：本脚本用于本地单节点 Apache Doris 演示/联调，不会修改任何已冻结 DDL 契约，也不会在连接失败时回退本地夹具。
"""
from __future__ import annotations

import argparse
import csv
import os
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Sequence

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_DDL = PROJECT_ROOT / "infra" / "doris" / "doris_v2_init_ddl.sql"
DEFAULT_FIXTURES_DIR = PROJECT_ROOT / "backend" / "tests" / "v2_golden" / "fixtures"
DEFAULT_RECONCILER = PROJECT_ROOT / "backend" / "tests" / "v2_golden" / "gs_reconciler.py"

# 9 张 DWD/DWS 事实表与黄金 CSV 的固定映射（7 DWD + 2 DWS）
DORIS_TABLE_CSV: dict[str, str] = {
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
SEMANTIC_VIEWS = ("v_sem_net_requirement_input", "v_sem_kpi_comparison_base")
_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_CREATE_TABLE_RE = re.compile(
    r"^CREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*\((.*?)\)\s*(?:UNIQUE|DUPLICATE|DISTRIBUTED)\b",
    re.I | re.S,
)
_CREATE_VIEW_RE = re.compile(r"^CREATE\s+(?:OR\s+REPLACE\s+)?VIEW\s+([A-Za-z_][A-Za-z0-9_]*)\b", re.I)


class DorisLoaderError(RuntimeError):
    """灌数/校验错误；抛错退出非 0，不吞掉失败。"""


@dataclass(frozen=True)
class TablePlan:
    table: str
    csv_file: str
    columns: list[str]
    rows: list[tuple[Any, ...]]

    @property
    def row_count(self) -> int:
        return len(self.rows)


@dataclass(frozen=True)
class LoadPlan:
    ddl_statements: list[str]
    tables: list[TablePlan]
    views: list[str]
    tenant_ids: list[str]

    @property
    def total_rows(self) -> int:
        return sum(t.row_count for t in self.tables)


def _clean_sql_lines(sql: str) -> str:
    return "\n".join(line for line in sql.splitlines() if not line.lstrip().startswith("--"))


def parse_ddl_statements(ddl_path: Path) -> list[str]:
    raw = ddl_path.read_text(encoding="utf-8")
    cleaned = _clean_sql_lines(raw)
    statements = [stmt.strip() for stmt in cleaned.split(";") if stmt.strip()]
    if not statements:
        raise DorisLoaderError(f"DDL 为空: {ddl_path}")
    return statements


def parse_table_columns(statements: Sequence[str]) -> dict[str, list[str]]:
    result: dict[str, list[str]] = {}
    for stmt in statements:
        m = _CREATE_TABLE_RE.match(stmt)
        if not m:
            continue
        table = m.group(1).lower()
        body = m.group(2)
        cols: list[str] = []
        for raw_line in body.splitlines():
            line = raw_line.strip().rstrip(",")
            if not line or line.upper().startswith(("PRIMARY KEY", "UNIQUE KEY", "DUPLICATE KEY", "INDEX", "KEY ")):
                continue
            token = line.split()[0].strip("`")
            if not _IDENT_RE.match(token):
                raise DorisLoaderError(f"无法解析 {table} 列定义: {raw_line!r}")
            cols.append(token)
        if not cols:
            raise DorisLoaderError(f"表 {table} 未解析到列定义")
        result[table] = cols
    return result


def parse_view_names(statements: Sequence[str]) -> list[str]:
    names: list[str] = []
    for stmt in statements:
        m = _CREATE_VIEW_RE.match(stmt)
        if m:
            names.append(m.group(1).lower())
    return names


def _read_csv(csv_path: Path) -> tuple[list[str], list[tuple[Any, ...]]]:
    with csv_path.open(encoding="utf-8-sig", newline="") as fh:
        reader = csv.reader(fh)
        header = next(reader, None)
        if not header:
            raise DorisLoaderError(f"CSV 为空或缺少表头: {csv_path}")
        columns = [c.strip() for c in header]
        for col in columns:
            if not _IDENT_RE.match(col):
                raise DorisLoaderError(f"CSV 表头含非法列名 {col!r}: {csv_path}")
        rows: list[tuple[Any, ...]] = []
        for raw in reader:
            if not raw:
                continue
            padded = list(raw) + [""] * (len(columns) - len(raw))
            rows.append(tuple(None if str(v).strip() == "" else v.strip() for v in padded[: len(columns)]))
    return columns, rows


def build_load_plan(ddl_path: Path = DEFAULT_DDL, fixtures_dir: Path = DEFAULT_FIXTURES_DIR) -> LoadPlan:
    statements = parse_ddl_statements(ddl_path)
    columns_by_table = parse_table_columns(statements)
    view_names = parse_view_names(statements)
    if len(columns_by_table) != 9:
        raise DorisLoaderError(f"DDL 应包含 9 张表，实际解析到 {len(columns_by_table)}: {sorted(columns_by_table)}")
    if set(columns_by_table) != set(DORIS_TABLE_CSV):
        raise DorisLoaderError(
            f"DDL 表清单与黄金灌数映射不一致: DDL={sorted(columns_by_table)} CSV映射={sorted(DORIS_TABLE_CSV)}"
        )
    if set(view_names) != set(SEMANTIC_VIEWS):
        raise DorisLoaderError(f"DDL 语义视图应为 {list(SEMANTIC_VIEWS)}，实际 {view_names}")
    tables: list[TablePlan] = []
    tenants: set[str] = set()
    for table, filename in DORIS_TABLE_CSV.items():
        csv_path = fixtures_dir / filename
        if not csv_path.is_file():
            raise DorisLoaderError(f"缺少黄金 CSV: {csv_path}")
        header, rows = _read_csv(csv_path)
        expected = columns_by_table[table]
        if header != expected:
            raise DorisLoaderError(f"{filename} 表头与 DDL {table} 不一致: {header} != {expected}")
        tenant_idx = header.index("tenant_id")
        for row in rows:
            if row[tenant_idx]:
                tenants.add(str(row[tenant_idx]))
        tables.append(TablePlan(table=table, csv_file=filename, columns=header, rows=rows))
    if not tenants:
        raise DorisLoaderError("黄金 CSV 未提供任何 tenant_id")
    return LoadPlan(
        ddl_statements=statements,
        tables=tables,
        views=list(view_names),
        tenant_ids=sorted(tenants),
    )


def _quote_ident(name: str) -> str:
    if not _IDENT_RE.match(name):
        raise DorisLoaderError(f"非法标识符: {name!r}")
    return f"`{name}`"


def _connect_doris(host: str, port: int, user: str, password: str) -> Any:
    try:
        import pymysql  # type: ignore[import-not-found]
    except ImportError as exc:
        raise DorisLoaderError("缺少 PyMySQL，请先执行: pip install 'pymysql>=1.1,<2.0'") from exc
    try:
        return pymysql.connect(
            host=host,
            port=int(port),
            user=user,
            password=password,
            charset="utf8mb4",
            autocommit=True,
            connect_timeout=5,
            read_timeout=60,
        )
    except Exception as exc:  # noqa: BLE001
        raise DorisLoaderError(
            f"无法连接 Apache Doris（{host}:{port}）：{exc}。"
            "请先启动本地 Doris（infra/doris/docker-compose.doris.yml 且宿主机 Docker 内存 >= 8GB），"
            "并完成 ALTER SYSTEM ADD BACKEND 注册后重试。"
        ) from exc


def _cursor_execute(conn: Any, sql: str, params: Sequence[Any] | None = None) -> None:
    cursor = conn.cursor()
    try:
        if params is None:
            cursor.execute(sql)
        else:
            cursor.execute(sql, tuple(params))
    finally:
        try:
            cursor.close()
        except Exception as exc:  # noqa: BLE001
            print(f"[warn] 关闭 cursor 失败: {exc}", file=sys.stderr)


def _cursor_scalar(conn: Any, sql: str, params: Sequence[Any] | None = None) -> Any:
    cursor = conn.cursor()
    try:
        if params is None:
            cursor.execute(sql)
        else:
            cursor.execute(sql, tuple(params))
        row = cursor.fetchone()
        if row is None:
            return None
        return row[0] if isinstance(row, (tuple, list)) else next(iter(row.values()))
    finally:
        try:
            cursor.close()
        except Exception as exc:  # noqa: BLE001
            print(f"[warn] 关闭 cursor 失败: {exc}", file=sys.stderr)


def _run_e2e_subprocess(env_overrides: dict[str, str], reconciler: Path) -> tuple[int, str]:
    env = dict(os.environ)
    env.update(env_overrides)
    completed = subprocess.run(
        [sys.executable, str(reconciler)],
        cwd=str(PROJECT_ROOT),
        env=env,
        capture_output=True,
        text=True,
        timeout=180,
        check=False,
    )
    output = (completed.stdout or "") + (completed.stderr or "")
    return int(completed.returncode), output.strip()


def load_golden_to_doris(
    plan: LoadPlan,
    *,
    host: str = "127.0.0.1",
    port: int = 9030,
    user: str = "root",
    password: str = "",
    database: str = "scm_dw",
    run_e2e: bool = True,
    connection_factory: Callable[[], Any] | None = None,
    e2e_runner: Callable[[dict[str, str], Path], tuple[int, str]] | None = None,
    log: Callable[[str], None] = print,
) -> dict[str, Any]:
    """真实/模拟连接执行 DDL、灌数、校验与 GS-01..07 端到端对账。"""
    conn = (connection_factory or (lambda: _connect_doris(host, port, user, password)))()
    table_counts: dict[str, int] = {}
    view_counts: dict[str, int] = {}
    try:
        for stmt in plan.ddl_statements:
            _cursor_execute(conn, stmt)
        log(f"[OK] DDL executed: statements={len(plan.ddl_statements)} tables={len(plan.tables)} views={len(plan.views)}")
        for table_plan in plan.tables:
            table = table_plan.table
            _cursor_execute(conn, f"TRUNCATE TABLE {_quote_ident(table)}")
            if table_plan.rows:
                col_sql = ", ".join(_quote_ident(c) for c in table_plan.columns)
                placeholders = ", ".join(["%s"] * len(table_plan.columns))
                insert_sql = f"INSERT INTO {_quote_ident(table)} ({col_sql}) VALUES ({placeholders})"
                cursor = conn.cursor()
                try:
                    batch_size = 500
                    for start in range(0, len(table_plan.rows), batch_size):
                        cursor.executemany(insert_sql, list(table_plan.rows[start:start + batch_size]))
                finally:
                    try:
                        cursor.close()
                    except Exception as exc:  # noqa: BLE001
                        print(f"[warn] 关闭 cursor 失败: {exc}", file=sys.stderr)
            count = _cursor_scalar(conn, f"SELECT COUNT(*) FROM {_quote_ident(table)}")
            actual = int(count or 0)
            if actual != table_plan.row_count:
                raise DorisLoaderError(f"表 {table} 行数校验失败: expected={table_plan.row_count} actual={actual}")
            table_counts[table] = actual
            log(f"[OK] table {table}: rows={actual} (file={table_plan.csv_file})")
        primary_tenant = plan.tenant_ids[0]
        for view in SEMANTIC_VIEWS:
            count = int(_cursor_scalar(conn, f"SELECT COUNT(*) FROM {_quote_ident(view)} WHERE tenant_id = %s", (primary_tenant,)) or 0)
            if count <= 0:
                raise DorisLoaderError(f"语义视图 {view} 对账失败: tenant={primary_tenant} rows={count}")
            view_counts[view] = count
            log(f"[OK] view {view}: tenant={primary_tenant} rows={count}")
        non_null_profit = int(
            _cursor_scalar(
                conn,
                f"SELECT COUNT(*) FROM {_quote_ident('v_sem_kpi_comparison_base')} "
                "WHERE tenant_id = %s AND profit_amount_nullable IS NOT NULL",
                (primary_tenant,),
            )
            or 0
        )
        if non_null_profit != 0:
            raise DorisLoaderError("v_sem_kpi_comparison_base.profit_amount_nullable 应全部为空槽位（Phase 1 不计算）")
        log("[OK] v_sem_kpi_comparison_base.profit_amount_nullable all NULL")
    finally:
        try:
            conn.close()
        except Exception as exc:  # noqa: BLE001
            log(f"[warn] 关闭 Doris 连接失败: {exc}")

    e2e_output = ""
    if run_e2e:
        env_overrides = {
            "SCM_DATA_SOURCE": "doris",
            "DORIS_HOST": host,
            "DORIS_PORT": str(port),
            "DORIS_USER": user,
            "DORIS_PASSWORD": password,
            "DORIS_DATABASE": database,
        }
        runner = e2e_runner or _run_e2e_subprocess
        code, e2e_output = runner(env_overrides, DEFAULT_RECONCILER)
        if code != 0:
            raise DorisLoaderError(f"SCM_DATA_SOURCE=doris GS-01..07 对账失败 (exit={code}):\n{e2e_output[-2000:]}")
        log("[OK] SCM_DATA_SOURCE=doris GS-01..07 reconciliation PASS")
        if e2e_output:
            log(e2e_output.splitlines()[-1])
    return {
        "database": database,
        "table_counts": table_counts,
        "total_rows": sum(table_counts.values()),
        "view_counts": view_counts,
        "tenant_ids": plan.tenant_ids,
        "e2e_passed": bool(run_e2e),
        "e2e_output_last_line": e2e_output.splitlines()[-1] if e2e_output else "",
    }


def _build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="SCM v2 本地 Apache Doris 黄金数据集一键灌数与 GS-01..07 端到端联调")
    parser.add_argument("--dry-run", action="store_true", help="只校验 DDL/CSV 契约并打印灌数计划，不连接数据库")
    parser.add_argument("--ddl", default=str(DEFAULT_DDL), help="Doris DDL 文件路径")
    parser.add_argument("--fixtures-dir", default=str(DEFAULT_FIXTURES_DIR), help="黄金 CSV 目录")
    parser.add_argument("--host", default=os.environ.get("DORIS_HOST", "127.0.0.1"))
    parser.add_argument("--port", type=int, default=int(os.environ.get("DORIS_PORT", "9030")))
    parser.add_argument("--user", default=os.environ.get("DORIS_USER", "root"))
    parser.add_argument("--password", default=os.environ.get("DORIS_PASSWORD", ""))
    parser.add_argument("--database", default=os.environ.get("DORIS_DATABASE", "scm_dw"))
    parser.add_argument("--skip-e2e", action="store_true", help="灌数后不运行 SCM_DATA_SOURCE=doris 对账器")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _build_arg_parser().parse_args(list(argv) if argv is not None else None)
    try:
        plan = build_load_plan(Path(args.ddl), Path(args.fixtures_dir))
    except (DorisLoaderError, OSError, ValueError) as exc:
        print(f"[FAIL] 灌数计划校验失败: {exc}", file=sys.stderr)
        return 2
    if args.dry_run:
        print(f"[DRY-RUN] DDL statements={len(plan.ddl_statements)} tables={len(plan.tables)} views={len(plan.views)}")
        for tp in plan.tables:
            print(f"[DRY-RUN] {tp.table} <- {tp.csv_file} rows={tp.row_count}")
        print(f"[DRY-RUN] tenants={','.join(plan.tenant_ids)} total_rows={plan.total_rows}")
        print("[DRY-RUN] no database connection attempted")
        print("DORIS_LOADER_DRY_RUN: PASS")
        return 0
    try:
        summary = load_golden_to_doris(
            plan,
            host=args.host,
            port=args.port,
            user=args.user,
            password=args.password,
            database=args.database,
            run_e2e=not args.skip_e2e,
        )
    except DorisLoaderError as exc:
        print(f"[FAIL] {exc}", file=sys.stderr)
        return 1
    print(
        "DORIS_LOADER: PASS "
        f"tables={len(summary['table_counts'])} rows={summary['total_rows']} "
        f"views={len(summary['view_counts'])} e2e={'PASS' if summary['e2e_passed'] else 'SKIPPED'}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
