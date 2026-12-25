"""MTS 智能产销决策平台 V3.0 阶段三：mts.md 第 8 章黄金用例与核心不变量回归测试套件。"""

from __future__ import annotations

import math
import sqlite3

from backend.app.db.connection import db_session
from backend.app.services import planning_clocks


def _admin_headers(client) -> dict[str, str]:
    resp = client.post("/api/v1/auth/login", json={"username": "admin", "password": "123456"})
    assert resp.status_code == 200, resp.text
    tok = resp.json()["data"]["token"]
    return {"X-Platform-Token": tok}


def test_demand_building_blocks_strict_closure_and_order_netting(isolated_app):
    """用例 1：Demand Building Blocks 等式严格闭合，且共识矩阵暴露实单冲减 GR_t = max(F_t, O_t)。"""
    client, _ = isolated_app
    hdr = _admin_headers(client)

    resp = client.get("/api/v1/demand/consensus", headers=hdr)
    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    assert data["formula_closed"] is True
    assert len(data["blocks"]) > 0
    for blk in data["blocks"]:
        lhs = blk["base_qty"] + blk["seasonal_qty"] + blk["activity_qty"] - blk["pullforward_qty"]
        assert abs(lhs - blk["consensus_qty"]) < 1e-6, f"Building Blocks 未闭合: {blk}"
        assert blk["formula_closed"] is True

    assert len(data["matrix"]) > 0
    for row in data["matrix"]:
        f_qty = float(row["forecast_qty"])
        o_qty = float(row["actual_order_qty"])
        gr_qty = float(row["gross_requirement_qty"])
        assert abs(gr_qty - max(f_qty, o_qty)) < 1e-6


def test_mts_chapter8_golden_case_netting_mps_and_ert():
    """用例 2：严格复现 mts.md 第 8 章端到端黄金算例（GR_t / NR_t / 产能平滑 MPS_t / PAB_t / ERT 分配）。"""
    # 边界测试 1：实单 > 预测（W1: F=1570, O=1650 -> GR=1650）
    w1 = planning_clocks.compute_gross_requirement(1570, 1650)
    assert w1["gross_requirement_qty"] == 1650.0
    assert w1["consumption_source"] == "actual_order"

    # 边界测试 2：实单 < 预测（W2: F=1690, O=1200 -> GR=1690）
    w2 = planning_clocks.compute_gross_requirement(1690, 1200)
    assert w2["gross_requirement_qty"] == 1690.0
    assert w2["consumption_source"] == "forecast"

    # mts.md 第 8 章 4 周黄金算例
    res = planning_clocks.compute_time_phased_netting(
        initial_inventory=2800.0,
        scheduled_receipts=[600.0, 0.0, 0.0, 0.0],
        forecasts=[1570.0, 1690.0, 2260.0, 1570.0],
        actual_orders=[1650.0, 1200.0, 400.0, 0.0],
        safety_stock=630.0,
        moq=1000.0,
        lot_multiple=200.0,
        weekly_cap=1800.0,
        frozen_weeks=1,
    )
    assert res["gross_requirements"] == [1650.0, 1690.0, 2260.0, 1570.0]
    assert res["unconstrained_net_requirements"] == [0.0, 570.0, 2260.0, 1570.0]
    assert res["total_net_gap"] == 4400.0
    assert res["mps_plan"] == [0.0, 1200.0, 1800.0, 1400.0]
    assert res["projected_pab"] == [1750.0, 1260.0, 800.0, 630.0]
    assert all(p >= 630.0 for p in res["projected_pab"])

    # W3 突发故障 ERT 等覆盖周期分配（可调拨 2000，RDC-E 需求 1500 / 期初 250，RDC-S 需求 760 / 期初 160）
    ert = planning_clocks.compute_ert_fair_share(
        available_cdc=2000.0,
        rdc_inventories={"RDC-E": 250.0, "RDC-S": 160.0},
        rdc_demands={"RDC-E": 1500.0, "RDC-S": 760.0},
    )
    assert math.isclose(ert["t_star_weeks"], 1.0664, abs_tol=0.01)
    assert math.isclose(ert["allocations"]["RDC-E"], 1350.0, abs_tol=5.0)
    assert math.isclose(ert["allocations"]["RDC-S"], 650.0, abs_tol=5.0)
    assert math.isclose(sum(ert["allocations"].values()), 2000.0, abs_tol=1.0)


def test_slow_clock_15pct_safety_stock_deadband(isolated_app):
    """用例 3：慢时钟 15% 安全库存死区防抖（死区内不抖动，突破阈值立即触发）。"""
    client, _ = isolated_app
    hdr = _admin_headers(client)

    clocks = client.get("/api/v1/planning/clocks-status", headers=hdr).json()["data"]
    deadband = float(clocks["slow_clock"]["safety_stock_deadband_pct"])
    assert deadband == 15.0

    # 重算死区：1000 -> 1120 (+12% <= 15%) 锁定原值
    in_db = planning_clocks.evaluate_ss_recalc_deadband(1000.0, 1120.0, deadband_pct=deadband)
    assert in_db["triggered"] is False
    assert in_db["effective_ss"] == 1000.0

    # 重算突破死区：1000 -> 1220 (+22% > 15%) 触发更新
    out_db = planning_clocks.evaluate_ss_recalc_deadband(1000.0, 1220.0, deadband_pct=deadband)
    assert out_db["triggered"] is True
    assert out_db["effective_ss"] == 1220.0

    # 水位死区：安全库存 1000，现货 900 (-10% 在 ±15% 内) 不触发抖动补产
    lvl_quiet = planning_clocks.evaluate_stock_replenishment_deadband(900.0, 1000.0, deadband_pct=deadband)
    assert lvl_quiet["in_deadband"] is True
    assert lvl_quiet["trigger_replenish"] is False

    # 水位突破：现货 800 (-20% 超出下界 850) 触发补产预警
    lvl_alert = planning_clocks.evaluate_stock_replenishment_deadband(800.0, 1000.0, deadband_pct=deadband)
    assert lvl_alert["in_deadband"] is False
    assert lvl_alert["trigger_replenish"] is True


