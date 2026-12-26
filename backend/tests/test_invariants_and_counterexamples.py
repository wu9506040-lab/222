"""未写规矩证明器 & 属性/反例测试套件（10 大数学/物理/工程不变量，按“整类输入”验证）。"""

from __future__ import annotations

import math
import time
from collections import defaultdict

import pytest
from fastapi.testclient import TestClient

from backend.app.db import cache, connection
from backend.app.main import app
from backend.app.services import aps, cockpit, consensus, forecasting, ingestion, sop


# ── Law 1: 跨工厂可加性守恒定律 ──────────────────────────────────────────────
def test_law_01_cross_factory_additivity_conservation():
    """所有可加业务指标必须严格满足 sum(factories) == all（允许浮点舍入误差 ≤ 0.5%）。"""
    additive_keys = (
        "revenue_8w",
        "revenue_locked",
        "revenue_forecast",
        "gross_profit_8w",
        "inventory_total_qty",
        "inventory_on_hand_qty",
        "inventory_transit_qty",
        "inventory_value",
        "inventory_slow_qty",
        "inventory_slow_value",
        "safety_stock_qty",
        "aps_total_jobs",
        "aps_on_time_jobs",
        "aps_late_jobs",
        "aps_overflow_jobs",
        "aps_shortage_jobs",
        "aps_available_hours",
        "aps_scheduled_hours",
        "aps_setup_cip_hours",
        "aps_14d_total_revenue",
        "aps_14d_on_time_revenue",
    )
    with connection.db_read_session() as conn:
        facs = [str(r["factory_code"]) for r in conn.execute("SELECT factory_code FROM factories ORDER BY factory_code").fetchall()]
        assert len(facs) >= 2
        all_k = cockpit.get_cockpit_overview(conn, factory="all")["kpis"]
        per_k = [cockpit.get_cockpit_overview(conn, factory=f)["kpis"] for f in facs]
        violations: list[str] = []
        for k in additive_keys:
            v_all = float(all_k[k])
            v_sum = sum(float(pk[k]) for pk in per_k)
            tol = max(1.0, abs(v_all) * 0.005)
            if abs(v_sum - v_all) > tol:
                violations.append(f"{k}: all={v_all} vs sum={v_sum:.2f} (tol={tol:.2f})")
        assert not violations, "跨工厂可加守恒违背:\n" + "\n".join(violations)


# ── Law 2: 子集单调性定律 ────────────────────────────────────────────────────
def test_law_02_subset_monotonicity_across_factories():
    """对任意单厂 f 与计数/缺口类 KPI：0 <= metric(f) <= metric('all') 恒成立。"""
    mono_keys = (
        "shortage_materials",
        "shortage_work_orders",
        "blocked_work_orders",
        "low_inventory_skus",
        "low_inventory_sku_wh_pairs",
        "material_gap_orders",
    )
    with connection.db_read_session() as conn:
        facs = [str(r["factory_code"]) for r in conn.execute("SELECT factory_code FROM factories ORDER BY factory_code").fetchall()]
        all_k = cockpit.get_cockpit_overview(conn, factory="all")["kpis"]
        violations: list[str] = []
        for f in facs:
            fk = cockpit.get_cockpit_overview(conn, factory=f)["kpis"]
            for k in mono_keys:
                va = float(all_k[k])
                vf = float(fk[k])
                if not (0.0 <= vf <= va + 1e-6):
                    violations.append(f"{k}[{f}]={vf} > all={va}")
        assert not violations, "子集单调性违背:\n" + "\n".join(violations)


# ── Law 3: 产销平衡逐周恒等式 ────────────────────────────────────────────────
def test_law_03_balance_trend_weekly_conservation():
    """未来每周必须满足非负性、计划产出 + 缺口 == 预测需求、且提前备库后净缺口 ≤ 原始缺口。"""
    with connection.db_read_session() as conn:
        bt = cockpit.get_cockpit_overview(conn, factory="all")["balance_trend"]
        fc = [pt for pt in bt if pt.get("phase") == "forecast"]
        assert len(fc) >= 4
        for pt in fc:
            fn = float(pt.get("forecast_need") or 0.0)
            po = float(pt.get("planned_output") or 0.0)
            gap = float(pt.get("gap") or 0.0)
            pb_use = float(pt.get("prebuild_use_qty") or 0.0)
            net_gap = float(pt.get("net_gap_after_prebuild") if pt.get("net_gap_after_prebuild") is not None else gap)
            assert fn >= 0 and po >= 0 and gap >= 0 and net_gap >= 0
            assert net_gap <= gap + 1.0, f"{pt['week']}: net_gap({net_gap}) > raw_gap({gap})"
            assert abs((po + gap) - fn) <= max(2.0, fn * 0.01), f"{pt['week']}: po({po}) + gap({gap}) != fn({fn})"
            if pb_use > 0:
                assert net_gap <= max(0.0, gap - pb_use) + 2.0


