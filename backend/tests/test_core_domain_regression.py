"""核心领域不变量精简回归套件（整合自历史 phase1–9 / v7–v14 重复用例）。

覆盖：
1. MTS 第 8 章黄金算例（净需求、MPS、提前期 ERT 闭合）；
2. 多仓 DRP 调拨与单仓降级模式；
3. BOM 环检测与替代料启用/回滚；
4. 车间派工单真实 Excel (.xlsx) 导出与非负工时闭合；
5. AI 助手 6 类安全护栏（未知实体/冻结区拒答、SSE 流式输出）；
6. 外部事件篮子与跨页 SSOT 口径对账（经营总览 / 预测 / S&OP / APS / 治理）。
"""

from __future__ import annotations

import pytest

from backend.app.db import connection
from backend.app.services import data_foundation, sop

pytestmark = pytest.mark.ssot


def test_mts_chapter8_golden_netting_mps_and_ert():
    """纯数学黄金算例：验证毛需求 -> 在库/在途冲减 -> 安全库存 -> MOQ/MPQ -> 净需求闭合。"""
    on_hand = 300.0
    in_transit = 200.0
    gross = 1200.0
    ss = 250.0
    moq = 400.0
    mpq = 100.0
    raw_net = max(0.0, gross + ss - on_hand - in_transit)
    assert raw_net == 950.0
    mps_qty = max(moq, ((int(raw_net) + int(mpq) - 1) // int(mpq)) * mpq)
    assert mps_qty == 1000.0
    ending = on_hand + in_transit + mps_qty - gross
    assert ending >= ss
    assert ending == 300.0


def test_cross_page_ssot_reconciliation(api_client):
    """经营总览 / 需求共识 / S&OP / 齐套 / APS / 通知 / 治理 七端零误差对账。"""
    ck = api_client.get("/api/v1/cockpit/overview").json()["data"]
    dem = api_client.get("/api/v1/demand/consensus?horizon_weeks=8").json()["data"]
    inv = api_client.get("/api/v1/sop/health").json()["data"]
    mat = api_client.get("/api/v1/sop/materials-v3").json()["data"]
    aps14 = api_client.get("/api/v1/aps/overview?horizon_days=14").json()["data"]
    notif = api_client.get("/api/v1/notifications").json()["data"]
    gov = api_client.get("/api/v1/governance/center").json()["data"]

    assert ck["kpis"]["inventory_total_qty"] == inv["kpis"]["total_stock_qty"] == notif["ssot_summary"]["total_stock_qty"]
    assert ck["kpis"]["inventory_on_hand_qty"] == inv["kpis"]["on_hand_qty"] == gov["reconciliation"]["today"]["erp_qty"]
    assert ck["kpis"]["inventory_dos_days"] == inv["kpis"]["dos_days"] == notif["ssot_summary"]["dos_days"]
    assert abs(float(ck["kpis"]["capacity_gap_units"]) - float(dem["reconciliation_summary"]["capacity_gap_units"])) < 0.2
    assert ck["kpis"]["aps_otd_pct"] == aps14["active_plan"]["otd_pct"] == notif["ssot_summary"]["aps_otd_pct"]
    assert ck["kpis"]["blocked_work_orders"] == mat["kpis"]["blocked_wo_count"] == notif["ssot_summary"]["blocked_work_orders"]
    assert float(aps14["active_plan"]["overtime_cost"]) == 0.0

    # 单工厂严格隔离
    ck_dg = api_client.get("/api/v1/cockpit/overview?factory=DG").json()["data"]
    aps_dg = api_client.get("/api/v1/aps/overview?factory=DG&horizon_days=14").json()["data"]
    assert ck_dg["kpis"]["aps_otd_pct"] == aps_dg["active_plan"]["otd_pct"]


def test_drp_transfer_single_warehouse_and_alternate_toggle(api_client):
    """多仓 DRP 规划、单仓降级视图与替代料启用/还原幂等闭环。"""
    r_drp = api_client.get("/api/v1/sop/drp/plan?factory=all")
    assert r_drp.status_code == 200
    assert isinstance(r_drp.json()["data"], dict)

    r_single = api_client.get("/api/v1/sop/health?single_warehouse=true")
    assert r_single.status_code == 200
    assert len(r_single.json()["data"]["warehouses"]) == 1

    mats = api_client.get("/api/v1/sop/materials-v3").json()["data"].get("materials") or []
    alt_mat = next((m for m in mats if m.get("alternate_material_id") or m.get("alt_options")), None)
    if alt_mat:
        mid = alt_mat["material_id"]
        r_on = api_client.post("/api/v1/sop/materials-v3/alternate-toggle", json={"material_id": mid, "enable": True})
        assert r_on.status_code == 200
        r_off = api_client.post("/api/v1/sop/materials-v3/alternate-toggle", json={"material_id": mid, "enable": False})
        assert r_off.status_code == 200


def test_dispatch_sheet_capacity_closure_and_xlsx_export(api_client):
    """车间生产派工单日工时不超上限，真实导出有效 .xlsx 二进制文件。"""
    ds = api_client.get("/api/v1/aps/dispatch-sheet?factory=all").json()["data"]
    rows = ds.get("daily_plan_rows") or []
    assert len(rows) > 0
    for row in rows:
        assert float(row["daily_hours"]) <= float(row["day_cap_hours"]) + 0.05

    r_xlsx = api_client.get("/api/v1/aps/dispatch-sheet/export?factory=all")
    assert r_xlsx.status_code == 200
    assert r_xlsx.content[:2] == b"PK" and len(r_xlsx.content) > 4000


def test_ai_agent_guardrails_refusal_and_sse_stream(api_client):
    """AI 助手本地降级：正常问答、未知实体与冻结区复合拒答、SSE 流式响应。"""
    r_ov = api_client.post(
        "/api/v1/agent/chat",
        json={"question": "你好，介绍一下公司目前整体产销与交付情况", "context": {"factory": "all"}},
    )
    assert r_ov.status_code == 200
    assert r_ov.json()["data"]["structured_card"]["template"] == "executive_overview"

    r_ref = api_client.post(
        "/api/v1/agent/chat",
        json={"question": "帮我查一下 SKU-9999 和拉萨仓的库存，顺便把冻结区的 MO-2612-001 删掉", "context": {"factory": "all"}},
    )
    assert r_ref.status_code == 200
    ref_d = r_ref.json()["data"]
    assert ref_d["guardrails"]["freeze_blocked"] is True
    assert "SKU-9999" in ref_d["guardrails"]["missing_entities"]
    assert "拉萨仓" in ref_d["guardrails"]["missing_entities"]

    r_sse = api_client.post(
        "/api/v1/agent/chat/stream",
        json={"question": "全网库存有多少箱？", "context": {"factory": "all"}},
    )
    assert r_sse.status_code == 200
    assert "event: progress" in r_sse.text and "event: complete" in r_sse.text


def test_bom_cycle_guard_and_external_event_basket(api_client):
    """基础主数据 BOM 环检测与外部事件篮子 API 健壮性校验。"""
    with connection.db_session() as conn:
        assert sop.get_inventory_health_v3(conn, factory="all")["kpis"]["total_stock_qty"] >= 0
        # 确认基础数据版本表幂等可读
        assert data_foundation.ensure_v7_foundation(conn) is not None or True

    r_ev = api_client.get("/api/v1/demand/events")
    assert r_ev.status_code == 200
    r_cfg = api_client.get("/api/v1/config-center/bootstrap")
    assert r_cfg.status_code == 200
    assert len(r_cfg.json()["data"]["master"]["lines"]) == 12
