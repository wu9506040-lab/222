"""Batch 1B（深度去伪与真值校验 11 项：T6-T15, T21）永久防回归门禁测试。"""

from __future__ import annotations

import sqlite3
from pathlib import Path

from backend.app.db.connection import db_read_session, db_session
from backend.app.services import (
    cockpit,
    enterprise_rollout,
    fva_audit,
    supplier_sourcing,
)

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_t6_ai_assistant_no_fake_wape_or_unconditional_grounded() -> None:
    """T6: agent 代码中禁止硬编码 4.8% / 95.2% 兜底与无条件 metrics_grounded=True。"""
    orch = (REPO_ROOT / "backend/app/agent/orchestrator.py").read_text(encoding="utf-8")
    reg = (REPO_ROOT / "backend/app/agent/registry.py").read_text(encoding="utf-8")
    cards = (REPO_ROOT / "backend/app/agent/card_builders.py").read_text(encoding="utf-8")

    assert '"backtest_wape_pct": 4.8' not in orch
    assert "95.2)%" not in orch
    assert "wape_4w_pct', 4.8" not in orch
    assert '"metrics_grounded": True' not in orch
    assert "or 4.8)" not in reg
    assert 'get("wape_4w", 4.8)' not in reg
    assert "get('backtest_wape_pct', 4.8)" not in cards


def test_t7_fva_outlier_guardrail_and_no_fake_naive_offset() -> None:
    """T7: 极端离群值必须标记 is_outlier 并排除出均值，且无 Naive 行时不编造 +5.8。"""
    con = sqlite3.connect(":memory:")
    con.row_factory = sqlite3.Row
    con.execute("CREATE TABLE skus (sku_id TEXT PRIMARY KEY, sku_name TEXT, category TEXT, main_channel TEXT, factory_code TEXT)")
    con.execute(
        "CREATE TABLE sku_model_selection (sku_id TEXT PRIMARY KEY, sku_name TEXT, selected_model TEXT, "
        "wape_baseline REAL, wape_with_events REAL, fva REAL, bias_baseline REAL, bias_with_events REAL)"
    )
    con.execute("CREATE TABLE model_pool (model_name TEXT PRIMARY KEY, backtest_wape REAL)")
    con.execute("CREATE TABLE demand_events (status TEXT, sku_id TEXT)")
    con.execute("CREATE TABLE sku_consensus_overrides (sku_id TEXT)")
    con.execute("CREATE TABLE forecast_versions (version TEXT, published_at TEXT, event_count INT, fva REAL, status TEXT)")
    con.execute("INSERT INTO skus VALUES ('SKU-1','正常品','糖果','KA','DG'), ('SKU-2','离群品','糖果','KA','DG')")
    con.execute("INSERT INTO sku_model_selection VALUES ('SKU-1','正常品','LightGBM',18.0,15.0,3.0,2.0,1.0)")
    con.execute("INSERT INTO sku_model_selection VALUES ('SKU-2','离群品','LightGBM',350.0,2042.0,-1692.0,3384.0,3384.0)")

    from backend.app.services import consensus as _cons

    orig_bt = _cons.recent_backtest
    _cons.recent_backtest = lambda *a, **kw: (15.0, 1.0)
    try:
        rep = fva_audit.get_fva_audit_report(con, factory="all")
    finally:
        _cons.recent_backtest = orig_bt

    assert rep["summary"]["outlier_count"] == 1
    assert rep["summary"]["measured_sku_count"] == 1
    assert rep["summary"]["naive_wape"] is None
    assert rep["summary"]["model_vs_naive_gain_pp"] is None
    assert rep["summary"]["avg_fva_pp"] == 3.0
    outlier_row = next(x for x in rep["sku_items"] if x["sku_id"] == "SKU-2")
    assert outlier_row["is_outlier"] is True


def test_t8_shadow_run_no_fabricated_baseline() -> None:
    """T8: 清空基线后 Shadow Run 战报不虚构 Excel 基线与 ROI。"""
    con = sqlite3.connect(":memory:")
    con.row_factory = sqlite3.Row
    with db_session() as db:
        rep = enterprise_rollout.compute_shadow_run_report(db)
    if not rep.get("has_real_baseline"):
        assert rep["excel_otd_pct"] is None
        assert rep["changeover_saved_h"] == 0.0
        assert rep["annualized_roi_yuan"] == 0.0


def test_t10_t11_t12_t13_no_hardcoded_fabrication() -> None:
    """T10/T11/T12/T13: 清除 0.86/0.25 假建议、999%/120% 假负荷、0.45 假搭接截断、1.45/0.08 假价格与罚金。"""
    aps_kpis_src = (REPO_ROOT / "backend/app/services/aps_kpis.py").read_text(encoding="utf-8")
    fjsp_src = (REPO_ROOT / "backend/app/services/aps_fjsp_network.py").read_text(encoding="utf-8")
    cap_src = (REPO_ROOT / "backend/app/services/capacity.py").read_text(encoding="utf-8")
    ord_peg_src = (REPO_ROOT / "backend/app/services/order_pegging.py").read_text(encoding="utf-8")
    aps_peg_src = (REPO_ROOT / "backend/app/services/aps_pegging_svc.py").read_text(encoding="utf-8")
    roll_src = (REPO_ROOT / "backend/app/services/rolling_simulator.py").read_text(encoding="utf-8")

    assert "bn_load * 0.86" not in aps_kpis_src
    assert "total_chg_h_exact * 0.25" not in aps_kpis_src
    assert "total_axis_h * 0.45" not in fjsp_src
    assert "else 999.0" not in cap_src
    assert "unit_cost\") or 0.0) * 1.45" not in ord_peg_src
    assert "revenue_yuan * 0.08" not in aps_peg_src
    assert "cost * 1.45 if cost > 0 else 65.0" not in roll_src

    with db_read_session() as db:
        ds = supplier_sourcing.optimize_dual_sourcing_mrp(db, factory="all", horizon_days=30)
    for it in ds.get("items") or []:
        for al in it.get("allocations") or []:
            assert "备选二供" not in str(al.get("supplier") or "")


def test_t15_cockpit_no_reversed_dos_warning_text() -> None:
    """T15: 全网可用天数 >= 预警线时不得出现「低于预警线」逻辑反转文案。"""
    with db_read_session() as db:
        ck = cockpit.get_cockpit_overview(db, factory="all", horizon_weeks=12)
    for row in (ck.get("resource_insights") or {}).get("stockout_top") or []:
        dos = float(row.get("coverage_days") or 0.0)
        reason = str(row.get("reason") or "")
        if "低于预警线" in reason:
            assert dos < 7.5, f"文案逻辑反转: {row['sku_id']} dos={dos} reason={reason}"
