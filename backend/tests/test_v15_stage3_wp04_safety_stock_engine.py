"""v15.1 Stage 3 / WP-04 验收测试：AC-09 模型推导分时段安全库存引擎（公式闭合、节日抬升与回落、短保封顶、过期回落、分支试算）。"""

from __future__ import annotations

import json
import sys
from statistics import median
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT / "backend") not in sys.path:
    sys.path.insert(0, str(ROOT / "backend"))

from fastapi.testclient import TestClient
from backend.app.db import connection, security
from backend.app.main import app
from backend.app.services import safety_stock_engine


def _client() -> TestClient:
    return TestClient(app, headers={"X-Platform-Token": security.issue_session_token("U-ADMIN", "admin", "管理层")})


def test_ac09_model_safety_stock_cny_uplift_shelf_cap_and_calc_closure():
    client = _client()

    with connection.db_session() as conn:
        safety_stock_engine.ensure_event_calendar_seeded(conn)
        # 校验预置 7 大食品节日
        events = safety_stock_engine.list_event_calendar(conn)
        names = {e["event_name"] for e in events}
        assert {"春节", "中秋", "端午", "618", "双11", "元旦", "国庆"}.issubset(names)

        # 注入 1 条短保 SKU 校验封顶 (shelf_life_days = 10)
        res = safety_stock_engine.calculate_ss_point(
            sl_pct=95.0,
            sigma_err=800.0,
            lt_days=3.0,
            k_event=1.45,
            shelf_life_days=10.0,
            buffer_days=2.0,
            daily_demand=50.0,
        )
        assert res["capped_by_shelf_life"] is True
        assert 0.0 <= res["final_ss"] <= res["shelf_cap"]

        # 验证春节前 4 周 vs 平周 / 节后 2 周的系数变化
        k_normal, _ = safety_stock_engine.compute_event_multiplier(conn, "2027-04-12", "坚果")
        k_pre_cny, evs = safety_stock_engine.compute_event_multiplier(conn, "2027-01-18", "坚果")
        k_post_cny, _ = safety_stock_engine.compute_event_multiplier(conn, "2027-02-22", "坚果")
        assert "春节" in evs
        assert k_pre_cny >= k_normal * 1.20
        assert k_post_cny <= 1.0

        # 运行 12 周覆盖春节前后的全量模型重算
        out = safety_stock_engine.recompute_all(
            conn,
            factory="all",
            horizon_weeks=12,
            via_branch=False,
            as_of="2026-12-28",
            actor="pytest",
        )
        assert out["summary"]["model_rows_computed"] > 0

        # 校验节前 4 周中位数较节后 2 周抬升 >= 20%
        pre_vals = [
            float(r["safety_stock_qty"])
            for r in conn.execute(
                "SELECT safety_stock_qty FROM safety_stock_schedules WHERE source='model' AND effective_from IN ('2027-01-11','2027-01-18','2027-01-25','2027-02-01')"
            ).fetchall()
        ]
        post_vals = [
            float(r["safety_stock_qty"])
            for r in conn.execute(
                "SELECT safety_stock_qty FROM safety_stock_schedules WHERE source='model' AND effective_from IN ('2027-02-15','2027-02-22')"
            ).fetchall()
        ]
        assert pre_vals and post_vals
        assert median(pre_vals) >= median(post_vals) * 1.20

        # 校验 calc_json 重算误差 <= 0.1 箱 & model 占比 >= 90%
        sample = conn.execute(
            "SELECT safety_stock_qty, calc_json FROM safety_stock_schedules WHERE source='model' LIMIT 25"
        ).fetchall()
        for row in sample:
            c = json.loads(row["calc_json"])
            recalc = safety_stock_engine.calculate_ss_point(
                sl_pct=c["sl_pct"],
                sigma_err=c["sigma_err"],
                lt_days=c["lt_days"],
                k_event=c["k_event"],
                shelf_life_days=c["shelf_life_days"],
                buffer_days=c["buffer_days"],
                daily_demand=c["daily_demand"],
            )
            assert abs(recalc["final_ss"] - float(row["safety_stock_qty"])) <= 0.1

    ov = client.get("/api/v1/safety-stock/model?factory=all").json()["data"]
    assert ov["model_ratio_pct"] >= 90.0


def test_ac09_manual_override_expiry_fallback_and_via_branch():
    client = _client()
    with connection.db_session() as conn:
        row = conn.execute("SELECT sku_id, warehouse_code FROM warehouse_sku_stock ORDER BY sku_id LIMIT 1").fetchone()
        assert row is not None
        sku_id, wh = str(row["sku_id"]), str(row["warehouse_code"])

        # 写入一条已过期手工覆写（expires_at='2026-11-01'）
        safety_stock_engine.set_manual_override(
            conn,
            sku_id=sku_id,
            warehouse_code=wh,
            safety_stock_qty=9999.0,
            expires_at="2026-11-01",
            reason="pytest expired override",
            actor="pytest",
        )
        # 重算后应自动清理过期手工覆写并回落模型值
        res = safety_stock_engine.recompute_all(conn, factory="all", horizon_weeks=8, via_branch=False, as_of="2026-12-07")
        assert res["summary"]["expired_manuals_cleared"] >= 1
        rem_manual = int(
            conn.execute(
                "SELECT COUNT(*) AS c FROM safety_stock_schedules WHERE sku_id = ? AND warehouse_code = ? AND source = 'manual'",
                (sku_id, wh),
            ).fetchone()["c"]
        )
        assert rem_manual == 0

    # via_branch=True 必须走 Plan Branch 且不直接改写正式表
    r_br = client.post(
        "/api/v1/safety-stock/recompute",
        json={"factory": "all", "horizon_weeks": 8, "via_branch": True, "actor": "pytest"},
    )
    assert r_br.status_code == 200, r_br.text
    d = r_br.json()["data"]
    assert d["via_branch"] is True
    assert d["main_untouched"] is True
    assert d["branch_id"].startswith("BR-")

    with connection.db_session() as conn:
        conn.execute("DELETE FROM plan_branches WHERE branch_id = ?", (d["branch_id"],))
