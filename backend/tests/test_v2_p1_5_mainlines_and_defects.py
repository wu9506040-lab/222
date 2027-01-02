"""SCM v2 Phase 1.5 深挖 26 项缺陷 + 主线一（四阶段/5M1E/快照）+ 主线二（全停/降载/利润成本）回归。"""
from __future__ import annotations

from contextlib import contextmanager
import copy
import json
import sqlite3
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.app.api import auth_guard
from backend.app.api.routers import ALL_DOMAIN_ROUTERS, v2_ai_router, v2_control_plane_router, v2_planning_router
from backend.app.db import security, warehouse_client
from backend.app.services import (
    v2_business_dictionary as dict_svc,
    v2_control_plane as cp_svc,
    v2_experience_rules as rule_svc,
    v2_planning_engine as engine,
    v2_planning_service as plan_svc,
)

ROOT = Path(__file__).resolve().parents[2]
FIX = ROOT / "backend" / "tests" / "v2_golden" / "fixtures"


def _token(role: str = "管理层", tenant_id: str = "default") -> str:
    return security.issue_session_token("U-ADMIN", "admin", role, tenant_id=tenant_id)


def _seed_conn() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:", check_same_thread=False)
    conn.row_factory = sqlite3.Row
    cp_svc.seed_control_plane_rows(conn, json.loads((FIX / "pg_cfg_control_plane_versions.json").read_text(encoding="utf-8")))
    dict_svc.seed_dictionary_rows(conn, json.loads((FIX / "pg_cfg_business_dictionary.json").read_text(encoding="utf-8")))
    rule_svc.seed_experience_rule_rows(conn, json.loads((FIX / "pg_ai_experience_rules.json").read_text(encoding="utf-8")))
    baseline = json.loads((FIX / "baseline_work_orders.json").read_text(encoding="utf-8"))["work_orders"]
    plan_svc.save_baseline_work_orders(conn, "T_GD01", "FAC01", baseline)
    return conn


