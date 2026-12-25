"""v15.1 Stage 2 / WP-02 验收测试：AC-03 / AC-04 / AC-05 / AC-06 完整 Plan Branch & Merge 双向闭环。"""

from __future__ import annotations

import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT / "backend") not in sys.path:
    sys.path.insert(0, str(ROOT / "backend"))

from fastapi.testclient import TestClient
from backend.app.db import cache, connection, security
from backend.app.main import app


def _client() -> TestClient:
    return TestClient(app, headers={"X-Platform-Token": security.issue_session_token("U-ADMIN", "admin", "管理层")})


def test_ac03_weather_readonly_and_refresh_branch():
    client = _client()
    with connection.db_session() as conn:
        cnt_before = int(conn.execute("SELECT COUNT(*) AS c FROM weather_demand_adjustments").fetchone()["c"])

    # 打开天气抽屉 3 次，DB 必须零写入
    for _ in range(3):
        r = client.get("/api/v1/weather/business-context?factory=all")
        assert r.status_code == 200, r.text

    with connection.db_session() as conn:
        cnt_after = int(conn.execute("SELECT COUNT(*) AS c FROM weather_demand_adjustments").fetchone()["c"])
    assert cnt_after == cnt_before

    # POST /weather/refresh 默认走 Plan Branch，带 6 项 impact_json 且未合并前不改主库
    r_ref = client.post("/api/v1/weather/refresh", json={"factory": "all", "via_branch": True, "actor": "pytest"})
    assert r_ref.status_code == 200, r_ref.text
    d = r_ref.json()["data"]
    assert d["via_branch"] is True
    assert d["main_untouched"] is True
    br = d["branch"]
    assert br["kind"] == "event_upsert"
    for k in ("demand", "service", "inventory", "waste", "cost", "schedule"):
        assert k in br["impact"]

    with connection.db_session() as conn:
        cnt_after_ref = int(conn.execute("SELECT COUNT(*) AS c FROM weather_demand_adjustments").fetchone()["c"])
        conn.execute("DELETE FROM plan_branches WHERE branch_id = ?", (br["branch_id"],))
    assert cnt_after_ref == cnt_before


