"""P1-4 守卫：真实确定性引擎跑通黄金数据集 GS-01..GS-07 并对账 expected。

校验重点：
1. 57 条 expected 断言逐项通过（退出码为 0 的 CLI 同源）；
2. GS-03/04/05 三方案完整 KPI 载荷（OTIF/DOS/换型/加班/变动工单/缺口/顺延订单）与 expected 一致；
3. 标准可执行工单包输出、零利润计算与 profit_amount_nullable 恒空槽位；
4. 引擎服务不硬编码黄金 SKU/订单字面量、不读取 expected/工作簿、不出现禁用词。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
GOLDEN_DIR = ROOT / "backend" / "tests" / "v2_golden"
if str(GOLDEN_DIR) not in sys.path:
    sys.path.insert(0, str(GOLDEN_DIR))

import gs_reconciler as rec  # noqa: E402
from backend.app.services import v2_planning_engine as engine  # noqa: E402

EXPECTED_DIR = GOLDEN_DIR / "expected"


@pytest.fixture(autouse=True)
def _local_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SCM_DATA_SOURCE", "local")


def _load_expected(sid: str) -> dict:
    return json.loads((EXPECTED_DIR / f"{sid}.json").read_text(encoding="utf-8"))


def test_gs_01_to_07_assertions_all_pass() -> None:
    outcome = rec.run_all_scenarios()
    failed = [c for c in outcome["checks"] if not c["passed"]]
    assert outcome["total"] == 57
    assert outcome["failed"] == 0, f"失败断言: {failed[:5]}"
    assert outcome["passed"] == 57


def test_expected_plan_payloads_match_engine_exactly() -> None:
    results = rec.run_all_scenarios()["scenario_results"]
    for sid in ("GS-03", "GS-04", "GS-05"):
        expected = _load_expected(sid)
        for label in ("A", "B", "C"):
            exp_plan = expected["plans"][label]
            actual_plan = results[sid]["plans"][label]
            for key, value in exp_plan.items():
                assert actual_plan.get(key) == value, f"{sid} plan_{label}.{key}: {actual_plan.get(key)} != {value}"

    gs01 = results["GS-01"]
    exp01 = _load_expected("GS-01")
    for assertion in exp01["assertions"]:
        actual = rec.resolve_metric(gs01, assertion["metric"])
        assert rec.check_assertion(actual, assertion["op"], assertion["expected"])

    gs07 = results["GS-07"]
    exp07 = _load_expected("GS-07")
    assert gs07["otif_rate"]["v1"]["value"] == exp07["dictionary"]["otif_rate"]["v1"]["value"]
    assert gs07["otif_rate"]["v2"]["value"] == exp07["dictionary"]["otif_rate"]["v2"]["value"]
    assert gs07["otif_rate"]["v2"]["by_item"] == exp07["dictionary"]["otif_rate"]["v2"]["by_item"]
    assert gs07["profit_amount_nullable"] is None


def test_work_order_package_standard_executable_and_zero_profit() -> None:
    outcome = rec.run_all_scenarios()
    results = outcome["scenario_results"]
    gs03 = results["GS-03"]["_raw"]
    ctx = results["GS-03"]["_ctx"]
    evaluation = gs03["plans"]["A"]
    package = engine.build_work_order_package(ctx, evaluation, plan_label="A")
    assert package["standard_executable"] is True
    assert package["external_write_performed"] is False
    assert package["profit_calculation_performed"] is False
    assert package["profit_amount_nullable"] is None
    assert package["work_order_count"] > 0
    assert all(wo["qty"] > 0 for wo in package["work_orders"])
    assert all("profit" not in key for key in package["kpis"] if key != "profit_amount_nullable")

    gs05 = results["GS-05"]["_raw"]
    ctx5 = results["GS-05"]["_ctx"]
    package5 = engine.build_work_order_package(ctx5, gs05["plans"]["B"], plan_label="B")
    rejected_batch = "B-RM01-2606"
    allocated_ids = {
        alloc.get("source_id")
        for wo in package5["work_orders"]
        for alloc in wo.get("material_allocations", [])
    }
    assert rejected_batch not in allocated_ids
    assert package5["profit_amount_nullable"] is None
    assert gs05["plans"]["B"]["kpis"]["rejected_batch_allocs"] == 0


def test_engine_has_no_golden_literals_or_forbidden_words() -> None:
    for filename in ("v2_planning_engine.py", "v2_scenario_planners.py"):
        src = (ROOT / "backend" / "app" / "services" / filename).read_text(encoding="utf-8")
        for forbidden in (
            "FG-MTS-", "FG-MTO-", "SO-26", "LN-0", "EXP-GS06", "EXP-DEFAULT",
            "CUST-A-02", "SCM_v2_Golden_Dataset", "openpyxl", "白盒", "沙盘",
        ):
            assert forbidden not in src, f"{filename} 出现禁用字面量/词: {forbidden}"
        lower = src.lower()
        assert "backend/tests" not in lower
        assert "backend\\\\tests" not in lower
        assert "expected/" not in lower
        assert "fixtures/" not in lower
        assert "data/v2_golden" not in lower
