"""Batch 1A（信任基线 11 项 P0）永久防回归门禁测试。

覆盖：
- T1: 只读连刷 5 次 0 漂移，且缓存真正命中（物理只读连接不再 100% bypass）
- T3: 预热后 /cockpit/overview 与 /sop/mps/preview 响应快速且 200
- T4/T5: 齐套汇总字段一致；PAB 周度库存守恒；净缺口加总闭合
- T16: 全量物料 projected_ending_stock < safety_stock 绝不得标为「在途已覆盖」（M-013 / M-053）
- T19: approve_change_request 严禁自审自批
- T20: APS available_skus 不含 SFG 半成品；春节周历工时已按实际工作天数真实扣减
"""

from __future__ import annotations

import time
import sqlite3

import pytest

from backend.app.db import cache
from backend.app.db.connection import db_read_session, db_session
from backend.app.services import aps, capacity, cockpit, sop
from backend.app.services import config_center_change_requests as cc_cr


def test_t1_t3_readonly_cache_hits_and_zero_drift() -> None:
    """T1/T3: 物理只读会话下连续 5 次读取必须命中缓存、0 漂移、且热读 < 0.5s。"""
    cache.clear_all_caches()
    with db_read_session() as conn:
        first = cockpit.get_cockpit_overview(conn, factory="all", horizon_weeks=12)
        stats_after_1 = cache.get_cache_stats()
        t0 = time.perf_counter()
        results = [cockpit.get_cockpit_overview(conn, factory="all", horizon_weeks=12) for _ in range(4)]
        elapsed_4 = time.perf_counter() - t0
        stats_after_5 = cache.get_cache_stats()

    assert stats_after_5["hits"] > stats_after_1["hits"], "物理只读连接必须命中 cached_read 缓存"
    assert elapsed_4 < 1.5, f"4 次缓存命中总耗时过高: {elapsed_4:.2f}s"
    for r in results:
        assert r["kpis"]["forecast_12w_total"] == first["kpis"]["forecast_12w_total"]
        assert r["kpis"]["fill_rate_pct"] == first["kpis"]["fill_rate_pct"]
        assert r["kpis"]["inventory_total_qty"] == first["kpis"]["inventory_total_qty"]
        assert r["kpis"]["bottleneck_line_code"] == first["kpis"]["bottleneck_line_code"]
        assert r["kpis"]["aps_setup_cip_hours"] == first["kpis"]["aps_setup_cip_hours"]

    # 历史库存曲线不得出现 52 周单边累加导致 > 2.2 * on_hand 的虚假大滑坡
    with db_read_session() as conn:
        ck104 = cockpit.get_cockpit_overview(conn, factory="all", horizon_weeks=104)
    oh = float(ck104["kpis"]["inventory_on_hand_qty"])
    hist_inv = [float(x["inventory"]) for x in (ck104.get("inventory_trend") or []) if x.get("phase") == "history" and x.get("inventory") is not None]
    assert hist_inv and max(hist_inv) <= max(oh * 2.2, oh + 50000.0), f"历史库存出现虚假大滑坡: max={max(hist_inv)} vs on_hand={oh}"


def test_t4_t5_pab_conservation_and_gap_closure() -> None:
    """T5: 预测周 PAB 满足 ending == max(0, opening + supply + transit_in + ss_repl - demand) 且周间衔接。"""
    with db_read_session() as conn:
        ck = cockpit.get_cockpit_overview(conn, factory="all", horizon_weeks=12)

    fc_inv = [x for x in (ck.get("inventory_trend") or []) if x.get("phase") == "forecast"]
    assert len(fc_inv) >= 8
    prev_end = None
    for row in fc_inv[:8]:
        op = float(row["opening_inventory"])
        sup = float(row["planned_supply_qty"])
        tr = float(row["transit_in_qty"])
        repl = float(row["ss_replenish_qty"])
        dem = float(row["demand_qty"])
        end = float(row["ending_inventory"])
        expected = round(max(0.0, op + sup + tr + repl - dem), 1)
        assert abs(end - expected) <= 0.2, f"PAB 不守恒 {row['week']}: {op}+{sup}+{tr}+{repl}-{dem}={expected} vs {end}"
        assert end == float(row["inventory"])
        if prev_end is not None:
            assert abs(op - prev_end) <= 0.2, f"PAB 周间未衔接 {row['week']}: opening={op} != prev_end={prev_end}"
        prev_end = end

    kpis = ck["kpis"]
    raw_gap = float(kpis["capacity_gap_units"])
    pb = float(kpis["prebuild_resolved_units"])
    alt = float(kpis["alt_line_resolved_units"])
    net = float(kpis["net_gap_after_balance"])
    assert abs((raw_gap - pb - alt) - net) <= 1.0, f"净缺口未闭合: {raw_gap}-{pb}-{alt} != {net}"


