"""WP-06 Core SSOT Metric Reconciliation, De-Margin Cleanup, Scorecard & FVA/Bias Truth tests."""

from __future__ import annotations

import re
from pathlib import Path

from backend.app.db.connection import get_connection
from backend.app.services import (
    accountability,
    aps,
    cockpit,
    consensus,
    fva_audit,
    planning_policy,
    sandbox_engine,
    simulator,
    sop,
)

REPO_ROOT = Path(__file__).resolve().parents[2]

OWNED_FILES = [
    REPO_ROOT / "backend" / "app" / "services" / "cockpit.py",
    REPO_ROOT / "backend" / "app" / "services" / "accountability.py",
    REPO_ROOT / "backend" / "app" / "services" / "consensus.py",
    REPO_ROOT / "backend" / "app" / "services" / "fva_audit.py",
    REPO_ROOT / "backend" / "app" / "services" / "simulator.py",
    REPO_ROOT / "backend" / "app" / "services" / "sandbox_engine.py",
    REPO_ROOT / "frontend" / "src" / "components" / "GlobalSimBar.tsx",
    REPO_ROOT / "frontend" / "src" / "pages" / "CockpitPage.tsx",
    REPO_ROOT / "frontend" / "src" / "pages" / "DemandPage.tsx",
    REPO_ROOT / "frontend" / "src" / "pages" / "DecisionCenterPage.tsx",
    REPO_ROOT / "frontend" / "src" / "pages" / "InventoryKittingPage.tsx",
]


def test_wp06_scorecard_otd_matches_aps_and_unplanned_downtime() -> None:
    """1. Scorecard OTD == APS overview OTD (not fake 100%) and unplanned downtime reads Chinese '否'."""
    conn = get_connection()
    try:
        sc = accountability.get_accountability_scorecard(conn, factory="all")
        ap = aps.get_aps_overview(conn, factory="all", horizon_days=14)
        aps_otd = round(float(ap["active_plan"]["otd_pct"]), 1)

        planning_pillar = next(p for p in sc["pillars"] if p["key"] == "planning")
        otd_metric = next(m for m in planning_pillar["metrics"] if "OTD" in m["label"])
        assert sc["aps_otd_pct"] == aps_otd
        assert otd_metric["value"] == f"{aps_otd:.1f}%"
        # Real DB has shortage/late jobs -> must not be fake 100.0% from empty active_aps_schedule
        if int(ap["active_plan"].get("on_time_jobs") or 0) < int(ap["active_plan"].get("total_jobs") or 0):
            assert aps_otd < 100.0
            assert planning_pillar["score"] < 100.0

        # Unplanned downtime must include rows where is_planned = '否'
        expected_unplanned = round(
            float(
                conn.execute(
                    "SELECT COALESCE(SUM(impact_h), 0) FROM downtime_events WHERE is_planned IN (0, '0', '否')"
                ).fetchone()[0]
                or 0.0
            ),
            1,
        )
        assert sc["unplanned_downtime_hours"] == expected_unplanned
        assert expected_unplanned > 0.0
    finally:
        conn.close()


def test_wp06_cockpit_card1_achieve_card2_shortage_card3_bottleneck() -> None:
    """2 & 3. Cockpit Card 1 achieve rate, Card 2 shortage SKUs == /sop unique set, Card 3 bottleneck == APS Card 2."""
    conn = get_connection()
    try:
        ck = cockpit.get_cockpit_overview(conn, factory="all")
        ih = sop.get_inventory_health_v3(conn, factory="all")
        ap = aps.get_aps_overview(conn, factory="all", horizon_days=14)
        k = ck["kpis"]

        # Card 1: achievement rate strictly revenue_8w / target_revenue_8w * 100
        expected_achieve = round(float(k["revenue_8w"]) / float(k["target_revenue_8w"]) * 100.0, 1)
        assert k["target_achieve_pct"] == expected_achieve

        # Card 2: unique shortage SKU count matching /sop (NOT 80/80 fallback)
        sop_shortage_skus = {
            str(a["sku_id"])
            for a in (ih.get("alerts") or [])
            if str(a.get("severity") or "") == "shortage" and a.get("sku_id")
        }
        assert k["low_inventory_skus"] == len(sop_shortage_skus)
        assert k["low_inventory_skus"] < len(ih.get("products") or [])

        # Card 3: bottleneck sorted by (risk_jobs DESC, load_pct DESC) matching APS Card 2
        aps_bn = ap["bottleneck_line"]
        assert aps_bn is not None
        assert k["bottleneck_line_code"] == aps_bn["line_code"]
        assert k["bottleneck_line_name"] == aps_bn["line_name"]
        assert k["bottleneck_load_pct"] == round(float(aps_bn["load_pct"]), 1)
        assert ck["resource_insights"]["bottleneck_line"]["line_code"] == aps_bn["line_code"]
        assert ck["resource_insights"]["bottleneck_line"]["load_pct"] == aps_bn["load_pct"]
    finally:
        conn.close()


