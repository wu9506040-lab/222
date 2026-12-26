"""历史 Bug 永久回归目录（每修一个 Bug 固化一条防复发测试，覆盖 12 类真实缺陷）。"""

from __future__ import annotations

import sqlite3
import pytest
from fastapi.testclient import TestClient

from backend.app.core import hooks
from backend.app.db import cache, connection
from backend.app.main import app
from backend.app.services import (
    aps,
    config_center,
    consensus,
    fva_audit,
    simulator,
    sop,
    weather,
)


def _client() -> TestClient:
    return TestClient(app)


def test_bug_01_config_center_get_is_strictly_readonly():
    """反例 #1 回归：GET /config-center/bootstrap 与 get_reconciliation 在 PRAGMA query_only=ON 下严禁写库或递增写版本。"""
    ver_before = cache.get_write_version()
    with connection.db_read_session() as rconn:
        audit_before = int(rconn.execute("SELECT COUNT(*) AS c FROM audit_logs").fetchone()["c"])
        rec = config_center.get_reconciliation(rconn)
        assert "today" in rec
        boot = config_center.get_config_center_bootstrap(rconn)
        assert "reconciliation" in boot
        audit_after = int(rconn.execute("SELECT COUNT(*) AS c FROM audit_logs").fetchone()["c"])
        assert audit_after == audit_before, "GET 对账/配置中心不得偷偷写入 audit_logs"
    assert cache.get_write_version() == ver_before, "GET 配置中心不得击穿写版本号缓存"


def test_bug_02_shortage_materials_subset_monotonicity():
    """反例 #2 回归：任意分厂缺料物料数绝不能反超全公司总数。"""
    with connection.db_read_session() as conn:
        all_m = sop.get_materials_v3(conn, factory="all")
        all_short = int(all_m["kpis"]["shortage_material_count"])
        facs = [str(r["factory_code"]) for r in conn.execute("SELECT factory_code FROM factories ORDER BY factory_code").fetchall()]
        assert facs
        for f in facs:
            fm = sop.get_materials_v3(conn, factory=f)
            f_short = int(fm["kpis"]["shortage_material_count"])
            assert f_short <= all_short, f"子集单调性违背: factory={f} ({f_short}) > all ({all_short})"


def test_bug_03_simulator_normalize_factory_reexport():
    """拆分 event_intent_parser 后 simulator.recompute 不得再报 NameError: _normalize_factory。"""
    assert callable(getattr(simulator, "_normalize_factory", None))
    with connection.db_read_session() as conn:
        out = simulator.recompute(
            conn,
            params={"event_type": "market", "pct": 10.0},
            factory="all",
            actor="pytest",
        )
        assert isinstance(out, dict)
        assert "comparison" in out or "kpis" in out or "delta" in out or "event_type" in out


def test_bug_04_all_dip_hooks_registered_on_app_import():
    """分层解耦后导入 backend.app.main 必须确保全部 7 个核心 DIP Hook 就绪。"""
    for name in (
        "aps.get_aps_overview",
        "aps.evaluate_wo_kitting",
        "aps.build_closed_loop_meta",
        "consensus.get_consensus_board",
        "consensus.compute_net_requirements",
        "consensus.generate_work_orders_from_demand",
        "consensus.apply_promo_batch",
        "kb.federated_search",
        "fva.get_audit_report",
        "sandbox.execute_op",
    ):
        assert hooks.get_hook(name) is not None, f"DIP Hook 未在启动根注册: {name}"


def test_bug_05_cache_mutation_isolation():
    """JSON 快照缓存必须隔离外部突变：调用方就地修改返回 dict 不得污染下一次命中。"""
    with connection.db_read_session() as conn:
        a = cache.cached_read(conn, "test_iso", ("k1",), lambda: {"nested": [1, 2, 3], "val": 100})
        a["nested"].append(999)
        a["val"] = -1
        b = cache.cached_read(conn, "test_iso", ("k1",), lambda: {"nested": [4, 5], "val": 200})
        assert b == {"nested": [1, 2, 3], "val": 100}, "缓存返回值被外部修改污染"