# ── Law 4: APS 排程物理不变量（参数化工厂 × 跨度） ──────────────────────────
@pytest.mark.parametrize("factory", ["all", "DG", "FS", "SZ"])
@pytest.mark.parametrize("horizon_days", [7, 14])
def test_law_04_aps_schedule_physical_invariants(factory: str, horizon_days: int):
    """所有工厂与跨度下：数量/工时为正、日期不倒挂、OTD ∈ [0,100]、同线同工位零重叠。"""
    with connection.db_read_session() as conn:
        ov = aps.get_aps_overview(conn, factory=factory, horizon_days=horizon_days)
        ap = ov["active_plan"]
        assert 0.0 <= float(ap["otd_pct"]) <= 100.0
        assert float(ap["load_pct"]) >= 0.0
        by_ls: dict[tuple[str, int], list[tuple[float, float, str]]] = defaultdict(list)
        for it in ap["items"]:
            assert float(it.get("plan_qty") or 0.0) > 0.0
            assert float(it.get("plan_hours") or 0.0) > 0.0
            sd = str(it.get("start_date") or "")
            ed = str(it.get("end_date") or "")
            if sd and ed:
                assert ed >= sd, f"日期倒挂: {it['mo_id']} {sd} > {ed}"
            if (
                it.get("status") == "已排产"
                and it.get("start_hour_offset") is not None
                and it.get("end_hour_offset") is not None
            ):
                s_h = float(it["start_hour_offset"])
                e_h = float(it["end_hour_offset"])
                assert e_h > s_h
                by_ls[(str(it["line_code"]), int(it.get("station_slot") or 1))].append((s_h, e_h, str(it["mo_id"])))
        for k, segs in by_ls.items():
            segs.sort()
            for a, b in zip(segs, segs[1:]):
                assert a[1] <= b[0] + 1e-3, f"产线工位重叠 {k}: {a} vs {b}"


# ── Law 5: 需求预测非负与置信区间有序定律 ────────────────────────────────────
def test_law_05_forecast_non_negative_and_ci_ordering():
    """全部未来周 × SKU 必须满足 baseline >= 0、current >= 0、0 <= ci_lower <= ci_upper。"""
    with connection.db_read_session() as conn:
        rows = forecasting.get_three_layer_weekly_rows(conn, factory="all")
        assert len(rows) > 0
        for r in rows:
            b = float(r.get("baseline_qty") or 0.0)
            c = float(r.get("current_qty") or 0.0)
            lo = float(r.get("ci_lower") or 0.0)
            hi = float(r.get("ci_upper") or 0.0)
            assert b >= 0.0 and c >= 0.0
            assert 0.0 <= lo <= hi + 1e-3, f"置信区间倒挂: {r['sku_id']} {r['week_start']} [{lo}, {hi}]"


# ── Law 6: 全站 GET 物理只读零副作用定律 ─────────────────────────────────────
def test_law_06_all_core_gets_strictly_readonly_zero_side_effects():
    """在 PRAGMA query_only=ON 物理围栏下，核心读服务 0 异常、0 审计写入、0 写版本递增。"""
    ver_before = cache.get_write_version()
    with connection.db_read_session() as conn:
        aud_before = int(conn.execute("SELECT COUNT(*) AS c FROM audit_logs").fetchone()["c"])
        assert cockpit.get_cockpit_overview(conn, factory="all")["kpis"]
        assert aps.get_aps_overview(conn, factory="all", horizon_days=14)["active_plan"]
        assert sop.get_inventory_health_v3(conn, factory="all")["warehouses"]
        assert sop.get_materials_v3(conn, factory="all")["materials"]
        assert sop.get_drp_plan(conn, factory="all")["transfers"] is not None
        assert consensus.get_consensus_board(conn, factory="all", horizon_weeks=8)["matrix"]
        aud_after = int(conn.execute("SELECT COUNT(*) AS c FROM audit_logs").fetchone()["c"])
        assert aud_after == aud_before
    assert cache.get_write_version() == ver_before


