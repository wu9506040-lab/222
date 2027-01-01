"""P1-4 黄金数据集全自动对账器：真实后端引擎跑 GS-01..GS-07 并逐项校验 expected。

运行：python backend/tests/v2_golden/gs_reconciler.py
退出码 0 表示 7 大场景全部期望断言通过；非 0 输出失败明细。
"""
from __future__ import annotations

import json
import math
import os
import re
import sqlite3
import sys
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[3]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))
os.environ.setdefault("SCM_DATA_SOURCE", "local")

from backend.app.services import (  # noqa: E402
    v2_business_dictionary as dict_svc,
    v2_control_plane as cp_svc,
    v2_experience_rules as rule_svc,
    v2_planning_engine as engine,
)

GOLDEN_DIR = Path(__file__).resolve().parent
FIXTURES = GOLDEN_DIR / "fixtures"
EXPECTED = GOLDEN_DIR / "expected"
TENANT = "T_GD01"
FACTORY = "FAC01"
PLAN_START = "2027-01-04"
PLAN_END = "2027-01-17"
SNAPSHOT = "2027-01-03"


def _load_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _seeded_conn() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    cp_svc.seed_control_plane_rows(conn, _load_json(FIXTURES / "pg_cfg_control_plane_versions.json"))
    dict_svc.seed_dictionary_rows(conn, _load_json(FIXTURES / "pg_cfg_business_dictionary.json"))
    rule_svc.seed_experience_rule_rows(conn, _load_json(FIXTURES / "pg_ai_experience_rules.json"))
    return conn


def _build_context(conn: sqlite3.Connection | None):
    baseline = _load_json(FIXTURES / "baseline_work_orders.json")["work_orders"]
    return engine.build_planning_context(
        TENANT,
        FACTORY,
        PLAN_START,
        PLAN_END,
        SNAPSHOT,
        conn=conn,
        baseline_work_orders=baseline,
    )


def _plan_payload(evaluation: dict[str, Any], **extra: Any) -> dict[str, Any]:
    payload = dict(evaluation.get("kpis") or {})
    payload.update(extra)
    if "brief" in evaluation:
        payload["brief"] = evaluation["brief"]
    return payload


def _brief_signature(evaluation: dict[str, Any]) -> str:
    brief = evaluation.get("brief") or {}
    keys = ("changed", "before_after", "impact", "why")
    present = [k for k in keys if str(brief.get(k) or "").strip()]
    return ",".join(present)


def _kpi_compare_tuple(evaluation: dict[str, Any]) -> tuple[Any, ...]:
    k = evaluation.get("kpis") or {}
    return (
        k.get("otif_rate"),
        k.get("inventory_dos_total"),
        k.get("changeover_count"),
        k.get("changeover_minutes"),
        k.get("overtime_hours"),
        k.get("shortage_qty"),
    )


def run_gs01() -> dict[str, Any]:
    conn = _seeded_conn()
    ctx = _build_context(conn)
    ev = engine.evaluate_plan(ctx, ctx.baseline_work_orders)
    k = ev["kpis"]
    return {
        "forecast_daily": dict(ev["forecast_daily"]),
        "usable_available_initial": dict(ctx.initial_available),
        "inventory_conservation_max_error": k["conservation_max_error"],
        "capacity_violation_days": k["capacity_violation_days"],
        "baseline_overtime_hours": k["overtime_hours"],
        "otif_rate": k["otif_rate"],
        "moq_violations": k["moq_violations"],
        "baseline_kpi": {
            "inventory_dos_days_total": k["inventory_dos_days_total"],
            "changeover_count": k["changeover_count"],
            "changeover_minutes": k["changeover_minutes"],
            "ending_fg_inventory": k["ending_fg_inventory"],
            "profit_amount_nullable": k["profit_amount_nullable"],
        },
        "_evaluation": ev,
        "_ctx": ctx,
    }


def run_gs02() -> dict[str, Any]:
    conn = _seeded_conn()
    ctx = _build_context(conn)
    cp_svc.create_control_plane_version(
        conn,
        TENANT,
        "PLANNING_MODE",
        {
            "default_plan_mode": "MTS",
            "sku_overrides": {"FG-MTO-01": "MTO", "FG-MTO-02": "MTO", "FG-MTS-02": "MTO"},
        },
        version_no=2,
        effective_from=PLAN_START,
        status="ACTIVE",
        created_by="planner",
    )
    item = "FG-MTS-02"
    r = engine.plan_mto_switch(ctx, conn, item)
    return {
        "planning_mode": {item: r["planning_mode"]},
        "forecast_weight": {item: r["forecast_weight"]},
        "forecast_driven_work_orders": {item: r["forecast_driven_work_orders"]},
        "gross_requirement_total": {item: r["gross_requirement_total"]},
        "effective_safety_stock": {item: r["effective_safety_stock"]},
        "planned_production_total": {item: r["planned_production_total"]},
        "mto_output_bound_to_real_order_pct": {item: r["mto_output_bound_to_real_order_pct"]},
        "bound_order_lines": {item: list(r["bound_order_lines"])},
        "_raw": r,
    }


