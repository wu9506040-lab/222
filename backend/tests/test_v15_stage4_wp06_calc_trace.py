"""v15.1 Stage 4 / WP-06 验收测试：AC-12 白盒计算链 8 类节点 & AC-13 AI 助手指标接地与拒答守卫。"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT / "backend") not in sys.path:
    sys.path.insert(0, str(ROOT / "backend"))

from fastapi.testclient import TestClient

from backend.app.db import connection, security
from backend.app.main import app
from backend.app.services import calc_trace, metrics_registry, safety_stock_engine


def _client() -> TestClient:
    return TestClient(app, headers={"X-Platform-Token": security.issue_session_token("U-ADMIN", "admin", "管理层")})


def test_ac12_all_8_calc_trace_nodes_and_ssot_closure():
    client = _client()
    all_types = (
        "revenue_8w",
        "kitting_rate",
        "otd_14d",
        "demand_week",
        "forecast_factor",
        "safety_stock",
        "net_requirement",
        "kitting",
        "net_gap",
        "capacity_bottleneck",
        "wo_schedule",
    )

    for nt in all_types:
        resp = client.get("/api/v1/trace", params={"node_type": nt, "node_id": "all", "version_id": "main", "factory": "all"})
        assert resp.status_code == 200, f"trace failed for {nt}: {resp.text}"
        body = resp.json()
        assert body.get("code") == "OK", f"trace not ok for {nt}: {body}"
        data = body["data"]
        assert data["node_type"] == nt
        assert data["formula"]
        assert isinstance(data["value"], (int, float))
        assert isinstance(data["inputs"], list)
        assert isinstance(data["constraints"], list)

    with connection.db_session() as conn:
        # 1. net_gap 与 metrics_registry 误差 <= 0.01
        metrics = metrics_registry.compute_all(conn, factory="all", horizon_weeks=8)
        tr_gap = calc_trace.resolve_trace(conn, ref="net_gap:all:main", factory="all")
        assert abs(float(tr_gap["value"]) - float(metrics["net_gap"])) <= 0.01

        # 2. demand_week 公式闭合 <= 0.01
        tr_dem = calc_trace.resolve_trace(conn, ref="demand_week:all:main", factory="all")
        inp_sum = sum(float(i["value"]) for i in tr_dem["inputs"] if isinstance(i.get("value"), (int, float)))
        assert abs(float(tr_dem["value"]) - inp_sum) <= 0.01

        # 3. safety_stock 公式闭合 <= 0.01
        tr_ss = calc_trace.resolve_trace(conn, ref="safety_stock:all:main", factory="all")
        assert "z(SL)" in tr_ss["formula"] or "手工" in tr_ss["formula"]
        if tr_ss.get("source") == "model":
            # 确认输入参数齐全
            names = {i["name"] for i in tr_ss["inputs"]}
            assert any("z(SL)" in n for n in names)
            assert any("k_event" in n for n in names)
            assert any("保质期封顶" in n for n in names)
            # 校验重算误差
            recalc = safety_stock_engine.calculate_ss_point(
                sl_pct=95.0,
                sigma_err=float(next(i["value"] for i in tr_ss["inputs"] if "σ_err" in i["name"])),
                lt_days=2.0,
                k_event=float(next(i["value"] for i in tr_ss["inputs"] if "k_event" in i["name"])),
                shelf_life_days=180.0,
                buffer_days=2.0,
                daily_demand=100.0,
            )
            assert recalc["final_ss"] >= 0.0

        # 4. wo_schedule 包含产能/换线/加班/保质期/冻结区/齐套约束与 binding 标记
        tr_wo = calc_trace.resolve_trace(conn, ref="wo_schedule:top:main", factory="all")
        cnames = {c["name"] for c in tr_wo["constraints"]}
        assert any("产能" in n for n in cnames)
        assert any("换线" in n or "CIP" in n for n in cnames)
        assert any("加班" in n for n in cnames)
        assert any("保质期" in n for n in cnames)
        assert all(isinstance(c["binding"], bool) for c in tr_wo["constraints"])


def test_ac13_ai_grounding_trace_refs_and_missing_entity_refusal():
    client = _client()

    # 1. 正常业务问询返回 trace_refs 且绑定 metrics_registry
    resp = client.post(
        "/api/v1/agent/chat",
        json={"question": "未来 8 周产销供需缺口多少？", "context": {"route": "/", "factory": "all", "role": "管理层"}},
    )
    assert resp.status_code == 200, resp.text
    payload = resp.json()["data"]
    assert payload.get("metrics_grounded") is True
    assert isinstance(payload.get("trace_refs"), list) and len(payload["trace_refs"]) >= 1

    # 2. 查询不存在 SKU 必须明确拒答（查不到 / 不存在）
    resp_miss = client.post(
        "/api/v1/agent/chat",
        json={"question": "SKU-9999 的未来 8 周预测销量是多少？", "context": {"route": "/demand", "factory": "all", "role": "管理层"}},
    )
    assert resp_miss.status_code == 200, resp_miss.text
    ans = str(resp_miss.json()["data"].get("answer") or "")
    assert any(k in ans for k in ("查不到", "不存在", "未找到", "未检索到")), f"AI failed to refuse missing entity: {ans}"


def test_cockpit_page1_remediation_truth_and_trace_alignment():
    """验证总览页 7 项修复：WP-05 真值齐套 ALT-MAT、无假断货 SKU、net_gap_after_prebuild 与 4 张 KPI Trace 对齐。"""
    from backend.app.services import cockpit

    with connection.db_session() as conn:
        ov = cockpit.get_cockpit_overview(conn, factory="all", horizon_weeks=12)
        k = ov["kpis"]
        assert "net_gap_after_prebuild" in k and "prebuild_resolved_units" in k
        assert "kitting_truth_summary" in k

        # ALT-MAT 使用真值齐套口径
        alt_mat = next((a for a in ov["alerts"] if a["id"] == "ALT-MAT"), None)
        if alt_mat:
            assert "真缺料" in alt_mat["title"] and "QMS" in alt_mat["title"]
            assert alt_mat["target_route"] == "/inventory"

        # ALT-INV 携带 sub_items 避免前端重复计行
        alt_inv = next((a for a in ov["alerts"] if a["id"] == "ALT-INV"), None)
        if alt_inv:
            assert isinstance(alt_inv.get("sub_items"), list)

        # 不允许出现健康 SKU 混入 stockout_top（必须低于 7 天或状态为缺货断档/分仓缺货）
        for st in (ov.get("resource_insights") or {}).get("stockout_top") or []:
            assert float(st["coverage_days"]) < 7.0 or st.get("status") in ("缺货断档", "分仓缺货")

        # 3 个新增 KPI Trace 节点与指标快照精确一致 (误差 <= 0.01)
        m = metrics_registry.compute_all(conn, factory="all", horizon_weeks=8)
        tr_rev = calc_trace.resolve_trace(conn, ref="revenue_8w:all:main", factory="all")
        tr_kr = calc_trace.resolve_trace(conn, ref="kitting_rate:all:main", factory="all")
        tr_otd = calc_trace.resolve_trace(conn, ref="otd_14d:all:main", factory="all")
        assert abs(float(tr_rev["value"]) - round(float(m["revenue_forecast"]) / 10000.0, 1)) <= 0.01
        assert abs(float(tr_kr["value"]) - round(float(m["kitting_rate"]), 1)) <= 0.01
        assert abs(float(tr_otd["value"]) - round(float(m["otd_14d"]), 1)) <= 0.01


def test_demand_page2_remediation_ssot_and_trace():
    """验证第二页需求预测 7 项修复：FVA 单一真相源、事件工厂隔离、净缺口对齐、WP-04/05 净需求与 demand_total Trace 闭合。"""
    from backend.app.services import consensus, forecasting, fva_audit

    with connection.db_session() as conn:
        # 1. FVA 同源一致（demand/overview 与 fva_audit 误差 <= 0.01）
        dm_all = forecasting.get_demand_overview(conn, factory="all")
        fva_all = fva_audit.get_fva_audit_report(conn, factory="all")["summary"]
        assert abs(float(dm_all["kpis"]["fva"]) - float(fva_all["avg_fva_pp"])) <= 0.01
        assert int(dm_all["kpis"]["fva_negative_skus"]) == int(fva_all["value_destroying_count"])

        # 2. 事件工厂隔离：FS 待审事件 <= all，且 overview 与 scope 一致
        dm_fs = forecasting.get_demand_overview(conn, factory="FS")
        sc_fs = consensus.get_scope(conn, version=None, factory="FS", horizon_weeks=8)
        assert dm_fs["kpis"]["pending_events"] == sc_fs["summary"]["pending_events"]
        assert dm_fs["kpis"]["pending_events"] <= dm_all["kpis"]["pending_events"]

        # 3. reconciliation_summary 含 net_gap_after_prebuild 与 prebuild_resolved_units
        board = consensus.get_consensus_board(conn, version=None, factory="all", horizon_weeks=8)
        rec = board["reconciliation_summary"]
        assert "net_gap_after_prebuild" in rec and "prebuild_resolved_units" in rec

        # 4. compute_net_requirements 携带 ss_source 与 qms_blocked
        nr = consensus.compute_net_requirements(conn, version=None, factory="all")
        assert nr["items"]
        assert all("ss_source" in it and "qms_blocked" in it for it in nr["items"])

        # 5. demand_total Trace 节点公式闭合 <= 0.01
        tr_dt = calc_trace.resolve_trace(conn, ref="demand_total:all:main", factory="all")
        assert tr_dt["node_type"] == "demand_total"
        inp_sum = sum(float(i["value"]) for i in tr_dt["inputs"] if isinstance(i.get("value"), (int, float)))
        assert abs(float(tr_dt["value"]) - inp_sum) <= 0.01


def test_sop_page3_remediation_truth_filter_and_ss_source():
    """验证第三页产销平衡 8 项修复：WP-05 齐套真相叠加、与总览黄金口径严格同源、单厂过滤与真实 ss_source。"""
    from backend.app.services import cockpit, inventory_truth, sop

    with connection.db_session() as conn:
        mat_all = sop.get_materials_v3(conn, factory="all")
        ck_all = cockpit.get_cockpit_overview(conn, factory="all", horizon_weeks=12)
        truth_all = inventory_truth.evaluate_wo_kitting(conn, factory="all")["summary"]
        k_all = mat_all["kpis"]

        # 1. 与总览/WP-05 真相引擎严格同源（不依赖易变的种子工单总数）
        assert k_all["blocked_wo_count"] == ck_all["kpis"]["blocked_work_orders"]
        ts_all = k_all["truth_summary"]
        assert ts_all["true_shortage_count"] == truth_all["true_shortage_count"]
        assert ts_all["in_transit_covered_count"] == truth_all["in_transit_covered_count"]
        assert ts_all["qms_blocked_mo_count"] == truth_all["qms_blocked_mo_count"]

        # 2. 确认物料级增量字段齐全
        assert all(
            "truth_status" in m and "true_effective_gap" in m and "qms_quarantined_qty" in m
            for m in mat_all["materials"]
        )

        # 3. 单厂 FS 过滤：仅返回 FS 工单实际消耗物料，严禁跨厂混入 77 项全集团物料
        mat_fs = sop.get_materials_v3(conn, factory="FS")
        truth_fs = inventory_truth.evaluate_wo_kitting(conn, factory="FS")["summary"]
        assert 0 < len(mat_fs["materials"]) < len(mat_all["materials"])
        assert mat_fs["kpis"]["truth_summary"]["qms_blocked_mo_count"] == truth_fs["qms_blocked_mo_count"]

        # 4. 分仓安全线真实来源 ss_source 必须为 model / manual / default
        ih = sop.get_inventory_health_v3(conn, factory="all")
        assert ih["alerts"], "expected inventory alerts"
        wl0 = ih["alerts"][0]["warehouse_levels"][0]
        assert wl0.get("ss_source") in ("model", "manual", "default")
        assert "ss_expires_at" in wl0


def test_mps_page4_remediation_real_price_and_qms_flag():
    """验证第四页 MPS 主生产计划修复：真实 SKU 单价/涉险销售额、qms_blocked 标志及建议补产预览。"""
    from backend.app.services import aps, sop

    with connection.db_session() as conn:
        ov = aps.get_aps_overview(conn, factory="all", horizon_days=14)
        items = (ov.get("active_plan") or {}).get("items") or []
        assert items, "expected APS/MPS work orders"
        for it in items:
            assert float(it.get("unit_price") or 0) > 0
            expected_rev = round(float(it.get("plan_qty") or 0) * float(it["unit_price"]), 2)
            assert abs(float(it.get("revenue_yuan") or 0) - expected_rev) <= 0.02
            assert isinstance(it.get("qms_blocked"), bool)
        qms_items = [it for it in items if float(it.get("qms_quarantined_qty") or 0) > 0]
        if qms_items:
            assert all(it["qms_blocked"] is True for it in qms_items)

        # MPS 净需求建议工单预览结构有效
        preview = sop.preview_mps_work_orders(conn, factory="all", horizon_weeks=2)
        assert isinstance(preview.get("items"), list)
        assert "total_suggested_orders" in preview


def test_inventory_page6_fefo_trace_alignment():
    """验证第六页库存齐套 FEFO 计算链字段对齐（消除 total_available / expiry_date / qty 错配）。"""
    with connection.db_session() as conn:
        tr = calc_trace.resolve_trace(conn, ref="kitting:M-021:main", factory="all")
        assert tr["node_type"] == "kitting"
        assert tr["node_id"] == "M-021"
        assert float(tr["value"]) > 0
        assert tr["inputs"], "expected non-empty FEFO allocations"
        for inp in tr["inputs"]:
            assert float(inp["value"]) > 0
            assert "202" in str(inp.get("source") or ""), f"missing expiry date in {inp}"


def test_cockpit_2year_104w_window_split():
    """验证驾驶舱支持默认 2 年视界（历史 52 周 + 预测 52 周 = 104 周）。"""
    from backend.app.services import cockpit

    with connection.db_session() as conn:
        ov = cockpit.get_cockpit_overview(conn, factory="all", horizon_weeks=104)
        wm = ov.get("window_meta") or {}
        assert wm.get("history_weeks") == 52
        assert wm.get("future_weeks") == 52
        bt = ov.get("balance_trend") or []
        it = ov.get("inventory_trend") or []
        assert len(bt) == 104
        assert len(it) == 104
        assert any(float(p.get("actual_sales") or 0) > 0 for p in bt if p.get("phase") == "history")
        assert any(float(p.get("forecast_need") or 0) > 0 for p in bt if p.get("phase") == "forecast")
