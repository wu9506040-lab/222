"""P3-4 终极体检守卫：
1. 底层硬编码清零静态扫描（v2 服务/路由/数仓客户端/前端 v2 页面）；
2. 断数仓（SCM_DATA_SOURCE=doris + 127.0.0.1:19999 不可达）全 v2 接口受控错误（503，不回退本地夹具/种子）；
3. 数仓连通但 9 表 + PG 控制面/字典/规则/基线全 0 行：全 v2 接口零 500/零崩溃/不编造数字。
"""
from __future__ import annotations

from contextlib import contextmanager
import csv
import json
import re
import shutil
import sqlite3
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.app.api.routers import v2_ai_router, v2_control_plane_router, v2_planning_router
from backend.app.db import security, warehouse_client
from backend.app.db.warehouse_client import LOCAL_TABLE_FILES
from backend.app.services import (
    v2_ai_copilot as copilot,
    v2_business_dictionary as dict_svc,
    v2_control_plane as cp_svc,
    v2_experience_rules as rule_svc,
    v2_planning_engine as engine,
    v2_planning_service as planning_svc,
    v2_time,
)

ROOT = Path(__file__).resolve().parents[2]
FIX = ROOT / "backend" / "tests" / "v2_golden" / "fixtures"
TENANT = "T_GD01"
FACTORY = "FAC01"
DATE_RE = re.compile(r"\b20\d{2}-\d{2}-\d{2}\b")
FIXTURE_CODE_RE = re.compile(r"\b(T_GD01|FAC01|FG-(?:MTS|MTO)-\d+|RM-0\d|B-RM0?\d[-\d]*|CUST-(?:A-02|KA-01)|SO-26\d\d)\b")
SILENT_EXCEPT_RE = re.compile(r"except[^\n]*:\s*(?:return\s+(?:\[\]|\{\}|None)|pass)\b")


def _token(role: str = "管理层") -> str:
    return security.issue_session_token("U-ADMIN", "admin", role)


def _golden_conn() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:", check_same_thread=False)
    conn.row_factory = sqlite3.Row
    cp_svc.seed_control_plane_rows(conn, json.loads((FIX / "pg_cfg_control_plane_versions.json").read_text(encoding="utf-8")))
    dict_svc.seed_dictionary_rows(conn, json.loads((FIX / "pg_cfg_business_dictionary.json").read_text(encoding="utf-8")))
    rule_svc.seed_experience_rule_rows(conn, json.loads((FIX / "pg_ai_experience_rules.json").read_text(encoding="utf-8")))
    baseline = json.loads((FIX / "baseline_work_orders.json").read_text(encoding="utf-8"))["work_orders"]
    planning_svc.save_baseline_work_orders(conn, TENANT, FACTORY, baseline)
    return conn


def _empty_conn() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:", check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn


def _client(conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch, role: str = "管理层") -> TestClient:
    import backend.app.api.routers.v2_ai as ai_r
    import backend.app.api.routers.v2_control_plane as cp_r
    import backend.app.api.routers.v2_planning as pl_r

    @contextmanager
    def _fake_db_session():
        yield conn

    monkeypatch.setattr(ai_r, "db_session", _fake_db_session)
    monkeypatch.setattr(cp_r, "db_session", _fake_db_session)
    monkeypatch.setattr(pl_r, "db_session", _fake_db_session)
    app = FastAPI()
    app.include_router(v2_planning_router)
    app.include_router(v2_control_plane_router)
    app.include_router(v2_ai_router)
    return TestClient(app, headers={"X-Platform-Token": _token(role)})


