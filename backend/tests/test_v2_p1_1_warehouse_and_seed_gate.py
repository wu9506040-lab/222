"""P1-1 守卫：warehouse_client 双模适配层 + seed_state 在 doris 模式硬阻断 7 个老演示种子脚本。"""
from __future__ import annotations

import sqlite3
from datetime import date
from pathlib import Path

import pytest

from backend.app.config import get_settings
from backend.app.db import seed_state, warehouse_client
from backend.app.db.seed_state import DemoSeedBlockedError


@pytest.fixture(autouse=True)
def _clean_warehouse_cache():
    warehouse_client.reset_warehouse_client_cache()
    yield
    warehouse_client.reset_warehouse_client_cache()


def test_config_data_source_modes_and_doris_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SCM_DATA_SOURCE", raising=False)
    monkeypatch.delenv("SCM_ALLOW_DEMO_SEED", raising=False)
    s = get_settings()
    assert s.scm_data_source == "local"
    assert s.scm_allow_demo_seed is False
    assert s.doris_host == "127.0.0.1" and s.doris_port == 9030 and s.doris_database == "scm_dw"

    monkeypatch.setenv("SCM_DATA_SOURCE", "DORIS")
    monkeypatch.setenv("SCM_ALLOW_DEMO_SEED", "true")
    monkeypatch.setenv("DORIS_HOST", "10.0.0.9")
    monkeypatch.setenv("DORIS_PORT", "19030")
    monkeypatch.setenv("DORIS_USER", "scm_ro")
    monkeypatch.setenv("DORIS_PASSWORD", "secret")
    monkeypatch.setenv("DORIS_DATABASE", "scm_dw_test")
    s2 = get_settings()
    assert s2.scm_data_source == "doris"
    assert s2.scm_allow_demo_seed is True
    assert (s2.doris_host, s2.doris_port, s2.doris_user, s2.doris_password, s2.doris_database) == (
        "10.0.0.9",
        19030,
        "scm_ro",
        "secret",
        "scm_dw_test",
    )
    cfg = warehouse_client.DorisConfig.from_settings(s2)
    assert cfg.host == "10.0.0.9" and cfg.port == 19030 and cfg.database == "scm_dw_test"

    monkeypatch.setenv("SCM_DATA_SOURCE", "mysql")
    with pytest.raises(ValueError, match="SCM_DATA_SOURCE"):
        get_settings()