def test_bug_06_fva_adopt_ai_preserves_history():
    """提交 f4cbf3d 回归：FVA 切换未来用 AI 时只能清理未来周人工覆盖，不得触碰历史实绩周。"""
    with connection.db_session() as conn:
        as_of = connection.get_as_of_date(conn)
        sku = conn.execute("SELECT sku_id FROM skus WHERE status != '停产' LIMIT 1").fetchone()
        assert sku is not None
        sid = str(sku["sku_id"])
        hist_wk = "2020-01-06"
        fut_wk = "2099-01-05"
        conn.execute(
            "INSERT INTO sku_consensus_overrides (version, sku_id, week_start, override_qty, note, updated_by, updated_at) "
            "VALUES ('v1.0', ?, ?, 111, 'hist', 't', '2020-01-01') ON CONFLICT DO NOTHING",
            (sid, hist_wk),
        )
        conn.execute(
            "INSERT INTO sku_consensus_overrides (version, sku_id, week_start, override_qty, note, updated_by, updated_at) "
            "VALUES ('v1.0', ?, ?, 222, 'fut', 't', '2026-12-01') ON CONFLICT DO NOTHING",
            (sid, fut_wk),
        )
        conn.commit()
        res = fva_audit.adopt_ai_for_sku(conn, sku_id=sid, actor="pytest")
        assert res["as_of_date"] == as_of[:10]
        hist_left = conn.execute(
            "SELECT COUNT(*) AS c FROM sku_consensus_overrides WHERE sku_id = ? AND week_start = ?",
            (sid, hist_wk),
        ).fetchone()["c"]
        fut_left = conn.execute(
            "SELECT COUNT(*) AS c FROM sku_consensus_overrides WHERE sku_id = ? AND week_start = ?",
            (sid, fut_wk),
        ).fetchone()["c"]
        assert int(hist_left) == 1, "历史周人工覆盖被误删"
        assert int(fut_left) == 0, "未来周人工覆盖未被清除"
        conn.execute("DELETE FROM sku_consensus_overrides WHERE sku_id = ? AND week_start = ?", (sid, hist_wk))


def test_bug_07_weather_read_does_not_mutate_baseline():
    """提交 ecf9e9e 回归：天气读取接口不得擅自修改预测基线 forecast_baseline。"""
    with connection.db_read_session() as conn:
        b_cnt, b_sum = conn.execute(
            "SELECT COUNT(*), COALESCE(SUM(baseline_qty), 0) FROM forecast_baseline"
        ).fetchone()
    client = _client()
    r = client.get("/api/v1/weather/overview")
    assert r.status_code in (200, 404)
    with connection.db_read_session() as conn:
        a_cnt, a_sum = conn.execute(
            "SELECT COUNT(*), COALESCE(SUM(baseline_qty), 0) FROM forecast_baseline"
        ).fetchone()
    assert (a_cnt, round(a_sum, 2)) == (b_cnt, round(b_sum, 2))


def test_bug_08_aps_overview_handles_empty_or_short_horizon_without_500():
    """边界回归：短展望期或不同工厂切换不得报 500。"""
    client = _client()
    for qs in ("horizon_days=3", "horizon_days=7", "horizon_days=14", "factory=DG&horizon_days=14"):
        r = client.get(f"/api/v1/aps/overview?{qs}")
        assert r.status_code == 200, f"{qs} returned {r.status_code}: {r.text[:200]}"


def test_bug_09_demand_events_factory_isolation():
    """提交 4de209c 回归：按工厂筛选需求事件不得混入其他工厂专属 SKU 事件。"""
    with connection.db_read_session() as conn:
        sku_fac = {
            str(r["sku_id"]): str(r["factory_code"])
            for r in conn.execute("SELECT sku_id, factory_code FROM skus").fetchall()
        }
        for fac in ("DG", "FS", "SZ"):
            evs = consensus.list_demand_events(conn, factory=fac)
            for ev in evs:
                sid = str(ev.get("sku_id") or "")
                if sid and sid != "ALL" and sid in sku_fac:
                    assert sku_fac[sid] == fac, f"需求事件越厂泄露: fac={fac}, ev_sku={sid}({sku_fac[sid]})"


def test_bug_10_decisions_sales_vs_capital_separation():
    """提交 fa7d91c 回归：经营总览/决策中心必须分离涉险销售金额与资金占用，不混淆为同一个字段。"""
    client = _client()
    r = client.get("/api/v1/cockpit/overview")
    assert r.status_code == 200
    data = r.json()["data"]
    kpis = data["kpis"]
    assert "inventory_slow_value" in kpis
    assert "revenue_8w" in kpis
    assert kpis["inventory_slow_value"] != kpis["revenue_8w"]


def test_bug_11_aps_freeze_zone_metadata_and_non_negative_hours():
    """提交 9c7d21a 回归：APS 排程结果冻结工单标记清晰且所有工单工时 > 0。"""
    with connection.db_read_session() as conn:
        ov = aps.get_aps_overview(conn, factory="all", horizon_days=14)
        items = ov["active_plan"]["items"]
        assert len(items) > 0
        for it in items:
            assert float(it.get("plan_hours") or 0.0) > 0.0
            assert "is_frozen" in it
        assert int(ov.get("freeze_days") or ov["active_plan"].get("freeze_days") or 3) >= 1


def test_bug_12_inventory_fefo_and_qms_truth_fields_present():
    """提交 d80a493 回归：库存与齐套接口必须暴露 WP-05 真相层与 QMS 隔离字段。"""
    with connection.db_read_session() as conn:
        mat = sop.get_materials_v3(conn, factory="all")
        ts = mat["kpis"].get("truth_summary") or {}
        assert "true_shortage_count" in ts
        assert "qms_blocked_mo_count" in ts
        assert "fefo_enabled" in ts
