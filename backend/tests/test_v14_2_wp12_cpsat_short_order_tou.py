"""v14.2 Phase 2 Track 2 (WP-12) 综合回归验收测试：
1. OR-Tools CP-SAT 12 产线 ~122 工单实求解（< 5s，OPTIMAL/FEASIBLE，0 共享模具冲突，周日及 2026-12-19 大修日排产 0h）；
2. 4 处数学建模修复验证：真峰谷电价目标、严按 parent_mo_id 跨线依赖、Circuit 相邻换线、INFEASIBLE 诚实上报；
3. APS 主工作台 CP-SAT 策略接入与 solver_meta / heuristic 切换；
4. 短单工时硬下限修复（100 箱 @ 200 箱/h -> 0.5h，支持单小时内多张短单）；
5. alt_bom.compute_tou_energy_bill 真峰谷分时电费逐段核算；
6. get_sku_line_rates 去除全量 0.88x 假笛卡尔积，严守工艺兼容性与 is_enabled。
"""

from __future__ import annotations

import shutil
import sqlite3
import time
from datetime import date, timedelta

import pytest

pytestmark = pytest.mark.cpsat
from pathlib import Path

import pytest

from backend.app.db import connection
from backend.app.db.cache import bump_write_version
from backend.app.services import alt_bom, aps, aps_calendar, aps_closed_loop, aps_cpsat


@pytest.fixture()
def isolated_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """在独立临时 SQLite 副本上运行测试，复用黄金模板库。"""
    import sys

    src_db = sys.modules["conftest"]._GOLDEN_DB_PATH
    assert src_db is not None and src_db.is_file()
    dst_db = tmp_path / "platform_wp12_test.db"
    shutil.copy2(src_db, dst_db)
    monkeypatch.setenv("PLATFORM_DB_PATH", str(dst_db))
    monkeypatch.delenv("DATABASE_URL", raising=False)
    aps._APS_SOLVE_CACHE.clear()
    with connection.db_session() as conn:
        bump_write_version(conn)
    yield dst_db
    aps._APS_SOLVE_CACHE.clear()


# --------------------------------------------------------------------------- #
# 1. 标准 12 线 ~122 单数据集：CP-SAT < 5s、OPTIMAL/FEASIBLE、0 撞模、0 休息/大修日排产
# --------------------------------------------------------------------------- #


def test_cpsat_12_lines_122_orders_feasible_under_5s_zero_mold_zero_rest_maint(isolated_db: Path):
    conn = sqlite3.connect(str(isolated_db))
    conn.row_factory = sqlite3.Row
    try:
        lines = {r["line_code"]: dict(r) for r in conn.execute("SELECT * FROM production_lines").fetchall()}
        wos = [dict(r) for r in conn.execute("SELECT * FROM work_orders").fetchall()]
        dt_events = [dict(r) for r in conn.execute("SELECT * FROM downtime_events").fetchall()]
        routing = aps_cpsat.load_multi_stage_map(conn)
        asym = aps_cpsat.load_asymmetric_setup_map(conn)
        molds = aps_cpsat.load_mold_requirements(conn)
    finally:
        conn.close()

    assert len(lines) == 12
    assert len(wos) >= 100

    by_line: dict[str, list[dict]] = {}
    for w in wos:
        by_line.setdefault(str(w["line_code"]), []).append(w)

    t0 = time.perf_counter()
    ordered, _, meta = aps_cpsat.optimize_cross_line_precedence_cpsat(
        by_line,
        routing_map=routing,
        asym_map=asym,
        week_start=date(2026, 12, 7),
        hours_per_day_map={lc: float(l["hours_per_day"]) for lc, l in lines.items()},
        workdays_per_wk_map={lc: int(l["workdays_per_wk"]) for lc, l in lines.items()},
        rest_weekday_map={
            lc: (-1 if int(l.get("continuous_ops") or 0) == 1 else int(l.get("rest_weekday") if l.get("rest_weekday") is not None else 6))
            for lc, l in lines.items()
        },
        downtime_events=dt_events,
        mold_requirements=molds,
        time_limit_sec=3.5,
    )
    wall_sec = time.perf_counter() - t0

    assert wall_sec < 5.0, f"12线122单求解耗时 {wall_sec:.2f}s 超过 5s 红线"
    assert meta["status"] in ("OPTIMAL", "FEASIBLE"), f"不应返回 INFEASIBLE/TIMEOUT: {meta}"
    assert meta["solver_status"] in ("OPTIMAL", "FEASIBLE")
    assert meta["solver_fallback"] is False
    assert meta["mold_constraints_applied"] >= 1
    assert meta["mold_conflicts"] == 0, f"共享模具冲突数必须为 0: {meta}"
    assert meta["rest_day_hours"] == 0.0, f"周日/休息日排产工时必须为 0: {meta}"
    assert meta["maintenance_day_hours"] == 0.0, f"2026-12-19 大修日排产工时必须为 0: {meta}"

    # 独立逐单复核全部 12 条产线：0 工时落在周日或 2026-12-19 大修日
    assert set(ordered.keys()) == set(lines.keys())
    for lc, jobs in ordered.items():
        for j in jobs:
            usage = j.get("cpsat_day_usage") or {}
            assert usage, f"{lc} {j['mo_id']} 缺少真实工作日历逐日工时映射"
            for d_iso, hrs in usage.items():
                assert d_iso != "2026-12-19" or hrs == 0.0, f"{lc} {j['mo_id']} 排入了全厂大修日 2026-12-19 ({hrs}h)"
                assert date.fromisoformat(d_iso).weekday() != 6 or hrs == 0.0, f"{lc} {j['mo_id']} 排入了周日 {d_iso} ({hrs}h)"