def test_ac04_ac05_fast_preview_fork_optimistic_lock_and_revert():
    client = _client()

    with connection.db_session() as conn:
        row = conn.execute(
            "SELECT sku_id, warehouse_code, safety_stock FROM warehouse_sku_stock ORDER BY sku_id LIMIT 1"
        ).fetchone()
        assert row is not None
        sku_id = str(row["sku_id"])
        wh_code = str(row["warehouse_code"])
        orig_ss = float(row["safety_stock"] or 0.0)

    target_ss = round(orig_ss + 120.0, 1)
    forked_ss = round(orig_ss + 260.0, 1)

    # 1. AC-04: via_branch 快算 (<800ms) + 不污染 main
    t0 = time.perf_counter()
    r_b1 = client.put(
        "/api/v1/sop/safety-stock",
        json={
            "sku_id": sku_id,
            "warehouse_code": wh_code,
            "safety_stock_qty": target_ss,
            "via_branch": True,
            "actor": "pytest",
        },
    )
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    assert r_b1.status_code == 200, r_b1.text
    assert elapsed_ms < 800.0, f"fast branch preview too slow: {elapsed_ms:.1f}ms"
    b1 = r_b1.json()["data"]["branch"]
    b1_id = b1["branch_id"]
    base_ver = b1["base_version_id"]

    # 同时创建另一个基于相同 base_ver 的竞争分支 B2（测试 409 乐观锁）
    r_b2 = client.post(
        "/api/v1/plan-branches/compute",
        json={
            "kind": "safety_stock_change",
            "payload": {"sku_id": sku_id, "warehouse_code": wh_code, "safety_stock_qty": round(orig_ss + 80.0, 1)},
            "precision": "fast",
            "actor": "pytest",
        },
    )
    assert r_b2.status_code == 200, r_b2.text
    b2 = r_b2.json()["data"]
    b2_id = b2["branch_id"]
    assert b2["base_version_id"] == base_ver

    # 校验未 Merge 前主库零变更
    with connection.db_session() as conn:
        cur_ss = float(
            conn.execute(
                "SELECT safety_stock FROM warehouse_sku_stock WHERE sku_id = ? AND warehouse_code = ?",
                (sku_id, wh_code),
            ).fetchone()["safety_stock"]
        )
    assert cur_ss == orig_ss

    # 2. Fork B1 -> B1_child，原分支标 forked，子分支下游影响同步更新
    r_fork = client.post(
        f"/api/v1/plan-branches/{b1_id}/fork",
        json={"patch_payload": {"safety_stock_qty": forked_ss}, "precision": "fast", "actor": "pytest"},
    )
    assert r_fork.status_code == 200, r_fork.text
    child = r_fork.json()["data"]["branch"]
    child_id = child["branch_id"]
    assert child["parent_branch_id"] == b1_id
    assert float(child["diff_summary"]["new_ss_total"]) == forked_ss
    assert client.get(f"/api/v1/plan-branches/{b1_id}").json()["data"]["status"] == "forked"

    # 3. AC-05: 合并子分支 -> 成功 + db_write_version 递增 + 业务表更新
    with connection.db_session() as conn:
        wv_before = cache.get_write_version(conn)

    r_m1 = client.post(
        f"/api/v1/plan-branches/{child_id}/merge",
        json={"expected_base_version_id": base_ver, "actor": "pytest"},
    )
    assert r_m1.status_code == 200, r_m1.text
    assert r_m1.json()["data"]["merged"] is True

    with connection.db_session() as conn:
        wv_after_merge = cache.get_write_version(conn)
        merged_ss = float(
            conn.execute(
                "SELECT safety_stock FROM warehouse_sku_stock WHERE sku_id = ? AND warehouse_code = ?",
                (sku_id, wh_code),
            ).fetchone()["safety_stock"]
        )
        active_cnt = int(
            conn.execute("SELECT COUNT(*) AS c FROM plan_versions WHERE domain = 'mps' AND is_active = 1").fetchone()["c"]
        )
    assert wv_after_merge > wv_before
    assert abs(merged_ss - forked_ss) < 0.2
    assert active_cnt == 1

    # 4. 并发同基线 Merge B2 -> 必须返回 409 Conflict（零脏覆盖）
    r_m2 = client.post(
        f"/api/v1/plan-branches/{b2_id}/merge",
        json={"expected_base_version_id": base_ver, "actor": "pytest"},
    )
    assert r_m2.status_code == 409, r_m2.text

    # 5. 一键 Revert 子分支 -> 逐字段还原至 orig_ss
    r_rev = client.post(f"/api/v1/plan-branches/{child_id}/revert", json={"actor": "pytest"})
    assert r_rev.status_code == 200, r_rev.text

    with connection.db_session() as conn:
        restored_ss = float(
            conn.execute(
                "SELECT safety_stock FROM warehouse_sku_stock WHERE sku_id = ? AND warehouse_code = ?",
                (sku_id, wh_code),
            ).fetchone()["safety_stock"]
        )
        assert abs(restored_ss - orig_ss) < 0.1
        conn.execute("DELETE FROM decision_outcomes WHERE branch_id IN (?, ?, ?)", (b1_id, b2_id, child_id))
        conn.execute("DELETE FROM plan_branches WHERE branch_id IN (?, ?, ?)", (b1_id, b2_id, child_id))


def test_ac06_reverse_capacity_options_only_after_6w_prebuild():
    client = _client()

    # 低需求场景（6 周提前备库可完全吸收）：不触发反向选项
    r_low = client.get("/api/v1/plan-branches/reverse-capacity-options?factory=all&demand_scale_pct=-40")
    assert r_low.status_code == 200, r_low.text
    d_low = r_low.json()["data"]
    assert d_low["triggered"] is False
    assert d_low["options"] == []

    # 高压峰值场景（6 周提前备库后仍有净缺口）：触发 3 个代价选项
    r_high = client.get("/api/v1/plan-branches/reverse-capacity-options?factory=all&demand_scale_pct=35")
    assert r_high.status_code == 200, r_high.text
    d_high = r_high.json()["data"]
    assert d_high["prebuild_weeks"] == 6
    assert d_high["triggered"] is True
    assert len(d_high["options"]) == 3
    keys = [o["key"] for o in d_high["options"]]
    assert keys == ["overtime", "subcontract_or_transfer", "demand_cap_or_delay"]

    # forecast_adjust 分支试算 +20% / +35% 应自动挂载反向选项且未合并前不改主库
    r_fc = client.post(
        "/api/v1/plan-branches/compute",
        json={
            "kind": "forecast_adjust",
            "payload": {"factory": "all", "category": "all", "delta_pct": 35.0},
            "precision": "fast",
            "actor": "pytest",
        },
    )
    assert r_fc.status_code == 200, r_fc.text
    fc_br = r_fc.json()["data"]
    assert fc_br["risk_level"] == "high"
    assert fc_br["diff_summary"]["reverse_gap_triggered"] is True
    assert len(fc_br["options"]) == 3

    with connection.db_session() as conn:
        conn.execute("DELETE FROM plan_branches WHERE branch_id = ?", (fc_br["branch_id"],))