def test_seed_gate_blocks_doris_even_when_allow_flag_true(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SCM_DATA_SOURCE", "doris")
    monkeypatch.setenv("SCM_ALLOW_DEMO_SEED", "true")
    assert seed_state.is_doris_mode() is True
    assert seed_state.demo_seed_allowed() is False
    status = seed_state.seed_gate_status()
    assert status["data_source"] == "doris"
    assert status["demo_seed_allowed"] is False
    assert len(status["blocked_demo_seed_scripts"]) == 7
    assert "backend/app/db/seed_state.py" in status["blocked_demo_seed_scripts"]
    for script in (
        "backend/app/services/food_factory_seed.py",
        "backend/app/db/wave4a_seed.py",
        "backend/app/services/sop_inventory_seed.py",
        "backend/app/db/wave4b_seed.py",
        "backend/app/services/consensus_commercial_seed.py",
        "backend/app/db/wave4c_seed.py",
    ):
        assert script in status["blocked_demo_seed_scripts"]

    with pytest.raises(DemoSeedBlockedError, match="SCM_DATA_SOURCE=doris"):
        seed_state.assert_demo_seed_allowed("unit.operation")
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    try:
        with pytest.raises(DemoSeedBlockedError):
            seed_state.ensure_seed_state_table(conn)
        with pytest.raises(DemoSeedBlockedError):
            seed_state.set_seed_state(conn, "demo_pack", "v15.3")
        assert seed_state.get_seed_state(conn, "demo_pack") is None
        with pytest.raises(DemoSeedBlockedError):
            seed_state.clear_seed_state(conn)
        assert conn.execute("SELECT COUNT(*) FROM sqlite_master WHERE name='seed_state'").fetchone()[0] == 0
    finally:
        conn.close()


def test_seed_gate_local_requires_explicit_allow_flag(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SCM_DATA_SOURCE", "local")
    monkeypatch.delenv("SCM_ALLOW_DEMO_SEED", raising=False)
    assert seed_state.demo_seed_allowed() is False
    with pytest.raises(DemoSeedBlockedError, match="SCM_ALLOW_DEMO_SEED=true"):
        seed_state.assert_demo_seed_allowed("unit.local_no_flag")

    monkeypatch.setenv("SCM_ALLOW_DEMO_SEED", "false")
    with pytest.raises(DemoSeedBlockedError):
        seed_state.assert_demo_seed_allowed("unit.local_flag_false")

    monkeypatch.setenv("SCM_ALLOW_DEMO_SEED", "true")
    assert seed_state.demo_seed_allowed() is True
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    try:
        seed_state.ensure_seed_state_table(conn)
        seed_state.set_seed_state(conn, "demo_pack", "v15.3", notes="p1 test")
        assert seed_state.get_seed_state(conn, "demo_pack")["version"] == "v15.3"
        seed_state.clear_seed_state(conn, "demo_pack")
        assert seed_state.get_seed_state(conn, "demo_pack") is None
    finally:
        conn.close()


def test_all_seven_legacy_seed_entrypoints_hard_blocked_in_doris(monkeypatch: pytest.MonkeyPatch) -> None:
    from backend.app.db import wave4a_seed, wave4b_seed, wave4c_seed
    from backend.app.services import (
        consensus_commercial_seed,
        demo_pack,
        food_factory_seed,
        sop_inventory_seed,
    )

    monkeypatch.setenv("SCM_DATA_SOURCE", "doris")
    monkeypatch.setenv("SCM_ALLOW_DEMO_SEED", "true")
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    try:
        calls = [
            lambda: demo_pack.install_demo_pack(conn),
            lambda: demo_pack.uninstall_demo_pack(conn),
            lambda: demo_pack.ensure_demo_post_migration_backfills(conn),
            lambda: food_factory_seed.ensure_v11_food_factory_foundation(conn),
            lambda: food_factory_seed.build_aps_w2_seed_orders(date(2027, 1, 4)),
            lambda: food_factory_seed.build_aps_default_downtime_event("2027-01-04"),
            lambda: food_factory_seed.get_demo_warehouse_plan_specs("SKU-1002", 0),
            lambda: wave4a_seed.ensure_wave4a_demo_seeded(conn),
            lambda: wave4a_seed.insert_sales_order_line_record(
                conn,
                order_id="SO-TEST",
                customer="C",
                channel="CH",
                sku_id="SKU-1002",
                sku_name="demo",
                qty=1.0,
                unit="箱",
                order_date="2027-01-04",
                due_date="2027-01-05",
                priority="高",
                notes="",
                header_id="H-1",
            ),
            lambda: wave4a_seed.update_sales_order_shipment_record(
                conn, order_id="SO-TEST", shipped_qty=1.0, shipped_at="2027-01-05", status="已发货"
            ),
            lambda: sop_inventory_seed.ensure_inventory_health_seeded(conn, force_demo_seed=True),
            lambda: wave4b_seed.ensure_wave4b_demo_seeded(conn),
            lambda: consensus_commercial_seed.ensure_commercial_seed(conn, force_demo_seed=True),
            lambda: wave4c_seed.ensure_wave4c_demo_seeded(conn),
        ]
        for fn in calls:
            with pytest.raises(DemoSeedBlockedError, match="SCM_DATA_SOURCE=doris"):
                fn()
    finally:
        conn.close()


def test_warehouse_local_mode_reads_golden_fixtures_readonly(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SCM_DATA_SOURCE", "local")
    client = warehouse_client.get_warehouse_client()
    assert client.mode == "local"
    assert client.read_only is True
    assert client.ping() is True

    items = client.table("dwd_scm_item_master", tenant_id="T_GD01", order_by="item_code")
    assert len(items) == 10
    assert [r["item_code"] for r in items][:2] == ["FG-MTO-01", "FG-MTO-02"]
    assert len(client.table("dwd_scm_item_master", tenant_id="T_GD01", filters={"item_type": "FG"})) == 6
    assert len(client.query("SELECT * FROM dwd_scm_sales_order WHERE tenant_id = ?", ("T_GD01",), tenant_id="T_GD01")) == 10
    assert len(client.query("SELECT * FROM dwd_scm_bom_routing WHERE tenant_id = %s", ("T_GD01",), tenant_id="T_GD01")) == 33
    rm01 = client.fetch_one(
        "SELECT usable_available_qty, total_on_hand_qty FROM dws_scm_inventory_available WHERE tenant_id = ? AND item_code = ?",
        ("T_GD01", "RM-01"),
        tenant_id="T_GD01",
    )
    assert rm01 and rm01["usable_available_qty"] == 2600 and rm01["total_on_hand_qty"] == 2600
    assert client.scalar("SELECT COUNT(*) AS c FROM dws_scm_line_capacity_daily WHERE tenant_id = ?", ("T_GD01",), tenant_id="T_GD01") == 42
    with pytest.raises(warehouse_client.WarehouseObjectUnavailableError):
        client.table("v_sem_net_requirement_input", tenant_id="T_GD01")


def test_warehouse_readonly_tenant_and_allowlist_guards(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SCM_DATA_SOURCE", "local")
    client = warehouse_client.get_warehouse_client()

    for bad_sql in (
        "DELETE FROM dwd_scm_item_master WHERE tenant_id = ?",
        "UPDATE dwd_scm_item_master SET item_name = 'x' WHERE tenant_id = ?",
        "INSERT INTO dwd_scm_item_master (tenant_id) VALUES (?)",
        "DROP TABLE dwd_scm_item_master",
        "CREATE TABLE x (a TEXT)",
        "SELECT * FROM dwd_scm_item_master WHERE tenant_id = ?; DROP TABLE dwd_scm_item_master",
        "SELECT * FROM dwd_scm_item_master WHERE tenant_id = ? INTO OUTFILE '/tmp/x'",
    ):
        with pytest.raises(warehouse_client.WarehouseWriteBlockedError):
            client.query(bad_sql, ("T_GD01",), tenant_id="T_GD01")

    with pytest.raises(warehouse_client.WarehouseWriteBlockedError):
        client.execute("DELETE FROM dwd_scm_item_master WHERE tenant_id = ?", ("T_GD01",))
    with pytest.raises(warehouse_client.WarehouseTenantRequiredError):
        client.query("SELECT * FROM dwd_scm_item_master WHERE tenant_id = ?", ("T_GD01",))
    with pytest.raises(warehouse_client.WarehouseTenantRequiredError):
        client.query("SELECT * FROM dwd_scm_item_master", ("T_GD01",), tenant_id="T_GD01")
    with pytest.raises(warehouse_client.WarehouseTenantRequiredError):
        client.query("SELECT * FROM dwd_scm_item_master WHERE tenant_id = 'T_GD01'", (), tenant_id="T_OTHER")
    with pytest.raises(warehouse_client.WarehouseObjectNotAllowedError):
        client.query("SELECT * FROM skus WHERE tenant_id = ?", ("T_GD01",), tenant_id="T_GD01")
    with pytest.raises(warehouse_client.WarehouseObjectNotAllowedError):
        client.table("skus", tenant_id="T_GD01")
    with pytest.raises(warehouse_client.WarehouseQueryError):
        client.table("dwd_scm_item_master", tenant_id="T_GD01", filters={"bad col": "x"})
    with pytest.raises(warehouse_client.WarehouseQueryError):
        client.table("dwd_scm_item_master", tenant_id="T_GD01", order_by="item_code; DROP TABLE x")


def test_warehouse_doris_mode_translates_placeholders_and_uses_dict_rows(monkeypatch: pytest.MonkeyPatch) -> None:
    import pymysql

    captured: dict[str, object] = {}

    class _FakeCursor:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def execute(self, sql, params=None):
            captured["sql"] = sql
            captured["params"] = params

        def fetchall(self):
            return [{"item_code": "FG-MTS-01", "item_type": "FG"}]

        def fetchone(self):
            return {"ok": 1}

    class _FakeConn:
        def cursor(self):
            return _FakeCursor()

        def close(self):
            captured["closed"] = True

    def _fake_connect(**kwargs):
        captured["connect_kwargs"] = kwargs
        return _FakeConn()

    monkeypatch.setenv("SCM_DATA_SOURCE", "doris")
    monkeypatch.setattr(pymysql, "connect", _fake_connect)
    client = warehouse_client.get_warehouse_client()
    rows = client.query(
        "SELECT item_code, item_type FROM dwd_scm_item_master WHERE tenant_id = ? AND item_type = ?",
        ("T_GD01", "FG"),
        tenant_id="T_GD01",
    )
    assert rows == [{"item_code": "FG-MTS-01", "item_type": "FG"}]
    assert captured["sql"] == "SELECT item_code, item_type FROM dwd_scm_item_master WHERE tenant_id = %s AND item_type = %s"
    assert captured["params"] == ("T_GD01", "FG")
    assert captured["closed"] is True
    assert client.ping() is True


def test_warehouse_doris_mode_never_falls_back_to_local(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SCM_DATA_SOURCE", "doris")
    client = warehouse_client.get_warehouse_client()
    assert client.mode == "doris"
    assert client.read_only is True
    assert isinstance(client._backend, warehouse_client._DorisBackend)

    def _boom():
        raise warehouse_client.WarehouseConnectionError("doris down: no local fallback allowed")

    monkeypatch.setattr(client._backend, "_connect", _boom)
    with pytest.raises(warehouse_client.WarehouseConnectionError, match="no local fallback"):
        client.table("dwd_scm_item_master", tenant_id="T_GD01")
    with pytest.raises(warehouse_client.WarehouseConnectionError, match="no local fallback"):
        client.ping()
    with pytest.raises(warehouse_client.WarehouseWriteBlockedError):
        client.query("DELETE FROM dwd_scm_item_master WHERE tenant_id = ?", ("T_GD01",), tenant_id="T_GD01")
