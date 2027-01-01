"""P3-2 守卫：本地 Doris 一键灌数脚本的 DDL/CSV 契约、mock 协议灌数、行数/视图校验与 doris 模式 GS 对账调用。"""
from __future__ import annotations

import importlib.util
import re
import sys
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT_PATH = ROOT / "infra" / "doris" / "load_golden_to_doris.py"


def _load_module():
    spec = importlib.util.spec_from_file_location("v2_load_golden_to_doris", SCRIPT_PATH)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


loader = _load_module()


class FakeCursor:
    def __init__(self, conn: "FakeConn") -> None:
        self.conn = conn
        self._one: tuple[Any, ...] | None = None
        self.closed = False

    def execute(self, sql: str, params: Any = None) -> None:
        self.conn.executed.append((sql, params))
        self._one = None
        if sql.startswith("SELECT COUNT(*) FROM"):
            if "profit_amount_nullable IS NOT NULL" in sql:
                self._one = (0,)
            elif "v_sem_net_requirement_input" in sql:
                self._one = (18,)
            elif "v_sem_kpi_comparison_base" in sql:
                self._one = (7,)
            else:
                m = re.search(r"FROM `([A-Za-z0-9_]+)`", sql)
                if not m:
                    raise AssertionError(f"unexpected count sql: {sql}")
                table = m.group(1)
                expected = self.conn.expected_counts.get(table, 0)
                override = self.conn.count_overrides.get(table)
                self._one = (override if override is not None else expected,)

    def executemany(self, sql: str, seq: Any) -> None:
        rows = list(seq)
        self.conn.executed_many.append((sql, len(rows)))

    def fetchone(self) -> tuple[Any, ...] | None:
        return self._one

    def close(self) -> None:
        self.closed = True


class FakeConn:
    def __init__(self, plan: Any, count_overrides: dict[str, int] | None = None) -> None:
        self.expected_counts = {tp.table: tp.row_count for tp in plan.tables}
        self.count_overrides = dict(count_overrides or {})
        self.executed: list[tuple[str, Any]] = []
        self.executed_many: list[tuple[str, int]] = []
        self.closed = False

    def cursor(self) -> FakeCursor:
        return FakeCursor(self)

    def close(self) -> None:
        self.closed = True


def test_build_load_plan_matches_frozen_ddl_and_fixtures() -> None:
    plan = loader.build_load_plan()
    assert len(plan.ddl_statements) == 13
    assert len(plan.tables) == 9
    assert len(plan.views) == 2
    assert set(plan.views) == {"v_sem_net_requirement_input", "v_sem_kpi_comparison_base"}
    assert plan.tenant_ids == ["T_GD01"]
    assert plan.total_rows == 247
    by_table = {t.table: t for t in plan.tables}
    assert by_table["dwd_scm_item_master"].row_count == 10
    assert by_table["dwd_scm_shipment_daily"].row_count == 120
    assert by_table["dws_scm_line_capacity_daily"].row_count == 42
    assert by_table["dwd_scm_exception_event"].row_count == 0
    assert "default_factory_code" in by_table["dwd_scm_item_master"].columns
    assert by_table["dwd_scm_inventory_batch"].columns[0] == "tenant_id"
    assert any("CREATE OR REPLACE VIEW v_sem_net_requirement_input" in s for s in plan.ddl_statements)
    assert any("CREATE OR REPLACE VIEW v_sem_kpi_comparison_base" in s for s in plan.ddl_statements)


def test_dry_run_cli_exits_zero(capsys: pytest.CaptureFixture[str]) -> None:
    code = loader.main(["--dry-run"])
    out = capsys.readouterr().out
    assert code == 0
    assert "DORIS_LOADER_DRY_RUN: PASS" in out
    assert "DDL statements=13 tables=9 views=2" in out
    assert "dwd_scm_shipment_daily <- dwd_scm_shipment_daily.csv rows=120" in out
    assert "[DRY-RUN] no database connection attempted" in out


def test_mock_protocol_load_verifies_counts_views_and_calls_doris_e2e() -> None:
    plan = loader.build_load_plan()
    conn = FakeConn(plan)
    captured: dict[str, Any] = {}

    def fake_e2e(env_overrides: dict[str, str], reconciler: Path) -> tuple[int, str]:
        captured["env"] = dict(env_overrides)
        captured["reconciler"] = reconciler
        return 0, "GS_RECONCILIATION: PASS scenarios=7 checks=57 passed=57 failed=0"

    summary = loader.load_golden_to_doris(
        plan,
        host="127.0.0.1",
        port=9030,
        user="root",
        password="secret",
        database="scm_dw",
        run_e2e=True,
        connection_factory=lambda: conn,
        e2e_runner=fake_e2e,
        log=lambda _msg: None,
    )
    assert conn.closed is True
    assert summary["table_counts"] == {tp.table: tp.row_count for tp in plan.tables}
    assert summary["total_rows"] == 247
    assert summary["view_counts"] == {"v_sem_net_requirement_input": 18, "v_sem_kpi_comparison_base": 7}
    assert summary["e2e_passed"] is True
    assert "GS_RECONCILIATION: PASS" in summary["e2e_output_last_line"]

    executed_sql = [sql for sql, _ in conn.executed]
    assert sum(1 for s in executed_sql if s.startswith("CREATE ")) == 12  # 1 DB + 9 tables + 2 views
    assert any(s.startswith("CREATE DATABASE IF NOT EXISTS scm_dw") for s in executed_sql)
    assert sum(1 for s in executed_sql if s.startswith("TRUNCATE TABLE")) == 9
    assert any("v_sem_kpi_comparison_base" in s and "profit_amount_nullable IS NOT NULL" in s for s in executed_sql)
    assert len(conn.executed_many) == 8  # 8 张非空表，exception_event 为 0 行不写 INSERT
    assert sum(n for _, n in conn.executed_many) == 247
    assert any("INSERT INTO `dwd_scm_shipment_daily`" in sql for sql, _ in conn.executed_many)

    env = captured["env"]
    assert env["SCM_DATA_SOURCE"] == "doris"
    assert env["DORIS_HOST"] == "127.0.0.1"
    assert env["DORIS_PORT"] == "9030"
    assert env["DORIS_USER"] == "root"
    assert env["DORIS_PASSWORD"] == "secret"
    assert env["DORIS_DATABASE"] == "scm_dw"
    assert captured["reconciler"] == ROOT / "backend" / "tests" / "v2_golden" / "gs_reconciler.py"
    assert captured["reconciler"].is_file()


def test_mock_protocol_fails_on_row_count_mismatch_and_e2e_failure() -> None:
    plan = loader.build_load_plan()
    bad_conn = FakeConn(plan, count_overrides={"dwd_scm_shipment_daily": 119})
    with pytest.raises(loader.DorisLoaderError, match="行数校验失败"):
        loader.load_golden_to_doris(
            plan,
            run_e2e=False,
            connection_factory=lambda: bad_conn,
            log=lambda _msg: None,
        )
    assert bad_conn.closed is True

    conn = FakeConn(plan)
    with pytest.raises(loader.DorisLoaderError, match="GS-01..07 对账失败"):
        loader.load_golden_to_doris(
            plan,
            run_e2e=True,
            connection_factory=lambda: conn,
            e2e_runner=lambda _env, _path: (1, "GS_RECONCILIATION: FAIL"),
            log=lambda _msg: None,
        )
    assert conn.closed is True
