"""Wave 2C 门禁测试：A10–A13, A25–A27, A30（实绩状态与模板目录、坏 CSV 快速定位、周期复盘导出、KPI 构成对账与快照历史、排产就绪阻断、老板汇报与限期只读分享链接）。"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from backend.app.db import security
from backend.app.db.connection import db_session, init_db
from backend.app.main import app
from backend.app.services import config_center, core_loop, onboarding_wizard, planning_policy, review_and_readiness


def _setup_db(tmp_path: Path) -> Path:
    db_path = tmp_path / "wave2c.db"
    init_db(db_path)
    with db_session(db_path) as conn:
        core_loop.ensure_v8_schema(conn)
        config_center.ensure_config_center_schema(conn)
        planning_policy.ensure_planning_policy_seeded(conn)
        conn.execute(
            "INSERT OR REPLACE INTO enterprise_config (id, enterprise_name, as_of_date, active_version) VALUES (1, '测试制造公司', '2026-12-07', 'v1.0')"
        )
        conn.execute(
            "INSERT OR REPLACE INTO production_lines (line_code, line_name, factory_code, category, net_rate, hours_per_day, workdays_per_wk) VALUES ('LN-A', '测试线A', 'FA', '通用', 100, 12, 6)"
        )
        conn.execute(
            "INSERT OR REPLACE INTO skus (sku_id, sku_name, category, main_line, factory_code, unit_price, unit_cost) VALUES ('ITEM-1', '测试产品1', '通用', 'LN-A', 'FA', 50, 30)"
        )
        conn.execute(
            "INSERT OR REPLACE INTO skus (sku_id, sku_name, category, main_line, factory_code, unit_price, unit_cost) VALUES ('ITEM-2', '测试产品2', '通用', 'LN-A', 'FA', 60, 35)"
        )
        conn.execute(
            "INSERT INTO sales_history (sku_id, week_start, week_end, actual_qty, channel, is_duplicate) VALUES ('ITEM-1', '2026-11-02', '2026-11-08', 120, '直营', '否')"
        )
        conn.execute(
            "INSERT INTO sales_history (sku_id, week_start, week_end, actual_qty, channel, is_duplicate) VALUES ('ITEM-2', '2026-11-02', '2026-11-08', 80, '直营', '否')"
        )
        conn.execute(
            "INSERT INTO forecast_baseline (version, sku_id, week_start, week_end, month_key, baseline_qty) VALUES ('v1.0', 'ITEM-1', '2026-11-02', '2026-11-08', '2026-11', 100)"
        )
        conn.execute(
            "INSERT INTO forecast_baseline (version, sku_id, week_start, week_end, month_key, baseline_qty) VALUES ('v1.0', 'ITEM-2', '2026-11-02', '2026-11-08', '2026-11', 100)"
        )
        conn.execute(
            "INSERT OR REPLACE INTO finished_goods_inventory (sku_id, sku_name, on_hand, safety_stock) VALUES ('ITEM-1', '测试产品1', 300, 100)"
        )
        conn.execute(
            "INSERT OR REPLACE INTO active_aps_schedule (mo_id, sku_id, sku_name, line_code, factory_code, plan_qty, due_date, end_date, on_time) VALUES ('MO-1', 'ITEM-1', '测试产品1', 'LN-A', 'FA', 100, '2026-12-10', '2026-12-09', 1)"
        )
        conn.execute(
            "INSERT OR REPLACE INTO active_aps_schedule (mo_id, sku_id, sku_name, line_code, factory_code, plan_qty, due_date, end_date, on_time) VALUES ('MO-2', 'ITEM-2', '测试产品2', 'LN-A', 'FA', 100, '2026-12-10', '2026-12-12', 0)"
        )
    return db_path


def test_wave2c_actuals_catalog_templates_and_bad_csv_validation(tmp_path: Path) -> None:
    db_path = _setup_db(tmp_path)
    with db_session(db_path) as conn:
        st = review_and_readiness.get_actuals_feed_status(conn)
        assert len(st["feeds"]) == 4
        assert st["as_of_date"] == "2026-12-07"

    cat = review_and_readiness.get_ingestion_catalog()
    assert cat["total"] >= 5
    tpl = review_and_readiness.build_table_template_csv("sales_history")
    assert tpl.startswith("\ufeffsku_id,week_start,actual_qty")

    # 坏 CSV 立即报错指出坏行坏列，不卡死
    bad_csv = "sku_id,week_start,actual_qty\nITEM-1,bad-date,-5\nITEM-2,2026-11-09,abc\n".encode("utf-8")
    res_bad = review_and_readiness.validate_csv_upload("bad.csv", bad_csv, "sales_history")
    assert res_bad["valid"] is False
    assert res_bad["error_rows"] == 2
    assert any(e["column"] == "week_start" and e["row_no"] == 2 for e in res_bad["errors"])
    assert any(e["column"] == "actual_qty" and e["row_no"] == 3 for e in res_bad["errors"])

    # 合法 CSV 校验通过
    good_csv = "sku_id,week_start,actual_qty\nITEM-1,2026-12-14,150\n".encode("utf-8")
    res_good = review_and_readiness.validate_csv_upload("good.csv", good_csv, "sales_history")
    assert res_good["valid"] is True and res_good["valid_rows"] == 1


def test_wave2c_periodic_review_and_kpi_constituent_reconciliation(tmp_path: Path) -> None:
    db_path = _setup_db(tmp_path)
    with db_session(db_path) as conn:
        rev = review_and_readiness.get_periodic_review(conn, period_type="month", period_key="2026-11")
        assert rev["summary"]["plan_total"] == 200.0
        assert rev["summary"]["actual_total"] == 200.0
        assert rev["summary"]["attainment_pct"] == 100.0
        assert rev["summary"]["wape_pct"] == 20.0

        csv_body, _, fname = review_and_readiness.export_periodic_review(conn, period_type="month", period_key="2026-11", fmt="csv")
        assert fname.endswith(".csv") and "ITEM-1" in csv_body
        html_body, _, hname = review_and_readiness.export_periodic_review(conn, period_type="month", period_key="2026-11", fmt="html")
        assert hname.endswith(".html") and "2026-11" in html_body

        # A13: KPI 构成合计严格等于卡面值 + 快照历史
        otd = review_and_readiness.get_kpi_breakdown_and_history(conn, kpi_key="otd")
        assert otd["headline_value"] == 50.0
        assert sum(1 for c in otd["constituents"] if c["passed"]) == 1
        assert len(otd["constituents"]) == 2

        att = review_and_readiness.get_kpi_breakdown_and_history(conn, kpi_key="plan_attainment")
        assert att["headline_value"] == 100.0

        acc = review_and_readiness.get_kpi_breakdown_and_history(conn, kpi_key="forecast_accuracy")
        assert acc["headline_value"] == 80.0

        snap = review_and_readiness.record_kpi_snapshot(conn, factory="all", period_type="week")
        assert snap["otd_pct"] == 50.0


def test_wave2c_readiness_gate_and_executive_share_link_expiry(tmp_path: Path) -> None:
    db_path = _setup_db(tmp_path)
    with db_session(db_path) as conn:
        # 完整配置下排产就绪
        ok_gate = review_and_readiness.check_schedule_readiness(conn)
        assert ok_gate["ready"] is True and ok_gate["blocking_count"] == 0

        # A30: 有效分享链接与过期分享链接
        live = review_and_readiness.create_executive_share_link(
            conn,
            factory="all",
            ttl_minutes=60,
            actor="admin",
        )
        expired = review_and_readiness.create_executive_share_link(
            conn,
            factory="all",
            expires_at_override="2020-01-01 00:00:00",
            actor="admin",
        )
        row = conn.execute("SELECT user_id, username, role FROM local_users WHERE username = 'admin'").fetchone()
        if row is None:
            security.create_local_user(conn, username="admin", password="Password123", display_name="管理员", role="管理层", must_change_password=False)
            row = conn.execute("SELECT user_id, username, role FROM local_users WHERE username = 'admin'").fetchone()
        _, tv = security.get_user_token_version(conn, str(row["user_id"]))
        admin_tok = security.issue_session_token(str(row["user_id"]), str(row["username"]), str(row["role"]), token_version=tv)

        # 删除关键产线触发阻断
        conn.execute("DELETE FROM production_lines")
        blocked = review_and_readiness.check_schedule_readiness(conn)
        assert blocked["ready"] is False
        assert any(b["key"] == "production_lines" for b in blocked["blockers"])
        assert onboarding_wizard.get_onboarding_health_check(conn)["ready"] is False

    client = TestClient(app)
    with (
        patch("backend.app.config.get_settings") as mock_s,
        patch("backend.app.db.connection.get_settings") as mock_conn_s,
    ):
        mock_s.return_value.db_path = db_path
        mock_s.return_value.database_url = ""
        mock_s.return_value.platform_env = "development"
        mock_s.return_value.allow_demo_auth = False
        mock_conn_s.return_value = mock_s.return_value

        # 未登录访问有效分享链接 -> 200
        r_live = client.get(f"/api/v1/executive/share/{live['token']}")
        assert r_live.status_code == 200

        # 访问已过期分享链接 -> 410
        r_exp = client.get(f"/api/v1/executive/share/{expired['token']}")
        assert r_exp.status_code == 410

        # 缺产线时调用 /aps/recompute -> 422 SCHEDULE_NOT_READY
        r_recomp = client.post(
            "/api/v1/aps/recompute",
            json={"factory": "all", "horizon_days": 14, "mode": "keep_locked"},
            headers={"X-Platform-Token": admin_tok},
        )
        assert r_recomp.status_code == 422
        assert r_recomp.json()["code"] == "SCHEDULE_NOT_READY"