def test_wp06_consensus_bias_and_fva_truth() -> None:
    """4. Consensus Bias uses real backtest SUM(pred-actual)/SUM(|actual|), unified across 3 places; FVA has no 100x blowup."""
    conn = get_connection()
    try:
        wape_bt, bias_bt = consensus.recent_backtest(conn, factory="all")
        scope = consensus.get_scope(conn, version=None, factory="all")
        fva_rep = fva_audit.get_fva_audit_report(conn, factory="all")
        ck = cockpit.get_cockpit_overview(conn, factory="all")

        # Unified Bias across demand KPI card, FVA banner, and cockpit overview
        assert scope["summary"]["bias_4w"] == bias_bt
        assert fva_rep["summary"]["avg_bias_pct"] == bias_bt
        assert ck["kpis"]["bias_4w"] == bias_bt
        assert 0.0 < wape_bt <= 18.0

        # Ensure Bias is NOT the fabricated (wape - 12.0) * 0.45 formula
        fake_bias = round(min(4.8, max(-4.8, (wape_bt - 12.0) * 0.45)), 1)
        assert bias_bt != fake_bias

        # FVA version_trend must NOT have 100x blowup (all within reasonable +-15 pp range)
        for vt in fva_rep["version_trend"]:
            assert -15.0 <= float(vt["fva_pp"]) <= 15.0, f"100x FVA blowup in version_trend: {vt}"

        assert -15.0 <= float(fva_rep["summary"]["avg_fva_pp"]) <= 15.0

        # SKU-1001 has wape_baseline=3.0 vs wape_with_events=9.2 -> fva_pp must be negative (-6.2), NOT +2.0
        sku_1001 = next((x for x in (fva_rep.get("sku_items") or []) if x["sku_id"] == "SKU-1001"), None)
        assert sku_1001 is not None
        assert sku_1001["fva_pp"] != 2.0
        assert sku_1001["fva_pp"] < 0.0
    finally:
        conn.close()


def test_wp06_promo_and_sandbox_real_sales_revenue() -> None:
    """Promo simulation and sandbox/simulator expose real sales_revenue_yuan (qty * unit_price) and policy rates."""
    conn = get_connection()
    try:
        promo = consensus.simulate_promo_batch(
            conn,
            sku_ids=["SKU-1001", "SKU-1002"],
            lift_pct=20.0,
            discount_rate=0.92,
            promo_cost_yuan=15000.0,
        )
        total_inc = 0.0
        for imp in promo["sku_impacts"]:
            expected_rev = round(float(imp["delta_qty"]) * float(imp["unit_price"]), 1)
            assert imp["sales_revenue_delta_yuan"] == expected_rev
            total_inc += expected_rev
        assert abs(float(promo["summary"]["incremental_sales_revenue_yuan"]) - round(total_inc, 1)) <= 0.5

        kpis, _, _ = sandbox_engine._extract_kpis(conn, "all")
        pol = planning_policy.get_shared_policy(conn)["policy"]
        wb = kpis["financial_whitebox"]
        assert kpis["sales_revenue_yuan"] == wb["sales_revenue_yuan"]
        assert kpis["sales_revenue_yuan"] == wb["revenue_yuan"]
        assert kpis["sales_revenue_wan"] == round(wb["sales_revenue_yuan"] / 10000.0, 2)
        assert kpis["sales_revenue_wan"] > kpis["net_profit_wan"]
        assert wb["setup_cip_rate_per_hour"] == float(pol.get("changeover_downtime_cost_per_hour", 380.0))

        sim = simulator.recompute(
            conn,
            params={"event_type": "insert", "sku_id": "SKU-1002", "qty": 500, "line_code": "L4"},
            factory="all",
        )
        assert sim["diff"]["new_sales_revenue_wan"] > 0
        assert "sales_revenue_delta_wan" in sim["diff"]
    finally:
        conn.close()


def test_wp06_source_cleanup_and_frontend_guards() -> None:
    """5. Zero banned de-margin hacks / undefined趋势 / 60-item truncation / hardcoded 6800 across owned files."""
    banned_patterns = [
        r"\.replace\(/毛利",
        r"预测净毛利",
        r"净利润同向变动",
        r"销售金额率",
        r"undefined趋势",
        r"预计净毛利",
    ]
    for path in OWNED_FILES:
        text = path.read_text(encoding="utf-8")
        for pat in banned_patterns:
            assert not re.search(pat, text), f"Banned pattern {pat!r} found in {path.name}"

    # Verify CockpitPage handles 8/12/24/52 windows without undefined (v14.6: month-facing labels)
    cockpit_tsx = (REPO_ROOT / "frontend" / "src" / "pages" / "CockpitPage.tsx").read_text(encoding="utf-8")
    assert "8: '未来 2 个月'" in cockpit_tsx
    assert "24: '未来 6 个月'" in cockpit_tsx
    assert "52: '未来 12 个月'" in cockpit_tsx

    # Verify DecisionCenterPage dedup regex & no hardcoded 6800 / || 68
    dec_tsx = (REPO_ROOT / "frontend" / "src" / "pages" / "DecisionCenterPage.tsx").read_text(encoding="utf-8")
    assert "^(?:del|kit|con|late|short)-" in dec_tsx
    assert "* 6800" not in dec_tsx
    assert "unit_price || 68" not in dec_tsx
    assert "risk_level" in dec_tsx
    assert "target_route" in dec_tsx

    # Verify InventoryKittingPage has no 60-item truncation, separates partial kitting, and reads /sop/health
    inv_tsx = (REPO_ROOT / "frontend" / "src" / "pages" / "InventoryKittingPage.tsx").read_text(encoding="utf-8")
    assert ".slice(0, 60)" not in inv_tsx
    assert "/sop/health" in inv_tsx
    assert "partialJobs" in inv_tsx
    assert "lineNaturalOrder" in inv_tsx

    # Verify consensus.py has no hardcoded WHERE f.version = 'v1.0' in recent_backtest
    cons_py = (REPO_ROOT / "backend" / "app" / "services" / "consensus.py").read_text(encoding="utf-8")
    assert "WHERE f.version = 'v1.0'" not in cons_py
    assert "(wape_val - 12.0) * 0.45" not in cons_py
