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


# ── Law 11: 生产态敏感 GET 鉴权门禁 (31/31) ───────────────────────────────────
SENSITIVE_GET_ENDPOINTS = [
    "/api/v1/aps/dispatch-sheet/export",
    "/api/v1/aps/executable-plan/export",
    "/api/v1/ops/exports/cockpit",
    "/api/v1/config-center/processes",
    "/api/v1/config-center/sku-line-rates",
    "/api/v1/config-center/bootstrap",
    "/api/v1/config-center/units",
    "/api/v1/config-center/units/SKU-1001",
    "/api/v1/config-center/quarantine",
    "/api/v1/config/effective-constraints",
    "/api/v1/config/one-screen",
    "/api/v1/config/bundle",
    "/api/v1/config/llm",
    "/api/v1/core/config",
    "/api/v1/demand/forecast-config",
    "/api/v1/demand/fva-audit",
    "/api/v1/demo-pack/status",
    "/api/v1/sop/briefing/export",
    "/api/v1/ops/root-cause-audit",
    "/api/v1/config/alert-rules",
    "/api/v1/governance/center",
    "/api/v1/governance/change-requests/next",
    "/api/v1/master-data/factories",
    "/api/v1/master-data/warehouses",
    "/api/v1/master-data/channels",
    "/api/v1/master-data/production-lines",
    "/api/v1/master-data/skus",
    "/api/v1/master-data/materials",
    "/api/v1/master-data/bom-items",
    "/api/v1/master-data/unit-conversions",
    "/api/v1/config-center/industry-packs/custom",
]


def test_law_11_sensitive_gets_require_auth_in_production(monkeypatch):
    """生产态下 31 个敏感 GET 接口未登录一律返回 401；开发态保持免登录可看。"""
    client = TestClient(app)
    assert len(SENSITIVE_GET_ENDPOINTS) == 31
    monkeypatch.setenv("PLATFORM_ENV", "production")
    for ep in SENSITIVE_GET_ENDPOINTS:
        r = client.get(ep)
        assert r.status_code == 401, f"生产态未拦阻敏感 GET: {ep} -> {r.status_code}"

    monkeypatch.setenv("PLATFORM_ENV", "development")
    for ep in (
        "/api/v1/config-center/bootstrap",
        "/api/v1/config/one-screen",
        "/api/v1/master-data/factories",
        "/api/v1/governance/center",
        "/api/v1/demo-pack/status",
    ):
        r = client.get(ep)
        assert r.status_code == 200, f"开发态误拦阻演示 GET: {ep} -> {r.status_code}"


# ── Law 12: 核心 GET 接口零副作用 / 零写库门禁 ─────────────────────────────────
def test_law_12_fixed_mutating_gets_never_mutate_db():
    """修复后的 7 个原写库 GET 接口调用后，写版本号与审计日志行数均不得增长。"""
    from backend.app.db.cache import get_write_version

    client = TestClient(app)
    # 预热一次确保非空库只读稳定
    client.get("/api/v1/config-center/bootstrap")
    with connection.db_read_session() as conn:
        wv_before = get_write_version(conn)
        aud_before = int(conn.execute("SELECT COUNT(*) FROM audit_logs").fetchone()[0])

    for ep in (
        "/api/v1/aps/diagnostics",
        "/api/v1/factors/studio",
        "/api/v1/config-center/bootstrap",
        "/api/v1/execution/dashboard",
        "/api/v1/weather/current",
        "/api/v1/weather/query",
        "/api/v1/weather/business-context",
    ):
        r = client.get(ep)
        assert r.status_code == 200, f"GET 异常: {ep} -> {r.status_code}"

    with connection.db_read_session() as conn:
        wv_after = get_write_version(conn)
        aud_after = int(conn.execute("SELECT COUNT(*) FROM audit_logs").fetchone()[0])

    assert wv_after == wv_before, f"GET 请求偷增了写版本号: {wv_before} -> {wv_after}"
    assert aud_after == aud_before, f"GET 请求偷写了审计日志: {aud_before} -> {aud_after}"


# ── Law 13: PG15 schema 对齐与 SQLite 专有语法清零 ────────────────────────────
def test_law_13_pg15_schema_parity_and_zero_forbidden_sqlite_idioms():
    """schema.sql 与 schema_pg.sql 表集合对齐、skus.shelf_life_days 可空、服务层 0 sqlite_master/INSERT OR REPLACE。"""
    import re
    from pathlib import Path

    root = Path(__file__).resolve().parents[1] / "app"
    sqlite_sql = (root / "db" / "schema.sql").read_text(encoding="utf-8")
    pg_sql = (root / "db" / "schema_pg.sql").read_text(encoding="utf-8")

    pat = re.compile(r"CREATE\s+TABLE\s+IF\s+NOT\s+EXISTS\s+([a-zA-Z0-9_]+)", re.IGNORECASE)
    sq_tables = {m.group(1).lower() for m in pat.finditer(sqlite_sql)}
    pg_tables = {m.group(1).lower() for m in pat.finditer(pg_sql)}

    for req_tbl in ("autonomy_green_digest", "planning_feature_registry", "seed_state"):
        assert req_tbl in sq_tables, f"schema.sql 缺少 {req_tbl}"
        assert req_tbl in pg_tables, f"schema_pg.sql 缺少 {req_tbl}"
    assert sq_tables == pg_tables, f"SQLite/PG15 表集合不一致: only_sqlite={sq_tables - pg_tables}, only_pg={pg_tables - sq_tables}"

    for label, txt in (("schema.sql", sqlite_sql), ("schema_pg.sql", pg_sql)):
        m_skus = re.search(r"CREATE\s+TABLE\s+IF\s+NOT\s+EXISTS\s+skus\s*\((.*?)\);", txt, re.IGNORECASE | re.DOTALL)
        assert m_skus is not None
        m_col = re.search(r"shelf_life_days[^\n,]+", m_skus.group(1))
        assert m_col is not None and "NOT NULL" not in m_col.group(0).upper(), f"{label} 中 skus.shelf_life_days 不应为 NOT NULL: {m_col.group(0) if m_col else None}"

    offenders: list[str] = []
    for folder in ("services", "core"):
        for fp in sorted((root / folder).glob("*.py")):
            src = fp.read_text(encoding="utf-8")
            for forbidden in ("sqlite_master", "INSERT OR REPLACE"):
                if forbidden in src:
                    offenders.append(f"{folder}/{fp.name}: {forbidden}")
    assert not offenders, f"残留禁止的 SQLite 专有语法: {offenders}"