def _mock_llm_degraded(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(copilot.llm_client, "get_effective_llm_config", lambda _conn: SimpleNamespace(configured=False))
    monkeypatch.setattr(copilot.llm_client, "chat_json", lambda *a, **k: (None, "local_fallback"))


def _body(resp) -> dict[str, Any]:
    try:
        return resp.json()
    except Exception:  # noqa: BLE001
        return {"code": "", "data": None, "message": resp.text}


def _assert_no_500(resp, label: str) -> None:
    assert resp.status_code != 500, f"{label}: 不得返回裸 500: {resp.text[:500]}"
    assert resp.status_code < 500 or resp.status_code == 503, f"{label}: 非预期 5xx({resp.status_code}): {resp.text[:300]}"
    assert "Traceback" not in resp.text, f"{label}: 不得泄漏堆栈"


def test_v2_sources_have_zero_hardcoded_fixture_dates_codes_or_silent_empty_fallbacks() -> None:
    files = sorted(
        list((ROOT / "backend" / "app" / "services").glob("v2_*.py"))
        + list((ROOT / "backend" / "app" / "api" / "routers").glob("v2_*.py"))
        + [ROOT / "backend" / "app" / "db" / "warehouse_client.py"]
        + sorted((ROOT / "frontend" / "src" / "pages").glob("V2*.tsx"))
        + [ROOT / "frontend" / "src" / "utils" / "v2Api.ts"]
    )
    date_hits: list[str] = []
    code_hits: list[str] = []
    silent_hits: list[str] = []
    for path in files:
        for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
            rel = path.relative_to(ROOT).as_posix()
            if DATE_RE.search(line):
                date_hits.append(f"{rel}:{lineno}: {line.strip()}")
            if FIXTURE_CODE_RE.search(line):
                code_hits.append(f"{rel}:{lineno}: {line.strip()}")
            if SILENT_EXCEPT_RE.search(line):
                silent_hits.append(f"{rel}:{lineno}: {line.strip()}")
    assert not date_hits, "v2 源码残留写死日期：\n" + "\n".join(date_hits)
    assert not code_hits, "v2 源码残留夹具编码：\n" + "\n".join(code_hits)
    assert not silent_hits, "v2 源码残留静默 except 空兜底：\n" + "\n".join(silent_hits)
    # 默认日期工具必须是 UTC+8，且业务服务不直接 date.today()
    assert v2_time.UTC8.utcoffset(None).total_seconds() == 8 * 3600
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2}", v2_time.today_utc8_iso())
    for name in ("v2_planning_engine.py", "v2_business_dictionary.py", "v2_control_plane.py", "v2_scenario_planners.py"):
        assert "date.today()" not in (ROOT / "backend" / "app" / "services" / name).read_text(encoding="utf-8")
    # 全链路界面走查抓出的两个真实前端缺陷的防复发静态守卫：
    # 1) addDays 在 UTC+8 下用本地午夜 toISOString 会少一天，必须用 Date.UTC 纯日期算术；
    # 2) fetchV2Scopes 走 GET 120s 缓存会让空库“重新检查”按钮两分钟内不发请求，必须 noCache。
    v2api_text = (ROOT / "frontend" / "src" / "utils" / "v2Api.ts").read_text(encoding="utf-8")
    add_days_body = v2api_text[v2api_text.index("export function addDays"):v2api_text.index("export function addDays") + 420]
    assert "Date.UTC" in add_days_body and "toISOString().slice(0, 10)" in add_days_body, "addDays 必须使用 UTC 纯日期算术防时区偏移"
    scopes_body = v2api_text[v2api_text.index("export async function fetchV2Scopes"):v2api_text.index("export async function fetchV2Scopes") + 360]
    assert "noCache: true" in scopes_body, "fetchV2Scopes 必须 noCache，保证空态/错误态重试按钮真实请求"


