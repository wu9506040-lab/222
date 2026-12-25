"""WP-11 验收测试：真实跨周提前备库（Pre-build）、清除伪造历史产出与 DOS 趋势曲线、真 PAB 自动补货闭环。"""

from __future__ import annotations

import re
from collections import defaultdict
from datetime import date, timedelta
from pathlib import Path

from backend.app.db.connection import db_session
from backend.app.services import aps, capacity, cockpit, forecasting, planning_policy, sop

REPO_ROOT = Path(__file__).resolve().parents[2]


def _monday(raw: str) -> str:
    d = date.fromisoformat(raw[:10])
    return (d - timedelta(days=d.weekday())).isoformat()


def test_wp11_cross_week_prebuild_capacity_warehouse_and_shelf_life(isolated_app) -> None:
    """1. 旺季周需求 > 产能时，真实向 W+k-1..W+k-prebuild_weeks 借用空闲产能，严守仓容与效期红线，保持闭合。"""
    _, db_file = isolated_app
    with db_session(db_file) as conn:
        # 取一条真实在售 SKU（如 SKU-1001，保质期 180 天）按其完整工艺路线精确折算单周满产箱数
        base = capacity.load_capacity_base(conn, factory="all")
        target_sid = "SKU-1001"
        ops = base["routes"][target_sid]
        assert ops
        hrs_per_case_by_line: dict[str, float] = defaultdict(float)
        for op in ops:
            hrs_per_case_by_line[str(op["line_code"])] += 1.0 / max(1.0, float(op["_rate"]))

        # 获取该 SKU 瓶颈工序单周满产箱数，构造 W1/W2 宽松（~45%/50%负荷）、W3 峰值超载（~145%负荷）
        w1, w2, w3 = "2027-03-01", "2027-03-08", "2027-03-15"
        wk_cap_cases = min(
            (float(base["all_lines"][lc].get("hours_per_day") or 8.0) * float(base["all_lines"][lc].get("workdays_per_wk") or 6)) / h_pc
            for lc, h_pc in hrs_per_case_by_line.items()
        )
        demands = [
            {"sku_id": target_sid, "week_start": w1, "qty": round(wk_cap_cases * 0.45, 1)},
            {"sku_id": target_sid, "week_start": w2, "qty": round(wk_cap_cases * 0.50, 1)},
            {"sku_id": target_sid, "week_start": w3, "qty": round(wk_cap_cases * 1.45, 1)},
        ]

        # A) 关闭预备库对比基线
        snap_no_pb = capacity.compute_capacity(conn, demands, base=base, prebuild_weeks=0)
        assert snap_no_pb["weeks"][w3]["bottleneck_gap_cases"] > 0
        assert snap_no_pb["weeks"][w2]["prebuild_in_qty"] == 0.0
        assert snap_no_pb["weeks"][w3]["prebuild_use_qty"] == 0.0

        # B) 开启 peak_prebuild_weeks=2：W2 空闲产能优先被占用，负荷/产出/工时真实抬升，W3 总供给满足峰值需求
        snap_pb = capacity.compute_capacity(conn, demands, base=base, prebuild_weeks=2, warehouse_headroom_cases=100000.0)
        for ws_k, wrow in snap_pb["weeks"].items():
            assert capacity.capacity_closure_check(wrow), f"{ws_k} 闭合校验失败: {wrow}"

        w2_pb = snap_pb["weeks"][w2]
        w3_pb = snap_pb["weeks"][w3]
        assert w2_pb["prebuild_in_qty"] > 0.0
        assert w2_pb["planned_output_qty"] > snap_no_pb["weeks"][w2]["planned_output_qty"]
        assert w2_pb["used_hours"] > snap_no_pb["weeks"][w2]["used_hours"]
        assert w2_pb["load_pct"] > snap_no_pb["weeks"][w2]["load_pct"]
        assert w2_pb["prebuild_buffer_qty"] > 0.0
        assert w3_pb["prebuild_use_qty"] > 0.0
        assert abs(w3_pb["effective_supply_qty"] - w3_pb["demand_qty"]) <= 0.5
        assert w3_pb["net_gap_after_prebuild"] <= 0.5
        assert snap_pb["prebuild_summary"]["total_prebuild_qty"] > 0.0
        assert snap_pb["prebuild_summary"]["net_gap_after_prebuild"] < snap_pb["prebuild_summary"]["raw_total_gap"]

        # C) 仓库余量硬约束：限制成品仓剩余容量为 500 箱，备库缓冲与动用量严守 <= 500 箱
        snap_wh_cap = capacity.compute_capacity(conn, demands, base=base, prebuild_weeks=2, warehouse_headroom_cases=500.0)
        assert snap_wh_cap["weeks"][w2]["prebuild_buffer_qty"] <= 500.0 + 0.1
        assert snap_wh_cap["weeks"][w3]["prebuild_use_qty"] <= 500.0 + 0.1
        assert snap_wh_cap["weeks"][w3]["net_gap_after_prebuild"] > 0.0

        # D) 保质期硬约束（<= 1/3 保质期）：
        #    1) 保质期 15 天（1/3 = 5 天 < 7 天）→ 禁止提前 1 周备库
        base_short = capacity.load_capacity_base(conn, factory="all")
        base_short["skus"][target_sid]["shelf_life_days"] = 15
        snap_short = capacity.compute_capacity(conn, demands, base=base_short, prebuild_weeks=2, warehouse_headroom_cases=100000.0)
        assert snap_short["weeks"][w3]["prebuild_use_qty"] == 0.0
        assert snap_short["weeks"][w2]["prebuild_in_qty"] == 0.0

        #    2) 保质期 30 天（1/3 = 10 天）→ 仅允许提前 1 周（W2→W3），严禁提前 2 周（W1→W3）
        base_30 = capacity.load_capacity_base(conn, factory="all")
        base_30["skus"][target_sid]["shelf_life_days"] = 30
        demands_need_2w = [
            {"sku_id": target_sid, "week_start": w1, "qty": round(wk_cap_cases * 0.20, 1)},
            {"sku_id": target_sid, "week_start": w2, "qty": round(wk_cap_cases * 0.85, 1)},
            {"sku_id": target_sid, "week_start": w3, "qty": round(wk_cap_cases * 1.60, 1)},
        ]
        snap_30 = capacity.compute_capacity(conn, demands_need_2w, base=base_30, prebuild_weeks=2, warehouse_headroom_cases=100000.0)
        assert snap_30["weeks"][w2]["prebuild_in_qty"] > 0.0
        assert snap_30["weeks"][w1]["prebuild_in_qty"] == 0.0
        assert all(d["lead_weeks"] == 1 for d in snap_30["prebuild_summary"]["details"])

        # E) 真实 12 周全厂预测数据集触发跨周 Pre-build 且品类缺口闭合
        weekly_fc = forecasting.get_three_layer_weekly_rows(conn, factory="all")
        live_demands = [
            {"sku_id": str(r["sku_id"]), "week_start": str(r["week_start"])[:10], "qty": float(r["current_qty"] or 0.0)}
            for r in weekly_fc
        ]
        live_cap = capacity.compute_capacity(conn, live_demands, factory="all")
        assert live_cap["prebuild_summary"]["enabled"] is True
        assert live_cap["prebuild_summary"]["total_prebuild_qty"] > 0.0
        assert live_cap["prebuild_summary"]["net_gap_after_prebuild"] < live_cap["prebuild_summary"]["raw_total_gap"]
        cat_gaps = capacity.category_capacity_gaps(conn, live_demands, factory="all")
        assert abs(sum(c["bottleneck_gap_cases"] for c in cat_gaps["categories"]) - live_cap["prebuild_summary"]["raw_total_gap"]) <= 2.0