def run_gs03() -> dict[str, Any]:
    conn = _seeded_conn()
    ctx = _build_context(conn)
    overlay = _load_json(FIXTURES / "gs" / "GS-03_overlay.json")
    result = engine.plan_rush_event(ctx, overlay["exception_event"], overlay["orders_append"][0])
    plans_out = {}
    for label in ("A", "B", "C"):
        ev = result["plans"][label]
        extras: dict[str, Any] = {
            "deferred_by_customer": ev["deferred_by_customer"],
            "outage_output_qty": 0.0,
        }
        if label == "A":
            extras["SO-2611_on_time_qty"] = ev["order_on_time_qty"].get("SO-2611", 0.0)
        plans_out[label] = _plan_payload(ev, **extras)
    return {
        "parsed_event": result["parsed_event"],
        "plans": plans_out,
        "plans_hard_constraints": [f"{x}:{result['plans'][x]['kpis']['hard_constraints']}" for x in ("A", "B", "C")],
        "plans_kpi_not_all_equal": len({_kpi_compare_tuple(result["plans"][x]) for x in ("A", "B", "C")}) > 1,
        "plans_brief_four_parts_present": [
            f"{x}:{_brief_signature(result['plans'][x])}" for x in ("A", "B", "C")
        ],
        "plan_A": plans_out["A"],
        "plan_B": plans_out["B"],
        "plan_C": plans_out["C"],
        "_raw": result,
        "_ctx": ctx,
    }


def run_gs04() -> dict[str, Any]:
    conn = _seeded_conn()
    ctx = _build_context(conn)
    overlay = _load_json(FIXTURES / "gs" / "GS-04_overlay.json")
    result = engine.plan_outage_event(ctx, overlay["exception_event"], overlay["capacity_overrides"])
    plans_out = {}
    for label in ("A", "B", "C"):
        ev = result["plans"][label]
        plans_out[label] = _plan_payload(
            ev,
            outage_output_qty=ev.get("outage_output_qty", 0.0),
            cust_a_deferred_count=int((ev.get("deferred_by_customer") or {}).get("CUST-A-02", 0)),
            deferred_by_customer=ev.get("deferred_by_customer") or {},
        )
    return {
        "outage_window": result["outage_window"],
        "outage_window_output_and_load": result["outage_window_output_and_load"],
        "plans": plans_out,
        "plans_hard_constraints": [f"{x}:{result['plans'][x]['kpis']['hard_constraints']}" for x in ("A", "B", "C")],
        "plans_kpi_not_all_equal": len({_kpi_compare_tuple(result["plans"][x]) for x in ("A", "B", "C")}) > 1,
        "plans_brief_four_parts_present": [
            f"{x}:{_brief_signature(result['plans'][x])}" for x in ("A", "B", "C")
        ],
        "plan_A": plans_out["A"],
        "plan_B": plans_out["B"],
        "plan_C": plans_out["C"],
        "_raw": result,
        "_ctx": ctx,
    }


def run_gs05() -> dict[str, Any]:
    conn = _seeded_conn()
    ctx = _build_context(conn)
    overlay = _load_json(FIXTURES / "gs" / "GS-05_overlay.json")
    result = engine.plan_rm_qc_reject_event(
        ctx,
        overlay["exception_event"],
        overlay["inventory_overrides"]["batch"],
    )
    plans_out = {}
    for label in ("A", "B", "C"):
        ev = result["plans"][label]
        plans_out[label] = _plan_payload(ev)
    rejected_allocs = [result["plans"][x]["kpis"]["rejected_batch_allocs"] for x in ("A", "B", "C")]
    return {
        "rejected_batch": result["rejected_batch"],
        "inventory_effect": result["inventory_effect"],
        "pre_replan_blocked": result["pre_replan_blocked"],
        "plans": {**plans_out, "rejected_batch_allocs": rejected_allocs},
        "plans_hard_constraints": [f"{x}:{result['plans'][x]['kpis']['hard_constraints']}" for x in ("A", "B", "C")],
        "plans_kpi_not_all_equal": len({_kpi_compare_tuple(result["plans"][x]) for x in ("A", "B", "C")}) > 1,
        "plans_brief_four_parts_present": [
            f"{x}:{_brief_signature(result['plans'][x])}" for x in ("A", "B", "C")
        ],
        "plan_A": plans_out["A"],
        "plan_B": plans_out["B"],
        "plan_C": plans_out["C"],
        "_raw": result,
        "_ctx": ctx,
    }