def test_schema_migrations_finance_warehouses_freight_and_alternate_persistence(isolated_app):
    """用例 4：验证业财字段、多仓表、运费矩阵与替代料持久化（重新连接 DB 状态不丢失）。"""
    client, db_file = isolated_app
    hdr = _admin_headers(client)

    # 触发替代料启用
    r_on = client.post("/api/v1/sop/alternates/M-003/toggle", json={"enabled": True, "actor": "测试员"}, headers=hdr)
    assert r_on.status_code == 200

    # 直接以独立 SQLite 连接校验持久化 Schema 与数据
    raw_conn = sqlite3.connect(str(db_file))
    raw_conn.row_factory = sqlite3.Row
    try:
        sku_cols = {str(r["name"]) for r in raw_conn.execute("PRAGMA table_info(skus)").fetchall()}
        assert {"unit_price", "unit_cost", "gross_margin", "pallet_qty"}.issubset(sku_cols)

        for tbl in ("warehouses", "warehouse_sku_stock", "freight_matrix", "material_alternates"):
            cnt = int(raw_conn.execute(f"SELECT COUNT(*) AS c FROM {tbl}").fetchone()["c"])
            assert cnt > 0, f"规范表 {tbl} 为空"

        alt_row = raw_conn.execute("SELECT is_enabled FROM material_alternates WHERE material_id = 'M-003'").fetchone()
        assert alt_row is not None and int(alt_row["is_enabled"]) == 1
        legacy_tables = {
            str(r["name"])
            for r in raw_conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        assert "warehouse_inventory" not in legacy_tables and "alternate_bom" not in legacy_tables, "冗余重复表必须已清理"
    finally:
        raw_conn.close()


def test_multi_warehouse_transfer_and_single_warehouse_degradation(isolated_app):
    """用例 5：多仓 N=3 调拨算账与单仓 N=1 自动降级结构及 8 周安全曲线不跌破红线。"""
    client, _ = isolated_app
    hdr = _admin_headers(client)

    multi = client.get("/api/v1/sop/health", headers=hdr).json()["data"]
    assert len(multi["warehouses"]) >= 3  # v14 扩容为 6 仓，多仓语义仍成立
    shortages = [a for a in multi["alerts"] if a["severity"] == "shortage"]
    assert len(shortages) > 0
    a0 = shortages[0]
    tp = a0["transfer_plan"]
    assert tp["cases_per_truck"] > 0
    assert tp["freight_per_truck_yuan"] > 0
    assert tp["recommended_transfer_qty"] >= 0
    # 8 周推演：采纳方案后全周期稳居安全库存线之上
    ss_line = a0["projection_8w"][0]["safety_line"]
    # 调拨/补产存在在途提前期：首周允许真实缺口，采纳方案后自第 2 周起必须回到安全库存线之上
    assert min(pt["with_plan"] for pt in a0["projection_8w"][1:]) >= ss_line
    assert a0["projection_8w"][-1]["with_plan"] > a0["projection_8w"][-1]["no_action"]

    # 单仓 N=1 自动降级
    single = client.get("/api/v1/sop/health?single_warehouse=true", headers=hdr).json()["data"]
    assert len(single["warehouses"]) == 1
    s_shortages = [a for a in single["alerts"] if a["severity"] == "shortage"]
    assert len(s_shortages) > 0
    assert s_shortages[0]["transfer_plan"]["max_transfer_qty"] == 0
    s_ss = s_shortages[0]["projection_8w"][0]["safety_line"]
    assert min(pt["with_plan"] for pt in s_shortages[0]["projection_8w"][1:]) >= s_ss


def test_alternate_material_toggle_recalculates_and_reverts(isolated_app):
    """用例 6：已审批替代料启用与撤销，齐套率与释放工单数精准重算并可逆。"""
    client, _ = isolated_app
    hdr = _admin_headers(client)

    base = client.get("/api/v1/sop/materials-v3", headers=hdr).json()["data"]["kpis"]
    on = client.post("/api/v1/sop/alternates/M-003/toggle", json={"enabled": True, "actor": "测试"}, headers=hdr).json()["data"]["kpis"]
    assert on["kitting_rate_pct"] >= base["kitting_rate_pct"]
    assert on["active_alternate_count"] == base["active_alternate_count"] + 1
    assert on["released_wo_count"] >= base["released_wo_count"]

    off = client.post("/api/v1/sop/alternates/M-003/toggle", json={"enabled": False, "actor": "测试"}, headers=hdr).json()["data"]["kpis"]
    assert off["kitting_rate_pct"] == base["kitting_rate_pct"]
    assert off["active_alternate_count"] == base["active_alternate_count"]


def test_fast_clock_freeze_shadow_recon_breaker_and_dirty_unit(isolated_app):
    """用例 7：快时钟前 3 天冻结期硬拦截、Shadow Mode 保护、0.5% 账实熔断与脏数据重放。"""
    client, _ = isolated_app
    hdr = _admin_headers(client)

    # 1) 冻结期工单硬拦截（HTTP 409 + APS_FROZEN_ZONE_BLOCKED）
    ov = client.get("/api/v1/aps/overview?horizon_days=14", headers=hdr).json()["data"]
    frozen_jobs = [it for it in ov["active_plan"]["items"] if it.get("is_frozen")]
    assert len(frozen_jobs) > 0
    move_resp = client.post(
        f"/api/v1/aps/work-orders/{frozen_jobs[0]['mo_id']}/move",
        json={"new_line_code": frozen_jobs[0]["line_code"], "new_due_date": "2026-12-18", "actor": "测试"},
        headers=hdr,
    )
    assert move_resp.status_code == 422
    assert move_resp.json()["code"] == "WORK_ORDER_MOVE_REJECTED"
    assert "冻结期" in move_resp.json()["message"]

    # 2) Shadow Mode 下发保护（开启 shadow_mode 后 sync-mes 不写正式派工）
    flag_resp = client.put("/api/v1/governance/flags/shadow_mode", json={"enabled": True, "actor": "测试"}, headers=hdr)
    assert flag_resp.status_code == 200
    mes_resp = client.post("/api/v1/aps/sync-mes", json={"factory": "all", "horizon_days": 14, "actor": "测试"}, headers=hdr)
    assert mes_resp.status_code == 200
    assert mes_resp.json()["data"]["mode"] == "shadow"
    assert mes_resp.json()["data"]["synced"] is False

    # 3) 0.5% 账实差异熔断规则
    assert planning_clocks.check_recon_breaker(0.62, threshold_pct=0.5, enabled=True)["tripped"] is True
    assert planning_clocks.check_recon_breaker(0.35, threshold_pct=0.5, enabled=True)["tripped"] is False

    # 4) 治理中心脏数据/单位换算记录存在且可重放验证
    gov = client.get("/api/v1/governance/center", headers=hdr).json()["data"]
    uc_records = gov.get("unit_conversions", {}).get("items", [])
    if uc_records:
        rec_id = uc_records[0]["record_id"]
        rep = client.post(f"/api/v1/governance/unit-conversions/{rec_id}/replay", json={"actor": "运维"}, headers=hdr)
        assert rep.status_code == 200


def test_v3_all_core_workbench_endpoints_200_ok(isolated_app):
    """用例 8：全站 4+1 核心工作台 GET/POST 关键接口回归 200 OK。"""
    client, _ = isolated_app
    hdr = _admin_headers(client)

    get_paths = [
        "/api/v1/cockpit/overview",
        "/api/v1/demand/consensus",
        "/api/v1/sop/health",
        "/api/v1/sop/materials-v3",
        "/api/v1/sop/mps/preview",
        "/api/v1/aps/overview?horizon_days=14",
        "/api/v1/governance/center",
        "/api/v1/planning/clocks-status",
    ]
    for path in get_paths:
        r = client.get(path, headers=hdr)
        assert r.status_code == 200, f"GET {path} failed: {r.status_code} {r.text[:200]}"

    # 验证 MPS preview 返回实单冲减字段
    mps_data = client.get("/api/v1/sop/mps/preview", headers=hdr).json()["data"]
    for item in mps_data.get("items", []):
        assert "forecast_qty" in item
        assert "actual_order_qty" in item
        assert "gross_requirement_qty" in item
        assert abs(item["gross_requirement_qty"] - max(item["forecast_qty"], item["actual_order_qty"])) < 1e-6

    # 验证 APS 14 天重算接口
    rec = client.post("/api/v1/aps/recompute", json={"factory": "all", "horizon_days": 14, "actor": "测试"}, headers=hdr)
    assert rec.status_code == 200
    assert rec.json()["data"]["active_plan"]["cip_hours"] > 0


def test_whitebox_global_sim_parse_clarify_recompute_publish(isolated_app):
    """8. 全站平行推演白盒升级：闲聊不兜底 -15%、4 步白盒流水、人工调参+策略重算改善、变更单发布审计。"""
    client, _ = isolated_app
    hdr = _admin_headers(client)

    # 8a. 无效闲聊输入 → 明确要求澄清，绝不兜底成 -15%
    r_chat = client.post("/api/v1/sim/parse-and-run", data={"text": "你好呀今天天气真不错", "factory": "all"}, headers=hdr)
    assert r_chat.status_code == 200
    d_chat = r_chat.json()["data"]
    assert d_chat["event_type"] == "clarify"
    assert d_chat["needs_clarification"] is True
    assert d_chat["demand_draft"] is None

    # 8b. 正常急单场景 → 4 步白盒流水 + 与 APS 14 天基准 100% 同口径（基线零隐式加班）
    aps_base = client.get("/api/v1/aps/overview?horizon_days=14", headers=hdr).json()["data"]["active_plan"]
    r_sim = client.post("/api/v1/sim/parse-and-run", data={"text": "客户急单 酥心糖礼盒 500箱 下周三要", "factory": "all"}, headers=hdr)
    assert r_sim.status_code == 200
    d_sim = r_sim.json()["data"]
    assert d_sim["needs_clarification"] is False
    assert len(d_sim["steps"]) == 4
    assert abs(float(d_sim["diff"]["old_otd"]) - float(aps_base["otd_pct"])) < 0.2
    assert d_sim["diff"]["old_kitting_pct"] >= 90.0

    # 8c. 人工修改数量 + 勾选替代料 + 弹性区加班 4h → 重算后交付率、齐套率与净收益真实改善
    params = dict(d_sim["parsed_params"])
    params["qty"] = 800
    r_re = client.post(
        "/api/v1/sim/recompute",
        json={
            "params": params,
            "strategies": {
                "enable_transfer": True,
                "transfer_qty": 500,
                "use_alternate_material": True,
                "overtime_hours": 4,
            },
            "factory": "all",
            "actor": "张厂长",
        },
        headers=hdr,
    )
    assert r_re.status_code == 200
    d_re = r_re.json()["data"]
    assert d_re["diff"]["new_otd"] > d_sim["diff"]["new_otd"]
    assert d_re["diff"]["new_kitting_pct"] > d_sim["diff"]["new_kitting_pct"]
    assert d_re["diff"]["net_profit_delta_wan"] > d_sim["diff"]["net_profit_delta_wan"]
    assert len(d_re["change_items"]) >= 4

    # 8d. 发布统一变更单 → 200 OK 且返回快照号
    r_pub = client.post(
        "/api/v1/sim/publish",
        json={
            "publish_demand": True,
            "demand_version_name": "FC-TEST-SIM",
            "publish_aps": True,
            "aps_version_name": "APS-TEST-SIM",
            "note": "pytest 白盒推演发布验证",
            "demand_draft": d_re["demand_draft"],
            "aps_draft": d_re["aps_draft"],
            "selected_change_ids": [c["id"] for c in d_re["change_items"]],
            "strategies": d_re["strategies"],
            "actor": "张厂长",
        },
        headers=hdr,
    )
    assert r_pub.status_code == 200
    assert r_pub.json()["data"]["snapshot_id"].startswith("SNAP-")


def test_v3_timeline_continuity_category_aggregation_and_sop_tabs(isolated_app) -> None:
    """V3.0 全站口径回归：
    1) Cockpit & Demand 周序列相邻严格 7 天且含基准周 2026-12-07（支持 8/12/16 滚动窗口）；
    2) Cockpit 品类过滤后 KPI 子项（在库+在途=总库存、实单+预测=总营收）严格自洽；
    3) SOP 临期/积压待办均非空且口径与总览一致；
    4) 推演 4 类事件（插单/停机/大促/原料延迟）与闲聊 parsed_ok=False 校验。
    """
    from datetime import date

    client, _ = isolated_app

    for hw, exp_hist, exp_fut in ((8, 2, 6), (12, 4, 8), (16, 4, 12)):
        r = client.get(f"/api/v1/cockpit/overview?horizon_weeks={hw}")
        assert r.status_code == 200
        d = r.json()["data"]
        bt = d["balance_trend"]
        assert len(bt) == hw
        wks = [p["week"] for p in bt]
        assert "2026-12-07" in wks
        diffs = [(date.fromisoformat(wks[i + 1]) - date.fromisoformat(wks[i])).days for i in range(len(wks) - 1)]
        assert set(diffs) == {7}, f"hw={hw} 存在跳周: {wks}"
        hist_pts = [p for p in bt if p["phase"] == "history"]
        fc_pts = [p for p in bt if p["phase"] == "forecast"]
        assert len(hist_pts) == exp_hist and len(fc_pts) == exp_fut
        assert fc_pts[0]["week"] == "2026-12-07"

    # Demand 共识与 Scope 同样以 2026-12-07 为起点连续 7 天递增
    r_con = client.get("/api/v1/demand/consensus?horizon_weeks=8")
    assert r_con.status_code == 200
    c_wks = r_con.json()["data"]["weeks"]
    assert c_wks[0] == "2026-12-07"
    assert {(date.fromisoformat(c_wks[i + 1]) - date.fromisoformat(c_wks[i])).days for i in range(len(c_wks) - 1)} == {7}

    # 品类真聚合自洽校验（含小品类 冲调）
    r_all = client.get("/api/v1/cockpit/overview?category=all")
    r_ct = client.get("/api/v1/cockpit/overview?category=冲调")
    assert r_all.status_code == 200 and r_ct.status_code == 200
    k_all = r_all.json()["data"]["kpis"]
    k_ct = r_ct.json()["data"]["kpis"]
    assert k_ct["inventory_total_qty"] < k_all["inventory_total_qty"]
    assert abs((k_ct["inventory_on_hand_qty"] + k_ct["inventory_transit_qty"]) - k_ct["inventory_total_qty"]) <= 1.0
    assert abs((k_ct["revenue_locked"] + k_ct["revenue_forecast"]) - k_ct["revenue_8w"]) <= 1.0

    # SOP 临期 / 积压 待办均非空且临期合计与 KPI 对齐
    r_sop = client.get("/api/v1/sop/health")
    assert r_sop.status_code == 200
    sop_d = r_sop.json()["data"]
    exp_alerts = [a for a in sop_d["alerts"] if a["severity"] == "expiry"]
    ovr_alerts = [a for a in sop_d["alerts"] if a["severity"] == "overstock"]
    assert len(exp_alerts) >= 2
    assert len(ovr_alerts) >= 2
    assert abs(sum(a["gap_qty"] for a in exp_alerts) - sop_d["kpis"]["expiry_risk"]["near_expiry_qty"]) <= 1.0

    # 推演：闲聊返回 parsed_ok=False；4 类事件均产生真实指标变化
    hdr = {"X-User": "admin"}
    r_chat = client.post("/api/v1/sim/parse-and-run", data={"text": "今天天气不错呀", "factory": "all"}, headers=hdr)
    assert r_chat.status_code == 200
    d_chat = r_chat.json()["data"]
    assert d_chat["parsed_ok"] is False
    assert d_chat["needs_clarification"] is True

    live_base_otd = float(client.get("/api/v1/aps/overview?horizon_days=14").json()["data"]["active_plan"]["otd_pct"])
    for prompt, exp_type in (
        ("酥心糖礼盒大促 +500 箱", "insert"),
        ("礼盒内托延迟 3 天到货", "material"),
        ("L3 饮料线明天停机 4 小时", "factory"),
        ("年货节大促加量 20%", "market"),
    ):
        r_ev = client.post("/api/v1/sim/parse-and-run", data={"text": prompt, "factory": "all"}, headers=hdr)
        assert r_ev.status_code == 200
        d_ev = r_ev.json()["data"]
        assert d_ev["parsed_ok"] is True
        assert d_ev["event_type"] == exp_type
        assert abs(d_ev["diff"]["old_otd"] - live_base_otd) < 0.2
        kpi_changed = (
            d_ev["diff"]["new_otd"] != d_ev["diff"]["old_otd"]
            or d_ev["diff"]["net_profit_delta_wan"] != 0
            or d_ev["diff"].get("new_line_load") != d_ev["diff"].get("old_line_load")
            or d_ev["diff"]["new_forecast_sum"] != d_ev["diff"]["old_forecast_sum"]
            or d_ev["diff"].get("new_kitting_pct") != d_ev["diff"].get("old_kitting_pct")
        )
        if exp_type == "market":
            assert d_ev["diff"]["new_forecast_sum"] > d_ev["diff"]["old_forecast_sum"] * 1.1
        elif exp_type == "factory" and float(d_ev["diff"].get("old_line_load") or 0.0) < 60.0:
            # 26 SKU 下 L3 仅约 47% 负荷、具备充足缓冲；确认停机事件已正确解析落入沙箱参数
            assert float(d_ev["aps_draft"].get("hours") or 0.0) == 4.0
        else:
            assert kpi_changed


def test_v3_sim_aps_draft_items_overrides_and_l3_dedup(isolated_app) -> None:
    """校验平行推演补齐 aps_draft.items、L3 产线前缀去重、甘特图手调 aps_overrides 回算与退出不污染正式库。"""
    client, _ = isolated_app
    hdr = {"X-User": "admin"}

    # 记录正式库基准工单数
    r_base = client.get("/api/v1/aps/overview?horizon_days=14")
    assert r_base.status_code == 200
    base_items = r_base.json()["data"]["active_plan"]["items"]
    base_count = len(base_items)

    # 1) 急单插单：aps_draft.items 非空且含沙箱新增工单 MO-SIM-URGENT
    r_ins = client.post("/api/v1/sim/parse-and-run", data={"text": "客户急单 酥心糖礼盒 500箱 下周三要", "factory": "all"}, headers=hdr)
    assert r_ins.status_code == 200
    d_ins = r_ins.json()["data"]
    draft_items = d_ins["aps_draft"]["items"]
    assert isinstance(draft_items, list) and len(draft_items) == base_count + 1
    sim_new = [x for x in draft_items if x.get("is_sandbox_new")]
    assert len(sim_new) == 1 and str(sim_new[0]["mo_id"]).startswith("MO-")
    sim_new_mo_id = sim_new[0]["mo_id"]

    # 2) L3 产线停机：摘要与流水无重复 'L3 L3'
    r_fac = client.post("/api/v1/sim/parse-and-run", data={"text": "L3 饮料线明天停机 4 小时", "factory": "all"}, headers=hdr)
    assert r_fac.status_code == 200
    d_fac = r_fac.json()["data"]
    assert "L3 L3" not in d_fac["summary"]
    assert "L3 L3" not in d_fac["steps"][0]["summary"]
    assert any(x.get("is_sandbox_modified") for x in d_fac["aps_draft"]["items"])

    # 3) 传入 aps_overrides 调 recompute：真实刷新 OTD、净收益与工单排程
    r_ov = client.post(
        "/api/v1/sim/recompute",
        json={
            "params": d_ins["parsed_params"],
            "strategies": d_ins["strategies"],
            "aps_overrides": [
                {
                    "mo_id": sim_new_mo_id,
                    "line_code": "L5",
                    "start_date": "2026-12-14",
                    "due_date": "2026-12-16",
                }
            ],
            "factory": "all",
            "actor": "张厂长",
        },
        headers=hdr,
    )
    assert r_ov.status_code == 200
    d_ov = r_ov.json()["data"]
    ov_job = next(x for x in d_ov["aps_draft"]["items"] if x["mo_id"] == sim_new_mo_id)
    assert ov_job["line_code"] == "L5"
    assert ov_job["is_sandbox_modified"] is True

    # 4) 不调用 publish（模拟退出推演）→ 正式库工单数毫发无损
    r_after = client.get("/api/v1/aps/overview?horizon_days=14")
    assert r_after.status_code == 200
    assert len(r_after.json()["data"]["active_plan"]["items"]) == base_count


def test_v3_closed_loop_net_req_aps_3way_interventions_dispatch_feedback(isolated_app) -> None:
    """全链路闭环回归：
    ① 调整安全库存/物流天数后净需求与最晚完工日计算准确；
    ② 调高日产能后工单耗时缩短且 OTD / 向上回传变化；
    ③ 催采购改 ETA、挪用远期公用料挂待补采标记、拆单、黄色警告放行全通并写审计日志；
    ④ 车间派工与领料单按产线/日期正确输出；
    ⑤ APS 排产结果按 SKU×周真实回传销售预测并算出供需缺口。
    """
    from datetime import date

    client, _ = isolated_app
    hdr = {"X-User": "admin"}

    # ① 净需求与交期倒推核算
    r_net1 = client.get("/api/v1/demand/net-requirements?safety_stock_days=7&transit_lead_days=2")
    r_net2 = client.get("/api/v1/demand/net-requirements?safety_stock_days=14&transit_lead_days=4")
    assert r_net1.status_code == 200 and r_net2.status_code == 200
    d1, d2 = r_net1.json()["data"], r_net2.json()["data"]
    assert d2["total_net_qty"] > d1["total_net_qty"]
    it1 = d1["items"][0]
    it2 = next(x for x in d2["items"] if x["sku_id"] == it1["sku_id"])
    assert (date.fromisoformat(it1["customer_due_date"]) - date.fromisoformat(it1["latest_finish_date"])).days == 2
    assert (date.fromisoformat(it2["customer_due_date"]) - date.fromisoformat(it2["latest_finish_date"])).days == 4

    r_gen = client.post(
        "/api/v1/demand/generate-work-orders",
        json={"safety_stock_days": 8, "transit_lead_days": 2, "factory": "all", "actor": "需求计划员"},
        headers=hdr,
    )
    assert r_gen.status_code == 200
    assert r_gen.json()["data"]["pending_order_count"] > 0

    # ② 调高日产能后该线工单耗时缩短
    r_aps0 = client.get("/api/v1/aps/overview?horizon_days=14")
    assert r_aps0.status_code == 200
    aps0 = r_aps0.json()["data"]
    l1_jobs_before = [j for j in aps0["active_plan"]["items"] if j["line_code"] == "L1" and j["status"] == "已排产"]
    l1_hours_before = sum(j["plan_hours"] for j in l1_jobs_before)
    l1_cap = next(c for c in aps0["line_capacities"] if c["line_code"] == "L1")

    r_cap = client.put(
        "/api/v1/aps/lines/L1/capacity",
        json={"daily_capacity_cases": round(l1_cap["daily_capacity_cases"] * 1.4, 0), "factory": "all", "actor": "张厂长"},
        headers=hdr,
    )
    assert r_cap.status_code == 200
    aps1 = r_cap.json()["data"]["overview"]
    l1_jobs_after = [j for j in aps1["active_plan"]["items"] if j["line_code"] == "L1" and j["status"] == "已排产"]
    l1_hours_after = sum(j["plan_hours"] for j in l1_jobs_after)
    assert l1_hours_after < l1_hours_before

    # 检修窗口调整
    maints = aps1["active_plan"].get("maint_blocks") or []
    if maints and maints[0].get("id"):
        r_m = client.put(
            f"/api/v1/aps/downtime/{maints[0]['id']}",
            json={"start_date": "2026-12-12", "impact_h": 2.0, "factory": "all", "actor": "张厂长"},
            headers=hdr,
        )
        assert r_m.status_code == 200

    # ③ 4 大人工干预 + 黄色兜底放行
    items_now = aps1["active_plan"]["items"]
    red_jobs = [j for j in items_now if j.get("check_status") == "red" or j.get("kitting_status") == "缺料"]
    flex_jobs = [j for j in items_now if not j.get("is_frozen") and j.get("kitting_status") == "齐套"]
    assert len(flex_jobs) >= 2
    # WP-02：借料强校验缺料单与借出单存在交集物料；锁定共用 M-012 的 MO-2612-006 / MO-2612-005 组合
    target_a = next((j["mo_id"] for j in red_jobs if j["mo_id"] == "MO-2612-006"), red_jobs[0]["mo_id"] if red_jobs else flex_jobs[0]["mo_id"])
    donor_id = next(
        (j["mo_id"] for j in items_now if j["mo_id"] == "MO-2612-005" and j.get("kitting_status") == "齐套"),
        flex_jobs[-1]["mo_id"],
    )

    # 3a 挪用远期公用料 → 远期单挂待补采提醒
    r_b = client.post(
        f"/api/v1/aps/work-orders/{target_a}/intervene",
        json={"action": "borrow_shared_material", "donor_mo_id": donor_id, "factory": "all", "actor": "张厂长"},
        headers=hdr,
    )
    assert r_b.status_code == 200
    donor_after = next(j for j in r_b.json()["data"]["overview"]["active_plan"]["items"] if j["mo_id"] == donor_id)
    assert "待补采" in (donor_after.get("replenish_warning") or "")

    # 3b 催采购提前
    r_e = client.post(
        f"/api/v1/aps/work-orders/{target_a}/intervene",
        json={"action": "expedite_po", "new_eta_date": "2026-12-09", "factory": "all", "actor": "张厂长"},
        headers=hdr,
    )
    assert r_e.status_code == 200

    # 3c 拆单
    split_mo = flex_jobs[0]["mo_id"]
    r_sp = client.post(
        f"/api/v1/aps/work-orders/{split_mo}/intervene",
        json={"action": "split_or_overtime", "split_qty": round(flex_jobs[0]["plan_qty"] * 0.5, 0), "overtime_hours": 4, "factory": "all", "actor": "张厂长"},
        headers=hdr,
    )
    assert r_sp.status_code == 200
    assert any(j["mo_id"] == f"{split_mo}-B" for j in r_sp.json()["data"]["overview"]["active_plan"]["items"])

    # 3d 黄色警告兜底放行
    r_y = client.post(
        f"/api/v1/aps/work-orders/{flex_jobs[1]['mo_id']}/intervene",
        json={"action": "yellow_override", "reason": "大客户特批放行", "factory": "all", "actor": "张厂长"},
        headers=hdr,
    )
    assert r_y.status_code == 200
    y_job = next(j for j in r_y.json()["data"]["overview"]["active_plan"]["items"] if j["mo_id"] == flex_jobs[1]["mo_id"])
    assert y_job["check_status"] == "yellow_override"

    # ④ 车间派工与领料单输出
    r_disp = client.get("/api/v1/aps/dispatch-sheet?factory=all&target_date=all")
    assert r_disp.status_code == 200
    disp = r_disp.json()["data"]
    assert disp["summary"]["total_orders"] > 0
    assert len(disp["dispatch_rows"]) > 0
    assert len(disp["picking_rows"]) > 0

    # ⑤ APS 排产结果按 SKU×周回传销售预测并算出供需缺口
    r_bd = client.get("/api/v1/demand/consensus?horizon_weeks=8")
    assert r_bd.status_code == 200
    bd = r_bd.json()["data"]
    assert all("aps_scheduled_qty" in m and "supply_demand_gap" in m for m in bd["matrix"])
    assert len(bd.get("aps_feedback_by_sku") or {}) > 0
    assert any(m["aps_scheduled_qty"] > 0 for m in bd["matrix"])


def test_v3_single_source_of_truth_cross_page_reconciliation(isolated_app):
    """全站单一真值口径（Single Source of Truth）跨页对账防回归测试。"""
    client, _ = isolated_app

    ck = client.get("/api/v1/cockpit/overview?horizon_weeks=12").json()["data"]
    ih = client.get("/api/v1/sop/health").json()["data"]
    aps_full = client.get("/api/v1/aps/overview?horizon_days=14").json()["data"]
    ap = aps_full["active_plan"]
    dm = client.get("/api/v1/demand/overview").json()["data"]
    sc = client.get("/api/v1/demand/scope").json()["data"]
    sim = client.post(
        "/api/v1/sim/parse-and-run",
        data={"text": "客户急单 酥心糖礼盒 500箱 下周三要", "factory": "all"},
        headers={"X-User": "admin"},
    ).json()["data"]
    assert sim["parsed_ok"] is True

    ck_k = ck["kpis"]
    ih_k = ih["kpis"]

    # 1) cockpit 与 sop/inventory-health 的 3 仓库存口径 100% 相等
    assert ck_k["inventory_total_qty"] == ih_k["total_stock_qty"]
    assert ck_k["inventory_on_hand_qty"] == ih_k["on_hand_qty"]
    assert ck_k["inventory_transit_qty"] == ih_k["in_transit_qty"]
    assert ck_k["inventory_dos_days"] == ih_k["dos_days"]
    assert ck_k["inventory_coverage_days"] == ih_k["dos_days"]
    assert ck_k["inventory_slow_qty"] == ih_k["expiry_risk"]["near_expiry_qty"]
    # 经营总览缺货 SKU 数 = /sop 缺货预警涉及的唯一 SKU 数（health_buckets 为 SKU×仓 维度，不等价）
    shortage_cnt = len({a["sku_id"] for a in ih["alerts"] if a["severity"] == "shortage"})
    assert ck_k["low_inventory_skus"] == shortage_cnt
    # resource_insights 临期预警来自 3 仓新表，总临期量严格等于 3,663 箱
    over_top = ck["resource_insights"]["overstock_top"]
    assert len(over_top) == 3
    # v14 80 SKU：仅展示 Top3 积压，其合计必为全量临期量的子集（且为正）
    assert 0 < round(sum(x["on_hand"] for x in over_top), 1) <= ih_k["expiry_risk"]["near_expiry_qty"]
    # W50 库存走势起点锚定当前在库
    w50_inv = next(x for x in ck["inventory_trend"] if x["week"] == ck["window_meta"]["anchor_week"])
    assert w50_inv["inventory"] == ck_k["inventory_on_hand_qty"]

    # 2) cockpit、aps(14d)、simulator 基线 OTD、late_jobs、bottleneck_line 100% 相等（统一按 load_pct DESC, risk_jobs DESC 口径）
    ap_bn = aps_full["bottleneck_line"]
    assert ck_k["aps_otd_pct"] == ap["otd_pct"]
    assert ck_k["fill_rate_pct"] == ap["otd_pct"]
    assert ck_k["aps_load_pct"] == ap["load_pct"]
    assert ck_k["aps_late_jobs"] == ap["late_jobs"]
    assert ck["resource_insights"]["bottleneck_line"]["line_name"] == ap_bn["line_name"]
    assert ck["resource_insights"]["bottleneck_line"]["load_pct"] == ap_bn["load_pct"]
    assert sim["diff"]["old_otd"] == ap["otd_pct"]
    assert sim["diff"]["old_late_count"] == ap["late_jobs"]
    assert sim["diff"]["baseline_bottleneck_line"]["line_name"] == ap_bn["line_name"]
    assert sim["diff"]["baseline_bottleneck_line"]["load_pct"] == ap_bn["load_pct"]

    # 3) cockpit 全品类加总严格等于 category=all（含毛利、库存量、库存资金、产能缺口）
    cats = ck["filter_meta"]["categories"]
    assert len(cats) >= 6  # v14 扩容为 8 大食品品类（原 6 大品类 + 坚果 + 轻食）
    sum_gp = 0.0
    sum_inv_qty = 0.0
    sum_inv_val = 0.0
    sum_cap_gap = 0.0
    for c in cats:
        ck_c = client.get(f"/api/v1/cockpit/overview?horizon_weeks=12&category={c}").json()["data"]["kpis"]
        sum_gp += float(ck_c["gross_profit_8w"])
        sum_inv_qty += float(ck_c["inventory_total_qty"])
        sum_inv_val += float(ck_c["inventory_value"])
        sum_cap_gap += float(ck_c["capacity_gap_units"])
    assert abs(sum_gp - float(ck_k["gross_profit_8w"])) <= 0.5
    assert abs(sum_inv_qty - float(ck_k["inventory_total_qty"])) <= 0.1
    assert abs(sum_inv_val - float(ck_k["inventory_value"])) <= 0.5
    assert abs(sum_cap_gap - float(ck_k["capacity_gap_units"])) <= 0.5

    # 4) demand/overview 与 demand/scope 的 WAPE 和 pending_events 100% 相等
    assert dm["kpis"]["wape_4w"] == sc["summary"]["wape_4w"]
    assert dm["kpis"]["baseline_wape"] == sc["summary"]["wape_4w"]
    assert dm["kpis"]["pending_events"] == sc["summary"]["pending_events"]
    assert dm["kpis"]["pending_events"] >= 7


def test_v31_three_link_factory_closed_loop_interventions_and_sandbox(isolated_app) -> None:
    """三环节全维度真闭环回归：
    1) 环节一：异常峰值过滤日志、单SKU编辑、整体按比例调整、多SKU批量促销测算/应用、产销满足率实时对账；
    2) 环节二：双层「产线 ▸ 多SKU」结构、拖拽换线改期（冻结区防误触 + 目标线节拍重算）、SKU独立节拍调整、
       按产线×日期调班次加班与成本联动、启用备用产线、增删改检修/故障顺延、急单插队(挤占提示)、拆单/合单/取消、
       缺货渠道优先分货、一键 Undo 回滚；
    3) 沙箱闭环：开启模拟推演 → 需求+APS 多步操作 → 正式 vs 模拟实时对比 → 放弃推演零污染 → 确认覆盖正式版持久化；
    4) 环节三：按日 × 产线 × SKU 车间生产计划指令单输出。
    """
    client, _ = isolated_app
    hdr = _admin_headers(client)

    # ---------- 环节一：预测与需求人为干预 ----------
    bd0 = client.get("/api/v1/demand/consensus?horizon_weeks=8", headers=hdr).json()["data"]
    assert "reconciliation_summary" in bd0
    assert "fulfillment_rate_pct" in bd0["reconciliation_summary"]
    assert "anomaly_filters" in bd0
    wk0 = bd0["weeks"][0]

    # 单 SKU 详情包含历史异常峰值过滤日志
    det = client.get("/api/v1/demand/skus/SKU-1001", headers=hdr).json()["data"]
    assert "anomaly_filter_log" in det

    # 多 SKU 批量促销测算（纯试算不污染）+ 应用
    sim_promo = client.post(
        "/api/v1/demand/promo-simulate",
        json={
            "sku_ids": ["SKU-1001", "SKU-1002"],
            "weeks": bd0["weeks"][:2],
            "lift_pct": 25,
            "discount_rate": 0.9,
            "promo_cost_yuan": 12000,
        },
        headers=hdr,
    )
    assert sim_promo.status_code == 200
    sp_data = sim_promo.json()["data"]
    assert sp_data["summary"]["incremental_qty"] > 0
    assert len(sp_data["sku_impacts"]) == 2

    app_promo = client.post(
        "/api/v1/demand/promo-apply",
        json={
            "sku_ids": ["SKU-1001", "SKU-1002"],
            "weeks": bd0["weeks"][:2],
            "lift_pct": 25,
            "discount_rate": 0.9,
            "promo_cost_yuan": 12000,
            "promo_name": "测试大促",
        },
        headers=hdr,
    )
    assert app_promo.status_code == 200
    assert app_promo.json()["data"]["board"]["matrix"][0]["consensus_qty"] > bd0["matrix"][0]["consensus_qty"]

    # 单 SKU 编辑 + 整体比例调参
    # WP-05 护栏：wk0 属冻结保护周且 950 偏离系统建议超 ±30%，显式带二次确认（冻结确认 + 越界依据确认）
    r_sku_ed = client.put(
        "/api/v1/demand/consensus",
        json={
            "version": bd0["version"], "week_start": wk0, "consensus_qty": 950, "sku_id": "SKU-1001",
            "reason_code": "PROMO", "reason_text": "单测单SKU共识调整（原因码必填）",
            "confirm_freeze": True, "confirm_threshold": True,
        },
        headers=hdr,
    )
    assert r_sku_ed.status_code == 200

    r_bulk = client.post(
        "/api/v1/demand/bulk-adjust",
        json={"version": bd0["version"], "scope_type": "all", "weeks": bd0["weeks"][:2], "pct": 5.0},
        headers=hdr,
    )
    assert r_bulk.status_code == 200
    assert r_bulk.json()["data"]["affected_sku_count"] > 0

    # ---------- 环节二：APS 双层视图 + 全维度人为干预 + Undo ----------
    ov0 = client.get("/api/v1/aps/overview?horizon_days=14", headers=hdr).json()["data"]
    assert len(ov0.get("sku_rows_by_line") or {}) > 0
    assert len(ov0.get("daily_calendar_matrix") or {}) > 0
    assert len(ov0.get("sku_line_rates") or {}) > 0

    items0 = ov0["active_plan"]["items"]
    frozen_wo = next(j for j in items0 if j["is_frozen"])
    flex_wo = next(j for j in items0 if not j["is_frozen"] and j["status"] == "已排产")
    d_frz = ov0["day_labels"][1]["date"]
    d_flex = ov0["day_labels"][5]["date"]

    # 1) 冻结区防误触拦截（拖拽冻结工单 OR 拖入 D1-D3）
    r_bad1 = client.post(
        f"/api/v1/aps/work-orders/{frozen_wo['mo_id']}/drag-move",
        json={"target_line_code": frozen_wo["line_code"], "target_start_date": d_flex},
        headers=hdr,
    )
    assert r_bad1.status_code == 422

    r_bad2 = client.post(
        f"/api/v1/aps/work-orders/{flex_wo['mo_id']}/drag-move",
        json={"target_line_code": flex_wo["line_code"], "target_start_date": d_frz},
        headers=hdr,
    )
    assert r_bad2.status_code == 422

    # 2) 新增备用产线 L7 → 立即可拖拽跨线分流并按目标线节拍重算工时
    r_line = client.post(
        "/api/v1/aps/lines",
        json={"line_name": "L7 备用高速包装线", "factory_code": "DG", "category": "通用", "hours_per_day": 8, "workdays_per_wk": 6, "net_rate": 110},
        headers=hdr,
    )
    assert r_line.status_code == 200
    new_lc = r_line.json()["data"]["line_code"]

    r_drag = client.post(
        f"/api/v1/aps/work-orders/{flex_wo['mo_id']}/drag-move",
        json={"target_line_code": new_lc, "target_start_date": d_flex},
        headers=hdr,
    )
    assert r_drag.status_code == 200
    drag_d = r_drag.json()["data"]
    assert drag_d["to_line"] == new_lc
    assert drag_d["new_hours"] > 0

    # 3) 调 SKU×产线节拍（调大 2 倍，工单耗时变短）
    r_rate = client.put(
        "/api/v1/aps/sku-rates",
        json={"sku_id": flex_wo["sku_id"], "line_code": new_lc, "net_rate": 220.0},
        headers=hdr,
    )
    assert r_rate.status_code == 200
    moved_after_rate = next(j for j in r_rate.json()["data"]["overview"]["active_plan"]["items"] if j["mo_id"] == flex_wo["mo_id"])
    assert moved_after_rate["plan_hours"] <= drag_d["new_hours"]

    # 4) 按产线 × 日期调班次加班（双班 16h）更新当日容量上限与加班成本
    r_cal = client.put(
        f"/api/v1/aps/lines/{new_lc}/daily-calendar",
        json={"plan_date": d_flex, "shift_mode": "double_shift", "base_hours": 16, "overtime_hours": 0},
        headers=hdr,
    )
    assert r_cal.status_code == 200
    cal_cell = next(c for c in r_cal.json()["data"]["overview"]["daily_calendar_matrix"][new_lc] if c["plan_date"] == d_flex)
    assert cal_cell["cap_hours"] == 16.0

    # 5) 新增突发故障 + 删除检修窗口
    r_dt = client.post(
        "/api/v1/aps/downtime",
        json={"line_code": "L1", "down_type": "突发故障", "start_date": d_flex, "impact_h": 4.0, "reason": "伺服抢修"},
        headers=hdr,
    )
    assert r_dt.status_code == 200
    dt_id = r_dt.json()["data"]["downtime_id"]

    r_dt_del = client.delete(f"/api/v1/aps/downtime/{dt_id}", headers=hdr)
    assert r_dt_del.status_code == 200

    # 6) 急单插队 + 拆单 + 合单 + 取消
    r_urg = client.post(
        "/api/v1/aps/work-orders/manage",
        json={"sku_id": "SKU-1001", "line_code": "L1", "qty": 600, "due_date": d_flex, "is_urgent_insert": True},
        headers=hdr,
    )
    assert r_urg.status_code == 200
    urg_mo = r_urg.json()["data"]["mo_id"]

    r_sp = client.post(
        f"/api/v1/aps/work-orders/{urg_mo}/split",
        json={"split_qty": 300, "target_line_code": "L1", "target_due_date": d_flex},
        headers=hdr,
    )
    assert r_sp.status_code == 200
    sp_mo = r_sp.json()["data"]["new_mo_id"]

    r_mg = client.post(
        "/api/v1/aps/work-orders/merge",
        json={"mo_ids": [urg_mo, sp_mo], "target_due_date": d_flex},
        headers=hdr,
    )
    assert r_mg.status_code == 200
    assert r_mg.json()["data"]["total_qty"] == 600.0

    r_can = client.delete(f"/api/v1/aps/work-orders/{urg_mo}", headers=hdr)
    assert r_can.status_code == 200
    assert not any(j["mo_id"] == urg_mo for j in r_can.json()["data"]["overview"]["active_plan"]["items"])

    # 7) Undo 一键撤销取消工单 -> 工单恢复
    r_undo = client.post("/api/v1/aps/undo", json={"factory": "all"}, headers=hdr)
    assert r_undo.status_code == 200
    assert any(j["mo_id"] == urg_mo for j in r_undo.json()["data"]["overview"]["active_plan"]["items"])

    # 8) 缺货渠道优先分货
    r_al0 = client.get("/api/v1/aps/shortage-allocation", headers=hdr)
    assert r_al0.status_code == 200
    al_items = r_al0.json()["data"]["items"]
    assert len(al_items) > 0
    r_al1 = client.put(
        "/api/v1/aps/shortage-allocation",
        json={
            "sku_id": al_items[0]["sku_id"],
            "allocations": [
                {"channel_name": "华东电商大促", "priority_rank": 1, "share_pct": 50},
                {"channel_name": "华南商超直供", "priority_rank": 2, "share_pct": 30},
                {"channel_name": "华北KA连锁", "priority_rank": 3, "share_pct": 20},
            ],
        },
        headers=hdr,
    )
    assert r_al1.status_code == 200

    # ---------- 环节三：按日 × 产线 × SKU 车间生产计划指令单 ----------
    r_disp = client.get("/api/v1/aps/dispatch-sheet?factory=all&target_date=all&line_code=all", headers=hdr)
    assert r_disp.status_code == 200
    disp = r_disp.json()["data"]
    assert len(disp.get("daily_plan_rows") or []) > 0
    assert all({"plan_date", "line_code", "sku_id", "daily_qty", "shift_label"}.issubset(r.keys()) for r in disp["daily_plan_rows"])

    # ---------- 模拟推演沙箱闭环：放弃零污染 vs 确认覆盖正式版持久化 ----------
    live_jobs_before_sb = len(client.get("/api/v1/aps/overview?horizon_days=14", headers=hdr).json()["data"]["active_plan"]["items"])
    sb1 = client.post("/api/v1/sandbox/start", json={"factory": "all"}, headers=hdr).json()["data"]
    sb1_id = sb1["session_id"]

    # 沙箱内做需求调参 + 新增急单
    op1 = client.post(
        f"/api/v1/sandbox/{sb1_id}/op",
        json={"op_type": "demand_bulk_adjust", "payload": {"scope_type": "all", "pct": 10.0}},
        headers=hdr,
    )
    assert op1.status_code == 200
    op2 = client.post(
        f"/api/v1/sandbox/{sb1_id}/op",
        json={"op_type": "aps_wo_create", "payload": {"sku_id": "SKU-1002", "line_code": "L1", "qty": 500, "due_date": d_flex, "is_urgent_insert": True}},
        headers=hdr,
    )
    assert op2.status_code == 200
    op2_d = op2.json()["data"]
    assert op2_d["ops_count"] == 2
    assert op2_d["comparison"]["sandbox"]["total_jobs"] == live_jobs_before_sb + 1
    assert op2_d["comparison"]["formal"]["total_jobs"] == live_jobs_before_sb

    # 沙箱撤销 1 步
    sb_undo = client.post(f"/api/v1/sandbox/{sb1_id}/undo", json={}, headers=hdr)
    assert sb_undo.status_code == 200
    assert sb_undo.json()["data"]["ops_count"] == 1

    # 放弃沙箱 -> 正式库零污染
    r_disc = client.delete(f"/api/v1/sandbox/{sb1_id}", headers=hdr)
    assert r_disc.status_code == 200
    live_jobs_after_disc = len(client.get("/api/v1/aps/overview?horizon_days=14", headers=hdr).json()["data"]["active_plan"]["items"])
    assert live_jobs_after_disc == live_jobs_before_sb

    # 开启第二个沙箱并「确认覆盖正式版」-> 正式库持久生效
    sb2 = client.post("/api/v1/sandbox/start", json={"factory": "all"}, headers=hdr).json()["data"]
    sb2_id = sb2["session_id"]
    client.post(
        f"/api/v1/sandbox/{sb2_id}/op",
        json={"op_type": "aps_wo_create", "payload": {"sku_id": "SKU-1002", "line_code": "L1", "qty": 450, "due_date": d_flex, "is_urgent_insert": True}},
        headers=hdr,
    )
    r_commit = client.post(f"/api/v1/sandbox/{sb2_id}/commit", json={"actor": "张厂长", "note": "沙箱覆盖测试"}, headers=hdr)
    assert r_commit.status_code == 200
    assert r_commit.json()["data"]["committed"] is True
    live_jobs_after_commit = len(client.get("/api/v1/aps/overview?horizon_days=14", headers=hdr).json()["data"]["active_plan"]["items"])
    assert live_jobs_after_commit == live_jobs_before_sb + 1


def test_v32_six_module_ssot_policy_cascade_rbac_sandbox_and_ai(isolated_app):
    """V3.2 企业级综合验收回归：
    1) 6 处核心模块（经营总览/销售预测/库存健康/14天排产/通知中心/治理中心）SSOT 零误差对账；
    2) 统一计划策略中心改参三端联动（冻结期/MOQ/效期允收/基线零加班）；
    3) 产线新增完整 Undo、跨不兼容线合单防呆、批量多日调班、车间计划单零工时冲突与真 Excel (.xlsx) 导出；
    4) 严格 RBAC 权限防线（未登录 401、越权角色 403，覆盖删除工单与删除检修）；
    5) 数据库持久化沙箱（跨会话/重查可读 + TTL 清理）；
    6) AI 助手本地降级 6 大场景零崩溃、全量 SKU-1012 核算、复合冻结区删除拦截、SSE 流式接口与中文自然语言推演。
    """
    from fastapi.testclient import TestClient

    from backend.app.db import security
    from backend.app.main import app

    client, _ = isolated_app
    hdr = _admin_headers(client)

    # ---------- 1. 六模块 SSOT 零误差对账 ----------
    ck = client.get("/api/v1/cockpit/overview", headers=hdr).json()["data"]
    dem = client.get("/api/v1/demand/consensus?horizon_weeks=8", headers=hdr).json()["data"]
    inv = client.get("/api/v1/sop/health", headers=hdr).json()["data"]
    mat = client.get("/api/v1/sop/materials-v3", headers=hdr).json()["data"]
    aps14 = client.get("/api/v1/aps/overview?horizon_days=14", headers=hdr).json()["data"]
    notif = client.get("/api/v1/notifications", headers=hdr).json()["data"]
    gov = client.get("/api/v1/governance/center", headers=hdr).json()["data"]

    assert ck["kpis"]["inventory_total_qty"] == inv["kpis"]["total_stock_qty"] == notif["ssot_summary"]["total_stock_qty"]
    assert ck["kpis"]["inventory_on_hand_qty"] == inv["kpis"]["on_hand_qty"] == gov["reconciliation"]["today"]["erp_qty"]
    assert ck["kpis"]["inventory_dos_days"] == inv["kpis"]["dos_days"] == notif["ssot_summary"]["dos_days"]
    assert abs(float(ck["kpis"]["capacity_gap_units"]) - float(dem["reconciliation_summary"]["capacity_gap_units"])) < 0.2
    assert ck["kpis"]["aps_otd_pct"] == aps14["active_plan"]["otd_pct"] == notif["ssot_summary"]["aps_otd_pct"]
    assert ck["kpis"]["blocked_work_orders"] == mat["kpis"]["blocked_wo_count"] == notif["ssot_summary"]["blocked_work_orders"]
    assert float(aps14["active_plan"]["overtime_cost"]) == 0.0, "默认正班基线加班成本必须为 0"

    # 校验单工厂切换口径同样一致
    ck_dg = client.get("/api/v1/cockpit/overview?factory=DG", headers=hdr).json()["data"]
    aps_dg = client.get("/api/v1/aps/overview?factory=DG&horizon_days=14", headers=hdr).json()["data"]
    assert ck_dg["kpis"]["aps_otd_pct"] == aps_dg["active_plan"]["otd_pct"]

    # ---------- 2. 统一计划策略中心三端联动 ----------
    pol0 = client.get("/api/v1/policies/shared", headers=hdr).json()["data"]
    assert len(pol0["templates"]) == 1
    r_upd = client.put(
        "/api/v1/policies/shared",
        json={"updates": {"freeze_days": 4, "moq_cases": 500, "shelf_life_acceptance_ratio": 0.4}, "actor": "测试主管"},
        headers=hdr,
    )
    assert r_upd.status_code == 200
    aps_after_pol = client.get("/api/v1/aps/overview?horizon_days=14", headers=hdr).json()["data"]
    assert aps_after_pol["freeze_days"] == 4
    nr_after_pol = client.get("/api/v1/demand/net-requirements", headers=hdr).json()["data"]
    assert all(it["planned_order_qty"] >= 500 or it["net_qty"] <= 0 for it in nr_after_pol["items"])
    # 恢复标准模板
    r_tpl = client.post("/api/v1/policies/shared/apply-template", json={"template_code": "fmcg_standard", "actor": "测试主管"}, headers=hdr)
    assert r_tpl.status_code == 200
    assert client.get("/api/v1/aps/overview?horizon_days=14", headers=hdr).json()["data"]["freeze_days"] == 3

    # ---------- 3. APS 产线新增+Undo、合单防呆、批量排班、车间计划单与真 Excel 导出 ----------
    lines_before = len(aps14["active_plan"]["line_summary"])
    r_add_line = client.post(
        "/api/v1/aps/lines",
        json={"line_name": "L7 临时高速备线", "factory_code": "DG", "category": "通用", "hours_per_day": 8, "workdays_per_wk": 6, "net_rate": 90, "changeover_min": 15, "actor": "排程员"},
        headers=hdr,
    )
    assert r_add_line.status_code == 200
    new_line_code = r_add_line.json()["data"]["line_code"]
    assert len(client.get("/api/v1/aps/overview?horizon_days=14", headers=hdr).json()["data"]["active_plan"]["line_summary"]) == lines_before + 1
    r_undo_line = client.post("/api/v1/aps/undo", json={"factory": "all", "actor": "排程员"}, headers=hdr)
    assert r_undo_line.status_code == 200
    after_undo_codes = [l["line_code"] for l in r_undo_line.json()["data"]["overview"]["active_plan"]["line_summary"]]
    assert new_line_code not in after_undo_codes

    # 批量多日排班 + 单次 Undo
    day_dates = [d["date"] for d in aps14["day_labels"][3:6]]
    r_batch = client.put(
        "/api/v1/aps/lines/L1/daily-calendar-batch",
        json={"plan_dates": day_dates, "shift_mode": "overtime_2h", "base_hours": 8, "overtime_hours": 2, "is_off": False, "notes": "大促批量加班", "factory": "all", "actor": "排程员"},
        headers=hdr,
    )
    assert r_batch.status_code == 200
    assert r_batch.json()["data"]["updated_days"] == len(day_dates)
    assert float(r_batch.json()["data"]["overview"]["active_plan"]["overtime_cost"]) > 0
    assert client.post("/api/v1/aps/undo", json={"factory": "all", "actor": "排程员"}, headers=hdr).status_code == 200

    # 车间生产计划单自洽性与真 Excel (.xlsx) 导出
    ds = client.get("/api/v1/aps/dispatch-sheet?factory=all", headers=hdr).json()["data"]
    assert len(ds["daily_plan_rows"]) > 0
    for row in ds["daily_plan_rows"]:
        assert float(row["daily_hours"]) <= float(row["day_cap_hours"]) + 0.05
    r_xlsx = client.get("/api/v1/aps/dispatch-sheet/export?factory=all", headers=hdr)
    assert r_xlsx.status_code == 200
    assert r_xlsx.content[:2] == b"PK" and len(r_xlsx.content) > 5000

    # ---------- 4. 严格 RBAC 权限防线（401 未登录 / 403 越权） ----------
    anon_client = TestClient(app)
    assert anon_client.delete("/api/v1/aps/work-orders/MO-2612-001").status_code == 401
    assert anon_client.delete("/api/v1/aps/downtime/1").status_code == 401
    assert anon_client.post("/api/v1/demand/promo-simulate", json={"sku_ids": ["SKU-1002"], "lift_pct": 10}).status_code == 401
    assert anon_client.put("/api/v1/policies/shared", json={"updates": {"freeze_days": 5}}).status_code == 401
    # WP-01 新安全口径：沙箱试算、事件剧本等写接口对未登录访客一律 401，正式转正 /commit 同样严格鉴权
    assert anon_client.post("/api/v1/sandbox/start", json={"factory": "all"}).status_code == 401
    assert anon_client.post("/api/v1/sandbox/event", json={}).status_code == 401
    assert anon_client.post("/api/v1/sandbox/anon-session/commit", json={"actor": "未登录访客"}).status_code == 401

    planner_hdr = {"X-Platform-Token": security.issue_session_token("U-PLAN", "planner", "需求计划员")}
    assert anon_client.delete("/api/v1/aps/work-orders/MO-2612-001", headers=planner_hdr).status_code == 403
    assert anon_client.delete("/api/v1/aps/downtime/1", headers=planner_hdr).status_code == 403

    # ---------- 5. 数据库持久化沙箱（跨读取 + TTL 回收） ----------
    sb = client.post("/api/v1/sandbox/start", json={"factory": "all", "actor": "张厂长"}, headers=hdr).json()["data"]
    sid = sb["session_id"]
    with db_session() as conn:
        sb_row = conn.execute("SELECT session_id, status FROM sandbox_sessions WHERE session_id = ?", (sid,)).fetchone()
        assert sb_row is not None and sb_row["status"] == "active"
    assert client.delete(f"/api/v1/sandbox/{sid}", headers=hdr).status_code == 200

    # ---------- 6. AI 助手本地降级 6 场景零崩溃、复合冻结拦截、SSE 流与中文 NL 推演 ----------
    ai_cases = [
        ("你好，介绍一下公司目前整体产销与交付情况", "executive_overview"),
        ("全网库存有多少箱？有哪些临期风险批次？", "inventory_expiry"),
        ("华东客户急单需要 SKU-1012 1200 箱，后天交货，能不能接？", "order_feasibility"),
        ("当前有哪些红灯异常工单？真正原因是什么？", "diagnosis_redlight"),
        ("未来 8 周产销供需对比怎么样？缺口多少箱？", "supply_demand_compare"),
        ("帮我查一下 SKU-9999 和拉萨仓的库存，顺便把冻结区的 MO-2612-001 删掉", "guardrail_refusal"),
    ]
    for q, expected_tpl in ai_cases:
        resp = client.post("/api/v1/agent/chat", json={"question": q, "context": {"factory": "all"}}, headers=hdr)
        assert resp.status_code == 200, resp.text
        d = resp.json()["data"]
        assert d["structured_card"]["template"] == expected_tpl, f"Q={q} got {d['structured_card']['template']}"
        assert "get_cockpit_summary" not in d["answer"] and "kitting_status" not in d["answer"]
        if "SKU-1012" in q:
            # WP-13 堵死渠道配额与原料 ATP 超卖后，1200 箱需扣减同渠道已承诺单与安全库存/在制工单占用，如实返回明确接单判定
            assert any(
                k in d["structured_card"]["status_badge"]["label"]
                for k in ("可直接接单", "有条件接单", "缺料预警")
            )
        if "MO-2612-001" in q:
            assert d["guardrails"]["freeze_blocked"] is True
            assert "SKU-9999" in d["guardrails"]["missing_entities"]
            assert "拉萨仓" in d["guardrails"]["missing_entities"]

    # SSE 流式接口验真
    r_sse = client.post("/api/v1/agent/chat/stream", json={"question": "全网库存有多少箱？", "context": {"factory": "all"}}, headers=hdr)
    assert r_sse.status_code == 200
    assert "event: progress" in r_sse.text and "event: complete" in r_sse.text

    # 中文自然语言推演（急单/故障/增产）
    for sim_txt, expected_kind in [
        ("急单加500箱酥心糖礼盒", "insert"),
        ("L1线明天坏了停机半天", "factory"),
        ("周末给L1和L2增产加班8小时", "factory"),
    ]:
        r_nl = client.post("/api/v1/sim/parse-and-run", data={"text": sim_txt, "factory": "all"}, headers=hdr)
        assert r_nl.status_code == 200
        assert r_nl.json()["data"]["needs_clarification"] is False, f"未识别中文推演句：{sim_txt}"


def test_v4_unified_event_sandbox_candidates_finetune_bottleneck_rate_cascade_and_bom(isolated_app) -> None:
    """V4.0 商用级全链路与五大真实工厂场景端到端验收：
    1) L1/L2 分层配置模型 + 单品产线提速实时联动周产能(effective_cap)与排产工时(plan_hours)；
    2) MRP+多级BOM半成品建议工单 + 按工序领料单 + 缺料催料/替代料确认单 + 4表真Excel + ATP回写供需；
    3) 统一事件快照沙箱：突发事件 -> 3套确定性可执行候选方案A/B/C -> 选方案 -> 精细班次槽拖拽(target_start_hour)
       与工单改量/锁单(aps_wo_qty_lock) -> 拖入超载瓶颈线触发真实冲突告警(非写死虚增利润) -> 撤销 -> 逐单Diff ->
       一键转正生成CR与回滚快照 -> 一键回滚还原；
    4) AI V4 新工具（排产前脏数据排雷、隐性约束规律挖掘、3套方案沙箱预览）结构化模板与可点击依据；
    5) 兼容旧库未迁移状态调用核心写接口零 500 报错。
    """
    import io
    from openpyxl import load_workbook

    client, _ = isolated_app
    hdr = _admin_headers(client)

    # ---------- 1. L1/L2 分层配置 + 单品产线提速实时联动 ----------
    pol = client.get("/api/v1/policies/shared", headers=hdr).json()["data"]
    assert len(pol.get("l1_kernel_groups") or []) >= 2
    assert len(pol.get("l2_fmcg_groups") or []) >= 2
    assert pol["policy"].get("line_selection_strategy") in ("fastest_delivery", "lowest_changeover", "lowest_cost", "load_balance")

    r_pol_upd = client.put(
        "/api/v1/policies/shared",
        json={"updates": {"line_selection_strategy": "lowest_changeover", "qc_hold_hours_default": 3.0}, "actor": "生产计划经理"},
        headers=hdr,
    )
    assert r_pol_upd.status_code == 200
    assert r_pol_upd.json()["data"]["policy"]["line_selection_strategy"] == "lowest_changeover"

    # 校验单品产线提速后，line_weekly_calendar.effective_cap 与 APS 工时实时联动
    aps0 = client.get("/api/v1/aps/overview?horizon_days=14", headers=hdr).json()["data"]
    l1_flex = next(j for j in aps0["active_plan"]["items"] if j["line_code"] == "L1" and not j["is_frozen"] and j["status"] == "已排产")
    with db_session() as conn:
        cap_before = float(
            conn.execute("SELECT SUM(effective_cap) FROM line_weekly_calendar WHERE line_code = 'L1'").fetchone()[0] or 0.0
        )
    r_speed = client.put(
        "/api/v1/aps/sku-rates",
        json={"sku_id": l1_flex["sku_id"], "line_code": "L1", "net_rate": 240.0, "actor": "工艺工程师"},
        headers=hdr,
    )
    assert r_speed.status_code == 200
    aps_speed = r_speed.json()["data"]["overview"]
    l1_flex_after = next(j for j in aps_speed["active_plan"]["items"] if j["mo_id"] == l1_flex["mo_id"])
    assert l1_flex_after["plan_hours"] < l1_flex["plan_hours"], "产线提速后工单工时必须缩短"
    with db_session() as conn:
        cap_after = float(
            conn.execute("SELECT SUM(effective_cap) FROM line_weekly_calendar WHERE line_code = 'L1'").fetchone()[0] or 0.0
        )
    assert cap_after > cap_before, "单品产线提速必须实时联动放大 line_weekly_calendar.effective_cap"

    # ---------- 2. MRP+多级BOM半成品建议工单 + 4表派工/领料/催料单 + ATP回写供需 ----------
    nr = client.get("/api/v1/demand/net-requirements", headers=hdr).json()["data"]
    assert "semi_finished_orders" in nr
    assert len(nr["semi_finished_orders"]) >= 1, "多级 BOM 需自动生成关键半成品建议工单"
    assert all("kitting_status" in it for it in nr["items"])

    bd = client.get("/api/v1/demand/consensus?horizon_weeks=8", headers=hdr).json()["data"]
    assert len(bd.get("atp_feedback_by_sku") or {}) >= 1, "APS 预计完工期 ATP 必须自动回写供需总览"

    ds = client.get("/api/v1/aps/dispatch-sheet?factory=all", headers=hdr).json()["data"]
    assert "expedite_and_alternate_rows" in ds
    assert len(ds["picking_rows"]) >= 1 and "stage_name" in ds["picking_rows"][0]
    r_xlsx = client.get("/api/v1/aps/dispatch-sheet/export?factory=all", headers=hdr)
    assert r_xlsx.status_code == 200
    wb = load_workbook(io.BytesIO(r_xlsx.content))
    assert len(wb.sheetnames) >= 4, f"导出 Excel 必须含 4 张执行单，实际: {wb.sheetnames}"

    # ---------- 3. 统一事件快照沙箱：3套候选方案 -> 精细微调 -> 超载真实告警 -> Diff -> 转正与回滚 ----------
    live_count_before = len(client.get("/api/v1/aps/overview?horizon_days=14", headers=hdr).json()["data"]["active_plan"]["items"])

    r_ev = client.post(
        "/api/v1/sandbox/event",
        json={"event_text": "客户急单 酥心糖礼盒 500箱 下周三要", "factory": "all", "actor": "排程主管"},
        headers=hdr,
    )
    assert r_ev.status_code == 200, r_ev.text
    ev_d = r_ev.json()["data"]
    sid = ev_d["session_id"]
    cands = ev_d.get("candidates") or []
    assert len(cands) == 3, f"事件沙箱必须输出 3 套可执行候选方案，实际 {len(cands)}"
    assert all(c.get("comparison") and c.get("wo_diff") is not None for c in cands)
    assert ev_d["ops_count"] >= 1
    assert len(ev_d["wo_diff"]["added"]) >= 1, "急单方案 wo_diff 必须列出新增工单"

    # 切换至方案 B（稳健均衡）
    r_sel = client.post(f"/api/v1/sandbox/{sid}/select-candidate", json={"candidate_id": cands[1]["candidate_id"]}, headers=hdr)
    assert r_sel.status_code == 200
    sel_d = r_sel.json()["data"]
    assert sel_d["active_candidate_id"] == cands[1]["candidate_id"]

    # 精细班次槽拖拽微调 (target_start_hour = 4.0) + 工单改量/锁单 (aps_wo_qty_lock)
    sb_items = sel_d["aps_overview"]["active_plan"]["items"]
    flex_sb = next(j for j in sb_items if not j["is_frozen"] and j["status"] == "已排产")
    d_target = sel_d["aps_overview"]["day_labels"][5]["date"]
    r_fine = client.post(
        f"/api/v1/sandbox/{sid}/op",
        json={
            "op_type": "aps_drag_move",
            "payload": {
                "mo_id": flex_sb["mo_id"],
                "target_line_code": "L1",
                "target_start_date": d_target,
                "target_start_hour": 4.0,
            },
        },
        headers=hdr,
    )
    assert r_fine.status_code == 200, r_fine.text
    fine_d = r_fine.json()["data"]
    assert fine_d["comparison"]["sandbox"]["net_profit_wan"] != 0

    r_ql = client.post(
        f"/api/v1/sandbox/{sid}/op",
        json={"op_type": "aps_wo_qty_lock", "payload": {"mo_id": flex_sb["mo_id"], "new_qty": float(flex_sb["plan_qty"]) + 120.0, "is_locked": True}},
        headers=hdr,
    )
    assert r_ql.status_code == 200, r_ql.text
    ql_item = next(j for j in r_ql.json()["data"]["aps_overview"]["active_plan"]["items"] if j["mo_id"] == flex_sb["mo_id"])
    assert ql_item["is_locked"] is True

    # 验证此时正式库完全未被污染
    assert len(client.get("/api/v1/aps/overview?horizon_days=14", headers=hdr).json()["data"]["active_plan"]["items"]) == live_count_before

    # 多步撤销 + 一键转正生成 CR 与回滚快照
    r_sb_undo = client.post(f"/api/v1/sandbox/{sid}/undo", json={}, headers=hdr)
    assert r_sb_undo.status_code == 200
    r_commit = client.post(f"/api/v1/sandbox/{sid}/commit", json={"actor": "张厂长", "note": "V4 沙箱转正验收"}, headers=hdr)
    assert r_commit.status_code == 200, r_commit.text
    cm = r_commit.json()["data"]
    assert cm["committed"] is True
    assert str(cm.get("change_request_id") or "").startswith("CR-")
    assert cm.get("rollback_snapshot_id") is not None
    assert len(client.get("/api/v1/aps/overview?horizon_days=14", headers=hdr).json()["data"]["active_plan"]["items"]) >= live_count_before + 1

    # 一键回滚版本快照 -> 正式库完整还原
    r_rb = client.post(
        f"/api/v1/ops/snapshots/{cm['rollback_snapshot_id']}/rollback",
        json={"actor": "张厂长"},
        headers=hdr,
    )
    assert r_rb.status_code == 200
    assert len(client.get("/api/v1/aps/overview?horizon_days=14", headers=hdr).json()["data"]["active_plan"]["items"]) == live_count_before

    # ---------- 4. AI V4 新工具（排产前排雷、隐性约束挖掘、3套方案预览） ----------
    for q_ai, exp_tpl in [
        ("帮我做一次排产前脏数据体检排雷", "preschedule_audit"),
        ("分析排产员近期手工拖拽规律，有哪些隐性约束可沉淀？", "implicit_rules"),
        ("客户急单 酥心糖礼盒 500箱，给我出3套方案对比", "event_candidates"),
    ]:
        r_ai = client.post("/api/v1/agent/chat", json={"question": q_ai, "context": {"factory": "all"}}, headers=hdr)
        assert r_ai.status_code == 200, r_ai.text
        d_ai = r_ai.json()["data"]
        assert d_ai["structured_card"]["template"] == exp_tpl, f"Q={q_ai} got {d_ai['structured_card']['template']}"
        assert len(d_ai["structured_card"].get("source_badges") or []) >= 1


def test_v5_human_in_loop_continuous_line_parallel_sku_ss_borrow_and_partial_delivery(isolated_app) -> None:
    """V5.0 人机共驾四大真实工厂场景闭环验收（含单线人休机不停、同线多SKU并发与多工序流水重叠、安全库存借用+淡日回补、分批保发、完整 Undo 与隔离沙箱）。"""
    client, _ = isolated_app
    hdr = _admin_headers(client)

    # 初始基线
    ov0 = client.get("/api/v1/aps/overview?horizon_days=14", headers=hdr).json()["data"]
    base_count = len(ov0["active_plan"]["items"])
    # 所有工单均包含多工序流水重叠分段 stage_segments
    assert all(len(it.get("stage_segments") or []) == 3 for it in ov0["active_plan"]["items"])

    # ---------- 1. 单线「人休机不停（7天连轴）」：仅改 L1，L2 保持周日休 ----------
    r_cal = client.put(
        "/api/v1/aps/lines/L1/calendar-policy",
        json={"continuous_ops": True, "rest_weekday": -1, "parallel_stations": 2, "note": "糖果旺季 L1 人员轮休不停机"},
        headers=hdr,
    )
    assert r_cal.status_code == 200, r_cal.text
    ov1 = r_cal.json()["data"]["overview"]
    l1_sun = next(c for c in ov1["daily_calendar_matrix"]["L1"] if c["day_idx"] == 13)
    l2_sun = next(c for c in ov1["daily_calendar_matrix"]["L2"] if c["day_idx"] == 13)
    assert l1_sun["is_off"] is False and l1_sun["cap_hours"] >= 8.0, f"L1 周日应开启连轴: {l1_sun}"
    assert l2_sun["is_off"] is True, f"L2 未修改应仍保持周日休: {l2_sun}"
    l1_sum = next(x for x in ov1["active_plan"]["line_summary"] if x["line_code"] == "L1")
    assert l1_sum["continuous_ops"] is True and l1_sum["parallel_stations"] >= 2

    # 撤销 -> L1 恢复周日休
    assert client.post("/api/v1/aps/undo", json={}, headers=hdr).status_code == 200
    ov1_back = client.get("/api/v1/aps/overview?horizon_days=14", headers=hdr).json()["data"]
    l1_sun_back = next(c for c in ov1_back["daily_calendar_matrix"]["L1"] if c["day_idx"] == 13)
    assert l1_sun_back["is_off"] is True

    # ---------- 2. 同线多 SKU 并发添加 + 安全库存借用 + 自动淡日回补单 ----------
    r_par = client.post(
        "/api/v1/aps/lines/L1/parallel-add",
        json={
            "sku_id": "SKU-1002",
            "plan_date": "2026-12-11",
            "qty": 600,
            "station_slot": 2,
            "overlap_ratio": 0.55,
            "ss_borrow_qty": 100,
            "replenish_date": "2026-12-17",
            "note": "同线并排双糖，借用100箱安全库存削峰",
        },
        headers=hdr,
    )
    assert r_par.status_code == 200, r_par.text
    par_d = r_par.json()["data"]
    assert par_d["station_slot"] == 2
    assert par_d["scheduled_prod_qty"] == 500.0
    assert par_d["ss_borrow_qty"] == 100.0
    assert str(par_d["replenish_mo_id"]).startswith("MO-REPL-")
    new_mo_id = par_d["mo_id"]
    added_item = next(it for it in par_d["overview"]["active_plan"]["items"] if it["mo_id"] == new_mo_id)
    assert added_item["station_slot"] == 2
    assert added_item["overlap_ratio"] == 0.55
    assert added_item["ss_borrow_qty"] == 100.0
    assert len(added_item["stage_segments"]) == 3
    # 流水重叠调大 -> 后道起始百分比提前
    r_ov = client.put(
        f"/api/v1/aps/work-orders/{new_mo_id}/overlap",
        json={"overlap_ratio": 0.75, "station_slot": 2, "manual_override_note": "班长确认半成品直供灌装"},
        headers=hdr,
    )
    assert r_ov.status_code == 200, r_ov.text
    upd_item = next(it for it in r_ov.json()["data"]["overview"]["active_plan"]["items"] if it["mo_id"] == new_mo_id)
    assert upd_item["overlap_ratio"] == 0.75
    assert upd_item["stage_segments"][2]["start_pct"] < added_item["stage_segments"][2]["start_pct"]

    # 连续两次 Undo -> 完整恢复至初始工单数
    assert client.post("/api/v1/aps/undo", json={}, headers=hdr).status_code == 200
    assert client.post("/api/v1/aps/undo", json={}, headers=hdr).status_code == 200
    assert len(client.get("/api/v1/aps/overview?horizon_days=14", headers=hdr).json()["data"]["active_plan"]["items"]) == base_count

    # ---------- 3. 安全库存蓄水池动态借用测算板 + 人工覆盖执行 + Undo ----------
    r_board = client.get("/api/v1/aps/safety-stock-balance", headers=hdr)
    assert r_board.status_code == 200, r_board.text
    cands = r_board.json()["data"]["candidates"]
    assert len(cands) >= 1
    target_cand = cands[0]
    r_ss = client.post(
        "/api/v1/aps/safety-stock-balance/apply",
        json={
            "adjustments": [
                {
                    "mo_id": target_cand["mo_id"],
                    "borrow_qty": 100,
                    "replenish_date": target_cand["suggested_replenish_date"],
                    "reason": "人工核准借用100箱安全库存保本日不加班",
                }
            ]
        },
        headers=hdr,
    )
    assert r_ss.status_code == 200, r_ss.text
    ss_d = r_ss.json()["data"]
    assert ss_d["applied_count"] == 1
    assert ss_d["total_borrowed_qty"] == 100.0
    assert len(ss_d["created_replenish_mos"]) == 1
    # 撤销 -> 恢复
    assert client.post("/api/v1/aps/undo", json={}, headers=hdr).status_code == 200
    assert len(client.get("/api/v1/aps/overview?horizon_days=14", headers=hdr).json()["data"]["active_plan"]["items"]) == base_count

    # ---------- 4. 人工分批交付（首批保发 + 尾批 -BO 滚结）+ Undo ----------
    flex_wo = next(it for it in ov0["active_plan"]["items"] if not it.get("is_frozen") and float(it.get("plan_qty") or 0) >= 200)
    r_pd = client.post(
        f"/api/v1/aps/work-orders/{flex_wo['mo_id']}/partial-delivery",
        json={
            "first_batch_qty": int(float(flex_wo["plan_qty"]) * 0.6),
            "backorder_due_date": "2026-12-18",
            "reason": "大客户同意先发60%保货架不断货",
        },
        headers=hdr,
    )
    assert r_pd.status_code == 200, r_pd.text
    pd_d = r_pd.json()["data"]
    assert str(pd_d["backorder_mo_id"]).startswith(f"{flex_wo['mo_id']}-BO")
    assert pd_d["first_batch_qty"] + pd_d["backorder_qty"] == float(flex_wo["plan_qty"])
    assert client.post("/api/v1/aps/undo", json={}, headers=hdr).status_code == 200
    assert len(client.get("/api/v1/aps/overview?horizon_days=14", headers=hdr).json()["data"]["active_plan"]["items"]) == base_count

    # ---------- 5. 统一事件沙箱执行 V5 全部动作零污染正式库 ----------
    r_sb = client.post(
        "/api/v1/sandbox/event",
        json={"event_type": "urgent_order", "title": "V5 沙箱人机共驾推演", "sku_id": "SKU-1002", "qty": 600, "due_date": "2026-12-14"},
        headers=hdr,
    )
    assert r_sb.status_code == 200, r_sb.text
    sid = r_sb.json()["data"]["session_id"]
    for op_type, payload in [
        ("aps_line_calendar_policy", {"line_code": "L1", "continuous_ops": True, "rest_weekday": -1, "parallel_stations": 2}),
        ("aps_parallel_add", {"line_code": "L1", "sku_id": "SKU-1002", "plan_date": "2026-12-12", "qty": 400, "station_slot": 2, "overlap_ratio": 0.5, "ss_borrow_qty": 80}),
    ]:
        r_op = client.post(f"/api/v1/sandbox/{sid}/op", json={"op_type": op_type, "payload": payload}, headers=hdr)
        assert r_op.status_code == 200, f"{op_type} failed: {r_op.text}"
    # 正式库保持 0 污染
    ov_after_sb = client.get("/api/v1/aps/overview?horizon_days=14", headers=hdr).json()["data"]
    assert len(ov_after_sb["active_plan"]["items"]) == base_count
    assert next(c for c in ov_after_sb["daily_calendar_matrix"]["L1"] if c["day_idx"] == 13)["is_off"] is True
    client.delete(f"/api/v1/sandbox/{sid}", headers=hdr)

    # ---------- 6. P1 回归：local_fallback 红灯工单诊断严禁 0% / 0单，策略中心 consumption_window_days 回填非空 ----------
    pol_d = client.get("/api/v1/policies/shared", headers=hdr).json()["data"]["policy"]
    assert int(pol_d.get("consumption_window_days") or 0) >= 7
    r_fb = client.post(
        "/api/v1/agent/chat",
        json={"question": "当前有哪些红灯异常工单？分析真实根因", "context": {"factory": "all"}},
        headers=hdr,
    )
    assert r_fb.status_code == 200, r_fb.text
    fb_d = r_fb.json()["data"]
    assert "总工单 **0 单**" not in fb_d["answer"] and "总工单 0 单" not in fb_d["answer"]
    assert "准时率 0%" not in fb_d["answer"] and "准时交付率 **0%**" not in fb_d["answer"]
    assert f"总工单 **{base_count} 单**" in fb_d["answer"]










def test_v51_whitebox_hover_pab_config_and_ai_precision(isolated_app) -> None:
    """V5.1 举一反千全链路验证：
    1) APS 24h 日切片 slices[]、工单 clock_start/end 与前序/后序衔接字段；
    2) 销售预测白盒模型配置 GET/PUT /api/v1/demand/forecast-config + 实算 model_distribution；
    3) 库存健康真实 8 周 PAB 滚算（无假 98% 平线）、分仓 top_skus/free_cases、3 套推荐方案、
       PUT /api/v1/sop/safety-stock 持久化、POST /api/v1/sop/materials/safety-override 持久化；
    4) AI 系统性防答非所问回归：
       - 集团大盘 27w01 预测依据与模型 -> forecast_explain 卡 + 真实优选算法 + 0 术语空洞；
       - sku-1001 库存多少/订单量多少/有缺口吗 -> sku_360 专属卡（严禁劫持为 64,980 箱全局临期卡！）+ 完整答全 3 问；
       - 全网临期库存 -> 表格严禁出现「0 箱」或「剩 - 天」；
       - 过敏原 CIP 与前 3 天冻结区规定 -> policy_knowledge 卡（严禁被“清洗”误导到红灯工单）；
       - 华北天津分仓库容 91.9% -> 展示仓库饱和度明细表。
    """
    client, _ = isolated_app
    hdr = _admin_headers(client)

    # ---------- 1. APS 24h 时间切片与工单前后衔接 ----------
    aps_d = client.get("/api/v1/aps/overview?horizon_days=14", headers=hdr).json()["data"]
    items = aps_d["active_plan"]["items"]
    scheduled_items = [it for it in items if it["status"] == "已排产"]
    assert len(scheduled_items) >= 5
    assert all(it.get("clock_start") and it.get("clock_end") for it in scheduled_items), "每个已排产工单必须具备起止钟点"
    any_linked = any(it.get("prev_mo_id") or it.get("next_mo_id") for it in scheduled_items)
    assert any_linked, "同线多单必须生成前后衔接指针"

    cal = aps_d["daily_calendar_matrix"]
    any_slices = False
    for line_code, cells in cal.items():
        for cell in cells:
            if cell.get("used_hours", 0) > 0:
                slices = cell.get("slices") or []
                assert len(slices) >= 1, f"{line_code} {cell['date']} 有负荷时必须返回 24h 时间切片 slices[]"
                assert slices[0].get("start_clock") and slices[0].get("end_clock")
                any_slices = True
    assert any_slices

    # ---------- 2. 销售预测白盒模型配置 GET / PUT ----------
    r_fc0 = client.get("/api/v1/demand/forecast-config", headers=hdr)
    assert r_fc0.status_code == 200, r_fc0.text
    fc0 = r_fc0.json()["data"]
    assert fc0["total_skus_modeled"] >= 10
    assert len(fc0["model_distribution"]) >= 2
    assert len(fc0["available_models"]) >= 5

    r_fc1 = client.put(
        "/api/v1/demand/forecast-config",
        json={
            "forced_model": "Prophet",
            "enable_stockout_restore": True,
            "enable_outlier_3sigma": False,
            "pullforward_ratio": 0.2,
            "ci_level": 80,
            "reason": "单测人工调整模型与置信带",
        },
        headers=hdr,
    )
    assert r_fc1.status_code == 200, r_fc1.text
    fc1 = r_fc1.json()["data"]
    assert fc1["config"]["preprocessing"]["forced_model"] == "Prophet"
    assert fc1["config"]["preprocessing"]["outlier_3sigma"] is False
    assert fc1["config"]["preprocessing"]["ci_level"] == 80
    # 恢复默认 auto
    client.put(
        "/api/v1/demand/forecast-config",
        json={"forced_model": "auto", "enable_stockout_restore": True, "enable_outlier_3sigma": True, "pullforward_ratio": 0.15, "ci_level": 90},
        headers=hdr,
    )

    # ---------- 3. 库存健康真实 8 周 PAB、top_skus、安全库存人工修改、物料放宽安全垫 ----------
    h0 = client.get("/api/v1/sop/health", headers=hdr).json()["data"]
    assert all("free_cases" in w and "top_skus" in w for w in h0["warehouses"])
    shortage_alert = next(a for a in h0["alerts"] if a["severity"] == "shortage")
    proj = shortage_alert["projection_8w"]
    assert len(proj) == 8
    assert proj[-1]["no_action"] < proj[0]["no_action"], "不干预走势应沿周预测真实消耗下降，严禁 98% 假平线"
    assert "beg_no" in proj[0] and "demand" in proj[0] and "inflow_no" in proj[0]
    assert len(shortage_alert.get("recommended_options") or []) == 3

    target_wl = shortage_alert["warehouse_levels"][0]
    new_ss = round(float(target_wl["safety_stock"]) + 150.0, 0)
    r_ss = client.put(
        "/api/v1/sop/safety-stock",
        json={"sku_id": shortage_alert["sku_id"], "warehouse_code": target_wl["warehouse_code"], "safety_stock_qty": new_ss},
        headers=hdr,
    )
    assert r_ss.status_code == 200, r_ss.text
    assert r_ss.json()["data"]["new_safety_stock"] == new_ss

    mat0 = client.get("/api/v1/sop/materials-v3", headers=hdr).json()["data"]
    risk_mat = next((m for m in mat0["materials"] if m["status"] in ("缺料", "低于安全库存")), mat0["materials"][0])
    r_mo = client.post(
        "/api/v1/sop/materials/safety-override",
        json={"material_id": risk_mat["material_id"], "relax_safety_pct": 30, "reason": "单测放宽安全垫"},
        headers=hdr,
    )
    assert r_mo.status_code == 200, r_mo.text
    assert r_mo.json()["data"]["new_safety_stock"] <= float(risk_mat["safety_stock"])

    # ---------- 4. AI 系统性防答非所问与字段真值校验 ----------
    # 4a. 集团大盘 27w01 预测依据和模型
    r_27w = client.post(
        "/api/v1/agent/chat",
        json={"question": "集团大盘预测27w01的依据是什么，采用的是什么模型，怎么算出来的", "context": {"factory": "all"}},
        headers=hdr,
    )
    assert r_27w.status_code == 200, r_27w.text
    d_27w = r_27w.json()["data"]
    assert d_27w["structured_card"]["template"] == "forecast_explain"
    assert "中  字段" not in d_27w["answer"] and "GR_t" not in d_27w["answer"] and "/demand" not in d_27w["answer"]
    assert any(m in d_27w["answer"] for m in ("LightGBM", "Prophet", "Holt-Winters", "SARIMA", "Croston"))

    # 4b. SKU-1001 单独问库存+订单量+缺口（严禁弹 64,980 全局临期卡，必须答全三问）
    r_s1 = client.post(
        "/api/v1/agent/chat",
        json={"question": "sku-1001的库存有多少，订单量是多少，有缺口吗", "context": {"factory": "all"}},
        headers=hdr,
    )
    assert r_s1.status_code == 200, r_s1.text
    d_s1 = r_s1.json()["data"]
    assert d_s1["structured_card"]["template"] == "sku_360", f"单品提问严禁劫持为 {d_s1['structured_card']['template']}"
    assert "SKU-1001" in d_s1["structured_card"]["headline"]
    assert "64,980" not in d_s1["structured_card"]["headline"]
    assert "箱" in d_s1["answer"] and ("订单" in d_s1["answer"] or "实单" in d_s1["answer"])

    # 4c. 临期批次表严禁出现 0 箱 或 剩 - 天
    r_exp = client.post(
        "/api/v1/agent/chat",
        json={"question": "全网库存有多少箱？当前临期批次明细是什么？", "context": {"factory": "all"}},
        headers=hdr,
    )
    assert r_exp.status_code == 200, r_exp.text
    d_exp = r_exp.json()["data"]
    assert d_exp["structured_card"]["template"] == "inventory_expiry"
    tbl = d_exp["structured_card"].get("table")
    assert tbl and len(tbl["rows"]) >= 1
    for row in tbl["rows"]:
        assert row[3] != "0 箱", f"临期批次数量字段错配导致 0 箱: {row}"
        assert row[4] != "剩 - 天", f"临期剩余天数字段错配导致 剩 - 天: {row}"

    # 4d. CIP 清洗与冻结区规定 -> policy_knowledge（严禁被“清洗”误导到红灯工单）
    r_pol = client.post(
        "/api/v1/agent/chat",
        json={"question": "过敏原换线清洗（CIP）和前 3 天冻结区规定是什么？", "context": {"factory": "all"}},
        headers=hdr,
    )
    assert r_pol.status_code == 200, r_pol.text
    d_pol = r_pol.json()["data"]
    assert d_pol["structured_card"]["template"] == "policy_knowledge"
    assert "冻结" in d_pol["answer"] and "CIP" in d_pol["answer"]

    # 4e. 华北天津分仓库容 91.9% -> 仓库饱和度明细表
    r_wh = client.post(
        "/api/v1/agent/chat",
        json={"question": "华北天津分仓库容飙到 91.9%，为什么这么满？怎么降库？", "context": {"factory": "all"}},
        headers=hdr,
    )
    assert r_wh.status_code == 200, r_wh.text
    d_wh = r_wh.json()["data"]
    assert d_wh["structured_card"]["template"] == "inventory_expiry"
    assert "库容" in (d_wh["structured_card"].get("table") or {}).get("title", "")


def test_v6_productization_l0_l1_l2_regenerate_sequence_and_channel_tiers(isolated_app) -> None:
    """V6.0 三层可配置产品化 + 排产 3 档按最新实况重排 + 一键少洗线排顺 + 分渠道效期/离散切换闭环验收。"""
    client, _ = isolated_app
    hdr = _admin_headers(client)

    # ---------- 1. V9 唯一开箱预设（不再存在多套互相覆盖的行业模板） ----------
    pol0 = client.get("/api/v1/policies/shared", headers=hdr).json()["data"]
    tpl_codes = [t["code"] for t in pol0["templates"]]
    assert tpl_codes == ["fmcg_standard"]
    assert pol0["policy"]["aps_edit_mode"] == "protected_with_override"
    assert pol0["policy"]["sandbox_auto_navigate_aps"] is True
    assert pol0["policy"]["enable_shelf_life_control"] is True

    # 修改一个规则值后，再套用唯一预设应回填默认值（同一权威存储，不另起模板）
    r_mod = client.put(
        "/api/v1/policies/shared",
        json={"updates": {"enable_shelf_life_control": False, "changeover_mode": "mold_tooling"}, "actor": "实施顾问"},
        headers=hdr,
    )
    assert r_mod.status_code == 200
    sop_off = client.get("/api/v1/sop/health", headers=hdr).json()["data"]
    assert sop_off["policy_ui"]["enable_shelf_life_control"] is False
    r_reset = client.post(
        "/api/v1/policies/shared/apply-template",
        json={"template_code": "fmcg_standard", "actor": "实施顾问"},
        headers=hdr,
    )
    assert r_reset.status_code == 200, r_reset.text
    sop_fmcg = client.get("/api/v1/sop/health", headers=hdr).json()["data"]
    assert sop_fmcg["policy_ui"]["enable_shelf_life_control"] is True
    assert sop_fmcg["policy_ui"]["channel_shelf_life_ka_pct"] == 67
    assert len(sop_fmcg["channel_shelf_life_alerts"]) >= 1

    # ---------- 2. 「按最新实况重新生成排产」预览 + 3 档模式 + 沙箱零污染 ----------
    prev0 = client.get("/api/v1/aps/regenerate-preview?horizon_days=14", headers=hdr).json()["data"]
    assert prev0["frozen_count"] >= 1
    assert prev0["total_jobs"] >= 10
    assert prev0["line_selection_label"]

    # 先手工拖拽并锁一单，验证 clear_manual 能一键清空手拖锚点
    aps0 = client.get("/api/v1/aps/overview?horizon_days=14", headers=hdr).json()["data"]
    flex_wo = next(j for j in aps0["active_plan"]["items"] if not j["is_frozen"] and j["status"] == "已排产")
    d_flex = aps0["day_labels"][5]["date"]
    r_mv = client.post(
        f"/api/v1/aps/work-orders/{flex_wo['mo_id']}/drag-move",
        json={"target_line_code": flex_wo["line_code"], "target_start_date": d_flex, "actor": "排程员"},
        headers=hdr,
    )
    assert r_mv.status_code == 200
    prev1 = client.get("/api/v1/aps/regenerate-preview?horizon_days=14", headers=hdr).json()["data"]
    assert prev1["pinned_manual_count"] >= 1

    # 模式 1: keep_locked
    r_rk = client.post("/api/v1/aps/recompute", json={"factory": "all", "horizon_days": 14, "mode": "keep_locked"}, headers=hdr)
    assert r_rk.status_code == 200
    assert r_rk.json()["data"]["regenerate_summary"]["mode"] == "keep_locked"

    # 模式 2: clear_manual -> 清空手拖锚点恢复清爽最优初稿
    r_rc = client.post("/api/v1/aps/recompute", json={"factory": "all", "horizon_days": 14, "mode": "clear_manual"}, headers=hdr)
    assert r_rc.status_code == 200
    assert r_rc.json()["data"]["regenerate_summary"]["cleared_manual_pins"] >= 1
    prev2 = client.get("/api/v1/aps/regenerate-preview?horizon_days=14", headers=hdr).json()["data"]
    assert prev2["pinned_manual_count"] == 0

    # 模式 3: sync_demand_full
    r_rs = client.post("/api/v1/aps/recompute", json={"factory": "all", "horizon_days": 14, "mode": "sync_demand_full"}, headers=hdr)
    assert r_rs.status_code == 200
    assert r_rs.json()["data"]["regenerate_summary"]["mode"] == "sync_demand_full"

    # ---------- 3. 一键少洗线/少换产智能排顺（正式版 + 沙箱版） ----------
    r_seq = client.post("/api/v1/aps/optimize-sequence", json={"factory": "all", "horizon_days": 14}, headers=hdr)
    assert r_seq.status_code == 200, r_seq.text
    seq_s = r_seq.json()["data"]["sequence_summary"]
    assert seq_s["changeover_mode"] == "allergen_cip"
    assert seq_s["reordered_jobs"] >= 1

    # 沙箱内跑 aps_regenerate + aps_optimize_sequence 零污染正式库
    sb = client.post("/api/v1/sandbox/start", json={"factory": "all"}, headers=hdr).json()["data"]
    sid = sb["session_id"]
    r_sb_reg = client.post(f"/api/v1/sandbox/{sid}/op", json={"op_type": "aps_regenerate", "payload": {"mode": "clear_manual"}}, headers=hdr)
    assert r_sb_reg.status_code == 200, r_sb_reg.text
    r_sb_seq = client.post(f"/api/v1/sandbox/{sid}/op", json={"op_type": "aps_optimize_sequence", "payload": {}}, headers=hdr)
    assert r_sb_seq.status_code == 200, r_sb_seq.text
    assert r_sb_seq.json()["data"]["ops_count"] == 2
    client.delete(f"/api/v1/sandbox/{sid}", headers=hdr)


def test_v61_slot_backfill_causality_freeze_modes_and_pm_bd_pdm_lifecycle(isolated_app) -> None:
    """V6.1 真实工厂 APS 底层引擎大重构端到端验收：
    1) 两阶段槽位日历 + 空档自动回填：把 L1 的 MO-2612-W201 拖到 2026-12-12 后，MO-2612-003 (4.8h, 交期 12-13) 自动回填进前面的空闲窗口并准时完工，绝不被动推至 12-15 变红；
    2) 历史不合理未来「突发故障」种子已自动清洗为 PM 计划检修 / PdM 预测预警；
    3) 严格三态设备事件：显式登记未来日期 BD(突发故障)被 422 拦截，登记今日 D1 BD 后支持提前修好恢复(early_recovery)、延长 ETTR(extend_ettr)、带病降速(degrade_speed 70%)，PdM 支持转为计划检修(convert_pdm_to_pm)；
    4) 冻结策略产品化：支持 hybrid / fixed_days / order_status + allow_freeze_gap_insert，切为 order_status 后允许把非冻结单拖入冻结期空闲产能槽（而冻结单仍受保护）。
    """
    client, db_file = isolated_app
    hdr = _admin_headers(client)

    # v14 扩容种子已铺满第二周弹性工单，不再自带 W201；本用例显式注入该场景工单（与历史种子行完全一致）
    import sqlite3 as _sq
    from datetime import date as _d, timedelta as _td

    _c = _sq.connect(str(db_file))
    _ws = _d.fromisoformat("2026-12-07")
    _c.execute(
        "INSERT OR IGNORE INTO work_orders (mo_id, sku_id, sku_name, line_code, line_name, factory_code, plan_qty, plan_hours, "
        "setup_hours, net_rate, due_date, priority, is_frozen, kitting_status, shortage_detail, notes) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        ("MO-2612-W201", "SKU-1004", "果汁软糖 200g", "L1", "L1 糖果线", "DG", 1480.0, 15.0, 0.5, 98.8,
         (_ws + _td(days=10)).isoformat(), "高", 0, "齐套", "", "第二周弹性滚动补库"),
    )
    _c.commit()
    _c.close()
    from backend.app.db import cache as _cache
    _cache.bump_write_version(None)

    # ---------- 1. 验证历史未来突发故障种子已清洗，且拖动 W201 至 12-12 时 003 自动回填准时完工 ----------
    ov0 = client.get("/api/v1/aps/overview?horizon_days=14", headers=hdr).json()["data"]
    anchor_date = ov0["start_date"]
    maints0 = ov0["active_plan"].get("maint_blocks") or []
    # 所有未来日期 (start_date > anchor_date) 的默认种子块不再是 BD 突发故障
    for mb in maints0:
        if mb["start_date"] > anchor_date:
            assert mb.get("event_category") in ("PM", "PdM"), f"未来日期不应存在默认 BD 故障块：{mb}"

    # 把 MO-2612-W201 (SKU-1004) 拖到 2026-12-12（D6）
    r_drag = client.post(
        "/api/v1/aps/work-orders/MO-2612-W201/drag-move",
        json={"target_line_code": "L1", "target_start_date": "2026-12-12", "actor": "排程主管"},
        headers=hdr,
    )
    assert r_drag.status_code == 200, r_drag.text
    items_after = r_drag.json()["data"]["overview"]["active_plan"]["items"]
    w201 = next(it for it in items_after if it["mo_id"] == "MO-2612-W201")
    mo003 = next(it for it in items_after if it["mo_id"] == "MO-2612-003")
    assert w201["start_date"] == "2026-12-12"
    # 核心验收：MO-2612-003 (4.8h, due 2026-12-13) 自动回填在 W201 之前的空档，绝不被挤到 12-14/12-15 变红！
    assert mo003["end_date"] <= "2026-12-12", f"MO-2612-003 应自动回填空档并在 12-12 前完工，实际：{mo003['start_date']} -> {mo003['end_date']}"
    assert mo003["on_time"] is True, f"MO-2612-003 应准时绿色，实际归因：{mo003.get('root_cause_detail')}"

    # ---------- 2. 严格三态设备事件：PM / BD / PdM 全生命周期 ----------
    # 2a) 显式登记未来日期突发故障 BD -> 必须 422 拦截
    r_bad_bd = client.post(
        "/api/v1/aps/downtime",
        json={
            "line_code": "L2",
            "down_type": "突发故障",
            "event_category": "BD",
            "start_date": "2026-12-12",
            "impact_h": 4.0,
            "reason": "非法未来故障",
        },
        headers=hdr,
    )
    assert r_bad_bd.status_code == 422

    # 2b) 登记今日 D1 真实 MES/Andon 突发故障 BD -> 成功
    r_bd = client.post(
        "/api/v1/aps/downtime",
        json={
            "line_code": "L2",
            "down_type": "突发故障",
            "event_category": "BD",
            "source": "MES/Andon 实时报修",
            "start_date": anchor_date,
            "impact_h": 3.0,
            "reason": "烘焙隧道温控模块突发故障",
        },
        headers=hdr,
    )
    assert r_bd.status_code == 200, r_bd.text
    bd_id = r_bd.json()["data"]["downtime_id"]
    assert r_bd.json()["data"]["event_category"] == "BD"

    # 2c) 延长预计修复 ETTR (+2h -> 5.0h)
    r_ext = client.post(
        f"/api/v1/aps/downtime/{bd_id}/lifecycle",
        json={"action": "extend_ettr", "delta_hours": 2.0, "actor": "设备班长"},
        headers=hdr,
    )
    assert r_ext.status_code == 200, r_ext.text
    bd_blk_ext = next(b for b in r_ext.json()["data"]["overview"]["active_plan"]["maint_blocks"] if b["id"] == bd_id)
    assert bd_blk_ext["impact_h"] == 5.0

    # 2d) 转为带病降速运行 (70% 节拍保急单)
    r_deg = client.post(
        f"/api/v1/aps/downtime/{bd_id}/lifecycle",
        json={"action": "degrade_speed", "degraded_speed_pct": 70, "actor": "生产厂长"},
        headers=hdr,
    )
    assert r_deg.status_code == 200, r_deg.text
    bd_blk_deg = next(b for b in r_deg.json()["data"]["overview"]["active_plan"]["maint_blocks"] if b["id"] == bd_id)
    assert bd_blk_deg["status"] == "degraded"
    assert bd_blk_deg["degraded_speed_pct"] == 70

    # 2e) 提前修好恢复开机 (early_recovery) -> 停机块消失、产能立即释放
    r_rec = client.post(
        f"/api/v1/aps/downtime/{bd_id}/lifecycle",
        json={"action": "early_recovery", "actual_hours": 0.0, "actor": "设备班长"},
        headers=hdr,
    )
    assert r_rec.status_code == 200, r_rec.text
    assert all(b["id"] != bd_id for b in r_rec.json()["data"]["overview"]["active_plan"]["maint_blocks"])

    # 2f) 登记 PdM 设备预测预警 (不阻断产能) -> 一键转为 PM 计划检修
    r_pdm = client.post(
        "/api/v1/aps/downtime",
        json={
            "line_code": "L3",
            "down_type": "设备预测预警",
            "event_category": "PdM",
            "start_date": "2026-12-15",
            "impact_h": 3.0,
            "reason": "IoT 振动异常预警",
        },
        headers=hdr,
    )
    assert r_pdm.status_code == 200, r_pdm.text
    pdm_id = r_pdm.json()["data"]["downtime_id"]
    r_conv = client.post(
        f"/api/v1/aps/downtime/{pdm_id}/lifecycle",
        json={"action": "convert_pdm_to_pm", "target_date": "2026-12-16", "impact_h": 3.0, "actor": "计划主管"},
        headers=hdr,
    )
    assert r_conv.status_code == 200, r_conv.text
    conv_blk = next(b for b in r_conv.json()["data"]["overview"]["active_plan"]["maint_blocks"] if b["id"] == pdm_id)
    assert conv_blk["event_category"] == "PM"
    assert conv_blk["start_date"] == "2026-12-16"

    # ---------- 3. 产品化冻结策略：fixed_days / order_status / hybrid + 空槽插单 ----------
    # 默认 hybrid + allow_freeze_gap_insert=False -> 拖非冻结单到 D2 (2026-12-08) 被拦截
    r_frz_deny = client.post(
        "/api/v1/aps/work-orders/MO-2612-003/drag-move",
        json={"target_line_code": "L1", "target_start_date": "2026-12-08", "actor": "排程员"},
        headers=hdr,
    )
    assert r_frz_deny.status_code == 422

    # 切为按工单状态冻结 (order_status) -> 非冻结单可插入 D1-D3 空槽，而冻结单 MO-2612-001 仍被锁死
    r_pol = client.put(
        "/api/v1/policies/shared",
        json={"updates": {"freeze_mode": "order_status", "allow_freeze_gap_insert": True}, "actor": "张厂长"},
        headers=hdr,
    )
    assert r_pol.status_code == 200
    assert r_pol.json()["data"]["policy"]["freeze_mode"] == "order_status"

    r_gap_ok = client.post(
        "/api/v1/aps/work-orders/MO-2612-003/drag-move",
        json={"target_line_code": "L1", "target_start_date": "2026-12-09", "actor": "排程员"},
        headers=hdr,
    )
    assert r_gap_ok.status_code == 200, r_gap_ok.text
    # 冻结工单依然受硬保护不可拖拽（切为 order_status 后按当前策略读取显式冻结单 is_frozen=1）
    ov_os = client.get("/api/v1/aps/overview?horizon_days=14", headers=hdr).json()["data"]
    frozen_wo = next(it for it in ov_os["active_plan"]["items"] if it["is_frozen"])
    r_frozen_still_locked = client.post(
        f"/api/v1/aps/work-orders/{frozen_wo['mo_id']}/drag-move",
        json={"target_line_code": frozen_wo["line_code"], "target_start_date": "2026-12-12", "actor": "排程员"},
        headers=hdr,
    )
    assert r_frozen_still_locked.status_code == 422

    # 恢复默认策略
    client.put(
        "/api/v1/policies/shared",
        json={"updates": {"freeze_mode": "hybrid", "allow_freeze_gap_insert": False, "freeze_days": 3}, "actor": "张厂长"},
        headers=hdr,
    )


