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


def test_bug_13_plan_branch_all_kinds_covered_and_merge_persists():
    """P0-1 回归：所有 create_branch(kind=...) 必须在 plan_branch._merge_branch_locked 有对应处理且真实落库。"""
    import ast
    import json
    from pathlib import Path
    from backend.app.services import plan_branch, plan_branch_store

    root = Path(__file__).resolve().parents[1] / "app" / "services"
    created_kinds: set[str] = set()
    for fp in sorted(root.glob("*.py")):
        tree = ast.parse(fp.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                fn = node.func
                if isinstance(fn, ast.Attribute) and fn.attr == "create_branch":
                    for kw in node.keywords:
                        if kw.arg == "kind" and isinstance(kw.value, ast.Constant) and isinstance(kw.value.value, str):
                            created_kinds.add(kw.value.value)
    pb_tree = ast.parse((root / "plan_branch.py").read_text(encoding="utf-8"))
    handled_kinds: set[str] = set()
    for node in ast.walk(pb_tree):
        if isinstance(node, ast.FunctionDef) and node.name == "_merge_branch_locked":
            for sub in ast.walk(node):
                if isinstance(sub, ast.Compare) and isinstance(sub.left, ast.Name) and sub.left.id == "kind":
                    for comp in sub.comparators:
                        if isinstance(comp, ast.Constant) and isinstance(comp.value, str):
                            handled_kinds.add(comp.value)
    missing = sorted(created_kinds - handled_kinds)
    assert not missing, f"Plan Branch 缺少 merge 处理分支: {missing}"

    with connection.db_session() as conn:
        # 1) config_change_preview
        br_cfg = plan_branch_store.create_branch(
            conn,
            kind="config_change_preview",
            title="回归测试配置试算",
            source="planner",
            risk_level="low",
            owner_role="管理层",
            payload={"card_id": "ai_boundary_policy", "updates": {"ai_allow_draft_branch": False}},
            actor="pytest",
        )
        res_cfg = plan_branch.merge_branch(conn, br_cfg["branch_id"], actor="pytest")
        assert res_cfg["merged"] is True
        from backend.app.services import planning_policy

        assert planning_policy.get_shared_policy(conn)["policy"].get("ai_allow_draft_branch") is False

        # 2) factor_publish
        fname = "回归测试因子X"
        conn.execute(
            "INSERT INTO factor_pool (factor_name, factor_type, is_whitelisted, verdict) VALUES (?, '外部', 0, '待检验') ON CONFLICT(factor_name) DO UPDATE SET is_whitelisted=0, verdict='待检验'",
            (fname,),
        )
        br_fac = plan_branch_store.create_branch(
            conn,
            kind="factor_publish",
            title="回归测试因子发布",
            source="planner",
            risk_level="low",
            owner_role="需求计划员",
            payload={"factor_name": fname, "target_nodes": ["demand_week"]},
            actor="pytest",
        )
        res_fac = plan_branch.merge_branch(conn, br_fac["branch_id"], actor="pytest")
        assert res_fac["merged"] is True
        row_fp = conn.execute("SELECT is_whitelisted, verdict FROM factor_pool WHERE factor_name = ?", (fname,)).fetchone()
        assert int(row_fp["is_whitelisted"]) == 1 and str(row_fp["verdict"]) == "已入池"

        # 3) shelf_life_action
        wo_row = conn.execute("SELECT mo_id FROM work_orders LIMIT 1").fetchone()
        assert wo_row is not None
        mo_id = str(wo_row["mo_id"])
        br_sl = plan_branch_store.create_branch(
            conn,
            kind="shelf_life_action",
            title="回归测试效期处置",
            source="expiry",
            risk_level="high",
            owner_role="排程主管",
            payload={"risky_items": [{"mo_id": mo_id}], "near_items": [{"sku_id": "TEST-NEAR"}]},
            actor="pytest",
        )
        res_sl = plan_branch.merge_branch(conn, br_sl["branch_id"], chosen_option="switch_channel", actor="pytest")
        assert res_sl["merged"] is True
        wo_after = conn.execute("SELECT notes FROM work_orders WHERE mo_id = ?", (mo_id,)).fetchone()
        assert "效期处置:switch_channel" in str(wo_after["notes"] or "")
        kv_row = conn.execute(
            "SELECT val FROM system_kv WHERE k = ?",
            (f"shelf_life_decision:{br_sl['branch_id']}",),
        ).fetchone()
        assert kv_row is not None
        assert json.loads(str(kv_row["val"]))["action"] == "switch_channel"


def test_bug_14_tou_reads_system_kv_without_kv_store_error(caplog):
    """P0-2 回归：alt_bom._load_tou_config 必须读取 system_kv(k, val)，禁止查询不存在的 kv_store。"""
    import json
    import logging
    from backend.app.services import alt_bom

    with connection.db_session() as conn:
        conn.execute(
            "INSERT INTO system_kv (k, val, updated_at) VALUES ('tou:tariff', ?, '2026-12-26 12:00:00') "
            "ON CONFLICT(k) DO UPDATE SET val = excluded.val, updated_at = excluded.updated_at",
            (json.dumps({"valley": 0.27, "flat": 0.59, "peak": 1.33}),),
        )
        with caplog.at_level(logging.WARNING):
            tariff, _, _ = alt_bom._load_tou_config(conn)
        assert tariff["valley"] == 0.27
        assert tariff["flat"] == 0.59
        assert tariff["peak"] == 1.33
        assert "kv_store" not in caplog.text


def test_bug_15_material_zero_propagates_to_aps_kitting_live():
    """P1-3 回归：物料现货与在途清零后，APS 只读总览必须实时标记缺料待排且不偷写 work_orders。"""
    from backend.app.db.cache import bump_write_version

    with connection.db_session() as conn:
        # 挑选一条当前为已排产且存在 BOM 物料关联的工单
        ov_before = aps.get_aps_overview(conn, factory="all", horizon_days=14, include_alternatives=False)
        before_shortage = int(ov_before["active_plan"].get("shortage_jobs") or 0)
        target_row = conn.execute(
            """
            SELECT w.mo_id, w.sku_id, b.material_id, w.kitting_status
            FROM work_orders w
            JOIN bom_items b ON b.sku_id = w.sku_id
            JOIN material_inventory m ON m.material_id = b.material_id
            WHERE COALESCE(w.exec_status, '') != '已完工'
              AND COALESCE(w.plan_qty, 0) > 0
              AND COALESCE(b.usage_per_unit, 0) > 0
              AND COALESCE(w.kitting_status, '齐套') = '齐套'
            LIMIT 1
            """
        ).fetchone()
        assert target_row is not None
        mo_id = str(target_row["mo_id"])
        mid = str(target_row["material_id"])
        orig_kit = str(target_row["kitting_status"])

        conn.execute("UPDATE material_inventory SET on_hand = 0, in_transit = 0 WHERE material_id = ?", (mid,))
        bump_write_version(conn)

    with connection.db_read_session() as rconn:
        ov_after = aps.get_aps_overview(rconn, factory="all", horizon_days=14, include_alternatives=False)
        after_shortage = int(ov_after["active_plan"].get("shortage_jobs") or 0)
        hit = next((it for it in ov_after["active_plan"]["items"] if str(it.get("mo_id")) == mo_id), None)
        assert hit is not None, f"未在 APS 排程项中找到目标工单 {mo_id}"
        assert hit.get("live_kitting_shortage") is True
        assert hit.get("status") == "缺料待排"
        assert after_shortage >= before_shortage + 1
        # 读路径绝不回写 work_orders
        wo_kit_now = rconn.execute("SELECT kitting_status FROM work_orders WHERE mo_id = ?", (mo_id,)).fetchone()["kitting_status"]
        assert str(wo_kit_now) == orig_kit