def test_wp11_cockpit_real_historical_output_aps_link_and_dos_trend(isolated_app) -> None:
    """2. 清除 sales*0.97 假历史产出，W1-W2 衔接真实 plan_by_week，主图库存视图含全网 & 瓶颈仓 DOS 趋势曲线。"""
    client, db_file = isolated_app

    # 源码红线检查：cockpit.py 中彻底清零 * 0.97
    cockpit_src = (REPO_ROOT / "backend" / "app" / "services" / "cockpit.py").read_text(encoding="utf-8")
    assert "* 0.97" not in cockpit_src, "cockpit.py 仍残留伪造的 * 0.97 历史产出公式"

    ck = client.get("/api/v1/cockpit/overview?horizon_weeks=12").json()["data"]
    bt = ck["balance_trend"]
    it = ck["inventory_trend"]
    hist_pts = [p for p in bt if p["phase"] == "history"]
    fc_pts = [p for p in bt if p["phase"] == "forecast"]
    assert len(hist_pts) == 4 and len(fc_pts) == 8

    # 1) 历史产出严禁等于 sales * 0.97，2026-11-30 严格等于 work_order_reports 真实报工量
    with db_session(db_file) as conn:
        exp_1130 = float(
            conn.execute("SELECT COALESCE(SUM(actual_qty), 0) FROM work_order_reports WHERE week_start = '2026-11-30'").fetchone()[0]
            or 0.0
        )
    w_1130 = next(p for p in hist_pts if p["week"] == "2026-11-30")
    assert w_1130["actual_output_source"] == "work_order_reports"
    assert abs(float(w_1130["actual_output"]) - round(exp_1130, 1)) <= 0.1
    for p in hist_pts:
        fake_097 = round(float(p["actual_sales"] or 0.0) * 0.97, 1)
        assert p["actual_output"] != fake_097, f"{p['week']} 疑似仍使用 sales*0.97 伪造产出: {p}"
        assert float(p["actual_output"] or 0.0) > 0.0

    # 插入真实 MES 完工报工记录后，对应历史周立即直读 mes_production_reports
    with db_session(db_file) as conn:
        mo_row = conn.execute("SELECT mo_id FROM work_orders LIMIT 1").fetchone()
        assert mo_row is not None
        conn.execute(
            """
            INSERT OR REPLACE INTO mes_production_reports (report_id, mo_id, report_date, good_qty, scrap_qty, actual_hours, operator, notes, created_at)
            VALUES ('MES-WP11-TEST', ?, '2026-11-24', 88888.0, 100.0, 20.0, '测试员', 'wp11', '2026-11-24 18:00:00')
            """,
            (str(mo_row["mo_id"]),),
        )
        from backend.app.db.cache import bump_write_version
        bump_write_version(conn)
    ck_mes = client.get("/api/v1/cockpit/overview?horizon_weeks=12").json()["data"]
    w_1123 = next(p for p in ck_mes["balance_trend"] if p["week"] == "2026-11-23")
    assert w_1123["actual_output_source"] == "mes_production_reports"
    assert w_1123["actual_output"] == 88888.0

    # 2) W1-W2 严格衔接真实 APS 排程产出 plan_by_week
    ap = client.get("/api/v1/aps/overview?horizon_days=14").json()["data"]["active_plan"]
    expected_pbw: dict[str, float] = defaultdict(float)
    for item in ap["items"]:
        if str(item.get("status") or "") == "已排产":
            ws_it = _monday(str(item.get("start_date") or item.get("due_date")))
            expected_pbw[ws_it] += float(item.get("plan_qty") or 0.0)
    for w_pt in fc_pts[:2]:
        assert w_pt["plan_source"] == "aps"
        assert abs(float(w_pt["aps_scheduled_output"]) - round(expected_pbw[w_pt["week"]], 1)) <= 0.1
    for w_pt in fc_pts[2:]:
        assert w_pt["plan_source"] == "rccp"
        assert w_pt["aps_scheduled_output"] is None

    # 3) inventory_trend 必须包含全网 DOS 与瓶颈仓 DOS 趋势曲线，且数值正向、一致
    assert len(it) == 12
    for row in it:
        assert row["network_dos_days"] is not None and float(row["network_dos_days"]) > 0.0
        assert row["bottleneck_wh_dos_days"] is not None and float(row["bottleneck_wh_dos_days"]) > 0.0
        assert row["target_dos_days"] is not None and float(row["target_dos_days"]) > 0.0
        assert row["bottleneck_wh_code"]
        assert row["bottleneck_wh_name"]
    anchor_row = next(r for r in it if r["week"] == ck["window_meta"]["anchor_week"])
    assert float(anchor_row["bottleneck_wh_dos_days"]) <= float(anchor_row["network_dos_days"]) + 0.1

    # 4) 前端 CockpitPage.tsx 已接入 DOS 双曲线、TermTip 与 Pre-build 提示
    tsx = (REPO_ROOT / "frontend" / "src" / "pages" / "CockpitPage.tsx").read_text(encoding="utf-8")
    assert 'dataKey="network_dos_days"' in tsx
    assert 'dataKey="bottleneck_wh_dos_days"' in tsx
    assert '<TermTip term="DOS"' in tsx
    assert "prebuild_in_qty" in tsx