# --------------------------------------------------------------------------- #
# 2. 数学建模 4 处修复精准单元测试
# --------------------------------------------------------------------------- #


def test_cross_line_precedence_strict_parent_mo_id_no_cartesian_infeasible():
    """两批同 SKU 跨线工单（P-A 与 P-B）带紧 max_wait_hours=2.0：按 parent_mo_id 精确配对必须可行，绝不因笛卡尔积 INFEASIBLE。"""
    ws = date(2026, 12, 7)
    line_jobs = {
        "L2": [
            {"mo_id": "MO-A-UP", "parent_mo_id": "P-A", "sku_id": "SKU-1002", "sku_name": "坚果礼盒", "plan_hours": 4.0, "due_date": "2026-12-08"},
            {"mo_id": "MO-B-UP", "parent_mo_id": "P-B", "sku_id": "SKU-1002", "sku_name": "坚果礼盒", "plan_hours": 4.0, "due_date": "2026-12-14"},
        ],
        "L4": [
            {"mo_id": "MO-A-DN", "parent_mo_id": "P-A", "sku_id": "SKU-1002", "sku_name": "坚果礼盒", "plan_hours": 4.0, "due_date": "2026-12-09"},
            {"mo_id": "MO-B-DN", "parent_mo_id": "P-B", "sku_id": "SKU-1002", "sku_name": "坚果礼盒", "plan_hours": 4.0, "due_date": "2026-12-15"},
        ],
    }
    routing = {
        "SKU-1002": [
            {"op_seq": 1, "line_code": "L2", "wait_after_hours": 1.0, "max_wait_hours": 2.0},
            {"op_seq": 2, "line_code": "L4", "wait_after_hours": 0.0, "max_wait_hours": 0.0},
        ]
    }
    ordered, _, meta = aps_cpsat.optimize_cross_line_precedence_cpsat(
        line_jobs,
        routing_map=routing,
        asym_map={},
        week_start=ws,
        hours_per_day_map={"L2": 12.0, "L4": 12.0},
        time_limit_sec=2.0,
    )
    assert meta["status"] in ("OPTIMAL", "FEASIBLE")
    assert meta["precedence_links"] == 2, f"应仅建立 2 条同批依赖边而非 4 条笛卡尔积边: {meta}"
    by_id = {j["mo_id"]: j for jobs in ordered.values() for j in jobs}
    # 批 A 后道必须在批 A 前道完工 +1h 后且 <= +2h 内开工
    assert by_id["MO-A-DN"]["cpsat_start_tenths"] >= by_id["MO-A-UP"]["cpsat_end_tenths"] + 10
    assert by_id["MO-A-DN"]["cpsat_start_tenths"] <= by_id["MO-A-UP"]["cpsat_end_tenths"] + 20


