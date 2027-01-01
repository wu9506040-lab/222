"""P3-1 守卫：一句话异常解析 / 一句话经验规则编译（严格 Schema、默认 SOFT、冲突预检、RBAC、无 Key 降级）。"""
from __future__ import annotations

from contextlib import contextmanager
import json
import sqlite3
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.app.api.routers import ALL_DOMAIN_ROUTERS, v2_ai_router
from backend.app.db import security
from backend.app.services import v2_ai_copilot as copilot
from backend.app.services import v2_experience_rules as rule_svc

ROOT = Path(__file__).resolve().parents[2]
FIX = ROOT / "backend" / "tests" / "v2_golden" / "fixtures"
TENANT = "T_GD01"
FACTORY = "FAC01"


def _token(role: str = "管理层") -> str:
    return security.issue_session_token("U-ADMIN", "admin", role)


@pytest.fixture()
def api(monkeypatch: pytest.MonkeyPatch):
    conn = sqlite3.connect(":memory:", check_same_thread=False)
    conn.row_factory = sqlite3.Row
    rule_svc.seed_experience_rule_rows(conn, json.loads((FIX / "pg_ai_experience_rules.json").read_text(encoding="utf-8")))

    import backend.app.api.routers.v2_ai as ai_router_module

    @contextmanager
    def _fake_db_session():
        yield conn

    monkeypatch.setattr(ai_router_module, "db_session", _fake_db_session)
    monkeypatch.setattr(copilot.llm_client, "get_effective_llm_config", lambda _conn: SimpleNamespace(configured=False))
    app = FastAPI()
    app.include_router(v2_ai_router)
    with TestClient(app, headers={"X-Platform-Token": _token("管理层")}) as client:
        yield client, conn


def _mock_llm(monkeypatch: pytest.MonkeyPatch, result: tuple[dict | None, str]) -> None:
    monkeypatch.setattr(copilot.llm_client, "chat_json", lambda *a, **k: result)


def test_router_mounted_paths_and_roles() -> None:
    assert v2_ai_router in ALL_DOMAIN_ROUTERS
    paths = {getattr(r, "path", "") for r in v2_ai_router.routes}
    assert "/v2/ai/parse-exception" in paths
    assert "/v2/ai/compile-rule" in paths


