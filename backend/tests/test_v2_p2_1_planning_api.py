"""P2-1 守卫：/api/v1/v2/planning/* 路由、RBAC、三类异常三方案与工单包导出。"""
from __future__ import annotations

from contextlib import contextmanager
import json
import sqlite3
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.app.api.auth_guard import ROLE_APS_WRITE
from backend.app.api.routers import ALL_DOMAIN_ROUTERS, v2_planning_router
from backend.app.db import security, warehouse_client
from backend.app.services import (
    v2_business_dictionary as dict_svc,
    v2_control_plane as cp_svc,
    v2_experience_rules as rule_svc,
    v2_planning_service as svc,
)

ROOT = Path(__file__).resolve().parents[2]
FIX = ROOT / "backend" / "tests" / "v2_golden" / "fixtures"
TENANT = "T_GD01"
FACTORY = "FAC01"


def _token(role: str = "管理层") -> str:
    return security.issue_session_token("U-ADMIN", "admin", role)


@pytest.fixture()
def api(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("SCM_DATA_SOURCE", "local")
    warehouse_client.reset_warehouse_client_cache()
    conn = sqlite3.connect(":memory:", check_same_thread=False)
    conn.row_factory = sqlite3.Row
    cp_svc.seed_control_plane_rows(conn, json.loads((FIX / "pg_cfg_control_plane_versions.json").read_text(encoding="utf-8")))
    dict_svc.seed_dictionary_rows(conn, json.loads((FIX / "pg_cfg_business_dictionary.json").read_text(encoding="utf-8")))
    rule_svc.seed_experience_rule_rows(conn, json.loads((FIX / "pg_ai_experience_rules.json").read_text(encoding="utf-8")))
    baseline = json.loads((FIX / "baseline_work_orders.json").read_text(encoding="utf-8"))["work_orders"]
    svc.save_baseline_work_orders(conn, TENANT, FACTORY, baseline)

    import backend.app.api.routers.v2_planning as planning_router_module

    @contextmanager
    def _fake_db_session():
        yield conn

    monkeypatch.setattr(planning_router_module, "db_session", _fake_db_session)
    app = FastAPI()
    app.include_router(v2_planning_router)
    with TestClient(app, headers={"X-Platform-Token": _token("管理层")}) as client:
        yield client, conn
    warehouse_client.reset_warehouse_client_cache()


def test_router_mounted_with_required_roles() -> None:
    assert v2_planning_router in ALL_DOMAIN_ROUTERS
    paths = {getattr(r, "path", "") for r in v2_planning_router.routes}
    assert "/v2/planning/context" in paths
    assert "/v2/planning/mode-switch" in paths
    assert "/v2/planning/exception" in paths
    assert "/v2/planning/exception/export" in paths
    assert "/v2/planning/baseline" in paths
    assert "管理层" in ROLE_APS_WRITE and "排程主管" in ROLE_APS_WRITE


def test_context_and_mode_switch_rbac_and_trusted_actor(api) -> None:
    client, _ = api
    resp = client.get("/v2/planning/context", params={"tenant_id": TENANT, "factory_code": FACTORY})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["code"] == "OK"
    data = body["data"]
    assert data["baseline_work_order_count"] == 28
    assert data["window"]["snapshot_date"] == "2027-01-03"
    assert data["window"]["plan_start"] == "2027-01-04"
    assert data["window"]["plan_end"] == "2027-01-17"
    assert data["baseline_kpi"]["otif_rate"] == 1.0
    assert data["baseline_kpi"]["changeover_count"] == 12
    assert any(t["event_type"] == "RUSH_ORDER" for t in data["exception_templates"])
    assert any(t["term_code"] == "otif_rate" for t in data["dictionary"])

    switch = client.post("/v2/planning/mode-switch", json={
        "tenant_id": TENANT,
        "factory_code": FACTORY,
        "item_code": "FG-MTS-02",
        "plan_mode": "MTO",
        "change_summary": "P2-1 一键切换验证",
        "actor": "forged-body-actor",
    })
    assert switch.status_code == 200, switch.text
    payload = switch.json()["data"]
    assert payload["version"]["version_no"] == 2
    assert payload["version"]["status"] == "ACTIVE"
    assert "forged-body-actor" not in payload["actor"]
    assert payload["planning_result"]["planning_mode"] == "MTO"
    assert payload["planning_result"]["forecast_weight"] == 0
    assert payload["planning_result"]["gross_requirement_total"] == 200.0
    assert payload["planning_result"]["planned_production_total"] == 120.0
    assert payload["planning_result"]["bound_order_lines"] == ["SO-2606:45", "SO-2610:155"]

    resp_unauth = client.post(
        "/v2/planning/mode-switch",
        headers={"X-Platform-Token": ""},
        json={"tenant_id": TENANT, "factory_code": FACTORY, "item_code": "FG-MTS-02", "plan_mode": "MTO"},
    )
    assert resp_unauth.status_code == 401
    resp_forbidden = client.post(
        "/v2/planning/mode-switch",
        headers={"X-Platform-Token": _token("高管只读")},
        json={"tenant_id": TENANT, "factory_code": FACTORY, "item_code": "FG-MTS-02", "plan_mode": "MTO"},
    )
    assert resp_forbidden.status_code == 403


def test_rush_outage_qc_reject_and_package_export(api) -> None:
    client, _ = api
    rush_req = {
        "tenant_id": TENANT,
        "factory_code": FACTORY,
        "event_type": "RUSH_ORDER",
        "item_code": "FG-MTS-01",
        "affected_qty": 120.0,
        "due_date": "2027-01-06",
        "order_no": "SO-2611",
        "customer_code": "CUST-KA-01",
        "customer_tier": "KA",
        "priority_level": 1,
        "raw_description": "KA 客户临时追加 120 箱",
    }
    resp = client.post("/v2/planning/exception", json=rush_req)
    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    assert set(data["plans"]) == {"A", "B", "C"}
    assert data["all_plans_hard_constraints_ok"] is True
    assert data["briefs_four_parts_complete"] is True
    for label in ("A", "B", "C"):
        brief = data["plans"][label]["brief"]
        assert set(brief) == {"changed", "before_after", "impact", "why"}
        assert all(str(v).strip() for v in brief.values())
        assert data["plans"][label]["work_order_package"]["profit_amount_nullable"] is None
    assert data["plans"]["A"]["kpis"]["otif_rate"] == 1.0
    assert data["plans"]["B"]["kpis"]["overtime_hours"] == 0.0
    assert data["plans"]["B"]["kpis"]["changeover_count"] <= 12
    assert data["recommended_plan"] == "C"
    assert data["triggered_by"] and "admin" in str(data["triggered_by"])

    exp = client.post("/v2/planning/exception/export", json={**rush_req, "plan_label": "C"})
    assert exp.status_code == 200, exp.text
    package = exp.json()["data"]
    assert package["standard_executable"] is True
    assert package["external_write_performed"] is False
    assert package["profit_calculation_performed"] is False
    assert package["profit_amount_nullable"] is None
    assert package["work_order_count"] > 0
    assert package["exported_by"] and "admin" in str(package["exported_by"])

    outage = client.post("/v2/planning/exception", json={
        "tenant_id": TENANT,
        "factory_code": FACTORY,
        "event_type": "LINE_OUTAGE",
        "line_code": "LN-02",
        "outage_start_time": "2027-01-07",
        "outage_end_time": "2027-01-08",
    })
    assert outage.status_code == 200, outage.text
    odata = outage.json()["data"]
    assert odata["outage_window_output_and_load"] == 0.0
    assert all(odata["plans"][x]["hard_constraints"] == "OK" for x in ("A", "B", "C"))
    assert "SO-2610:155" in odata["plans"]["B"]["kpis"]["deferred_orders"]

    qc = client.post("/v2/planning/exception", json={
        "tenant_id": TENANT,
        "factory_code": FACTORY,
        "event_type": "RM_QC_REJECT",
        "item_code": "RM-01",
        "batch_no": "B-RM01-2606",
        "affected_qty": 600.0,
    })
    assert qc.status_code == 200, qc.text
    qdata = qc.json()["data"]
    assert qdata["pre_replan_blocked"]["shortage_kg"] == 171.52
    assert qdata["rejected_batch"]["B-RM01-2606"]["qc_status"] == "REJECTED"
    assert qdata["rejected_batch"]["B-RM01-2606"]["allocated_qty"] == 0.0
    assert qdata["inventory_effect"]["RM-01"] == {
        "usable_available_qty": 2000.0,
        "qc_blocked_qty": 600.0,
        "total_on_hand_qty": 2600.0,
    }
    assert all(qdata["plans"][x]["kpis"]["rejected_batch_allocs"] == 0 for x in ("A", "B", "C"))