def test_tou_objective_prefers_valley_over_peak_not_inverted():
    """真峰谷电价目标：高耗能弹性工单在 10:00-12:00 尖峰与 22:00-24:00 谷段之间选择时，必须主动避开尖峰选谷段。"""
    ws = date(2026, 12, 7)
    # 16h 班次 08:00-24:00：08-10 平, 10-12 峰, 12-18 平, 18-21 峰, 21-22 平, 22-24 谷
    # J_LOCK 占 08:00-10:00 (2h, min_start=0, max_end=20)，剩余弹性高耗能单 J_HE (2h, 200kW) 交期宽裕
    jobs = [
        {"mo_id": "J_LOCK", "sku_id": "SKU-1", "sku_name": "普品", "plan_hours": 2.0, "due_date": "2026-12-07", "min_start_tenths": 0, "max_end_tenths": 20},
        {"mo_id": "J_HE", "sku_id": "SKU-2", "sku_name": "高耗能烘焙", "plan_hours": 2.0, "due_date": "2026-12-10", "high_energy": True, "power_kw": 200.0},
    ]
    ordered, meta = aps_cpsat.optimize_line_order_cpsat(
        jobs,
        line_code="L2",
        asym_map={},
        week_start=ws,
        hours_per_day=16.0,
        day_start_hour=8.0,
        tou_weight=0.8,
        due_weight=0.5,
        setup_weight=0.1,
        time_limit_sec=2.0,
    )
    assert meta["status"] in ("OPTIMAL", "FEASIBLE")
    j_he = next(j for j in ordered if j["mo_id"] == "J_HE")
    # 若仍是旧的反向 +starts[i]，J_HE 会紧贴 10:00 (尖峰！)；修复后应避开 10:00-12:00 尖峰，选入谷段(>=22:00)或非峰段
    chosen_cost = aps_cpsat.compute_tou_interval_cost(j_he["cpsat_start_hour"], 2.0)
    peak_cost = aps_cpsat.compute_tou_interval_cost(10.0, 2.0)
    assert chosen_cost < peak_cost, f"高耗能单应避开 10:00 尖峰，实际开工 {j_he['cpsat_start_hour']}h (cost={chosen_cost} vs peak={peak_cost})"
    assert j_he["cpsat_start_hour"] >= 22.0 or j_he["cpsat_start_hour"] < 8.0, (
        f"高权重 TOU 下应排入谷段 22:00-24:00，实际为 {j_he['cpsat_start_hour']}h"
    )


def test_circuit_adjacent_changeover_avoids_expensive_allergen_cip():
    """Circuit 相邻换线变量：坚果->常规需 55m CIP，常规->坚果仅 15m；应将坚果排在常规之后以消除 CIP 损耗。"""
    ws = date(2026, 12, 7)
    asym = {
        ("ALL", "常规", "坚果"): (15.0, False),
        ("ALL", "坚果", "常规"): (55.0, True),
    }
    jobs = [
        {"mo_id": "M-NUT", "sku_id": "SKU-N", "sku_name": "核桃坚果礼盒", "plan_hours": 2.0, "due_date": "2026-12-12"},
        {"mo_id": "M-REG1", "sku_id": "SKU-R1", "sku_name": "原味饼干A", "plan_hours": 2.0, "due_date": "2026-12-12"},
        {"mo_id": "M-REG2", "sku_id": "SKU-R2", "sku_name": "原味饼干B", "plan_hours": 2.0, "due_date": "2026-12-12"},
    ]
    ordered, meta = aps_cpsat.optimize_line_order_cpsat(
        jobs,
        line_code="L2",
        asym_map=asym,
        week_start=ws,
        hours_per_day=12.0,
        due_weight=0.2,
        setup_weight=0.8,
        tou_weight=0.0,
        time_limit_sec=2.0,
    )
    assert meta["status"] in ("OPTIMAL", "FEASIBLE")
    assert ordered[-1]["mo_id"] == "M-NUT", f"坚果单应排在最后避免 55m CIP 切回常规，实际顺序: {[j['mo_id'] for j in ordered]}"