def test_v2_schema_ensure_fast_path_avoids_ddl_on_hot_path() -> None:
    """已建表后高频读写不得重复执行 CREATE TABLE（SQLite DDL 会放大写锁竞争，真实走查曾触发 database is locked 500）。"""
    conn = _empty_conn()
    dict_svc.ensure_v2_control_plane_schema(conn)
    planning_svc.ensure_planning_store_schema(conn)
    traced: list[str] = []
    conn.set_trace_callback(traced.append)
    try:
        for _ in range(5):
            dict_svc.ensure_v2_control_plane_schema(conn)
            planning_svc.ensure_planning_store_schema(conn)
    finally:
        conn.set_trace_callback(None)
    assert traced, "快路径应只查元数据"
    assert all("CREATE TABLE" not in s.upper() for s in traced), f"已建表后仍执行 DDL: {traced}"
    assert all("SELECT" in s.upper() for s in traced if s.strip()), f"快路径只允许元数据 SELECT: {traced}"


def test_default_dates_are_dynamic_not_fixture_magic() -> None:
    conn = _empty_conn()
    cp = cp_svc.create_control_plane_version(conn, TENANT, "PLANNING_MODE", {"default_plan_mode": "MTS"}, version_no=1)
    assert cp["effective_from"] == v2_time.today_utc8_iso()
    assert cp["effective_from"] not in ("2026-12-01", "2027-01-04")
    d = dict_svc.create_dictionary_version(
        conn, TENANT, "otif_rate", "订单满足率", "KPI", "测试白话释义", formula_expression="SUM(on_time_qty) / SUM(shipped_qty)"
    )
    assert d["effective_from"] == v2_time.today_utc8_iso()