def test_wp11_sop_real_pab_identity_and_auto_replenish_closed_loop(isolated_app) -> None:
    """3. 彻底消除 sop.py 中 0.68 / 1.02 硬编码，全部预警 PAB 逐周误差 0.0 且具备自动补货闭环。"""
    client, _ = isolated_app

    # 源码红线：严禁残留硬编码 0.68 / 1.02 / 0.92 / 0.25 / 0.85 伪造入库系数
    sop_src = (REPO_ROOT / "backend" / "app" / "services" / "sop.py").read_text(encoding="utf-8")
    for banned in ("w_dem * 0.68", "w_dem * 1.02", "w_dem * 0.92", "w_dem * 0.25", "w_dem * 0.85"):
        assert banned not in sop_src, f"sop.py 仍存在硬编码伪造入库: {banned}"

    for query in ("", "?single_warehouse=true"):
        resp = client.get(f"/api/v1/sop/health{query}")
        assert resp.status_code == 200, resp.text
        data = resp.json()["data"]
        alerts = data["alerts"]
        shortages = [a for a in alerts if a["severity"] == "shortage"]
        assert len(shortages) > 0

        auto_replenish_triggered_skus = 0
        for al in alerts:
            proj = al["projection_8w"]
            assert len(proj) == 8
            moq_qty = int((al.get("pallet_moq") or {}).get("moq_qty") or 1)
            for idx, pt in enumerate(proj):
                # 逐周精确恒等式（误差 0.0）
                assert pt["no_action"] == round(pt["beg_no"] + pt["inflow_no"] - pt["demand"], 0), (
                    f"{al['alert_id']} W{idx+1} no_action 恒等式不闭合: {pt}"
                )
                assert pt["with_plan"] == round(pt["beg_yes"] + pt["inflow_yes"] - pt["demand"], 0), (
                    f"{al['alert_id']} W{idx+1} with_plan 恒等式不闭合: {pt}"
                )
                assert pt["inflow_no"] == round(pt["aps_inflow"] + pt.get("mps_inflow", 0.0) + pt["in_transit_inflow"], 0), (
                    f"{al['alert_id']} W{idx+1} inflow_no 明细不闭合: {pt}"
                )
                if idx > 0:
                    assert pt["beg_no"] == proj[idx - 1]["no_action"]
                    assert pt["beg_yes"] == proj[idx - 1]["with_plan"]

                if al["severity"] == "shortage":
                    assert pt["inflow_yes"] == round(
                        pt["aps_inflow"] + pt.get("mps_inflow", 0.0) + pt["in_transit_inflow"] + pt["transfer_inflow"] + pt["replenish_order_qty"],
                        0,
                    ), f"{al['alert_id']} W{idx+1} inflow_yes 明细不闭合: {pt}"
                    if pt["replenish_order_qty"] > 0:
                        assert int(round(pt["replenish_order_qty"])) % moq_qty == 0, (
                            f"{al['alert_id']} W{idx+1} 补产单量 {pt['replenish_order_qty']} 未按 MOQ={moq_qty} 取整"
                        )
                    # W+3..W+8：只要不补单会跌破安全线，就必然自动触发 MOQ 补产并回升至安全线之上
                    if idx >= 2:
                        proj_without_repl = pt["beg_yes"] + pt["aps_inflow"] + pt.get("mps_inflow", 0.0) + pt["in_transit_inflow"] + pt["transfer_inflow"] - pt["demand"]
                        if proj_without_repl < pt["safety_line"]:
                            assert pt["replenish_order_qty"] > 0, (
                                f"{al['alert_id']} W{idx+1} 预计跌破安全线 ({proj_without_repl} < {pt['safety_line']}) 却未触发补产"
                            )
                            assert pt["with_plan"] >= pt["safety_line"]

            if al["severity"] == "shortage":
                ss_line = proj[0]["safety_line"]
                assert min(pt["with_plan"] for pt in proj[1:]) >= ss_line
                assert proj[-1]["with_plan"] > proj[-1]["no_action"]
                assert proj[-1]["no_action"] < proj[0]["no_action"]
                if any(pt["replenish_order_qty"] > 0 for pt in proj[2:]):
                    auto_replenish_triggered_skus += 1

        # 多款高频缺货品必须在 W+3..W+8 真实呈现「跌近安全线 → 自动触发补产 → 拐点回升」闭环
        min_expected = min(3, len(shortages))
        assert auto_replenish_triggered_skus >= min_expected, (
            f"query={query!r} 触发后续周自动补货闭环的缺货预警数不足: {auto_replenish_triggered_skus}/{len(shortages)}"
        )