def run_gs06() -> dict[str, Any]:
    conn = _seeded_conn()
    ctx = _build_context(conn)
    overlay = _load_json(FIXTURES / "gs" / "GS-04_overlay.json")
    result = engine.confirm_and_rerun_with_rules(
        ctx,
        conn,
        overlay["exception_event"],
        overlay["capacity_overrides"],
        rule_code="EXP-GS06-R01",
        customer_code="CUST-A-02",
        default_rule_code="EXP-DEFAULT-SOFT-01",
        approved_by="boss",
    )
    rules = result["rules"]
    why = str(result.get("post_rerun_brief_why") or "")
    return {
        "pre_rerun_deferred_cust_a_orders": result["pre_rerun_deferred_customer_orders"],
        "post_rerun_cust_a_on_time_pct": result["post_rerun_customer_on_time_pct"],
        "post_rerun_brief_why": why,
        "post_rerun_brief_why_contains": why,
        "EXP-GS06-R01": rules["EXP-GS06-R01"],
        "EXP-DEFAULT-SOFT-01": rules["EXP-DEFAULT-SOFT-01"],
        "default_rule_strength": result["default_rule_strength"],
        "post_rerun_plan": result["post_rerun_plan"],
    }


def run_gs07() -> dict[str, Any]:
    conn = _seeded_conn()
    return engine.preview_formula_version_30d(conn, TENANT, "otif_rate", snapshot_date=SNAPSHOT, days=30)


RUNNERS = {
    "GS-01": run_gs01,
    "GS-02": run_gs02,
    "GS-03": run_gs03,
    "GS-04": run_gs04,
    "GS-05": run_gs05,
    "GS-06": run_gs06,
    "GS-07": run_gs07,
}


_TOKEN_RE = re.compile(r"([^\.\[\]]+)|\[([^\]]+)\]")


def resolve_metric(result: dict[str, Any], metric: str) -> Any:
    tokens: list[tuple[str, str]] = []
    for dot_part, bracket_part in _TOKEN_RE.findall(metric):
        if dot_part:
            tokens.append(("key", dot_part))
        elif bracket_part:
            tokens.append(("bracket", bracket_part))
    current: Any = result
    for kind, token in tokens:
        if kind == "bracket" and "|" in token:
            keys = [k for k in token.split("|")]
            if not isinstance(current, dict):
                return None
            return [current.get(k) for k in keys]
        if isinstance(current, dict):
            if token not in current:
                return None
            current = current[token]
        else:
            return None
    return current


def _num_equal(a: Any, b: Any) -> bool:
    if isinstance(a, bool) or isinstance(b, bool):
        return a is b
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return math.isclose(float(a), float(b), rel_tol=0.0, abs_tol=1e-9)
    return a == b


def _value_equal(actual: Any, expected: Any) -> bool:
    if isinstance(actual, dict) and isinstance(expected, dict):
        return set(actual) == set(expected) and all(_value_equal(actual[k], expected[k]) for k in expected)
    if isinstance(actual, list) and isinstance(expected, list):
        return len(actual) == len(expected) and all(_value_equal(a, b) for a, b in zip(actual, expected))
    return _num_equal(actual, expected)


def check_assertion(actual: Any, op: str, expected: Any) -> bool:
    if op == "==":
        return _value_equal(actual, expected)
    if op == ">=":
        try:
            return float(actual) >= float(expected) - 1e-9
        except (TypeError, ValueError):
            return False
    if op == "<=":
        try:
            return float(actual) <= float(expected) + 1e-9
        except (TypeError, ValueError):
            return False
    if op == "contains":
        if isinstance(actual, str):
            return str(expected) in actual
        if isinstance(actual, (list, tuple, set)):
            return expected in actual
        return False
    raise ValueError(f"不支持的断言操作符: {op}")


def run_all_scenarios() -> dict[str, Any]:
    scenario_results: dict[str, dict[str, Any]] = {}
    checks: list[dict[str, Any]] = []
    for scenario_id in ("GS-01", "GS-02", "GS-03", "GS-04", "GS-05", "GS-06", "GS-07"):
        result = RUNNERS[scenario_id]()
        scenario_results[scenario_id] = result
        spec = _load_json(EXPECTED / f"{scenario_id}.json")
        for assertion in spec.get("assertions", []):
            aid = assertion["id"]
            metric = assertion["metric"]
            op = assertion["op"]
            expected = assertion["expected"]
            actual = resolve_metric(result, metric)
            ok = check_assertion(actual, op, expected)
            checks.append({
                "scenario_id": scenario_id,
                "assertion_id": aid,
                "metric": metric,
                "op": op,
                "expected": expected,
                "actual": actual,
                "passed": bool(ok),
            })
    passed = sum(1 for c in checks if c["passed"])
    failed = len(checks) - passed
    return {
        "scenario_results": scenario_results,
        "checks": checks,
        "passed": passed,
        "failed": failed,
        "total": len(checks),
    }


def main() -> int:
    outcome = run_all_scenarios()
    for c in outcome["checks"]:
        status = "PASS" if c["passed"] else "FAIL"
        print(f"[{status}] {c['assertion_id']} {c['metric']} {c['op']} expected={c['expected']!r} actual={c['actual']!r}")
    print(
        f"GS_RECONCILIATION: {'PASS' if outcome['failed'] == 0 else 'FAIL'} "
        f"scenarios=7 checks={outcome['total']} passed={outcome['passed']} failed={outcome['failed']}"
    )
    return 0 if outcome["failed"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
