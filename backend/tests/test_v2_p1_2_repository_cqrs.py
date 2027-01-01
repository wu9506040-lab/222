"""P1-2 守卫：7 个 Repository 的只读事实查询切至 warehouse_client（doris | local）。"""
from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from backend.app.db import warehouse_client
from backend.app.db.repositories import (
    capacity_repo,
    demand_forecast_repo,
    inventory_repo,
    master_repo,
    mfg_engineering_repo,
    sku_repo,
    work_order_repo,
)


@pytest.fixture(autouse=True)
def _reset(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("SCM_DATA_SOURCE", "local")
    warehouse_client.reset_warehouse_client_cache()
    yield
    warehouse_client.reset_warehouse_client_cache()


def test_seven_repositories_source_declare_warehouse_client_cqrs() -> None:
    repo_dir = Path(__file__).resolve().parents[1] / "app" / "db" / "repositories"
    for name in (
        "sku_repo.py",
        "inventory_repo.py",
        "mfg_engineering_repo.py",
        "master_repo.py",
        "capacity_repo.py",
        "demand_forecast_repo.py",
        "work_order_repo.py",
    ):
        text = (repo_dir / name).read_text(encoding="utf-8")
        assert "warehouse_client" in text, f"{name} 未接入 warehouse_client"
        assert "SCM v2 CQRS 只读查询（P1-2）" in text, f"{name} 缺少 v2 只读查询区"


def test_sku_and_master_repo_read_golden_items_locally() -> None:
    items = sku_repo.list_warehouse_items("T_GD01")
    assert len(items) == 10
    assert {r["item_code"] for r in items} >= {"FG-MTS-01", "FG-MTO-01", "RM-01"}
    fg = sku_repo.list_warehouse_items("T_GD01", item_type="FG")
    assert len(fg) == 6
    assert sku_repo.get_warehouse_item("T_GD01", "FG-MTS-01")["safety_stock_qty"] == 120.0
    assert sku_repo.warehouse_item_exists("T_GD01", "RM-04") is True
    assert sku_repo.warehouse_item_exists("T_GD01", "NOT-EXIST") is False

    skus = master_repo.list_warehouse_skus("T_GD01", item_type="FG")
    assert len(skus) == 6 and all(r["sku_id"] == r["item_code"] for r in skus)
    assert master_repo.get_warehouse_sku("T_GD01", "FG-MTO-02")["sku_name"]
    assert master_repo.list_factories_from_warehouse("T_GD01") == ["FAC01"]
    assert master_repo.list_warehouses_from_warehouse("T_GD01") == ["WH-FG", "WH-RM"]

    with pytest.raises(warehouse_client.WarehouseTenantRequiredError):
        sku_repo.list_warehouse_items("")


def test_inventory_repo_reads_inventory_batch_and_transit_from_warehouse() -> None:
    avail = inventory_repo.list_inventory_available_warehouse("T_GD01")
    assert len(avail) == 9
    rm01 = inventory_repo.list_inventory_available_warehouse("T_GD01", item_code="RM-01")[0]
    assert rm01["usable_available_qty"] == 2600.0 and rm01["in_transit_7d_qty"] == 8800.0
    assert inventory_repo.get_usable_inventory_qty("T_GD01", "RM-01") == 2600.0
    assert len(inventory_repo.list_inventory_batches_warehouse("T_GD01")) == 16
    assert len(inventory_repo.list_inventory_batches_warehouse("T_GD01", qc_status="REJECTED")) == 1
    transit = inventory_repo.list_supply_in_transit_warehouse("T_GD01", eta_to="2027-01-07")
    assert {r["supply_doc_no"] for r in transit} == {"PO-2601", "PO-2602", "PO-2606"}


def test_mfg_repo_bom_queries_and_control_plane_override() -> None:
    bom = mfg_engineering_repo.list_bom_routing_warehouse("T_GD01")
    assert len(bom) == 33
    assert len(mfg_engineering_repo.list_bom_routing_warehouse("T_GD01", line_code="LN-01")) > 0
    assert len(mfg_engineering_repo.list_bom_routing_warehouse("T_GD01", effective_on="2027-01-04")) == 33

    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    try:
        conn.execute(
            "CREATE TABLE cfg_control_plane_versions (id INTEGER PRIMARY KEY, tenant_id TEXT, config_domain TEXT, "
            "version_no INTEGER, status TEXT, effective_from TEXT, payload_json TEXT)"
        )
        conn.execute(
            "INSERT INTO cfg_control_plane_versions (tenant_id, config_domain, version_no, status, effective_from, payload_json) "
            "VALUES (?, 'CONSTRAINTS_5M1E', 1, 'ACTIVE', '2026-12-01', ?)",
            ("T_GD01", '{"routing_overrides":{"FG-MTS-01":{"std_changeover_minutes":99}}}'),
        )
        rows = mfg_engineering_repo.list_effective_bom_routing(conn, "T_GD01", effective_on="2027-01-04")
        target = [r for r in rows if r["parent_item_code"] == "FG-MTS-01"]
        assert target and all(r["std_changeover_minutes"] == 99 for r in target)
        assert all(r["control_plane_version"] == 1 for r in rows)
        other = [r for r in rows if r["parent_item_code"] != "FG-MTS-01"]
        assert other and all(r["control_plane_overridden"] is False for r in other)
    finally:
        conn.close()


def test_capacity_and_demand_forecast_repo_read_dws_dwd() -> None:
    cap = capacity_repo.list_capacity_daily_warehouse("T_GD01", line_code="LN-02")
    assert len(cap) == 14
    jan7 = capacity_repo.list_capacity_daily_warehouse("T_GD01", line_code="LN-02", date_from="2027-01-07", date_to="2027-01-08")
    assert [r["calendar_date"] for r in jan7] == ["2027-01-07", "2027-01-08"]
    base_events = capacity_repo.list_downtime_exceptions_warehouse("T_GD01")
    assert base_events == []

    ship = demand_forecast_repo.list_shipment_history_warehouse("T_GD01", item_code="FG-MTS-01")
    assert len(ship) == 30
    forecast = demand_forecast_repo.compute_mts_daily_forecast_warehouse("T_GD01")
    assert forecast == {"FG-MTS-01": 20.0, "FG-MTS-02": 15.0, "FG-MTS-03": 40.0, "FG-MTS-04": 25.0}


def test_work_order_repo_reads_sales_orders_and_master_control_plane_lines() -> None:
    orders = work_order_repo.list_sales_orders_warehouse("T_GD01")
    assert len(orders) == 10
    assert sum(float(r["open_qty"]) for r in orders) == 1475.0
    open_orders = work_order_repo.list_open_sales_orders_warehouse("T_GD01")
    assert len(open_orders) == 10
    one = work_order_repo.get_sales_order_warehouse("T_GD01", "SO-2609")
    assert len(one) == 1 and one[0]["order_status"] == "PARTIAL" and one[0]["open_qty"] == 60.0

    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    try:
        conn.execute(
            "CREATE TABLE cfg_control_plane_versions (id INTEGER PRIMARY KEY, tenant_id TEXT, config_domain TEXT, "
            "version_no INTEGER, status TEXT, effective_from TEXT, payload_json TEXT)"
        )
        conn.execute(
            "INSERT INTO cfg_control_plane_versions (tenant_id, config_domain, version_no, status, effective_from, payload_json) "
            "VALUES (?, 'LINES', 1, 'ACTIVE', '2026-12-01', ?)",
            ("T_GD01", '{"lines":[{"line_code":"LN-01","line_name":"一线","status":"ACTIVE"},{"line_code":"LN-02","line_name":"二线","status":"ACTIVE"}]}'),
        )
        lines = master_repo.list_production_lines_from_control_plane(conn, "T_GD01", factory_code="FAC01")
        assert [r["line_code"] for r in lines] == ["LN-01", "LN-02"]
        assert all(r["control_plane_version"] == 1 for r in lines)
        assert master_repo.list_production_lines_from_control_plane(conn, "T_OTHER") == []
    finally:
        conn.close()


def test_doris_mode_repository_reads_fail_loud_without_local_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SCM_DATA_SOURCE", "doris")
    warehouse_client.reset_warehouse_client_cache()

    def _boom():
        raise warehouse_client.WarehouseConnectionError("doris unavailable")

    monkeypatch.setattr(warehouse_client._DorisBackend, "_connect", lambda self: _boom())
    for fn in (
        lambda: sku_repo.list_warehouse_items("T_GD01"),
        lambda: inventory_repo.list_inventory_available_warehouse("T_GD01"),
        lambda: mfg_engineering_repo.list_bom_routing_warehouse("T_GD01"),
        lambda: master_repo.list_warehouse_skus("T_GD01"),
        lambda: capacity_repo.list_capacity_daily_warehouse("T_GD01"),
        lambda: demand_forecast_repo.list_shipment_history_warehouse("T_GD01"),
        lambda: work_order_repo.list_sales_orders_warehouse("T_GD01"),
    ):
        with pytest.raises(warehouse_client.WarehouseConnectionError, match="doris unavailable"):
            fn()