def test_parse_exception_success_strict_schema_and_trusted_actor(api, monkeypatch: pytest.MonkeyPatch) -> None:
    client, _ = api
    _mock_llm(
        monkeypatch,
        (
            {
                "event_type": "LINE_OUTAGE",
                "line_code": "LN-02",
                "outage_start_time": "2027-01-05",
                "outage_end_time": "2027-01-05",
                "raw_description": "2号线明天停机半天",
            },
            "llm:deepseek-chat",
        ),
    )
    resp = client.post(
        "/v2/ai/parse-exception",
        json={
            "tenant_id": TENANT,
            "factory_code": FACTORY,
            "text": "2号线明天停机半天",
            "reference_date": "2027-01-04",
            "actor": "forged-body-actor",
        },
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    assert data["degraded"] is False
    assert data["ready"] is True
    assert data["missing_fields"] == []
    assert data["persisted"] is False
    assert data["requires_confirmation"] is True
    assert data["draft"]["event_type"] == "LINE_OUTAGE"
    assert data["draft"]["line_code"] == "LN-02"
    assert set(data["draft"].keys()) == {
        "event_type", "line_code", "item_code", "batch_no", "order_no", "affected_qty",
        "due_date", "customer_code", "customer_tier", "priority_level",
        "outage_start_time", "outage_end_time", "raw_description",
    }
    assert "otif_rate" not in data["draft"] and "kpis" not in data["draft"]
    assert "admin" in data["requested_by"]
    assert "forged-body-actor" not in data["requested_by"]


def test_parse_exception_missing_fields_and_strict_reject_extra_kpi(api, monkeypatch: pytest.MonkeyPatch) -> None:
    client, _ = api
    _mock_llm(monkeypatch, ({"event_type": "RUSH_ORDER"}, "llm:mock"))
    resp = client.post("/v2/ai/parse-exception", json={
        "tenant_id": TENANT, "factory_code": FACTORY, "text": "有个急单", "reference_date": "2027-01-04",
    })
    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    assert data["ready"] is False
    assert set(data["missing_fields"]) == {"item_code", "affected_qty", "due_date"}

    _mock_llm(
        monkeypatch,
        (
            {
                "event_type": "RUSH_ORDER",
                "item_code": "SKU-X",
                "affected_qty": 10,
                "due_date": "2027-01-06",
                "otif_rate": 0.99,
            },
            "llm:mock",
        ),
    )
    bad = client.post("/v2/ai/parse-exception", json={
        "tenant_id": TENANT, "factory_code": FACTORY, "text": "急插 10 箱", "reference_date": "2027-01-04",
    })
    assert bad.status_code == 422
    body = bad.json()
    assert body["code"] == "AI_PARSE_SCHEMA_INVALID"


def test_compile_rule_defaults_soft_conflict_precheck_and_never_persists(api, monkeypatch: pytest.MonkeyPatch) -> None:
    client, conn = api
    before = len(rule_svc.list_experience_rules(conn, TENANT))
    _mock_llm(
        monkeypatch,
        (
            {
                "title_zh": "同品类优先连产",
                "normalized_text": "交期接近时，优先把同品类产品排在一起连续生产，减少换型。",
                "priority_weight": 60,
                "constraint_strength": "HARD",
                "factory_code": "FAC01",
                "customer_code": None,
            },
            "llm:deepseek-chat",
        ),
    )
    resp = client.post("/v2/ai/compile-rule", json={
        "tenant_id": TENANT,
        "raw_nl_text": "同品类尽量连着做，少换型",
        "factory_code": FACTORY,
        "actor": "forged-body-actor",
    })
    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    assert data["degraded"] is False
    assert data["persisted"] is False
    assert data["requires_confirmation"] is True
    assert data["status"] == "DRAFT"
    draft = data["draft"]
    assert draft["constraint_strength"] == "SOFT"
    assert draft["priority_weight"] == 60
    assert draft["scope_json"]["factory_code"] == FACTORY
    assert draft["compiled_dsl_json"]["allow_violation"] is True
    assert "manual_escalation" not in draft["compiled_dsl_json"]
    assert data["conflict_check"]["status"] == "PASSED"
    assert draft["status"] == "DRAFT"
    assert any("HARD" in note and "SOFT" in note for note in data["guardrail_notes"])
    assert "admin" in data["requested_by"]
    assert "forged-body-actor" not in data["requested_by"]
    assert len(rule_svc.list_experience_rules(conn, TENANT)) == before


def test_compile_rule_conflict_precheck_detects_conflict_without_persisting(api, monkeypatch: pytest.MonkeyPatch) -> None:
    client, conn = api
    rule_svc.create_experience_rule(
        conn,
        TENANT,
        "EXP-ALLOW-CUST",
        title_zh="允许某客户顺延",
        raw_nl_text="CUST-A-02 可顺延 2 天",
        constraint_strength="SOFT",
        priority_weight=30,
        scope_json={"customer_codes": ["CUST-A-02"]},
        compiled_dsl_json={"type": "ALLOW_DEFER_BY_CUSTOMER", "customer_code": "CUST-A-02", "max_delay_days": 2, "allow_violation": True},
        created_by="tester",
        status="ACTIVE",
        run_conflict_check=False,
    )
    before = len(rule_svc.list_experience_rules(conn, TENANT))
    _mock_llm(
        monkeypatch,
        (
            {
                "title_zh": "A客户订单永不顺延",
                "normalized_text": "A 客户订单永远不能往后顺延，必须按期交货。",
                "priority_weight": 70,
                "constraint_strength": "SOFT",
                "factory_code": None,
                "customer_code": "CUST-A-02",
            },
            "llm:mock",
        ),
    )
    resp = client.post("/v2/ai/compile-rule", json={
        "tenant_id": TENANT,
        "raw_nl_text": "CUST-A-02 的订单永不顺延",
        "customer_code": "CUST-A-02",
    })
    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    assert data["conflict_check"]["status"] == "CONFLICT"
    assert data["draft"]["conflict_check_status"] == "CONFLICT"
    assert data["persisted"] is False
    assert len(rule_svc.list_experience_rules(conn, TENANT)) == before


def test_no_api_key_and_upstream_failure_graceful_degrade(api, monkeypatch: pytest.MonkeyPatch) -> None:
    client, conn = api
    before = len(rule_svc.list_experience_rules(conn, TENANT))
    _mock_llm(monkeypatch, (None, "local_fallback"))
    resp = client.post("/v2/ai/parse-exception", json={
        "tenant_id": TENANT, "factory_code": FACTORY, "text": "2号线明天停机半天", "reference_date": "2027-01-04",
    })
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["code"] == "OK"
    data = body["data"]
    assert data["degraded"] is True
    assert data["reason"] == "llm_unconfigured"
    assert data["draft"] is None
    assert data["ready"] is False
    assert "API Key" in data["message"]

    resp2 = client.post("/v2/ai/compile-rule", json={"tenant_id": TENANT, "raw_nl_text": "同品类尽量连产"})
    assert resp2.status_code == 200, resp2.text
    data2 = resp2.json()["data"]
    assert data2["degraded"] is True
    assert data2["reason"] == "llm_unconfigured"
    assert data2["draft"] is None
    assert data2["persisted"] is False
    assert "API Key" in data2["message"]

    def _raise(*args, **kwargs):
        raise RuntimeError("upstream timeout")

    monkeypatch.setattr(copilot.llm_client, "chat_json", _raise)
    resp3 = client.post("/v2/ai/parse-exception", json={
        "tenant_id": TENANT, "factory_code": FACTORY, "text": "2号线明天停机半天", "reference_date": "2027-01-04",
    })
    assert resp3.status_code == 200, resp3.text
    assert resp3.json()["data"]["degraded"] is True
    assert resp3.json()["data"]["reason"] == "llm_unavailable"
    assert len(rule_svc.list_experience_rules(conn, TENANT)) == before


def test_ai_endpoints_rbac(api, monkeypatch: pytest.MonkeyPatch) -> None:
    client, _ = api
    _mock_llm(monkeypatch, (None, "local_fallback"))
    payload_parse = {"tenant_id": TENANT, "factory_code": FACTORY, "text": "2号线明天停机半天"}
    payload_rule = {"tenant_id": TENANT, "raw_nl_text": "同品类优先连产"}

    assert client.post("/v2/ai/parse-exception", json=payload_parse, headers={"X-Platform-Token": ""}).status_code == 401
    assert client.post("/v2/ai/parse-exception", json=payload_parse, headers={"X-Platform-Token": _token("高管只读")}).status_code == 403
    assert client.post("/v2/ai/parse-exception", json=payload_parse, headers={"X-Platform-Token": _token("排程主管")}).status_code == 200

    assert client.post("/v2/ai/compile-rule", json=payload_rule, headers={"X-Platform-Token": ""}).status_code == 401
    assert client.post("/v2/ai/compile-rule", json=payload_rule, headers={"X-Platform-Token": _token("排程主管")}).status_code == 403
    assert client.post("/v2/ai/compile-rule", json=payload_rule, headers={"X-Platform-Token": _token("需求计划员")}).status_code == 200


def test_frontend_ai_entries_wired_to_backend() -> None:
    workbench = (ROOT / "frontend" / "src" / "pages" / "V2WorkbenchPage.tsx").read_text(encoding="utf-8")
    config = (ROOT / "frontend" / "src" / "pages" / "V2ConfigCenterPage.tsx").read_text(encoding="utf-8")
    assert "/v2/ai/parse-exception" in workbench
    assert "/v2/planning/exception" in workbench
    assert "v2-ai-exception-confirm" in workbench
    assert "v2-ai-exception-degraded" in workbench
    assert "/v2/ai/compile-rule" in config
    assert "/v2/experience-rules" in config
    assert "v2-ai-rule-save" in config
    assert "v2-ai-rule-degraded" in config
    assert "explicit_hard_escalation: false" in config
