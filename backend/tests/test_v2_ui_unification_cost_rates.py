"""SCM v2 UI 合一（成本显示收口）回归：未配置作业成本单价时不得伪装成真实 0 元成本。"""
from __future__ import annotations

import copy
import json
import sqlite3
from pathlib import Path

from backend.app.services import (
    v2_business_dictionary as dict_svc,
    v2_control_plane as cp_svc,
    v2_experience_rules as rule_svc,
    v2_planning_engine as engine,
    v2_planning_service as plan_svc,
)

ROOT = Path(__file__).resolve().parents[2]
FIX = ROOT / "backend" / "tests" / "v2_golden" / "fixtures"


def _seed_conn() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:", check_same_thread=False)
    conn.row_factory = sqlite3.Row
    cp_svc.seed_control_plane_rows(conn, json.loads((FIX / "pg_cfg_control_plane_versions.json").read_text(encoding="utf-8")))
    dict_svc.seed_dictionary_rows(conn, json.loads((FIX / "pg_cfg_business_dictionary.json").read_text(encoding="utf-8")))
    rule_svc.seed_experience_rule_rows(conn, json.loads((FIX / "pg_ai_experience_rules.json").read_text(encoding="utf-8")))
    baseline = json.loads((FIX / "baseline_work_orders.json").read_text(encoding="utf-8"))["work_orders"]
    plan_svc.save_baseline_work_orders(conn, "T_GD01", "FAC01", baseline)
    return conn


def test_unconfigured_cost_rates_flag_false_and_no_fake_configured_cost():
    conn = _seed_conn()
    ctx, _ = plan_svc.build_request_context(conn, "T_GD01", "FAC01")
    ev = engine.evaluate_plan(ctx, ctx.baseline_work_orders)
    fin = ev["financials"]
    assert fin["cost_rates_configured"] is False
    assert all(float(v) == 0.0 for v in fin["params"].values())
    # 数值槽位保持向后兼容，但前端必须以 cost_rates_configured=False 展示“未配置成本单价”而非 0.00 元
    assert fin["operational_cost_delta"] == 0.0


def test_configured_cost_rates_compute_operational_cost_delta():
    conn = _seed_conn()
    ctx, _ = plan_svc.build_request_context(conn, "T_GD01", "FAC01")
    ctx = copy.deepcopy(ctx)
    ctx.constraints_5m1e = {
        **dict(ctx.constraints_5m1e or {}),
        "overtime_cost_per_hour": 120.0,
        "changeover_cost_per_event": 15.0,
        "shortage_penalty_per_unit": 8.0,
    }
    ev = engine.evaluate_plan(ctx, ctx.baseline_work_orders)
    fin = ev["financials"]
    assert fin["cost_rates_configured"] is True
    assert fin["params"] == {
        "overtime_cost_per_hour": 120.0,
        "changeover_cost_per_event": 15.0,
        "shortage_penalty_per_unit": 8.0,
    }
    expected_changeover = round(float(ev["kpis"]["changeover_count"]) * 15.0, 2)
    assert fin["changeover_cost"] == expected_changeover
    assert fin["operational_cost_delta"] == round(fin["overtime_cost"] + fin["changeover_cost"] + fin["shortage_penalty_cost"], 2)
    assert fin["operational_cost_delta"] > 0

    # 只配置任一单价也视为“已配置”，其余未配置项按 0 计，不阻断其余真实成本计算
    ctx_partial = copy.deepcopy(ctx)
    ctx_partial.constraints_5m1e = {
        **dict(ctx_partial.constraints_5m1e or {}),
        "overtime_cost_per_hour": 0.0,
        "changeover_cost_per_event": 0.0,
        "shortage_penalty_per_unit": 5.0,
    }
    fin_partial = engine.evaluate_plan(ctx_partial, ctx_partial.baseline_work_orders)["financials"]
    assert fin_partial["cost_rates_configured"] is True
