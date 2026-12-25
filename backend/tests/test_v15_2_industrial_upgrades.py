"""v15.2 工业级全栈升级回归测试：三层节拍联动、DDMRP 三色安全带、动态拆批/绿区吸收/跨线同工艺拼单、三级自治闭环、Page 8 一屏配置持久化。"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from backend.app.db import connection, security
from backend.app.db.migrations import ensure_v15_2_industrial_schema
from backend.app.main import app
from backend.app.services import (
    aps_smart_batching,
    autonomy_and_docs,
    capacity,
    cockpit,
    config_center,
    one_screen_config,
    safety_stock_engine,
)


def _client() -> TestClient:
    return TestClient(app, headers={"X-Platform-Token": security.issue_session_token("U-ADMIN", "admin", "管理层")})


def test_page8_one_screen_config_real_column_persistence():
    with connection.db_session() as conn:
        orig_sched = dict(conn.execute("SELECT * FROM auto_plan_schedule WHERE id = 1").fetchone())
        orig_auto = dict(conn.execute("SELECT * FROM autonomy_policy WHERE id = 1").fetchone())
        try:
            one_screen_config.save_one_screen_card(
                conn,
                card_id="auto_run_schedule",
                updates={"cadence": "weekdays", "run_time": "07:15", "is_enabled": True},
                actor="pytest",
            )
            one_screen_config.save_one_screen_card(
                conn,
                card_id="autonomy_mode_breaker",
                updates={"autonomy_mode": "exception_auto", "max_auto_merges_per_day": 8, "revert_window_hours": 72},
                actor="pytest",
            )
            one_screen_config.save_one_screen_card(
                conn,
                card_id="timeout_auto_merge",
                updates={"auto_merge_delay_minutes": 180, "auto_merge_clock_mode": "calendar_hours"},
                actor="pytest",
            )
            one_screen_config.save_one_screen_card(
                conn,
                card_id="safety_stock_sl",
                updates={"ddmrp_red_zone_ratio": 0.6},
                actor="pytest",
            )

            sched = dict(conn.execute("SELECT * FROM auto_plan_schedule WHERE id = 1").fetchone())
            apol = dict(conn.execute("SELECT * FROM autonomy_policy WHERE id = 1").fetchone())
            assert sched["cadence"] == "weekdays"
            assert sched["run_time"] == "07:15"
            assert apol["autonomy_mode"] == "exception_auto"
            assert int(apol["max_auto_merges_per_day"]) == 8
            assert int(apol["revert_window_hours"]) == 72
            assert int(apol["auto_merge_delay_minutes"]) == 180
            assert apol["auto_merge_clock_mode"] == "calendar_hours"

            cfg = one_screen_config.get_one_screen_config(conn)
            dom1 = next(d for d in cfg["domains"] if d["domain_id"] == "autonomy_schedule")
            card_sched = next(c for c in dom1["cards"] if c["card_id"] == "auto_run_schedule")
            assert "工作日" in card_sched["summary"]
            assert "07:15" in card_sched["summary"]
            card_mode = next(c for c in dom1["cards"] if c["card_id"] == "autonomy_mode_breaker")
            assert "L2 例外自动合并" in card_mode["summary"]
        finally:
            conn.execute(
                "UPDATE auto_plan_schedule SET cadence=?, run_time=?, is_enabled=?, next_run_at=? WHERE id = 1",
                (orig_sched["cadence"], orig_sched["run_time"], orig_sched["is_enabled"], orig_sched["next_run_at"]),
            )
            conn.execute(
                """UPDATE autonomy_policy
                   SET autonomy_mode=?, max_auto_merges_per_day=?, revert_window_hours=?,
                       auto_merge_delay_minutes=?, auto_merge_clock_mode=?
                   WHERE id = 1""",
                (
                    orig_auto["autonomy_mode"],
                    orig_auto["max_auto_merges_per_day"],
                    orig_auto["revert_window_hours"],
                    orig_auto["auto_merge_delay_minutes"],
                    orig_auto["auto_merge_clock_mode"],
                ),
            )
            one_screen_config.save_one_screen_card(
                conn, card_id="safety_stock_sl", updates={"ddmrp_red_zone_ratio": 0.55}, actor="pytest"
            )


def test_3tier_process_rate_cascade_lifts_capacity():
    with connection.db_session() as conn:
        ensure_v15_2_industrial_schema(conn)
        proc = conn.execute("SELECT * FROM processes WHERE process_code = 'PROC-NUT'").fetchone()
        assert proc is not None
        orig_base = float(proc["default_rate"])
        orig_eff = float(proc["process_eff_factor"] or 1.0)
        before_rates = [
            dict(r)
            for r in conn.execute(
                "SELECT sku_id, line_code, net_rate, manual_rate_override FROM sku_line_rates WHERE process_code = 'PROC-NUT'"
            ).fetchall()
        ]
        assert len(before_rates) > 0
        before_lines = [
            dict(r) for r in conn.execute("SELECT line_code, net_rate, std_rate FROM production_lines WHERE category = ?", (proc["category"],)).fetchall()
        ]
        try:
            # 记录提升前产能工时
            sample_sku = before_rates[0]["sku_id"]
            dem = [{"sku_id": sample_sku, "week_start": "2026-12-07", "qty": 10000.0}]
            cap_before = capacity.compute_capacity(conn, dem)
            hrs_before = float(cap_before["aggregate"]["demand_hours"])

            res = config_center.update_process_efficiency(
                conn,
                process_code="PROC-NUT",
                process_eff_factor=round(orig_eff * 1.15, 4),
                actor="pytest",
            )
            assert res["updated_sku_line_count"] >= 1
            assert abs(res["rate_delta_pct"] - 15.0) < 0.5

            cap_after = capacity.compute_capacity(conn, dem)
            hrs_after = float(cap_after["aggregate"]["demand_hours"])
            assert hrs_after < hrs_before * 0.92
        finally:
            conn.execute(
                "UPDATE processes SET default_rate = ?, process_eff_factor = ? WHERE process_code = 'PROC-NUT'",
                (orig_base, orig_eff),
            )
            for br in before_rates:
                conn.execute(
                    "UPDATE sku_line_rates SET net_rate = ? WHERE sku_id = ? AND line_code = ?",
                    (br["net_rate"], br["sku_id"], br["line_code"]),
                )
            for bl in before_lines:
                conn.execute(
                    "UPDATE production_lines SET net_rate = ?, std_rate = ? WHERE line_code = ?",
                    (bl["net_rate"], bl["std_rate"], bl["line_code"]),
                )


def test_ddmrp_3zone_band_and_cockpit_series():
    with connection.db_session() as conn:
        safety_stock_engine.recompute_all(conn, factory="all", horizon_weeks=8, via_branch=False, actor="pytest")
        rows = conn.execute(
            "SELECT safety_stock_qty, red_min_qty, yellow_reorder_qty, green_max_qty FROM safety_stock_schedules LIMIT 50"
        ).fetchall()
        assert len(rows) > 0
        for r in rows:
            assert float(r["red_min_qty"]) <= float(r["yellow_reorder_qty"]) <= float(r["green_max_qty"])
            assert float(r["yellow_reorder_qty"]) == pytest.approx(float(r["safety_stock_qty"]), abs=0.2)

        bands = safety_stock_engine.get_sku_ddmrp_bands(conn, factory="all")
        assert len(bands) > 0
        sample = next(iter(bands.values()))
        assert sample["zone"] in ("red", "yellow", "green")

        ov = cockpit.get_cockpit_overview(conn, factory="all", horizon_weeks=12)
        inv = ov.get("inventory_trend") or []
        assert len(inv) > 0
        for pt in inv:
            assert "ss_red_min" in pt and "ss_yellow_trigger" in pt and "ss_green_max" in pt
            assert float(pt["ss_red_min"]) <= float(pt["ss_yellow_trigger"]) <= float(pt["ss_green_max"])


def test_dynamic_lot_split_green_absorption_and_campaign():
    with connection.db_session() as conn:
        ensure_v15_2_industrial_schema(conn)
        sku_row = conn.execute("SELECT sku_id, sku_name, main_line, category FROM skus WHERE status != '停产' LIMIT 1").fetchone()
        assert sku_row is not None
        sid = str(sku_row["sku_id"])
        lc = str(sku_row["main_line"])
        line_row = conn.execute("SELECT * FROM production_lines WHERE line_code = ?", (lc,)).fetchone()
        assert line_row is not None
        hpd = max(8.0, float(line_row["hours_per_day"] or 12.0))
        rate = max(10.0, float(line_row["net_rate"] or 100.0))
        daily_cap = (int((rate * hpd) // 50) * 50) or 1000

        # Case 1: daily_cap + 100 remainder (< min_split 200) -> green absorption (or merge into campaign)
        synthetic_wos = [
            {
                "mo_id": "MO-SYN-ABSORB",
                "sku_id": sid,
                "sku_name": str(sku_row["sku_name"]),
                "category": str(sku_row["category"]),
                "line_code": lc,
                "line_name": str(line_row["line_name"]),
                "net_rate": rate,
                "plan_qty": float(daily_cap + 100),
                "due_date": "2026-12-15",
                "is_frozen": 0,
                "is_locked": 0,
                "kitting_status": "齐套",
                "parent_mo_id": "",
                "pallet_qty": 50,
            },
            # Case 2: daily_cap + 350 remainder (>= min_split 200) -> dynamic lot split
            {
                "mo_id": "MO-SYN-SPLIT",
                "sku_id": sid,
                "sku_name": str(sku_row["sku_name"]),
                "category": str(sku_row["category"]),
                "line_code": lc,
                "line_name": str(line_row["line_name"]),
                "net_rate": rate,
                "plan_qty": float(daily_cap + 350),
                "due_date": "2026-12-16",
                "is_frozen": 0,
                "is_locked": 0,
                "kitting_status": "齐套",
                "parent_mo_id": "",
                "pallet_qty": 50,
            },
        ]
        res = aps_smart_batching.evaluate_smart_batching(
            conn,
            factory="all",
            horizon_days=14,
            work_orders=synthetic_wos,
            lines={lc: dict(line_row)},
        )
        split_ids = {x["mo_id"] for x in res["lot_splits"]}
        absorb_ids = {x["mo_id"] for x in res["buffer_absorptions"]}
        assert "MO-SYN-SPLIT" in split_ids
        assert ("MO-SYN-ABSORB" in absorb_ids) or ("MO-SYN-ABSORB" in split_ids)


def test_autonomy_3zone_summary_and_green_sweep():
    client = _client()
    r1 = client.get("/api/v1/autonomy/zone-summary")
    assert r1.status_code == 200, r1.text
    d1 = r1.json()["data"]
    assert "green" in d1 and "yellow" in d1 and "red" in d1
    assert "today_count" in d1["green"]
    assert "pending_count" in d1["yellow"]
    assert "alert_count" in d1["red"]

    r2 = client.post("/api/v1/autonomy/run-green-sweep", json={"factory": "all", "actor": "pytest"})
    assert r2.status_code == 200, r2.text
    d2 = r2.json()["data"]
    assert "message" in d2 and "executed_count" in d2