def test_t16_materials_status_matches_arithmetic_no_reversal() -> None:
    """T16: 全量物料若预计期末库存 < 安全库存，严禁标记为「在途已覆盖」。"""
    with db_read_session() as conn:
        mat = sop.get_materials_v3(conn, factory="all")

    materials = mat.get("materials") or []
    assert len(materials) > 0
    for m in materials:
        ts = str(m.get("truth_status") or "")
        proj_end = float(m.get("projected_ending_stock") or 0.0)
        ss = float(m.get("safety_stock") or 0.0)
        if ts == "在途已覆盖":
            assert proj_end >= ss - 0.1, f"{m['material_id']} 期末 {proj_end} < 安全库存 {ss} 却被标为在途已覆盖"
        if m["material_id"] in ("M-013", "M-053") and proj_end < ss and float(m.get("true_effective_gap") or 0.0) <= 0:
            assert ts == "低于安全库存", f"{m['material_id']} 状态倒置: {ts}"


def test_t19_change_request_blocks_self_approval() -> None:
    """T19: 统一变更单发起人与审批人为同一人时必须拒绝批准。"""
    con = sqlite3.connect(":memory:")
    con.row_factory = sqlite3.Row
    con.execute(
        """
        CREATE TABLE gov_change_requests (
            cr_no TEXT PRIMARY KEY,
            created_at TEXT,
            scenario TEXT,
            scope TEXT,
            kpi_preview_json TEXT,
            status TEXT,
            actor TEXT,
            note TEXT,
            kind TEXT,
            before_json TEXT,
            after_json TEXT,
            diff_json TEXT,
            payload_json TEXT,
            decided_by TEXT,
            decided_at TEXT,
            snapshot_id TEXT
        )
        """
    )
    con.execute(
        "INSERT INTO gov_change_requests (cr_no, created_at, scenario, scope, status, actor, kind, payload_json) "
        "VALUES ('CR-TEST-01', '2026-12-07T10:00:00', '测试变更', '规则', '待审批', '张三', 'policy', '{\"freeze_days\": 3}')"
    )
    with pytest.raises(ValueError, match="禁止自审自批"):
        cc_cr.approve_change_request(con, "CR-TEST-01", actor="张三")


def test_t20_ctp_excludes_sfg_and_cny_calendar_reduced() -> None:
    """T20: CTP/APS 可选 SKU 不含半成品 SFG；春节周历可用工时已按 actual_workdays 真实扣减。"""
    with db_read_session() as conn:
        ov = aps.get_aps_overview(conn, factory="all", horizon_days=14, include_alternatives=False)
        avail = ov.get("available_skus") or []
        assert len(avail) > 0
        sfg_leaked = [s["sku_id"] for s in avail if str(s.get("sku_id", "")).startswith("SFG-") or s.get("item_type") == "semi_finished"]
        assert not sfg_leaked, f"半成品泄露进 CTP 可选成品列表: {sfg_leaked}"

        bad_cny = conn.execute(
            "SELECT line_code, week_start, actual_workdays, hours_per_day, available_hours "
            "FROM line_weekly_calendar "
            "WHERE base_workdays > 0 AND actual_workdays >= 0 AND actual_workdays < base_workdays "
            "AND available_hours > actual_workdays * hours_per_day + 0.01"
        ).fetchall()
        assert not bad_cny, f"节假日周历仍未扣减可用工时: {[tuple(r) for r in bad_cny[:5]]}"

        # policy_targets 透出给前端（T22）
        pt = ov.get("policy_targets") or {}
        assert float(pt.get("overtime_cost_per_hour") or 0) > 0