def test_disconnected_doris_all_v2_endpoints_controlled_503_without_local_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SCM_DATA_SOURCE", "doris")
    monkeypatch.setenv("DORIS_HOST", "127.0.0.1")
    monkeypatch.setenv("DORIS_PORT", "19999")
    monkeypatch.setenv("DORIS_QUERY_TIMEOUT_SEC", "1")
    warehouse_client.reset_warehouse_client_cache()
    _mock_llm_degraded(monkeypatch)
    conn = _golden_conn()
    client = _client(conn, monkeypatch)
    try:
        # 需要数仓读事实的 planning 接口：一律 503 受控错误，绝不返回黄金数据
        warehouse_calls = [
            ("GET", "/v2/planning/scopes", None),
            ("GET", "/v2/planning/context?tenant_id=T_GD01&factory_code=FAC01", None),
            ("POST", "/v2/planning/mode-switch", {
                "tenant_id": TENANT, "factory_code": FACTORY, "item_code": "FG-MTS-01", "plan_mode": "MTO",
            }),
            ("POST", "/v2/planning/exception", {
                "tenant_id": TENANT, "factory_code": FACTORY, "event_type": "RUSH_ORDER",
                "item_code": "FG-MTS-01", "affected_qty": 120, "due_date": "2027-01-06", "order_no": "SO-2611",
            }),
            ("POST", "/v2/planning/exception/export", {
                "tenant_id": TENANT, "factory_code": FACTORY, "event_type": "RUSH_ORDER",
                "item_code": "FG-MTS-01", "affected_qty": 120, "due_date": "2027-01-06", "order_no": "SO-2611",
                "plan_label": "C",
            }),
            ("GET", "/v2/dictionary/terms/otif_rate/preview?tenant_id=T_GD01&candidate_formula_expression=SUM(on_time_qty)%20%2F%20SUM(shipped_qty)", None),
            ("POST", "/v2/dictionary/terms/otif_rate/drafts", {
                "tenant_id": TENANT, "display_name_zh": "订单满足率", "plain_explanation_zh": "测试",
                "formula_expression": "SUM(on_time_qty) / SUM(shipped_qty)",
            }),
        ]
        for method, url, payload in warehouse_calls:
            resp = client.request(method, url, json=payload) if payload is not None else client.get(url)
            _assert_no_500(resp, f"{method} {url}")
            body = _body(resp)
            assert resp.status_code == 503, f"{method} {url}: 断数仓必须返回 503，实际 {resp.status_code} {resp.text[:200]}"
            assert body["code"] == "WAREHOUSE_UNAVAILABLE"
            assert body["data"] is None
            assert "不会回退" in body["message"]
            assert "plans" not in resp.text and "work_order_package" not in resp.text
        # 断库时写草稿必须在计算预览阶段就失败，不留下半成品草稿
        terms_after = dict_svc.list_dictionary_terms(conn, TENANT)
        assert len(terms_after) == 6
        assert len(cp_svc.list_control_plane_versions(conn, TENANT)) == 4

        # PG 控制面/字典/规则只读与只写 PG 的接口仍可控工作（不依赖数仓、不 500）
        pg_gets = [
            "/v2/control-plane/versions?tenant_id=T_GD01",
            "/v2/control-plane/active?tenant_id=T_GD01&config_domain=PLANNING_MODE",
            "/v2/control-plane/planning-mode?tenant_id=T_GD01&item_code=FG-MTS-01",
            "/v2/control-plane/constraints?tenant_id=T_GD01",
            "/v2/control-plane/lines?tenant_id=T_GD01",
            "/v2/control-plane/shifts?tenant_id=T_GD01",
            "/v2/dictionary/terms?tenant_id=T_GD01",
            "/v2/dictionary/display?tenant_id=T_GD01",
            "/v2/dictionary/terms/otif_rate?tenant_id=T_GD01",
            "/v2/experience-rules?tenant_id=T_GD01",
            "/v2/experience-rules/match?tenant_id=T_GD01&factory_code=FAC01",
            "/v2/experience-rules/EXP-GS06-R01?tenant_id=T_GD01",
        ]
        for url in pg_gets:
            resp = client.get(url)
            _assert_no_500(resp, f"GET {url}")
            assert resp.status_code == 200, f"GET {url}: {resp.text[:200]}"
            assert _body(resp)["code"] == "OK"

        # 只写 PG 的接口在断数仓下仍按业务规则受控返回（不是 500，也不伪造排程数字）
        cp_new = client.post("/v2/control-plane/versions", json={
            "tenant_id": TENANT, "config_domain": "PLANNING_MODE", "payload_json": {"default_plan_mode": "MTS"},
            "status": "DRAFT", "change_summary": "断数仓 PG 写入检查",
        })
        _assert_no_500(cp_new, "POST control-plane versions")
        assert cp_new.status_code == 200
        assert _body(cp_new)["data"]["effective_from"] == v2_time.today_utc8_iso()
        cp_ver = _body(cp_new)["data"]["version_no"]
        assert client.post(f"/v2/control-plane/versions/PLANNING_MODE/{cp_ver}/activate?tenant_id=T_GD01").status_code == 200

        rule_compile = client.post("/v2/experience-rules/compile", json={"raw_nl_text": "同品类尽量连续生产，减少换型"})
        _assert_no_500(rule_compile, "POST experience-rules/compile")
        assert rule_compile.status_code == 200 and _body(rule_compile)["data"]["constraint_strength"] == "SOFT"
        rule_create = client.post("/v2/experience-rules", json={
            "tenant_id": TENANT, "rule_code": "EXP-CHAOS-DISC-01", "raw_nl_text": "同品类尽量连续生产，减少换型",
            "factory_code": FACTORY,
        })
        _assert_no_500(rule_create, "POST experience-rules")
        assert rule_create.status_code == 200 and _body(rule_create)["data"]["constraint_strength"] == "SOFT"
        assert client.post("/v2/experience-rules/EXP-CHAOS-DISC-01/conflict-check?tenant_id=T_GD01").status_code == 200
        assert client.post("/v2/experience-rules/EXP-CHAOS-DISC-01/activate?tenant_id=T_GD01").status_code == 200
        assert client.post("/v2/experience-rules/EXP-CHAOS-DISC-01/disable?tenant_id=T_GD01").status_code == 200
        assert client.post("/v2/experience-rules/EXP-NOT-EXIST/activate?tenant_id=T_GD01").status_code == 422

        # AI 入口不依赖数仓：无 Key 时 200 降级提示，不 500 不编造排程数字
        for path, payload in [
            ("/v2/ai/parse-exception", {"tenant_id": TENANT, "factory_code": FACTORY, "text": "某产线明天停机半天"}),
            ("/v2/ai/compile-rule", {"tenant_id": TENANT, "raw_nl_text": "同品类尽量连产"}),
        ]:
            resp = client.post(path, json=payload)
            _assert_no_500(resp, f"POST {path}")
            assert resp.status_code == 200, resp.text[:200]
            data = _body(resp)["data"]
            assert data["degraded"] is True and data["draft"] is None and data["persisted"] is False
    finally:
        warehouse_client.reset_warehouse_client_cache()


