"""Batch 3 · Wave 3A 门禁测试：F1–F7 假响应清零（安全库存联动与回执、夹逼显式提示、SOP/MPS 分支返回、MPS 快照非零、坏 CSV 明确报错）。"""

from __future__ import annotations

from pathlib import Path

from backend.app.db.connection import db_session, init_db
from backend.app.services import config_center, core_loop, importer, plan_branch, plan_versions, planning_policy


def _setup_db(tmp_path: Path) -> Path:
    db_path = tmp_path / "wave3a.db"
    init_db(db_path)
    with db_session(db_path) as conn:
        core_loop.ensure_v8_schema(conn)
        config_center.ensure_config_center_schema(conn)
        planning_policy.ensure_planning_policy_seeded(conn)
        conn.execute(
            "INSERT OR REPLACE INTO enterprise_config (id, enterprise_name, as_of_date, active_version) VALUES (1, '测试公司', '2026-12-07', 'v1.0')"
        )
        conn.execute(
            "INSERT OR REPLACE INTO production_lines (line_code, line_name, factory_code, category, net_rate, hours_per_day, workdays_per_wk) VALUES ('LN-1', '测试线', 'FA', '通用', 100, 12, 6)"
        )
        conn.execute(
            "INSERT OR REPLACE INTO skus (sku_id, sku_name, category, main_line, factory_code, unit_price, unit_cost) VALUES ('ITEM-A', '测试品A', '通用', 'LN-1', 'FA', 50, 30)"
        )
        conn.execute(
            "INSERT OR REPLACE INTO warehouse_sku_stock (warehouse_code, sku_id, on_hand, in_transit, safety_stock, avg_wk_demand) VALUES ('WH-1', 'ITEM-A', 100, 0, 70, 70)"
        )
        conn.execute(
            "INSERT OR REPLACE INTO finished_goods_inventory (sku_id, sku_name, on_hand, safety_stock, avg_wk_demand) VALUES ('ITEM-A', '测试品A', 100, 70, 70)"
        )
        conn.execute(
            "INSERT OR REPLACE INTO work_orders (mo_id, sku_id, sku_name, line_code, factory_code, plan_qty, plan_hours, due_date) VALUES ('MO-W3A-1', 'ITEM-A', '测试品A', 'LN-1', 'FA', 200, 2.0, '2026-12-10')"
        )
        conn.execute(
            "INSERT OR REPLACE INTO active_aps_schedule (mo_id, sku_id, sku_name, line_code, factory_code, plan_qty, due_date, end_date, on_time) VALUES ('MO-W3A-1', 'ITEM-A', '测试品A', 'LN-1', 'FA', 200, '2026-12-10', '2026-12-09', 1)"
        )
    return db_path


def test_wave3a_f1_safety_stock_linkage_and_f7_clamp_receipt(tmp_path: Path) -> None:
    db_path = _setup_db(tmp_path)
    with db_session(db_path) as conn:
        # F1: 7 -> 14 天立即联动库存表并返回非零 impact_receipt
        res = planning_policy.update_shared_policy(conn, patch={"default_safety_stock_days": 14}, actor="admin")
        rcpt = res["impact_receipt"]
        assert rcpt["default_safety_stock_days_before"] == 7.0
        assert rcpt["default_safety_stock_days_after"] == 14.0
        assert rcpt["safety_stock_after_cases"] > rcpt["safety_stock_before_cases"]
        wh_ss = float(conn.execute("SELECT safety_stock FROM warehouse_sku_stock WHERE sku_id = 'ITEM-A'").fetchone()["safety_stock"])
        fg_ss = float(conn.execute("SELECT safety_stock FROM finished_goods_inventory WHERE sku_id = 'ITEM-A'").fetchone()["safety_stock"])
        assert wh_ss == 140.0 and fg_ss == 140.0

        # F7: 冻结窗口 -5 不允许静默钳制，必须返回 clamped_fields 明确提示
        res_clamp = planning_policy.update_shared_policy(conn, patch={"freeze_days": -5}, actor="admin")
        clamps = res_clamp["clamped_fields"]
        assert any(c["key"] == "freeze_days" and c["requested"] == -5.0 and c["applied"] == 0 for c in clamps)


def test_wave3a_f3_f4_plan_branch_and_mps_snapshot_non_zero(tmp_path: Path) -> None:
    db_path = _setup_db(tmp_path)
    with db_session(db_path) as conn:
        br = plan_branch.create_and_compute(
            conn,
            kind="forecast_adjust",
            payload={"factory": "all", "delta_pct": 0},
            title="Wave3A MPS 分支测试",
            actor="admin",
        )
        assert br.get("branch_id")

        ver = plan_versions.publish_version(conn, domain="mps", version_tag="MPS-W3A", freeze=False, actor="admin")
        assert ver["kpi_summary"]["total_jobs"] >= 1
        assert ver["kpi_summary"]["otd_pct"] > 0.0


def test_wave3a_f6_bad_csv_raises_clear_error(tmp_path: Path) -> None:
    db_path = _setup_db(tmp_path)
    with db_session(db_path) as conn:
        bad_bytes = "col_a,col_b\n1,2\n".encode("utf-8")
        try:
            importer.import_uploaded_sales_file(conn, "bad_cols.csv", bad_bytes)
            assert False, "坏 CSV 必须抛 ValueError 明确报错"
        except ValueError as exc:
            assert "缺少必要列映射" in str(exc)