@pytest.fixture(autouse=True)
def _local_env(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("SCM_DATA_SOURCE", "local")
    warehouse_client.reset_warehouse_client_cache()
    yield
    warehouse_client.reset_warehouse_client_cache()


def _client(conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch, token: str | None = None) -> TestClient:
    import backend.app.api.routers.v2_ai as ai_r
    import backend.app.api.routers.v2_control_plane as cp_r
    import backend.app.api.routers.v2_planning as pl_r

    @contextmanager
    def _fake_db():
        yield conn

    monkeypatch.setattr(ai_r, "db_session", _fake_db)
    monkeypatch.setattr(cp_r, "db_session", _fake_db)
    monkeypatch.setattr(pl_r, "db_session", _fake_db)
    app = FastAPI()
    app.include_router(v2_planning_router)
    app.include_router(v2_control_plane_router)
    app.include_router(v2_ai_router)
    return TestClient(app, headers={"X-Platform-Token": token or _token("管理层")})


def _golden_ctx(conn: sqlite3.Connection):
    ctx, window = plan_svc.build_request_context(conn, "T_GD01", "FAC01")
    return ctx, window


def _mini_ctx(
    *,
    items: dict[str, dict[str, Any]],
    components: dict[str, list[dict[str, Any]]],
    plan_dates: list[str],
    **kwargs: Any,
) -> engine.PlanningContext:
    return engine.PlanningContext(
        tenant_id="T-MINI",
        factory_code="F-MINI",
        plan_start=plan_dates[0],
        plan_end=plan_dates[-1],
        snapshot_date=plan_dates[0],
        plan_dates=plan_dates,
        items=items,
        bom_rows=kwargs.pop("bom_rows", []),
        item_components=components,
        **kwargs,
    )


# ─────────────────────────── 1. 多租户 + RBAC ───────────────────────────


def test_multi_tenant_isolation_and_rbac_routes(monkeypatch: pytest.MonkeyPatch) -> None:
    conn = _seed_conn()
    bound = _token("管理层", tenant_id="T_OTHER")
    client = _client(conn, monkeypatch, token=bound)
    for url in [
        "/v2/planning/context?tenant_id=T_GD01&factory_code=FAC01",
        "/v2/planning/stages?tenant_id=T_GD01&factory_code=FAC01",
        "/v2/control-plane/versions?tenant_id=T_GD01",
        "/v2/dictionary/terms?tenant_id=T_GD01",
        "/v2/experience-rules?tenant_id=T_GD01",
    ]:
        resp = client.get(url)
        assert resp.status_code == 403, f"跨租户读取必须 403: {url} -> {resp.status_code}"
    scopes = client.get("/v2/planning/scopes")
    assert scopes.status_code == 200
    assert scopes.json()["data"]["scopes"] == []
    write_resp = client.post("/v2/planning/exception", json={
        "tenant_id": "T_GD01", "factory_code": "FAC01", "event_type": "RUSH_ORDER",
        "item_code": "FG-MTS-01", "affected_qty": 10, "due_date": "2027-01-06",
    })
    assert write_resp.status_code == 403
    ai_resp = client.post("/v2/ai/parse-exception", json={
        "tenant_id": "T_GD01", "factory_code": "FAC01", "text": "某产线停机",
    })
    assert ai_resp.status_code == 403
    for route in ("/v2", "/v2/config"):
        for role in auth_guard.ROLE_ALLOWED_ROUTES:
            assert route in auth_guard.ROLE_ALLOWED_ROUTES[role], f"{role} 缺少路由 {route}"


# ─────────────────────────── 2. PG 探针 / 3. 并发版本 ───────────────────────────


def test_pg_schema_probe_never_touches_sqlite_master() -> None:
    executed: list[str] = []

    class _FakeCursor:
        def __init__(self, row: Any) -> None:
            self._row = row

        def fetchone(self) -> Any:
            return self._row

    class _PgConn:
        dialect = "postgresql"

        def execute(self, sql: str, params: Any = None) -> _FakeCursor:
            executed.append(sql)
            assert "sqlite_master" not in sql.lower(), f"PG 方言禁止访问 sqlite_master: {sql}"
            if "information_schema.tables" in sql:
                return _FakeCursor({"c": 3 if "(?, ?, ?)" in sql else 2})
            return _FakeCursor(None)

        def rollback(self) -> None:
            return None

    plan_svc.ensure_planning_store_schema(_PgConn())
    assert executed and all("sqlite_master" not in sql.lower() for sql in executed)


def test_version_creation_retries_unique_conflict_without_500() -> None:
    class _ConflictProxy:
        def __init__(self, raw: sqlite3.Connection) -> None:
            self._raw = raw
            self._failed_once = False
            self.insert_attempts = 0

        def execute(self, sql: str, params: Any = None) -> Any:
            if "INSERT INTO cfg_control_plane_versions" in sql or "INSERT INTO cfg_business_dictionary" in sql:
                self.insert_attempts += 1
                if not self._failed_once:
                    self._failed_once = True
                    raise sqlite3.IntegrityError("UNIQUE constraint failed: simulated concurrent insert")
            return self._raw.execute(sql, params) if params is not None else self._raw.execute(sql)

        def rollback(self) -> None:
            self._raw.rollback()

    raw = sqlite3.connect(":memory:")
    raw.row_factory = sqlite3.Row
    proxy = _ConflictProxy(raw)
    cp_row = cp_svc.create_control_plane_version(proxy, "T-CONC", "LINES", {"lines": []})
    assert cp_row["version_no"] == 1
    assert proxy.insert_attempts == 2
    dict_row = dict_svc.create_dictionary_version(
        proxy, "T-CONC", "otif_rate", "订单满足率", "KPI", "白话", formula_expression="SUM(on_time_qty) / SUM(shipped_qty)"
    )
    assert dict_row["version_no"] == 1
    assert proxy.insert_attempts == 3


# ─────────────────────────── 4. SOFT 规则真实评分/排序 ───────────────────────────


def test_soft_rules_applied_rules_and_scoring(monkeypatch: pytest.MonkeyPatch) -> None:
    ctx, _ = _golden_ctx(_seed_conn())
    soft_rule = {
        "rule_code": "EXP-SOFT-TEST",
        "constraint_strength": "SOFT",
        "priority_weight": 40,
        "status": "ACTIVE",
        "scope_json": {},
        "compiled_dsl_json": {
            "type": "NO_DEFER_BY_CUSTOMER",
            "customer_code": "CUST-A-02",
            "max_delay_days": 0,
            "allow_violation": True,
        },
    }
    no_rules = engine.evaluate_plan(ctx, ctx.baseline_work_orders, deferred_orders=["SO-2610:155"])
    with_rules = engine.evaluate_plan(
        ctx, ctx.baseline_work_orders, deferred_orders=["SO-2610:155"], active_rules=[soft_rule]
    )
    assert no_rules["soft_penalty_score"] == 0.0
    assert with_rules["soft_penalty_score"] > 0
    applied = {r["rule_code"]: r for r in with_rules["applied_rules"]}
    assert applied["EXP-SOFT-TEST"]["hit"] is True
    assert applied["EXP-SOFT-TEST"]["penalty"] > 0

    # PREFER_CONSECUTIVE_SAME_CATEGORY 真实改变同日换型排序
    d1 = "2030-01-01"
    mini = _mini_ctx(
        items={
            "FG-A": {"item_code": "FG-A", "item_name": "A", "item_type": "FG", "category_code": "CAT_A", "base_uom": "件", "safety_stock_qty": 0, "min_order_qty": 0},
            "FG-B": {"item_code": "FG-B", "item_name": "B", "item_type": "FG", "category_code": "CAT_B", "base_uom": "件", "safety_stock_qty": 0, "min_order_qty": 0},
        },
        components={"FG-A": [], "FG-B": []},
        plan_dates=[d1],
        bom_rows=[
            {"parent_item_code": "FG-A", "line_code": "LN-X", "std_rate_per_hour": 10, "std_changeover_minutes": 30, "is_primary": 1},
            {"parent_item_code": "FG-B", "line_code": "LN-X", "std_rate_per_hour": 10, "std_changeover_minutes": 30, "is_primary": 1},
        ],
        initial_available={"FG-A": 1000, "FG-B": 1000},
        capacity=[{"line_code": "LN-X", "calendar_date": d1, "net_available_hours": 100, "overtime_cap_hours": 0}],
    )
    wos = [
        {"wo_no": "W1", "calendar_date": d1, "line_code": "LN-X", "item_code": "FG-A", "qty": 10, "rate_per_hour": 10},
        {"wo_no": "W2", "calendar_date": d1, "line_code": "LN-X", "item_code": "FG-B", "qty": 10, "rate_per_hour": 10},
        {"wo_no": "W3", "calendar_date": d1, "line_code": "LN-X", "item_code": "FG-A", "qty": 10, "rate_per_hour": 10},
    ]
    prefer = {
        "rule_code": "EXP-PREFER-TEST",
        "constraint_strength": "SOFT",
        "priority_weight": 60,
        "status": "ACTIVE",
        "scope_json": {},
        "compiled_dsl_json": {"type": "PREFER_CONSECUTIVE_SAME_CATEGORY", "group_by": "category_code", "soft_penalty_weight": 60, "allow_violation": True},
    }
    ev_off = engine.evaluate_plan(mini, wos)
    ev_on = engine.evaluate_plan(mini, wos, active_rules=[prefer])
    assert ev_off["soft_penalty_score"] == 0.0
    assert ev_on["soft_penalty_score"] > 0
    assert ev_on["kpis"]["changeover_count"] <= ev_off["kpis"]["changeover_count"]
    assert any(r["rule_code"] == "EXP-PREFER-TEST" and r["hit"] for r in ev_on["applied_rules"])


# ─────────────────────────── 5/6/7. FEFO + 多级 BOM ───────────────────────────


def test_fefo_expired_and_future_transit_are_not_allocated() -> None:
    mini = _mini_ctx(
        items={
            "FG-1": {"item_code": "FG-1", "item_name": "成品", "item_type": "FG", "base_uom": "件", "safety_stock_qty": 0, "min_order_qty": 0},
            "RM-1": {"item_code": "RM-1", "item_name": "原料", "item_type": "RM", "base_uom": "kg", "safety_stock_qty": 0, "min_order_qty": 0},
        },
        components={"FG-1": [{"parent_item_code": "FG-1", "child_item_code": "RM-1", "qty_per_parent": 1.0, "scrap_rate": 0.0, "is_primary": 1}]},
        plan_dates=["2030-02-01", "2030-02-02"],
        raw_batches=[
            {"batch_no": "B-OLD", "item_code": "RM-1", "item_type": "RM", "on_hand_qty": 100, "qc_status": "AVAILABLE", "expiry_date": "2030-01-20"},
            {"batch_no": "B-EXP-SOON", "item_code": "RM-1", "item_type": "RM", "on_hand_qty": 40, "qc_status": "AVAILABLE", "expiry_date": "2030-01-31"},
            {"batch_no": "B-VALID", "item_code": "RM-1", "item_type": "RM", "on_hand_qty": 50, "qc_status": "AVAILABLE", "expiry_date": "2030-03-01"},
        ],
        raw_in_transit=[
            {"supply_doc_no": "PO-LATE", "item_code": "RM-1", "in_transit_qty": 100, "eta_date": "2030-02-02"},
        ],
    )
    wos = [
        {"wo_no": "W1", "calendar_date": "2030-02-01", "line_code": "LN-1", "item_code": "FG-1", "qty": 80},
        {"wo_no": "W2", "calendar_date": "2030-02-02", "line_code": "LN-1", "item_code": "FG-1", "qty": 30},
    ]
    raw = engine.compute_raw_material(mini, wos)
    by_wo: dict[str, list[dict[str, Any]]] = {}
    for alloc in raw["allocations"]:
        by_wo.setdefault(alloc["wo_no"], []).append(alloc)
    assert all(a["source_id"] != "B-OLD" for a in raw["allocations"])
    assert all(a["source_id"] != "B-EXP-SOON" for w in by_wo.get("W1", []) for a in [w])
    assert any(a["source_id"] == "B-VALID" for a in by_wo.get("W1", []))
    assert all(a["source_id"] != "PO-LATE" for a in by_wo.get("W1", []))
    assert any(a["source_id"] == "PO-LATE" for a in by_wo.get("W2", []))
    assert raw["expired_blocked_qty"] >= 100
    assert raw["expired_blocked_by_item"]["RM-1"] >= 100
    assert raw["kitting_shortage"] > 0


def test_multilevel_bom_explosion_cycle_guard_and_dirty_data_warning() -> None:
    items = {
        "FG-1": {"item_code": "FG-1", "item_type": "FG", "base_uom": "件", "min_order_qty": 0},
        "SFG-1": {"item_code": "SFG-1", "item_type": "SFG", "base_uom": "件", "min_order_qty": 0},
        "RM-1": {"item_code": "RM-1", "item_type": "RM", "base_uom": "kg", "min_order_qty": 0},
    }
    components = {
        "FG-1": [
            {"parent_item_code": "FG-1", "child_item_code": "SFG-1", "qty_per_parent": 2.0, "scrap_rate": 0.0, "is_primary": 1},
            {"parent_item_code": "FG-1", "child_item_code": "RM-BAD", "qty_per_parent": -1.0, "scrap_rate": 0.0, "is_primary": 1},
        ],
        "SFG-1": [
            {"parent_item_code": "SFG-1", "child_item_code": "RM-1", "qty_per_parent": 3.0, "scrap_rate": 0.1, "is_primary": 1},
            {"parent_item_code": "SFG-1", "child_item_code": "FG-1", "qty_per_parent": 1.0, "scrap_rate": 0.0, "is_primary": 1},
            {"parent_item_code": "SFG-1", "child_item_code": "RM-1", "qty_per_parent": 1.0, "scrap_rate": 1.5, "is_primary": 1},
        ],
    }
    mini = _mini_ctx(items=items, components=components, plan_dates=["2030-03-01"])
    wos = [{"wo_no": "W1", "calendar_date": "2030-03-01", "line_code": "LN-1", "item_code": "FG-1", "qty": 10}]
    raw = engine.compute_raw_material(mini, wos)
    # FG 10 -> SFG 20；合法 RM 行 20*3*1.1=66；脏损耗率行收敛到 0.9999 后 20*1*1.9999=39.998，且绝无负需求
    assert raw["bom_explosion"]["raw_net_requirements"]["RM-1"] == pytest.approx(66.0 + 20 * 1 * 1.9999, abs=1e-5)
    levels = raw["bom_explosion"]["levels"]
    assert any(r["level"] == 1 and r["child_item"] == "SFG-1" for r in levels)
    assert any(r["level"] == 2 and r["child_item"] == "RM-1" for r in levels)
    assert raw["blocked_work_orders"] and all(b["missing_qty_kg"] > 0 for b in raw["blocked_work_orders"])
    warnings_text = " ".join(raw["bom_warnings"])
    assert "单耗非法" in warnings_text and "环路" in warnings_text and "损耗率 >=1" in warnings_text


# ─────────────────────────── 10/11/12. 守恒 / DOS / OTIF ───────────────────────────


def test_inventory_conservation_dos_nonnegative_and_otif_no_ss_cliff() -> None:
    d1, d2, d5 = "2030-04-01", "2030-04-02", "2030-04-05"
    mini = _mini_ctx(
        items={"FG-1": {"item_code": "FG-1", "item_type": "FG", "base_uom": "件", "safety_stock_qty": 100, "min_order_qty": 0}},
        components={"FG-1": []},
        plan_dates=[d1, d2],
        initial_available={"FG-1": 10},
        sales_orders=[
            {"order_no": "SO-IN", "item_code": "FG-1", "customer_code": "C1", "open_qty": 10, "order_qty": 10, "due_date": d1, "priority_level": 1, "order_status": "OPEN"},
            {"order_no": "SO-OUT", "item_code": "FG-1", "customer_code": "C1", "open_qty": 50, "order_qty": 50, "due_date": d5, "priority_level": 1, "order_status": "OPEN"},
        ],
    )
    ev = engine.evaluate_plan(mini, [])
    # 期末 0 低于安全库存 100，但物理上满足当日订单，不再因 SS 悬崖把 OTIF 归零
    assert ev["kpis"]["otif_rate"] == 1.0
    assert ev["ss_violations"], "安全库存违约应单独记录"
    assert ev["kpis"]["conservation_max_error"] == 0.0
    assert ev["out_of_window_orders"] and ev["out_of_window_orders"][0]["order_no"] == "SO-OUT"
    assert ev["kpis"]["total_due_qty"] == pytest.approx(10.0)
    assert ev["kpis"]["inventory_dos_total"] >= 0.0

    shortage_ctx = copy.deepcopy(mini)
    shortage_ctx.initial_available = {"FG-1": 0.0}
    ev_short = engine.evaluate_plan(shortage_ctx, [])
    assert ev_short["kpis"]["otif_rate"] == 0.0
    assert ev_short["kpis"]["shortage_qty"] == pytest.approx(10.0)
    assert ev_short["kpis"]["inventory_dos_total"] >= 0.0
    assert ev_short["kpis"]["conservation_max_error"] == 0.0


# ─────────────────────────── 13. 场景边界防崩 ───────────────────────────


def test_boundary_rush_over_capacity_outage_single_sku_and_rm_absorbed() -> None:
    conn = _seed_conn()
    ctx, window = _golden_ctx(conn)
    extra = {
        "tenant_id": "T_GD01", "order_no": "RUSH-HUGE", "order_line_no": 1, "customer_code": "CUST-KA-01",
        "customer_tier": "KA", "factory_code": "FAC01", "warehouse_code": "WH-FG", "item_code": "FG-MTS-01",
        "order_qty": 99999, "shipped_qty": 0, "open_qty": 99999, "due_date": window["plan_start"],
        "is_rush_order": 1, "priority_level": 1, "order_status": "OPEN",
    }
    event = {"event_type": "RUSH_ORDER", "item_code": "FG-MTS-01", "affected_qty": 99999, "batch_or_order_no": "RUSH-HUGE", "due_date": window["plan_start"]}
    rush = engine.plan_rush_event(ctx, event, extra)
    for label in ("A", "B", "C"):
        plan = rush["plans"][label]
        assert plan["unscheduled_qty"] > 0
        assert plan["capacity_shortage"] > 0
        assert plan["scheduling_suggestions"], f"方案 {label} 应给出松弛建议"

    # 单 SKU 产线停机 + 停机窗口首末/窗外
    mini_items = {"FG-ONLY": {"item_code": "FG-ONLY", "item_type": "FG", "category_code": "CAT", "base_uom": "件", "safety_stock_qty": 0, "min_order_qty": 0}}
    dates = ["2030-05-01", "2030-05-02", "2030-05-03"]
    mini = _mini_ctx(
        items=mini_items,
        components={"FG-ONLY": []},
        plan_dates=dates,
        bom_rows=[{"parent_item_code": "FG-ONLY", "line_code": "LN-1", "std_rate_per_hour": 10, "std_changeover_minutes": 10, "is_primary": 1}],
        capacity=[{"line_code": "LN-1", "calendar_date": d, "net_available_hours": 8, "overtime_cap_hours": 2, "planned_shift_hours": 8} for d in dates],
        baseline_work_orders=[
            {"wo_no": "W1", "calendar_date": dates[0], "line_code": "LN-1", "item_code": "FG-ONLY", "qty": 50, "rate_per_hour": 10},
            {"wo_no": "W2", "calendar_date": dates[1], "line_code": "LN-1", "item_code": "FG-ONLY", "qty": 80, "rate_per_hour": 10},
            {"wo_no": "W3", "calendar_date": dates[2], "line_code": "LN-1", "item_code": "FG-ONLY", "qty": 80, "rate_per_hour": 10},
        ],
    )
    for outage_day in (dates[0], dates[1], dates[2]):
        overrides = [
            {"line_code": "LN-1", "calendar_date": d, "net_available_hours": 0.0 if d == outage_day else 8.0, "overtime_cap_hours": 0.0 if d == outage_day else 2.0, "planned_shift_hours": 8.0}
            for d in dates
        ]
        out = engine.plan_outage_event(mini, {"event_type": "LINE_OUTAGE", "line_code": "LN-1", "outage_start_time": outage_day, "outage_end_time": outage_day}, overrides)
        assert set(out["plans"]) == {"A", "B", "C"}
        for plan in out["plans"].values():
            assert "unscheduled_qty" in plan and "scheduling_suggestions" in plan
    outside = engine.plan_outage_event(mini, {"event_type": "LINE_OUTAGE", "line_code": "LN-1", "outage_start_time": "2030-06-01", "outage_end_time": "2030-06-01"}, [])
    assert outside["no_affected_work_orders"] is True
    assert set(outside["plans"]) == {"A", "B", "C"}

    # 来料拒收被库存吸收：不抛错，返回 ABSORBED + 余量报告
    absorbed_ctx = _mini_ctx(
        items={
            "FG-X": {"item_code": "FG-X", "item_type": "FG", "base_uom": "件", "safety_stock_qty": 0, "min_order_qty": 0},
            "RM-X": {"item_code": "RM-X", "item_type": "RM", "base_uom": "kg", "safety_stock_qty": 0, "min_order_qty": 0},
        },
        components={"FG-X": [{"parent_item_code": "FG-X", "child_item_code": "RM-X", "qty_per_parent": 1, "scrap_rate": 0, "is_primary": 1}]},
        plan_dates=["2030-07-01"],
        raw_batches=[
            {"batch_no": "B-GOOD", "item_code": "RM-X", "item_type": "RM", "on_hand_qty": 500, "qc_status": "AVAILABLE", "expiry_date": ""},
            {"batch_no": "B-REJ", "item_code": "RM-X", "item_type": "RM", "on_hand_qty": 10, "qc_status": "AVAILABLE", "expiry_date": ""},
        ],
        baseline_work_orders=[{"wo_no": "WX", "calendar_date": "2030-07-01", "line_code": "LN-1", "item_code": "FG-X", "qty": 50, "rate_per_hour": 10}],
    )
    absorbed = engine.plan_rm_qc_reject_event(
        absorbed_ctx,
        {"event_type": "RM_QC_REJECT", "batch_or_order_no": "B-REJ"},
        {"batch_no": "B-REJ", "to_qc_status": "REJECTED"},
    )
    assert absorbed["status"] == "ABSORBED"
    assert absorbed["inventory_surplus_report"]
    assert set(absorbed["plans"]) == {"A", "B", "C"}


# ─────────────────────────── 15. 日期严格校验 ───────────────────────────


def test_invalid_dates_return_422(monkeypatch: pytest.MonkeyPatch) -> None:
    conn = _seed_conn()
    client = _client(conn, monkeypatch)
    assert client.get("/v2/planning/context", params={"tenant_id": "T_GD01", "factory_code": "FAC01", "plan_start": "2030-02-30"}).status_code == 422
    assert client.get("/v2/planning/context", params={"tenant_id": "T_GD01", "factory_code": "FAC01", "snapshot_date": "2030/01/01"}).status_code == 422
    assert client.get("/v2/control-plane/active", params={"tenant_id": "T_GD01", "config_domain": "LINES", "effective_on": "bad-date"}).status_code == 422
    assert client.get("/v2/dictionary/terms/otif_rate", params={"tenant_id": "T_GD01", "effective_on": "2030-13-01"}).status_code == 422
    assert client.get("/v2/dictionary/terms/otif_rate/preview", params={"tenant_id": "T_GD01", "candidate_formula_expression": "SUM(on_time_qty) / SUM(shipped_qty)", "date_to": "2030-02-29"}).status_code == 422
    resp = client.post("/v2/planning/exception", json={
        "tenant_id": "T_GD01", "factory_code": "FAC01", "event_type": "RUSH_ORDER",
        "item_code": "FG-MTS-01", "affected_qty": 10, "due_date": "not-a-date",
    })
    assert resp.status_code == 422
    resp2 = client.post("/v2/planning/mode-switch", json={
        "tenant_id": "T_GD01", "factory_code": "FAC01", "item_code": "FG-MTS-01", "plan_mode": "MTO", "effective_from": "2030/01/01",
    })
    assert resp2.status_code == 422


# ─────────────────────────── 16/18/23. 查询上限 / 字典门控 / 默认词条 ───────────────────────────


def test_query_limits_dictionary_gating_and_default_changeover_term(monkeypatch: pytest.MonkeyPatch) -> None:
    for path in list((ROOT / "backend" / "app" / "services").glob("v2_*.py")):
        text = path.read_text(encoding="utf-8")
        assert "SELECT *" not in text.upper(), f"{path.name} 残留 SELECT *"
    conn = _seed_conn()
    client = _client(conn, monkeypatch)
    term_preview = client.get("/v2/dictionary/terms/usable_available_qty/preview", params={"tenant_id": "T_GD01", "candidate_formula_expression": ""})
    assert term_preview.status_code == 200
    body = term_preview.json()["data"]
    assert body["no_data"] is True and body["reason"] == "PREVIEW_METRIC_NOT_SUPPORTED"
    assert "otif_rate" in body["message"]
    metrics = client.get("/v2/dictionary/preview-metrics")
    assert metrics.status_code == 200 and metrics.json()["data"]["supported_term_codes"] == ["otif_rate"]

    created = dict_svc.seed_default_dictionary_terms(conn, "T_GD01")
    assert created == 1
    display = {r["term_code"]: r for r in dict_svc.get_effective_dictionary_for_display(conn, "T_GD01")}
    assert "changeover_standard" in display
    # 纯 TERM 白话释义草稿保存并生效，跳过公式回测
    draft = client.post("/v2/dictionary/terms/changeover_standard/drafts", json={
        "tenant_id": "T_GD01", "display_name_zh": "换型标准工时", "plain_explanation_zh": "更新后的白话释义",
        "formula_expression": "", "term_category": "TERM",
    })
    assert draft.status_code == 200, draft.text
    d = draft.json()["data"]
    assert d["preview"]["skipped"] is True and d["draft"]["formula_expression"] is None

    golden_terms = json.loads((FIX / "pg_cfg_business_dictionary.json").read_text(encoding="utf-8"))
    assert len(golden_terms) == 6, "黄金夹具 6 条基线不得被默认词条污染"


# ─────────────────────────── 主线一：四阶段 + 5M1E + 快照 ───────────────────────────


def test_four_stages_mts_mto_switch_and_5m1e_constraints(monkeypatch: pytest.MonkeyPatch) -> None:
    conn = _seed_conn()
    client = _client(conn, monkeypatch)
    r = client.get("/v2/planning/stages", params={"tenant_id": "T_GD01", "factory_code": "FAC01"})
    assert r.status_code == 200, r.text
    data = r.json()["data"]
    for key in ("stage1_demand_sources", "stage2_net_requirements", "stage3_mps", "stage4_aps", "traceability"):
        assert key in data
    s1 = data["stage1_demand_sources"]["by_item"]["FG-MTS-01"]
    assert s1["plan_mode"] == "MTS" and s1["forecast_weight"] == 1 and s1["forecast_total"] > 0
    s2 = data["stage2_net_requirements"]["by_item"]["FG-MTS-01"]["by_date"]
    first = next(iter(s2.values()))
    assert {"opening_available", "safety_stock", "gross_requirement", "net_requirement"} <= set(first)
    assert data["stage4_aps"]["by_line"]["LN-02"]["by_date"]
    assert data["traceability"]["llm_used_for_numbers"] is False

    switched = client.post("/v2/planning/mode-switch", json={
        "tenant_id": "T_GD01", "factory_code": "FAC01", "item_code": "FG-MTS-02", "plan_mode": "MTO",
    })
    assert switched.status_code == 200, switched.text
    data2 = client.get("/v2/planning/stages", params={"tenant_id": "T_GD01", "factory_code": "FAC01"}).json()["data"]
    s1_mto = data2["stage1_demand_sources"]["by_item"]["FG-MTS-02"]
    assert s1_mto["plan_mode"] == "MTO" and s1_mto["forecast_weight"] == 0 and s1_mto["forecast_total"] == 0.0
    assert s1_mto["effective_gross_daily"]

    # 5M1E：设备降额 + 环境限电时段 + 人工加班上限预警均真实进入求解器
    ctx, _ = _golden_ctx(_seed_conn())
    constraints = copy.deepcopy(ctx.constraints_5m1e)
    constraints["machine"] = {"derating_factor": 0.5}
    constraints["labor"] = {"on_duty_headcount": 8, "available_hours": 8, "max_overtime_hours": 0.1}
    constraints["env_windows"] = [{"line_code": "LN-01", "start_date": ctx.plan_start, "end_date": ctx.plan_start, "deduct_hours": 1.0}]
    ctx.constraints_5m1e = constraints
    cap = engine._capacity_map(ctx)
    base_cap = engine._capacity_map(_golden_ctx(_seed_conn())[0])
    key = ("LN-01", ctx.plan_start)
    assert cap[key]["net_available_hours"] == pytest.approx(max(0.0, base_cap[key]["net_available_hours"] * 0.5 - 1.0), abs=1e-5)
    assert cap[key]["env_deduct_hours"] == pytest.approx(1.0)
    ev = engine.evaluate_plan(ctx, ctx.baseline_work_orders, capacity_overrides=[{"line_code": "LN-02", "calendar_date": ctx.plan_start, "net_available_hours": 0.5, "overtime_cap_hours": 0.0}])
    assert ev["five_m_one_e"]["机_machine"]["derated_lines"]["LN-01"] == pytest.approx(0.5)
    assert ev["five_m_one_e"]["环_environment"]["env_windows"]


def test_snapshot_confirm_and_export_do_not_rerun_solver(monkeypatch: pytest.MonkeyPatch) -> None:
    conn = _seed_conn()
    client = _client(conn, monkeypatch)
    base_confirm = client.post("/v2/planning/confirm", json={
        "tenant_id": "T_GD01", "factory_code": "FAC01", "plan_type": "BASELINE",
    })
    assert base_confirm.status_code == 200, base_confirm.text
    base_data = base_confirm.json()["data"]
    snap_id = base_data["snapshot_id"]
    assert base_data["locked"] is True and base_data["work_order_count"] > 0
    assert " " not in snap_id

    # 异常方案锁定快照后原样导出（与确认前选中方案工单包完全一致）
    trigger_payload = {
        "tenant_id": "T_GD01", "factory_code": "FAC01", "event_type": "RUSH_ORDER",
        "item_code": "FG-MTS-01", "affected_qty": 120, "due_date": "2027-01-06",
        "order_no": "SO-2611", "customer_code": "CUST-KA-01",
    }
    trigger = client.post("/v2/planning/exception", json=trigger_payload)
    assert trigger.status_code == 200, trigger.text
    plan_c = trigger.json()["data"]["plans"]["C"]
    exc_confirm = client.post("/v2/planning/confirm", json={**trigger_payload, "plan_type": "EXCEPTION", "plan_label": "C"})
    assert exc_confirm.status_code == 200, exc_confirm.text
    exc_data = exc_confirm.json()["data"]

    def _boom(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("锁定快照导出不得重跑求解器")

    with monkeypatch.context() as m:
        m.setattr(plan_svc, "execute_exception_plan", _boom)
        m.setattr(plan_svc, "build_request_context", _boom)
        exported = client.get(f"/v2/planning/snapshots/{snap_id}/export")
        assert exported.status_code == 200, exported.text
        pkg = exported.json()["data"]
        assert pkg["snapshot_id"] == snap_id
        assert pkg["work_order_count"] == base_data["work_order_count"]
        assert pkg["work_orders"] == base_data["work_order_package"]["work_orders"]
        assert pkg["kpis"] == base_data["kpis"]
        assert pkg["profit_amount_nullable"] is None and pkg["external_write_performed"] is False
        assert pkg["profit_calculation_performed"] is False
        exc_export = client.get(f"/v2/planning/snapshots/{exc_data['snapshot_id']}/export")
        assert exc_export.status_code == 200, exc_export.text
        exc_pkg = exc_export.json()["data"]
        assert exc_pkg["work_orders"] == plan_c["work_order_package"]["work_orders"]
        assert exc_pkg["kpis"] == plan_c["kpis"]
        assert exc_pkg["selected_plan_label"] == "C"
    # 跨租户访问快照必须 403
    other = _client(conn, monkeypatch, token=_token("管理层", tenant_id="T_OTHER"))
    assert other.get(f"/v2/planning/snapshots/{snap_id}/export").status_code == 403


# ─────────────────────────── 主线二：全停/降载 + 利润/成本量化 ───────────────────────────


def test_disruption_full_outage_vs_derating(monkeypatch: pytest.MonkeyPatch) -> None:
    conn = _seed_conn()
    client = _client(conn, monkeypatch)
    full = client.post("/v2/planning/exception", json={
        "tenant_id": "T_GD01", "factory_code": "FAC01", "event_type": "LINE_OUTAGE",
        "line_code": "LN-02", "outage_start_time": "2027-01-07", "outage_end_time": "2027-01-08",
        "disruption_mode": "FULL_OUTAGE",
    })
    assert full.status_code == 200, full.text
    fdata = full.json()["data"]
    assert fdata["disruption_mode"] == "FULL_OUTAGE"
    assert fdata["outage_window"]["net_available_hours"] == 0.0
    assert set(fdata["plans"]) == {"A", "B", "C"}

    derate = client.post("/v2/planning/exception", json={
        "tenant_id": "T_GD01", "factory_code": "FAC01", "event_type": "LINE_OUTAGE",
        "line_code": "LN-02", "outage_start_time": "2027-01-07", "outage_end_time": "2027-01-08",
        "disruption_mode": "DERATING", "capacity_ratio": 0.5,
    })
    assert derate.status_code == 200, derate.text
    ddata = derate.json()["data"]
    assert ddata["disruption_mode"] == "DERATING" and ddata["capacity_ratio"] == 0.5
    assert ddata["outage_window"]["net_available_hours"] > 0.0
    assert ddata["outage_window"]["disruption_mode"] == "DERATING"
    assert ddata["derating_impact"]["capacity_ratio"] == 0.5
    for label in ("A", "B", "C"):
        plan = ddata["plans"][label]
        assert plan["disruption_mode"] == "DERATING"
        assert plan["capacity_ratio"] == 0.5
        assert plan["derating_impact"]["derated_dates"] == ["2027-01-07", "2027-01-08"]
        assert plan["kpis"]["hard_constraints"] == "OK", f"降载方案 {label} 不得产生硬约束违约: {plan['kpis']}"
        assert all(k in plan["kpis"] for k in ("otif_rate", "inventory_dos_total"))
    plan_kpis = [json.dumps(ddata["plans"][l]["kpis"], sort_keys=True) for l in ("A", "B", "C")]
    assert not (plan_kpis[0] == plan_kpis[1] == plan_kpis[2]), "降载模式三方案应体现策略差异"


def test_financial_profit_and_cost_proxy_quantification() -> None:
    conn = _seed_conn()
    ctx, window = _golden_ctx(conn)
    ctx.constraints_5m1e = dict(ctx.constraints_5m1e or {})
    ctx.constraints_5m1e.update({
        "overtime_cost_per_hour": 100,
        "changeover_cost_per_event": 5,
        "shortage_penalty_per_unit": 20,
    })
    for code, row in ctx.items.items():
        if str(row.get("item_type") or "") == "FG":
            row["unit_margin"] = 30.0
    base_eval = engine.evaluate_plan(ctx, ctx.baseline_work_orders)
    fin0 = base_eval["financials"]
    assert fin0["profit_mode"] == "NET_PROFIT"
    assert fin0["estimated_net_profit"] is not None and fin0["profit_delta"] == 0.0
    assert base_eval["kpis"]["profit_amount_nullable"] is None

    extra = {
        "tenant_id": "T_GD01", "order_no": "SO-PROFIT", "order_line_no": 1, "customer_code": "CUST-KA-01",
        "customer_tier": "KA", "factory_code": "FAC01", "warehouse_code": "WH-FG", "item_code": "FG-MTS-01",
        "order_qty": 120, "shipped_qty": 0, "open_qty": 120, "due_date": "2027-01-06",
        "is_rush_order": 1, "priority_level": 1, "order_status": "OPEN",
    }
    rush = engine.plan_rush_event(
        ctx,
        {"event_type": "RUSH_ORDER", "item_code": "FG-MTS-01", "affected_qty": 120, "batch_or_order_no": "SO-PROFIT", "due_date": "2027-01-06"},
        extra,
    )
    for label in ("A", "B", "C"):
        plan = rush["plans"][label]
        fin = plan["financials"]
        assert fin["profit_mode"] == "NET_PROFIT"
        assert fin["estimated_net_profit"] is not None and fin["profit_delta"] is not None
        assert fin["operational_cost_delta"] == pytest.approx(
            fin["overtime_cost"] + fin["changeover_cost"] + fin["shortage_penalty_cost"], abs=0.02
        )
        assert fin["profit_delta"] == pytest.approx(fin["estimated_net_profit"] - fin0["estimated_net_profit"], abs=0.02)
        assert plan["operational_cost_delta"] == pytest.approx(fin["operational_cost_delta"])
        assert plan["kpis"]["profit_amount_nullable"] is None
    # 缺失毛利单价：降级为成本代理，不得伪造利润数字
    ctx2, _ = _golden_ctx(_seed_conn())
    base2 = engine.evaluate_plan(ctx2, ctx2.baseline_work_orders)
    assert base2["financials"]["profit_mode"] == "COST_PROXY_MISSING_PRICE"
    assert base2["financials"]["estimated_net_profit"] is None and base2["financials"]["profit_delta"] is None
    assert base2["financials"]["operational_cost_delta"] == 0.0
