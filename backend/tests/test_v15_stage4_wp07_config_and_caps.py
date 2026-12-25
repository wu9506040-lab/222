"""v15.1 Stage 4 / WP-07 验收测试：AC-14 4步因子工坊、AC-15 事件日历/有效约束/行业包零僵尸开关、AC-18 一屏 1-2-3 级配置中心。"""

from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT / "backend") not in sys.path:
    sys.path.insert(0, str(ROOT / "backend"))

from fastapi.testclient import TestClient

from backend.app.core.industry_packs import CAPABILITY_CATALOG
from backend.app.db import connection, security
from backend.app.main import app
from backend.app.services import calc_trace, feature_registry, safety_stock_engine


def _client() -> TestClient:
    return TestClient(app, headers={"X-Platform-Token": security.issue_session_token("U-ADMIN", "admin", "管理层")})


def test_industry_caps_wired_100_percent():
    """AC-15: 所有可见 cap_* 能力开关 100% 在后端 services/ 中有真实消费点，无僵尸开关。"""
    services_dir = ROOT / "backend" / "app" / "services"
    all_py = "\n".join(p.read_text(encoding="utf-8", errors="ignore") for p in services_dir.glob("*.py"))
    missing = [c["key"] for c in CAPABILITY_CATALOG if not re.search(rf"\b{re.escape(c['key'])}\b", all_py)]
    assert missing == [], f"发现未接线的僵尸行业能力开关: {missing}"


def test_ac14_four_step_factor_wizard_publish_and_trace():
    client = _client()
    test_name = "测试开学季脉冲_v15"

    try:
        # Step 1 & 2: 创建定义
        r1 = client.post(
            "/api/v1/factors/studio/definitions",
            json={
                "factor_name": test_name,
                "factor_type": "企业自建",
                "source_mode": "auto_derived",
                "future_availability": "known_future",
                "applicable_categories": ["all"],
                "formula_spec": {"kind": "promo_calendar"},
                "is_enabled": True,
            },
        )
        assert r1.status_code == 200, r1.text

        # Step 3: 影子回测
        r2 = client.post(
            "/api/v1/factors/studio/shadow-backtest",
            json={"factor_name": test_name, "target_nodes": ["demand_week", "forecast_factor"]},
        )
        assert r2.status_code == 200, r2.text
        bt = r2.json()["data"]
        assert bt["window_weeks"] >= 4
        assert "wape_gain_pct" in bt
        assert isinstance(bt["recommended_publish"], bool)

        # Step 4: 发布进预测分支与 factor_contributions
        r3 = client.post(
            "/api/v1/factors/studio/publish",
            json={"factor_name": test_name, "target_nodes": ["demand_week", "forecast_factor"], "via_branch": True},
        )
        assert r3.status_code == 200, r3.text
        pub = r3.json()["data"]
        assert pub["published"] is True
        assert pub["contribution_rows"] >= 1
        assert pub["branch"] is not None

        with connection.db_session() as conn:
            cnt = int(conn.execute("SELECT COUNT(*) FROM factor_contributions WHERE factor_name = ?", (test_name,)).fetchone()[0])
            assert cnt >= 1
            tr = calc_trace.resolve_trace(conn, ref="forecast_factor:all:main")
            assert tr["node_type"] == "forecast_factor"
    finally:
        with connection.db_session() as conn:
            conn.execute("DELETE FROM factor_contributions WHERE factor_name = ?", (test_name,))
            conn.execute("DELETE FROM factor_definitions WHERE factor_name = ?", (test_name,))
            conn.execute("DELETE FROM factor_pool WHERE factor_name = ?", (test_name,))
            conn.execute("DELETE FROM factor_category_scores WHERE factor_name = ?", (test_name,))
            conn.execute("DELETE FROM plan_branches WHERE title LIKE ?", (f"%{test_name}%",))


def test_ac15_event_calendar_crud_and_effective_constraints_sync():
    client = _client()
    # 1. 预置 7 大节日
    r_list = client.get("/api/v1/event-calendar")
    assert r_list.status_code == 200
    items = r_list.json()["data"]["items"]
    names = {i["event_name"] for i in items}
    assert {"春节", "中秋", "端午", "618", "双11", "元旦", "国庆"}.issubset(names)

    # 2. 新增 & 删除自有事件
    r_add = client.post(
        "/api/v1/event-calendar",
        json={"event_name": "鼎峰经销商订货会_TMP", "event_type": "custom", "start_date": "2027-04-10", "end_date": "2027-04-12", "uplift_pct": 25.0, "lead_weeks": 3, "tail_weeks": 1},
    )
    assert r_add.status_code == 200, r_add.text
    eid = r_add.json()["data"]["event_id"]

    r_del = client.delete(f"/api/v1/event-calendar/{eid}")
    assert r_del.status_code == 200, r_del.text

    # 3. 修改春节 uplift_pct 后联动 k_event
    cny = next(i for i in items if i["event_name"] == "春节")
    old_uplift = float(cny["uplift_pct"])
    try:
        r_upd = client.put(
            f"/api/v1/event-calendar/{cny['event_id']}",
            json={**cny, "uplift_pct": 30.0},
        )
        assert r_upd.status_code == 200
        with connection.db_session() as conn:
            k_ev, matched = safety_stock_engine.compute_event_multiplier(conn, "2027-01-25", "礼盒")
            assert k_ev >= 1.30 and "春节" in matched
    finally:
        client.put(f"/api/v1/event-calendar/{cny['event_id']}", json={**cny, "uplift_pct": old_uplift})

    # 4. effective_constraints 同步 APS 班次与换线
    with connection.db_session() as conn:
        ec = feature_registry.get_effective_constraints(conn)
        assert ec["shift"]["hours_per_day"] == 12.0
        assert ec["freeze_zone"]["freeze_days"] >= 0
    r_aps = client.get("/api/v1/aps/overview")
    assert r_aps.status_code == 200
    assert "effective_constraints" in r_aps.json()["data"]


def test_ac18_one_screen_5_domains_save_and_restore_defaults():
    client = _client()
    r = client.get("/api/v1/config/one-screen")
    assert r.status_code == 200, r.text
    cfg = r.json()["data"]
    domains = cfg["domains"]
    assert len(domains) == 5
    for d in domains:
        assert 1 <= len(d["cards"]) <= 6, f"域 {d['domain_id']} 卡片数超出单屏上限: {len(d['cards'])}"
    assert "pack_blueprint" in cfg and "objects" in cfg["pack_blueprint"]

    # 试算分支（不直接改主配置）
    r_prev = client.post(
        "/api/v1/config/one-screen/save",
        json={"card_id": "peak_prebuild", "updates": {"peak_prebuild_weeks": 8}, "preview_branch": True},
    )
    assert r_prev.status_code == 200
    assert r_prev.json()["data"]["preview_branch"] is True

    # 恢复默认
    r_res = client.post("/api/v1/config/one-screen/restore-defaults", json={})
    assert r_res.status_code == 200
    assert r_res.json()["data"]["restored"] is True
    with connection.db_session() as conn:
        conn.execute("DELETE FROM plan_branches WHERE kind = 'config_change_preview'")
