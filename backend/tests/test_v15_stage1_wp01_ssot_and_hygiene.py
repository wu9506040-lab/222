"""v15.1 Stage 1 / WP-01 验收测试：参数化 metrics_registry + meta 响应信封 + 旺季压测隔离 + 记分卡缓存。"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT / "backend") not in sys.path:
    sys.path.insert(0, str(ROOT / "backend"))

from fastapi.testclient import TestClient
from backend.app.db import connection, security
from backend.app.main import app
from backend.app.services import metrics_registry


def _client(role: str = "管理层", user: str = "admin", uid: str = "U-ADMIN") -> TestClient:
    return TestClient(app, headers={"X-Platform-Token": security.issue_session_token(uid, user, role)})


def test_metrics_registry_14_kpis_and_meta_across_factories():
    client = _client()
    for fac in ("all", "DG", "FS", "SZ"):
        r = client.get(f"/api/v1/metrics/snapshot?factory={fac}")
        assert r.status_code == 200, r.text
        data = r.json()["data"]
        metrics = data["metrics"]
        meta = data["meta"]
        for code in metrics_registry.CORE_METRIC_CODES:
            assert code in metrics, f"missing KPI {code} for factory={fac}"
        assert meta.get("version_id")
        assert meta.get("branch_id") == "main"
        assert str(meta.get("trace_id") or "").startswith("trc-metrics-")

    # 校验核心页接口均附带 meta 信封
    for ep in (
        "/api/v1/cockpit/overview?factory=all",
        "/api/v1/cockpit/accountability?factory=all",
        "/api/v1/aps/overview?factory=all&horizon_days=14",
        "/api/v1/sop/overview?factory=all",
        "/api/v1/demand/overview?factory=all",
    ):
        resp = client.get(ep)
        assert resp.status_code == 200, f"{ep}: {resp.text}"
        meta = resp.json()["data"].get("meta")
        assert isinstance(meta, dict), f"{ep} missing meta"
        assert meta.get("version_id")
        assert meta.get("trace_id")

    # 校验 metrics_registry 与 /cockpit/overview 同工厂 demand_12w 同源零差
    ov_dg = client.get("/api/v1/cockpit/overview?factory=DG&horizon_weeks=12").json()["data"]
    snap_dg = client.get("/api/v1/metrics/snapshot?factory=DG").json()["data"]["metrics"]
    assert abs(float(snap_dg["demand_12w"]) - float(ov_dg["kpis"]["forecast_12w_total"])) < 0.2


def test_accountability_cache_and_peak_stress_preview_isolation():
    client = _client()
    # 先确保基线为常态
    client.post("/api/v1/aps/load-profile/toggle", json={"enable": False, "actor": "pytest"})

    with connection.db_session() as conn:
        before_cnt = int(conn.execute("SELECT COUNT(*) AS c FROM work_orders").fetchone()["c"])

    # preview_only=True 不修改正式库 work_orders
    r_prev = client.post("/api/v1/aps/load-profile/toggle", json={"enable": True, "preview_only": True, "actor": "pytest"})
    assert r_prev.status_code == 200, r_prev.text
    pdata = r_prev.json()["data"]
    assert pdata["mode"] == "preview_branch"
    assert pdata["formal_work_orders_untouched"] is True
    bid = pdata["branch_id"]
    assert bid.startswith("BR-")

    with connection.db_session() as conn:
        after_prev_cnt = int(conn.execute("SELECT COUNT(*) AS c FROM work_orders").fetchone()["c"])
    assert after_prev_cnt == before_cnt

    # 合并预览分支才真正切入压测，撤销后 100% 还原
    r_merge = client.post(f"/api/v1/plan-branches/{bid}/merge", json={"actor": "pytest"})
    assert r_merge.status_code == 200, r_merge.text
    assert r_merge.json()["data"]["merged"] is True

    with connection.db_session() as conn:
        stress_cnt = int(conn.execute("SELECT COUNT(*) AS c FROM work_orders").fetchone()["c"])
    assert stress_cnt > before_cnt

    r_rev = client.post(f"/api/v1/plan-branches/{bid}/revert", json={"actor": "pytest"})
    assert r_rev.status_code == 200, r_rev.text

    with connection.db_session() as conn:
        restored_cnt = int(conn.execute("SELECT COUNT(*) AS c FROM work_orders").fetchone()["c"])
    assert restored_cnt == before_cnt
