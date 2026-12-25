"""v14.2 WP-07 核心测试：
1. 独立激活 v14_2_wh_aps_balance_v1（含已置 v14_medium_factory_scale_v1 的存量库与全新库）；
2. 6 仓健康余量/可调拨余量、APS 14 天平均负荷 68%–85%、2026-12-18 非空、downtime_events id=1 12 线大修全班次覆盖；
3. exporter.py 全域 Excel 导出零 '件' / 零 '1月需求'、显式 '(箱)' 表头、动态月份列及产线自然排序；
4. config_center.py 与 capacity.py 产线严格按 L1..L12 自然排序。
"""
from __future__ import annotations

import re
import shutil
import sqlite3
from pathlib import Path

import openpyxl
import pytest

from backend.app.config import PROJECT_ROOT
from backend.app.db.connection import db_session
from backend.app.main import ensure_platform_ready
from backend.app.services import aps, capacity, config_center, exporter, medium_factory_scale, sop


EXPECTED_NATURAL_LINES = [f"L{i}" for i in range(1, 13)]


def _extract_workbook_texts(xlsx_path: Path) -> tuple[list[str], dict[str, list[str]]]:
    wb = openpyxl.load_workbook(xlsx_path, data_only=True)
    all_texts: list[str] = []
    headers_by_sheet: dict[str, list[str]] = {}
    for ws in wb.worksheets:
        row3 = [str(ws.cell(row=3, column=c).value or "") for c in range(1, ws.max_column + 1)]
        headers_by_sheet[ws.title] = row3
        for row in ws.iter_rows(values_only=True):
            for cell in row:
                if cell is not None:
                    all_texts.append(str(cell))
    wb.close()
    return all_texts, headers_by_sheet