def test_infeasible_honestly_reported_never_disguised_as_timeout():
    """冲突硬约束必须诚实上报 INFEASIBLE，绝不伪装成 timeout_fallback。"""
    ws = date(2026, 12, 7)
    impossible_jobs = [
        {"mo_id": "M1", "sku_id": "SKU-1", "sku_name": "A", "plan_hours": 4.0, "due_date": "2026-12-08", "min_start_tenths": 100, "max_end_tenths": 50},
        {"mo_id": "M2", "sku_id": "SKU-2", "sku_name": "B", "plan_hours": 4.0, "due_date": "2026-12-08"},
    ]
    _, meta = aps_cpsat.optimize_line_order_cpsat(
        impossible_jobs, line_code="L1", asym_map={}, week_start=ws, time_limit_sec=1.0
    )
    assert meta["status"] == "INFEASIBLE"
    assert meta["solver_status"] == "INFEASIBLE"
    assert meta["solver_fallback"] is True
    assert meta["status"] != "timeout_fallback"

    # 跨线求解器同样诚实上报 INFEASIBLE
    _, _, xmeta = aps_cpsat.optimize_cross_line_precedence_cpsat(
        {"L1": impossible_jobs},
        routing_map={},
        asym_map={},
        week_start=ws,
        hours_per_day_map={"L1": 8.0},
        time_limit_sec=1.0,
    )
    assert xmeta["status"] == "INFEASIBLE"
    assert xmeta["solver_status"] == "INFEASIBLE"
    assert xmeta["solver_fallback"] is True


# --------------------------------------------------------------------------- #
# 3. APS 主工作台 CP-SAT 接入与策略切换
# --------------------------------------------------------------------------- #


def test_aps_workbench_uses_real_cpsat_and_supports_heuristic_switch(isolated_db: Path):
    with connection.db_session() as conn:
        t0 = time.perf_counter()
        ov_cp = aps.get_aps_overview(conn, factory="all", horizon_days=14, solver_mode="cpsat")
        dt_cp = time.perf_counter() - t0
        smeta = ov_cp["active_plan"].get("solver_meta") or {}
        assert dt_cp < 5.0, f"get_aps_overview CP-SAT 模式耗时过长: {dt_cp:.2f}s"
        assert smeta.get("solver_engine") == "ortools_cpsat"
        assert smeta.get("solver_status") in ("OPTIMAL", "FEASIBLE")
        assert smeta.get("solver_fallback") is False
        assert smeta.get("mold_conflicts") == 0

        # 确认 2026-12-19 全厂大修日排产工时为 0
        cal_mat = ov_cp["active_plan"].get("daily_calendar_matrix") or {}
        for lc, days in cal_mat.items():
            for drow in days:
                if drow.get("plan_date") == "2026-12-19":
                    assert float(drow.get("used_hours") or 0.0) == 0.0, f"{lc} 2026-12-19 大修日不应有排产工时"

        # 显式切换 heuristic 模式
        ov_h = aps.get_aps_overview(conn, factory="all", horizon_days=14, solver_mode="heuristic")
        hmeta = ov_h["active_plan"].get("solver_meta") or {}
        assert hmeta.get("solver_engine") == "heuristic"
        assert hmeta.get("solver_mode") == "heuristic"
        assert hmeta.get("solver_fallback") is False


# --------------------------------------------------------------------------- #
# 4. 短单工时硬下限修复（100 箱 @ 200 箱/h -> 0.5h）
# --------------------------------------------------------------------------- #