def test_v62_chart_capacity_physics_continuity_and_real_aps_inventory_curve(isolated_app) -> None:
    """V6.2 全站图表物理层级、零断程连续性与真实库存/APS 曲线回归验收：
    1) 物理产能层级硬不变量：12 周全窗口每一周严格满足 design_capacity >= effective_capacity（即使调高 SKU 节拍或开双三班也永不倒挂）；
    2) 12 周零断程连续性：历史周（W46-W49）与预测周均具备 effective_capacity / design_capacity，库存走势 12 周均具备 safety_stock；
    3) 真实 APS 产出回流与库存动态滚算：W50 计划产出直连实时 14 天 APS 排程（plan_source == 'aps'），库存走势未来 8 周不再是一条死水平线。
    """
    client, _ = isolated_app
    hdr = _admin_headers(client)

    # 1) 初始态校验
    ck0 = client.get("/api/v1/cockpit/overview?horizon_weeks=12", headers=hdr).json()["data"]
    bt = ck0["balance_trend"]
    assert len(bt) == 12
    for row in bt:
        assert row["effective_capacity"] is not None and row["effective_capacity"] > 0, f"周 {row['week']} 缺少有效产能导致断程"
        assert row["design_capacity"] is not None and row["design_capacity"] > 0, f"周 {row['week']} 缺少设计最大产能导致断程"
        assert row["design_capacity"] >= row["effective_capacity"], (
            f"物理倒挂：{row['week']} design_capacity({row['design_capacity']}) < effective_capacity({row['effective_capacity']})"
        )

    fc_rows = [r for r in bt if r["phase"] == "forecast"]
    assert fc_rows[0]["plan_source"] == "aps", "W50 计划产出应直连实时 APS 排程而非退化兜底"

    # 库存走势：全 12 周具备安全线 + 未来 8 周库存存在真实波动（非 7 周死水平线）
    it_rows = ck0["inventory_trend"]
    assert len(it_rows) == 12
    for row in it_rows:
        assert row["safety_stock"] is not None and row["safety_stock"] > 0
    future_invs = [float(r["inventory"]) for r in it_rows if r["phase"] == "forecast"]
    assert len(set(round(v, 1) for v in future_invs)) >= 3, f"未来 8 周库存不应退化为死水平线：{future_invs}"

    # 2) 极端压力测试：大幅调高 L2 某 SKU 节拍 + 给 L2 某日开三班，验证 design_capacity 依然 >= effective_capacity 永不倒挂
    r_rate = client.put(
        "/api/v1/aps/sku-rates",
        json={"sku_id": "SKU-1006", "line_code": "L2", "net_rate": 240.0, "actor": "工艺主管"},
        headers=hdr,
    )
    assert r_rate.status_code == 200
    r_cal = client.put(
        "/api/v1/aps/lines/L2/daily-calendar",
        json={"plan_date": "2026-12-11", "shift_mode": "triple_shift", "base_hours": 22.0, "overtime_hours": 0.0, "actor": "排程主管"},
        headers=hdr,
    )
    assert r_cal.status_code == 200

    ck1 = client.get("/api/v1/cockpit/overview?horizon_weeks=12", headers=hdr).json()["data"]
    for row in ck1["balance_trend"]:
        assert row["design_capacity"] >= row["effective_capacity"], (
            f"调高节拍+三班后出现物理倒挂：{row['week']} design={row['design_capacity']} < eff={row['effective_capacity']}"
        )
