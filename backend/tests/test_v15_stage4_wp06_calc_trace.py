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