def _make_empty_warehouse(tmp_path: Path) -> Path:
    empty_dir = tmp_path / "empty_warehouse"
    empty_dir.mkdir()
    for filename in LOCAL_TABLE_FILES.values():
        with (FIX / filename).open(encoding="utf-8-sig", newline="") as fh:
            header = next(csv.reader(fh))
        with (empty_dir / filename).open("w", encoding="utf-8", newline="") as out:
            csv.writer(out).writerow(header)
    return empty_dir


def test_zero_data_connected_warehouse_all_v2_endpoints_no_crash_no_fabricated_numbers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    empty_dir = _make_empty_warehouse(tmp_path)
    monkeypatch.setenv("SCM_DATA_SOURCE", "local")
    monkeypatch.setenv("SCM_LOCAL_WAREHOUSE_DIR", str(empty_dir))
    warehouse_client.reset_warehouse_client_cache()
    _mock_llm_degraded(monkeypatch)
    conn = _empty_conn()
    client = _client(conn, monkeypatch)
    try:
        # 0 行空库范围/上下文：明确空值，不崩溃、不编造
        scopes = client.get("/v2/planning/scopes")
        _assert_no_500(scopes, "GET planning/scopes")
        assert scopes.status_code == 200
        assert _body(scopes)["data"] == {"scopes": [], "count": 0}

        ctx_resp = client.get("/v2/planning/context?tenant_id=T_GD01&factory_code=FAC01")
        _assert_no_500(ctx_resp, "GET planning/context")
        assert ctx_resp.status_code == 200, ctx_resp.text[:400]
        ctx = _body(ctx_resp)["data"]
        assert ctx["data_available"] is False
        assert ctx["baseline_work_order_count"] == 0 and ctx["baseline_kpi"] is None
        assert ctx["items"] == [] and ctx["raw_items"] == [] and ctx["raw_batches"] == [] and ctx["lines"] == []
        assert ctx["dictionary"] == [] and ctx["rules"] == [] and ctx["control_plane_versions"] == []
        assert "暂无可排程事实数据" in ctx["message"]
        assert re.fullmatch(r"\d{4}-\d{2}-\d{2}", ctx["window"]["snapshot_date"])

        # 0 行空库异常/模式快切/基线：受控 422 白话提示，无 500、无假数字
        for method, url, payload in [
            ("POST", "/v2/planning/mode-switch", {"tenant_id": TENANT, "factory_code": FACTORY, "item_code": "FG-MTS-01", "plan_mode": "MTO"}),
            ("POST", "/v2/planning/exception", {"tenant_id": TENANT, "factory_code": FACTORY, "event_type": "RUSH_ORDER", "item_code": "FG-MTS-01", "affected_qty": 120, "due_date": "2027-01-06"}),
            ("POST", "/v2/planning/exception/export", {"tenant_id": TENANT, "factory_code": FACTORY, "event_type": "RUSH_ORDER", "item_code": "FG-MTS-01", "affected_qty": 120, "due_date": "2027-01-06", "plan_label": "C"}),
            ("POST", "/v2/planning/baseline", {"tenant_id": TENANT, "factory_code": FACTORY, "work_orders": []}),
        ]:
            resp = client.post(url, json=payload)
            _assert_no_500(resp, f"POST {url}")
            assert resp.status_code == 422, f"{url}: {resp.status_code} {resp.text[:200]}"
            assert _body(resp)["data"] is None
            assert _body(resp)["message"]
        assert cp_svc.list_control_plane_versions(conn, TENANT) == []
        assert planning_svc.load_baseline_work_orders(conn, TENANT, FACTORY) == []

        # 控制面/字典/规则空表读取：200 空结构，不编造数据
        for url in [
            "/v2/control-plane/versions?tenant_id=T_GD01",
            "/v2/control-plane/active?tenant_id=T_GD01&config_domain=PLANNING_MODE",
            "/v2/control-plane/planning-mode?tenant_id=T_GD01&item_code=FG-MTS-01",
            "/v2/control-plane/constraints?tenant_id=T_GD01",
            "/v2/control-plane/lines?tenant_id=T_GD01",
            "/v2/control-plane/shifts?tenant_id=T_GD01",
            "/v2/dictionary/terms?tenant_id=T_GD01",
            "/v2/dictionary/display?tenant_id=T_GD01",
            "/v2/experience-rules?tenant_id=T_GD01",
            "/v2/experience-rules/match?tenant_id=T_GD01&factory_code=FAC01",
        ]:
            resp = client.get(url)
            _assert_no_500(resp, f"GET {url}")
            assert resp.status_code == 200, f"{url}: {resp.text[:200]}"
        assert _body(client.get("/v2/control-plane/versions?tenant_id=T_GD01"))["data"] == []
        assert _body(client.get("/v2/control-plane/lines?tenant_id=T_GD01"))["data"] == []
        assert _body(client.get("/v2/control-plane/shifts?tenant_id=T_GD01"))["data"] == {}
        assert _body(client.get("/v2/dictionary/terms?tenant_id=T_GD01"))["data"] == []
        assert _body(client.get("/v2/experience-rules?tenant_id=T_GD01"))["data"] == []
        missing_term = client.get("/v2/dictionary/terms/otif_rate?tenant_id=T_GD01")
        _assert_no_500(missing_term, "GET dictionary term")
        assert missing_term.status_code == 404

        # 30 天试算：无生效字典版本 -> 200 no_data，空值而非编造 0.0；断库不在此态
        preview = client.get(
            "/v2/dictionary/terms/otif_rate/preview",
            params={"tenant_id": TENANT, "candidate_formula_expression": "AVG_over_item(SUM(on_time_qty) / SUM(shipped_qty))"},
        )
        _assert_no_500(preview, "GET dictionary preview")
        assert preview.status_code == 200, preview.text[:300]
        pdata = _body(preview)["data"]
        assert pdata["no_data"] is True and pdata["reason"] == "NO_ACTIVE_DICTIONARY_TERM"
        assert pdata["old_value"] is None and pdata["new_value"] is None and pdata["delta"] is None and pdata["delta_pp"] is None
        assert pdata["by_item"] == {}
        assert pdata["message"]
        assert "0.0" not in json.dumps(pdata, ensure_ascii=False)

        # 字典草稿在 0 数据下允许保存为无数据预览，而不是编造数字
        draft = client.post("/v2/dictionary/terms/otif_rate/drafts", json={
            "tenant_id": TENANT, "display_name_zh": "订单满足率", "plain_explanation_zh": "测试白话",
            "formula_expression": "AVG_over_item(SUM(on_time_qty) / SUM(shipped_qty))",
        })
        _assert_no_500(draft, "POST dictionary draft")
        assert draft.status_code == 200, draft.text[:300]
        ddata = _body(draft)["data"]
        assert ddata["preview"]["no_data"] is True and ddata["preview"]["old_value"] is None
        assert ddata["draft"]["effective_from"] == v2_time.today_utc8_iso()
        assert ddata["draft"]["preview_30d_impact_json"]["no_data"] is True
        # 激活不存在版本 -> 受控 422
        bad_activate = client.post("/v2/dictionary/terms/otif_rate/versions/99/activate?tenant_id=T_GD01")
        _assert_no_500(bad_activate, "POST dictionary activate")
        assert bad_activate.status_code == 422

        # 控制面在空库可新建草稿（动态默认日期）并生效；异常规则同
        cp = client.post("/v2/control-plane/versions", json={
            "tenant_id": TENANT, "config_domain": "LINES", "payload_json": {"lines": []}, "status": "DRAFT",
        })
        _assert_no_500(cp, "POST control-plane version")
        assert cp.status_code == 200
        assert _body(cp)["data"]["effective_from"] == v2_time.today_utc8_iso()
        assert client.post(f"/v2/control-plane/versions/LINES/{_body(cp)['data']['version_no']}/activate?tenant_id=T_GD01").status_code == 200
        assert client.post("/v2/control-plane/versions/LINES/999/activate?tenant_id=T_GD01").status_code == 422

        compiled = client.post("/v2/experience-rules/compile", json={"raw_nl_text": "交期接近时同品类尽量连续生产，减少换型"})
        _assert_no_500(compiled, "POST rule compile")
        assert compiled.status_code == 200 and _body(compiled)["data"]["constraint_strength"] == "SOFT"
        created = client.post("/v2/experience-rules", json={
            "tenant_id": TENANT, "rule_code": "EXP-ZERO-01", "raw_nl_text": "交期接近时同品类尽量连续生产，减少换型",
            "factory_code": "FACTORY-X",
        })
        _assert_no_500(created, "POST rule create")
        assert created.status_code == 200 and _body(created)["data"]["constraint_strength"] == "SOFT"
        assert _body(created)["data"]["conflict_check_status"] == "PASSED"
        assert client.post("/v2/experience-rules/EXP-ZERO-01/conflict-check?tenant_id=T_GD01").status_code == 200
        assert client.post("/v2/experience-rules/EXP-ZERO-01/activate?tenant_id=T_GD01").status_code == 200
        assert client.post("/v2/experience-rules/EXP-ZERO-01/disable?tenant_id=T_GD01").status_code == 200
        assert client.get("/v2/experience-rules/EXP-ZERO-01?tenant_id=T_GD01").status_code == 200
        assert client.get("/v2/experience-rules/EXP-NOT-EXIST?tenant_id=T_GD01").status_code == 404

        # AI 入口无 Key 降级 200，不 500 不编造
        for path, payload in [
            ("/v2/ai/parse-exception", {"tenant_id": TENANT, "factory_code": FACTORY, "text": "某产线明天停机半天"}),
            ("/v2/ai/compile-rule", {"tenant_id": TENANT, "raw_nl_text": "同品类尽量连产"}),
        ]:
            resp = client.post(path, json=payload)
            _assert_no_500(resp, f"POST {path}")
            assert resp.status_code == 200, resp.text[:200]
            assert _body(resp)["data"]["degraded"] is True

        # 空上下文直接交给确定性引擎评估也不崩（不产生除零/索引/空值崩溃；无基线时无 KPI 数字）
        empty_ctx = engine.build_planning_context(
            TENANT,
            FACTORY,
            ctx["window"]["plan_start"],
            ctx["window"]["plan_end"],
            ctx["window"]["snapshot_date"],
            conn=conn,
            baseline_work_orders=[],
        )
        assert empty_ctx.items == {} and empty_ctx.planning_modes == {}
        evaluation = engine.evaluate_plan(empty_ctx, [])
        assert evaluation["kpis"]["profit_amount_nullable"] is None
    finally:
        warehouse_client.reset_warehouse_client_cache()