def test_short_order_hours_exact_0_5h_not_clamped_to_1_5h_or_2h(isolated_db: Path):
    with connection.db_session() as conn:
        # 设定 SKU-1001 @ L1 节拍精确为 200 箱/h
        aps_closed_loop.update_sku_line_rate(
            conn, sku_id="SKU-1001", line_code="L1", net_rate=200.0, actor="测试员"
        )
        # 1) 下发 100 箱短单 -> 排程工时必须为 0.5h（不再被拉长到 1.5h / 2.0h）
        created = aps_closed_loop.create_work_order_managed(
            conn,
            sku_id="SKU-1001",
            line_code="L1",
            qty=100.0,
            due_date="2026-12-15",
            priority="高",
            actor="测试员",
        )
        mo_id = created["mo_id"]
        assert abs(float(created["plan_hours"]) - 0.5) < 1e-6, f"下发返回工时应为 0.5h，实际 {created['plan_hours']}"
        row = conn.execute("SELECT plan_hours, net_rate FROM work_orders WHERE mo_id = ?", (mo_id,)).fetchone()
        assert abs(float(row["plan_hours"]) - 0.5) < 1e-6, f"DB 工单工时应为 0.5h，实际 {row['plan_hours']}"

        # 2) 微调数量至 60 箱 @ 200 箱/h -> 0.3h（支持单小时排多张小单）
        upd = aps_closed_loop.update_work_order_qty_or_lock(conn, mo_id=mo_id, new_qty=60.0, actor="测试员")
        assert abs(float(upd["plan_hours"]) - 0.3) < 1e-6, f"60箱@200箱/h 应为 0.3h，实际 {upd['plan_hours']}"

        # 3) _normalize_wo_rates_and_hours 归一化同样保留 0.3h / 0.5h（下限 0.25h）
        lines = {str(r["line_code"]): dict(r) for r in conn.execute("SELECT * FROM production_lines").fetchall()}
        sample_wos = [
            {"mo_id": "T1", "sku_id": "SKU-1001", "line_code": "L1", "plan_qty": 100.0, "net_rate": 200.0},
            {"mo_id": "T2", "sku_id": "SKU-1001", "line_code": "L1", "plan_qty": 60.0, "net_rate": 200.0},
        ]
        aps_calendar._normalize_wo_rates_and_hours(conn, sample_wos, lines)
        assert abs(float(sample_wos[0]["plan_hours"]) - 0.5) < 1e-6
        assert abs(float(sample_wos[1]["plan_hours"]) - 0.3) < 1e-6


# --------------------------------------------------------------------------- #
# 5. 真峰谷电费逐段核算（alt_bom.compute_tou_energy_bill）
# --------------------------------------------------------------------------- #


def test_real_piecewise_tou_energy_bill_valley_strictly_cheaper_than_peak():
    def _ov_for_slot(start_h: float, dur_h: float, line_code: str = "L2") -> dict:
        return {
            "active_plan": {
                "items": [
                    {
                        "mo_id": "MO-TOU-1",
                        "line_code": line_code,
                        "status": "已排产",
                        "start_date": "2026-12-08",
                        "end_date": "2026-12-08",
                        "start_hour": start_h,
                        "end_hour": start_h + dur_h,
                        "plan_hours": dur_h,
                    }
                ]
            }
        }

    # L2 功率 145 kW，2 小时 = 290 kWh
    bill_peak = alt_bom.compute_tou_energy_bill(_ov_for_slot(10.0, 2.0))    # 10:00-12:00 全峰段 (1.35 元/kWh)
    bill_flat = alt_bom.compute_tou_energy_bill(_ov_for_slot(14.0, 2.0))    # 14:00-16:00 全平段 (0.85 元/kWh)
    bill_valley = alt_bom.compute_tou_energy_bill(_ov_for_slot(22.0, 2.0))  # 22:00-24:00 全谷段 (0.45 元/kWh)
    bill_night = alt_bom.compute_tou_energy_bill(_ov_for_slot(2.0, 2.0))    # 02:00-04:00 全谷段 (0.45 元/kWh)

    assert abs(bill_peak["total_energy_cost_yuan"] - 391.50) < 0.01
    assert abs(bill_flat["total_energy_cost_yuan"] - 246.50) < 0.01
    assert abs(bill_valley["total_energy_cost_yuan"] - 130.50) < 0.01
    assert abs(bill_night["total_energy_cost_yuan"] - 130.50) < 0.01
    assert bill_valley["total_energy_cost_yuan"] < bill_flat["total_energy_cost_yuan"] < bill_peak["total_energy_cost_yuan"]
    assert bill_valley["estimated_weekly_saving_yuan"] > bill_flat["estimated_weekly_saving_yuan"] > bill_peak["estimated_weekly_saving_yuan"]

    # 跨时段检验：09:00-13:00 (4h) = 1h 平 + 2h 峰 + 1h 平 = 145*(2*0.85 + 2*1.35) = 638.00 元
    bill_cross = alt_bom.compute_tou_energy_bill(_ov_for_slot(9.0, 4.0))
    assert abs(bill_cross["flat_kwh"] - 290.0) < 0.01
    assert abs(bill_cross["peak_kwh"] - 290.0) < 0.01
    assert abs(bill_cross["valley_kwh"] - 0.0) < 0.01
    assert abs(bill_cross["total_energy_cost_yuan"] - 638.0) < 0.01