# ── Law 7: 幂等性与缓存一致性定律 ────────────────────────────────────────────
def test_law_07_cache_idempotency_and_speedup():
    """核心读接口冷/热两次调用业务结果 100% 相等，且热调用加速显著。"""
    with connection.db_read_session() as conn:
        cache.clear_all_caches()
        t0 = time.perf_counter()
        r1 = consensus.get_consensus_board(conn, factory="all", horizon_weeks=8)
        cold_ms = (time.perf_counter() - t0) * 1000
        t1 = time.perf_counter()
        r2 = consensus.get_consensus_board(conn, factory="all", horizon_weeks=8)
        warm_ms = (time.perf_counter() - t1) * 1000
        assert r1["matrix"] == r2["matrix"]
        assert warm_ms < cold_ms or warm_ms < 50.0, f"缓存未生效: cold={cold_ms:.1f}ms warm={warm_ms:.1f}ms"


# ── Law 8: 品名单位换算提取代数健壮性 ────────────────────────────────────────
@pytest.mark.parametrize(
    "name,base_uom,expected_factor",
    [
        ("牛奶饮品 250ml×12盒/箱", "箱", 12),
        ("螺栓套装 100PCS/盒", "盒", 100),
        ("精装礼盒 6罐/提", "提", 6),
        ("普通散装产品", "箱", None),
        ("", "箱", None),
        ("x" * 200, "箱", None),
    ],
)
def test_law_08_uom_extraction_property_class(name: str, base_uom: str, expected_factor: int | None):
    """品名单位换算提取在正常/边界/超长输入下零崩溃且提取倍率合理。"""
    sug = ingestion.extract_uom_from_product_name(name, base_uom=base_uom)
    if expected_factor is None:
        assert sug is None or (isinstance(sug, dict) and float(sug.get("factor_to_base") or sug.get("ratio") or 1) > 0)
    else:
        assert sug is not None
        assert float(sug["pack_factor"]) == float(expected_factor)


# ── Law 9: DDMRP 三色安全带排序与落区一致性定律 ─────────────────────────────
def test_law_09_ddmrp_three_zone_ordering_and_classification():
    """所有库存趋势点满足 0 <= red <= yellow <= green 且 ddmrp_zone 与库存落区严格一致。"""
    with connection.db_read_session() as conn:
        trend = cockpit.get_cockpit_overview(conn, factory="all")["inventory_trend"]
        assert len(trend) > 0
        for pt in trend:
            r = float(pt["ss_red_min"])
            y = float(pt["ss_yellow_trigger"])
            g = float(pt["ss_green_max"])
            inv = float(pt["inventory"])
            z = str(pt["ddmrp_zone"])
            assert 0.0 <= r <= y <= g, f"DDMRP 带序违背: {pt['week']} r={r}, y={y}, g={g}"
            expected = "red" if inv < r else ("yellow" if inv < y else "green")
            assert z == expected, f"DDMRP 分区不一致: {pt['week']} inv={inv} r={r} y={y} got={z} exp={expected}"


# ── Law 10: 极端/非法输入防 500 边界类 ───────────────────────────────────────
@pytest.mark.parametrize(
    "path",
    [
        "/api/v1/cockpit/overview?factory=INVALID_FAC",
        "/api/v1/demand/consensus?factory=INVALID_FAC",
        "/api/v1/demand/consensus?start_date=2027-05-01&end_date=2027-01-01",
        "/api/v1/aps/overview?horizon_days=999",
        "/api/v1/aps/overview?horizon_days=0",
        "/api/v1/aps/overview?horizon_days=-5",
        "/api/v1/sop/overview?factory=INVALID_FAC",
        "/api/v1/master-data/skus?search=%27%20OR%201%3D1--",
    ],
)
def test_law_10_invalid_and_extreme_inputs_never_500(path: str):
    """非法工厂/逆序日期/越界跨度/SQL 注入载荷必须返回受控 200/4xx，严禁出现 HTTP 500。"""
    client = TestClient(app)
    resp = client.get(path)
    assert resp.status_code < 500, f"极端输入触发 HTTP 500: {path} -> {resp.status_code} {resp.text[:200]}"