def test_v14_2_balance_activates_on_already_seeded_db(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """当 v14_medium_factory_scale_v1 已置位时，ensure_platform_ready() 仍必须独立激活 v14_2_wh_aps_balance_v1。"""
    import sys

    src_db = sys.modules["conftest"]._GOLDEN_DB_PATH
    if src_db is None or not src_db.is_file():
        pytest.skip("golden db not present")

    seeded_copy = tmp_path / "already_seeded.db"
    shutil.copy2(src_db, seeded_copy)

    # 确保处于「v14_medium_factory_scale_v1 已完成、v14_2_wh_aps_balance_v1 未执行」的存量库态
    raw_conn = sqlite3.connect(str(seeded_copy))
    try:
        has_v14 = raw_conn.execute(
            "SELECT 1 FROM system_seed_flags WHERE flag_key = ?",
            (medium_factory_scale.SEED_FLAG_KEY,),
        ).fetchone()
        assert has_v14 is not None, "测试前置存量库应已包含 v14_medium_factory_scale_v1"
        raw_conn.execute(
            "DELETE FROM system_seed_flags WHERE flag_key = ?",
            (medium_factory_scale.BALANCE_SEED_FLAG_KEY,),
        )
        raw_conn.execute("DELETE FROM system_kv WHERE k = 'v14_2_wh_aps_balance'")
        raw_conn.commit()
    finally:
        raw_conn.close()

    # 1. 先在原始黄金库副本上校验均衡态（6 仓健康余量、14天平均负荷 68%-85%、2026-12-18 非空、12线大修全覆盖），
    #    避免删除标记重跑导致 work_orders.plan_qty 被二次乘性放大。
    baseline_copy = tmp_path / "golden_baseline.db"
    shutil.copy2(src_db, baseline_copy)
    monkeypatch.setenv("PLATFORM_DB_PATH", str(baseline_copy))
    monkeypatch.delenv("DATABASE_URL", raising=False)

    with db_session() as conn:
        # 2. 验证 6 仓健康余量与可调拨余量（>=3 仓健康有余量，非 6 仓全红余量为 0）
        ih = sop.get_inventory_health_v3(conn)
        warehouses = ih["warehouses"]
        assert len(warehouses) == 6
        healthy_cap_whs = [
            w for w in warehouses if float(w["free_cases"]) > 0 and float(w["saturation_pct"]) < 80.0
        ]
        assert len(healthy_cap_whs) >= 3, f"健康余量仓不足3个: {warehouses}"

        shortage_alerts = [a for a in ih["alerts"] if a.get("severity") == "shortage"]
        assert shortage_alerts, "应保留真实局部缺货预警场景"
        top_alert = shortage_alerts[0]
        surplus_whs = [
            wl
            for wl in (top_alert.get("warehouse_levels") or [])
            if float(wl["on_hand"]) >= float(wl["safety_stock"])
            and float(wl["max_transferable"]) > 0
        ]
        assert len(surplus_whs) >= 3, (
            f"Top 缺货预警 {top_alert['sku_id']} 应有 >=3 个健康可调拨分仓，实际={surplus_whs}"
        )

        # 3. 验证 APS 14 天全厂平均负荷达到 68%–85%，且 2026-12-18 (周五) 非空
        ov_aps = aps.get_aps_overview(conn, factory="all", horizon_days=14)
        active = ov_aps["active_plan"]
        avg_load = float(active["load_pct"])
        assert 68.0 <= avg_load <= 85.0, f"APS 14天全厂平均负荷应在 68%-85%，实际={avg_load}%"

        jobs_dec18 = [
            it
            for it in active["items"]
            if it["status"] == "已排产"
            and str(it["start_date"]) <= "2026-12-18" <= str(it["end_date"])
        ]
        assert len(jobs_dec18) > 0, "2026-12-18 (周五) 不应全厂空转"

        # 4. 验证 downtime_events id=1 文案为 12 条产线且 impact_h 100% 覆盖双班产线全天班次
        dt1 = dict(
            conn.execute("SELECT * FROM downtime_events WHERE id = 1").fetchone()
        )
        assert "全厂 12 条产线年度大修" in str(dt1["reason"])
        assert "6 条产线" not in str(dt1["reason"])
        max_hpd = float(
            conn.execute(
                "SELECT MAX(hours_per_day) FROM production_lines WHERE COALESCE(status,'启用') != '停用'"
            ).fetchone()[0]
        )
        assert float(dt1["impact_h"]) >= max_hpd, (
            f"impact_h={dt1['impact_h']} 必须覆盖最大日班次上限 {max_hpd}h"
        )
        dt1_blocks = [b for b in active.get("downtime_blocks", []) if b.get("id") == 1]
        assert len(dt1_blocks) >= 12
        for blk in dt1_blocks:
            span = float(blk["end_slot"]) - float(blk["start_slot"])
            assert span >= 0.99, (
                f"产线 {blk['line_code']} 在 2026-12-19 大修覆盖不足全天: span={span}"
            )
        jobs_dec19 = [
            it
            for it in active["items"]
            if it["status"] == "已排产"
            and str(it["start_date"]) <= "2026-12-19" <= str(it["end_date"])
        ]
        assert len(jobs_dec19) == 0, f"2026-12-19 全厂大修日不应排入工单: {jobs_dec19}"

    # 5. 验证「v14_medium_factory_scale_v1 已置位、v14_2_wh_aps_balance_v1 未执行」时仍独立激活且二次调用幂等
    monkeypatch.setenv("PLATFORM_DB_PATH", str(seeded_copy))
    monkeypatch.delenv("DATABASE_URL", raising=False)
    ensure_platform_ready()

    with db_session() as conn:
        flag = conn.execute(
            "SELECT flag_key FROM system_seed_flags WHERE flag_key = ?",
            (medium_factory_scale.BALANCE_SEED_FLAG_KEY,),
        ).fetchone()
        assert flag is not None, "v14_2_wh_aps_balance_v1 未写入 system_seed_flags"

        # 幂等性校验：再次调用不会重复放大工单
        wo_sum_before = float(
            conn.execute("SELECT SUM(plan_qty) FROM work_orders").fetchone()[0] or 0.0
        )
        res_again = medium_factory_scale.ensure_v14_medium_factory_scale(conn)
        assert res_again["balance_applied"] is False
        wo_sum_after = float(
            conn.execute("SELECT SUM(plan_qty) FROM work_orders").fetchone()[0] or 0.0
        )
        assert wo_sum_after == pytest.approx(wo_sum_before, rel=1e-6)


def test_v14_2_balance_active_on_fresh_db() -> None:
    """全新隔离库经 ensure_platform_ready() 后同样激活 v14_2_wh_aps_balance_v1 并满足核心均衡指标。"""
    with db_session() as conn:
        flag = conn.execute(
            "SELECT flag_key FROM system_seed_flags WHERE flag_key = ?",
            (medium_factory_scale.BALANCE_SEED_FLAG_KEY,),
        ).fetchone()
        assert flag is not None, "全新库也应已写入 v14_2_wh_aps_balance_v1"

        dt1 = dict(
            conn.execute("SELECT * FROM downtime_events WHERE id = 1").fetchone()
        )
        assert "全厂 12 条产线年度大修" in str(dt1["reason"])
        assert float(dt1["impact_h"]) >= 16.0

        ih = sop.get_inventory_health_v3(conn)
        assert len(ih["warehouses"]) == 6
        assert sum(1 for w in ih["warehouses"] if float(w["free_cases"]) > 0) >= 4
        shortage_alerts = [a for a in ih["alerts"] if a.get("severity") == "shortage"]
        assert shortage_alerts
        surplus_whs = [
            wl
            for wl in (shortage_alerts[0].get("warehouse_levels") or [])
            if float(wl["on_hand"]) >= float(wl["safety_stock"])
            and float(wl["max_transferable"]) > 0
        ]
        assert len(surplus_whs) >= 3

        ov_aps = aps.get_aps_overview(conn, factory="all", horizon_days=14)
        active = ov_aps["active_plan"]
        avg_load = float(active["load_pct"])
        assert 68.0 <= avg_load <= 85.0, f"全新库 APS 14天平均负荷={avg_load}%"
        jobs_dec18 = [
            it
            for it in active["items"]
            if it["status"] == "已排产"
            and str(it["start_date"]) <= "2026-12-18" <= str(it["end_date"])
        ]
        assert len(jobs_dec18) > 0


def test_exporter_units_dynamic_month_and_natural_line_order(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """验证 exporter.py 所有导出均无 '件' / '1月需求'，包含 '(箱)' 表头、动态月份列及 L1..L12 自然排序。"""
    monkeypatch.setenv("PLATFORM_VAR_DIR", str(tmp_path / "var_export_test"))

    with db_session() as conn:
        for report_type in ("forecast", "sop", "aps", "execution", "dispatch", "picking", "procurement"):
            out_path, fname = exporter.export_report(conn, report_type)
            assert out_path.is_file(), f"未生成报表文件: {report_type}"
            texts, headers_by_sheet = _extract_workbook_texts(out_path)
            joined = "\n".join(texts)

            # 校验表头中零计量单位 '件'（排除中文词「事件」）、全文零 '1月需求'
            all_headers = [h for hs in headers_by_sheet.values() for h in hs]
            assert all(re.search(r"(?<!事)件", h) is None for h in all_headers), (
                f"{report_type} 表头仍残留单位 '件': {all_headers}"
            )
            assert "(件)" not in joined and "（件）" not in joined, (
                f"{report_type} 报表仍残留 '(件)': {joined[:300]}"
            )
            assert "1月需求" not in joined, f"{report_type} 仍残留硬编码 '1月需求'"
            assert "1月缺口" not in joined, f"{report_type} 仍残留硬编码 '1月缺口'"

            if report_type == "forecast":
                fc_headers = headers_by_sheet["需求预测明细"]
                assert any("(箱)" in h for h in fc_headers), f"forecast 表头缺少 (箱): {fc_headers}"
                assert "统计基线(箱)" in fc_headers
                assert "当前预测(箱)" in fc_headers

            elif report_type == "sop":
                mb_headers = headers_by_sheet["月度供需平衡"]
                assert "需求合计(箱)" in mb_headers
                assert "有效产能合计(箱)" in mb_headers
                assert "供需缺口(箱)" in mb_headers
                mat_headers = headers_by_sheet["物料齐套与库存"]
                assert any(re.match(r"^\d{4}-\d{2}\s*需求$", h) for h in mat_headers), (
                    f"sop 物料表头缺少动态月份需求列: {mat_headers}"
                )
                assert any(re.match(r"^\d{4}-\d{2}\s*缺口$", h) for h in mat_headers), (
                    f"sop 物料表头缺少动态月份缺口列: {mat_headers}"
                )

            elif report_type == "dispatch":
                disp_headers = headers_by_sheet["车间日派工单"]
                assert "计划产量(箱)" in disp_headers
                wb = openpyxl.load_workbook(out_path, data_only=True)
                ws = wb.active
                seen_lines: list[str] = []
                for r_idx in range(4, ws.max_row + 1):
                    cell_val = str(ws.cell(row=r_idx, column=1).value or "")
                    lc = cell_val.split()[0] if cell_val else ""
                    if lc and (not seen_lines or seen_lines[-1] != lc):
                        seen_lines.append(lc)
                wb.close()
                assert seen_lines == sorted(
                    seen_lines,
                    key=lambda x: (int(re.sub(r"\D", "", x) or 9999), x),
                ), f"dispatch 产线未按自然顺序排列: {seen_lines}"


def test_natural_line_sorting_config_center_and_capacity() -> None:
    """验证 config_center.py 与 capacity.py 严格按 L1, L2, ..., L12 自然排序。"""
    with db_session() as conn:
        # 1. config_center.get_master_data & get_config_center_bootstrap
        master = config_center.get_master_data(conn)
        master_codes = [str(x["line_code"]) for x in master["lines"]]
        assert master_codes[:12] == EXPECTED_NATURAL_LINES, (
            f"config_center.get_master_data 产线排序错误: {master_codes}"
        )

        boot = config_center.get_config_center_bootstrap(conn)
        boot_codes = [str(x["line_code"]) for x in boot["master"]["lines"]]
        assert boot_codes[:12] == EXPECTED_NATURAL_LINES, (
            f"config_center bootstrap 产线排序错误: {boot_codes}"
        )

        # 2. capacity.load_capacity_base & compute_capacity
        base = capacity.load_capacity_base(conn)
        assert list(base["lines"].keys())[:12] == EXPECTED_NATURAL_LINES, (
            f"capacity.load_capacity_base lines 排序错误: {list(base['lines'].keys())}"
        )
        assert list(base["all_lines"].keys())[:12] == EXPECTED_NATURAL_LINES

        # 构造覆盖全部 12 条产线的周需求，验证 compute_capacity 输出行严格 L1..L12
        active_skus = conn.execute(
            "SELECT sku_id FROM skus WHERE COALESCE(status, '在售') NOT IN ('停产', '半成品')"
        ).fetchall()
        demands = [
            {"sku_id": str(r["sku_id"]), "week_start": "2026-12-07", "qty": 500.0}
            for r in active_skus
            if r["sku_id"]
        ]
        cap = capacity.compute_capacity(conn, demands, base=base)
        week_lines = [str(lr["line_code"]) for lr in cap["weeks"]["2026-12-07"]["lines"]]
        assert week_lines == sorted(
            week_lines,
            key=lambda x: (int(re.sub(r"\D", "", x) or 9999), x),
        ), f"capacity.compute_capacity lines 排序错误: {week_lines}"
        assert week_lines[:12] == EXPECTED_NATURAL_LINES
