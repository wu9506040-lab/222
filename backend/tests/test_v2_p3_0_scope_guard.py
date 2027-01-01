"""P3-0 守卫：前端不得静默回退演示租户/工厂；后端 scopes 必须动态发现且空库返回空态。"""
from __future__ import annotations

from contextlib import contextmanager
import json
import sqlite3
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.app.api.routers import ALL_DOMAIN_ROUTERS, v2_planning_router
from backend.app.db import security, warehouse_client
from backend.app.services import (
    v2_business_dictionary as dict_svc,
    v2_control_plane as cp_svc,
    v2_experience_rules as rule_svc,
    v2_planning_service as svc,
)

ROOT = Path(__file__).resolve().parents[2]
FRONTEND_SRC = ROOT / "frontend" / "src"
FIX = ROOT / "backend" / "tests" / "v2_golden" / "fixtures"
TENANT = "T_GD01"
FACTORY = "FAC01"


def _token(role: str = "管理层") -> str:
    return security.issue_session_token("U-ADMIN", "admin", role)


def test_frontend_has_no_hardcoded_demo_scope_fallback() -> None:
    offenders: list[str] = []
    for path in sorted(FRONTEND_SRC.rglob("*.ts*")):
        if not path.is_file():
            continue
        text = path.read_text(encoding="utf-8")
        for lineno, line in enumerate(text.splitlines(), start=1):
            if "T_GD01" in line or "FAC01" in line:
                offenders.append(f"{path.relative_to(ROOT)}:{lineno}: {line.strip()}")
    assert not offenders, "前端不得出现写死的演示租户/工厂常量：\n" + "\n".join(offenders)
    api_text = (FRONTEND_SRC / "utils" / "v2Api.ts").read_text(encoding="utf-8")
    assert "/v2/planning/scopes" in api_text
    assert "export async function fetchV2Scopes" in api_text
    assert "function getV2Scope(" not in api_text


def test_scopes_endpoint_dynamically_discovers_and_returns_empty_for_blank_db(monkeypatch: pytest.MonkeyPatch) -> None:
    assert v2_planning_router in ALL_DOMAIN_ROUTERS
    paths = {getattr(r, "path", "") for r in v2_planning_router.routes}
    assert "/v2/planning/scopes" in paths

    monkeypatch.setenv("SCM_DATA_SOURCE", "local")
    warehouse_client.reset_warehouse_client_cache()

    import backend.app.api.routers.v2_planning as planning_router_module

    def make_client(conn: sqlite3.Connection) -> TestClient:
        @contextmanager
        def _fake_db_session():
            yield conn

        monkeypatch.setattr(planning_router_module, "db_session", _fake_db_session)
        app = FastAPI()
        app.include_router(v2_planning_router)
        return TestClient(app, headers={"X-Platform-Token": _token("管理层")})

    # 1) 空白 PG 库：不得返回任何写死的演示 scope
    blank = sqlite3.connect(":memory:", check_same_thread=False)
    blank.row_factory = sqlite3.Row
    with make_client(blank) as client:
        resp = client.get("/v2/planning/scopes")
        assert resp.status_code == 200, resp.text
        assert resp.json()["code"] == "OK"
        assert resp.json()["data"] == {"scopes": [], "count": 0}

    # 2) 写入黄金基线后：从 PG 基线 + 数仓主数据动态发现 T_GD01/FAC01
    seeded = sqlite3.connect(":memory:", check_same_thread=False)
    seeded.row_factory = sqlite3.Row
    cp_svc.seed_control_plane_rows(seeded, json.loads((FIX / "pg_cfg_control_plane_versions.json").read_text(encoding="utf-8")))
    dict_svc.seed_dictionary_rows(seeded, json.loads((FIX / "pg_cfg_business_dictionary.json").read_text(encoding="utf-8")))
    rule_svc.seed_experience_rule_rows(seeded, json.loads((FIX / "pg_ai_experience_rules.json").read_text(encoding="utf-8")))
    baseline = json.loads((FIX / "baseline_work_orders.json").read_text(encoding="utf-8"))["work_orders"]
    svc.save_baseline_work_orders(seeded, TENANT, FACTORY, baseline)
    with make_client(seeded) as client:
        resp = client.get("/v2/planning/scopes")
        assert resp.status_code == 200, resp.text
        data = resp.json()["data"]
        assert data["count"] == 1
        assert data["scopes"][0]["tenant_id"] == TENANT
        assert data["scopes"][0]["factory_code"] == FACTORY

    warehouse_client.reset_warehouse_client_cache()