# ── Law 14: DDMRP 动态安全库存线与受限产能补货防掉零定律 ──────────────────────
def test_law_14_cockpit_ddmrp_replenishment_never_zeros_and_dynamic_ss():
    """两年预测跨度下，全公司及三厂安全库存线随需求动态波动且库存结余不掉零；富余厂(FS)低水位周数 <= 1。"""
    with connection.db_read_session() as conn:
        for fac in ("all", "DG", "FS", "SZ"):
            for hw in (12, 104):
                ov = cockpit.get_cockpit_overview(conn, factory=fac, horizon_weeks=hw)
                inv_fut = [x for x in (ov.get("inventory_trend") or []) if x.get("phase") == "forecast"]
                assert len(inv_fut) >= 8
                ss_set = {round(float(x["safety_stock"]), 1) for x in inv_fut}
                assert len(ss_set) > 1, f"{fac} ({hw}w) safety_stock 仍是死直线: {ss_set}"
                min_inv = min(float(x["inventory"]) for x in inv_fut)
                assert min_inv > 0.0, f"{fac} ({hw}w) 预测库存掉零: min={min_inv}"
                if fac == "FS":
                    below_cnt = sum(1 for x in inv_fut if float(x["inventory"]) < float(x["safety_stock"]))
                    assert below_cnt <= 1, f"富余厂 FS ({hw}w) 跌破安全库存周数过多: {below_cnt}"


# ── Law 15: APS 30 天滚动预测预排单（纯只读无写库）────────────────────────────
def test_law_15_aps_30day_rolling_forecast_pre_scheduling():
    """30 天排程窗在只读会话下自动生成滚动预测预排单(PL-*)，覆盖第 25 天后且全厂负荷 >= 50%。"""
    from datetime import date, timedelta

    with connection.db_read_session() as conn:
        ov30 = aps.get_aps_overview(conn, factory="all", horizon_days=30, include_alternatives=False)
        ap30 = ov30["active_plan"]
        start_d = date.fromisoformat(str(ov30["start_date"])[:10])
        items = ap30.get("items") or []
        planned_items = [it for it in items if it.get("order_type") == "planned_forecast" or str(it.get("mo_id") or "").startswith("PL-")]
        assert len(planned_items) > 0, "30 天窗口未生成滚动预测预排单(PL-*)"
        sched_ends = [str(it.get("end_date") or "")[:10] for it in items if it.get("status") == "已排产" and it.get("end_date")]
        assert sched_ends, "30 天窗口无已排产工单"
        assert max(sched_ends) >= (start_d + timedelta(days=24)).isoformat(), f"30 天窗口尾部空转: last_end={max(sched_ends)}, start={start_d}"
        assert float(ap30.get("load_pct") or 0.0) >= 50.0, f"30 天窗口全厂负荷偏低: {ap30.get('load_pct')}%"


# ── Law 16: 跨页面齐套统一对账账本 SSOT ──────────────────────────────────────
def test_law_16_cross_page_kitting_reconciliation_ssot():
    """经营总览、产销物料页与 APS 排产页的齐套对账数字必须 100% 同源一致。"""
    with connection.db_read_session() as conn:
        ck = cockpit.get_cockpit_overview(conn, factory="all")
        mv = sop.get_materials_v3(conn, factory="all")
        ap = aps.get_aps_overview(conn, factory="all", horizon_days=14, include_alternatives=False)["active_plan"]

        ck_rec = ck["kpis"].get("kitting_reconciliation") or {}
        mv_rec = mv["kpis"].get("kitting_reconciliation") or {}
        assert ck_rec and mv_rec
        assert ck_rec["gross_shortage_materials"] == mv_rec["gross_shortage_materials"]
        assert ck_rec["in_transit_covered_materials"] == mv_rec["in_transit_covered_materials"]
        assert ck_rec["net_true_shortage_materials"] == mv_rec["net_true_shortage_materials"]
        assert ck_rec["qms_hold_blocked_mos"] == mv_rec["qms_hold_blocked_mos"]
        assert ck_rec["aps_blocked_mos"] == int(ap.get("shortage_jobs") or 0)
        assert ck_rec.get("one_line_summary") and mv_rec.get("one_line_summary")