# --------------------------------------------------------------------------- #
# 6. get_sku_line_rates 去除全量 0.88x 假笛卡尔积，遵循工艺兼容与 is_enabled
# --------------------------------------------------------------------------- #


def test_get_sku_line_rates_no_fake_cross_category_cartesian_product(isolated_db: Path):
    with connection.db_session() as conn:
        lines = {
            str(r["line_code"]): str(r["category"] or "")
            for r in conn.execute("SELECT line_code, category FROM production_lines").fetchall()
        }
        skus = {
            str(r["sku_id"]): (str(r["main_line"] or ""), str(r["category"] or ""))
            for r in conn.execute("SELECT sku_id, main_line, category FROM skus WHERE status != '停产'").fetchall()
        }
        rates = aps_closed_loop.get_sku_line_rates(conn)

        # 总条数必须远小于全量笛卡尔积 len(skus) * len(lines)
        full_cartesian = len(skus) * len(lines)
        assert 0 < len(rates) < full_cartesian * 0.4, (
            f"get_sku_line_rates 返回 {len(rates)} 条，疑似仍生成全量笛卡尔积 ({full_cartesian})"
        )

        # 坚果 SKU 绝不能与饮料产线 (L3/L12) 配对；饮料 SKU 绝不能与坚果线 (L8) 配对
        nut_skus = [sid for sid, (_, cat) in skus.items() if "坚果" in cat]
        bev_lines = [lc for lc, cat in lines.items() if "饮料" in cat]
        assert nut_skus and bev_lines
        for sid in nut_skus:
            for blc in bev_lines:
                assert f"{sid}@{blc}" not in rates, f"坚果 SKU {sid} 不应生成饮料线 {blc} 的假节拍！"

        # is_enabled = False 生效：禁用后不再出现在 get_sku_line_rates
        target_sku = nut_skus[0]
        target_lc = skus[target_sku][0]
        assert f"{target_sku}@{target_lc}" in rates
        aps_closed_loop.update_sku_line_rate(
            conn, sku_id=target_sku, line_code=target_lc, is_enabled=False, actor="测试员"
        )
        rates_after = aps_closed_loop.get_sku_line_rates(conn)
        assert f"{target_sku}@{target_lc}" not in rates_after

        # 验证 WP-13 process_line_compat 协同：建表后严格按 process_line_compat 过滤
        conn.execute(
            "CREATE TABLE IF NOT EXISTS processes (process_code TEXT PRIMARY KEY, process_name TEXT, category TEXT)"
        )
        conn.execute(
            "CREATE TABLE IF NOT EXISTS process_line_compat (process_code TEXT, line_code TEXT, is_enabled INTEGER DEFAULT 1, PRIMARY KEY (process_code, line_code))"
        )
        conn.execute(
            "INSERT OR REPLACE INTO processes (process_code, process_name, category) VALUES ('PROC-PASTRY', '烘焙糕点', '糕点')"
        )
        conn.execute(
            "INSERT OR REPLACE INTO process_line_compat (process_code, line_code, is_enabled) VALUES ('PROC-PASTRY', 'L2', 1)"
        )
        conn.execute(
            "INSERT OR REPLACE INTO process_line_compat (process_code, line_code, is_enabled) VALUES ('PROC-PASTRY', 'L7', 0)"
        )
        pastry_sku = next(sid for sid, (ml, cat) in skus.items() if cat == "糕点" and ml == "L2")
        # 清理显式 L7 行（若存在）后验证仅保留 L2、不生成已禁用的 L7
        conn.execute("DELETE FROM sku_line_rates WHERE sku_id = ? AND line_code = 'L7'", (pastry_sku,))
        rates_proc = aps_closed_loop.get_sku_line_rates(conn)
        assert f"{pastry_sku}@L2" in rates_proc
        assert f"{pastry_sku}@L7" not in rates_proc
