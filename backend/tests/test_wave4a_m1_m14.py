"""Wave 4A (M1/M2/M5/M6/M7/M13/M14) permanent root-cause regression tests."""

from __future__ import annotations

import pytest

from backend.app.db.connection import db_session
from backend.app.services import aps, customer_po_trace, mfg_modeling


def test_m1_product_family_impact_split_and_repack() -> None:
    """M1: 产品族同源、母配方影响清单、族预测拆分与同族改包装转库存校验。"""
    with db_session() as conn:
        data = mfg_modeling.get_product_families(conn)
        assert len(data["families"]) >= 4
        fam = next((f for f in data["families"] if len(f["variants"]) >= 2), None)
        assert fam is not None

        imp = mfg_modeling.get_parent_recipe_impact(conn, family_id=fam["family_id"])
        assert imp["impacted_sku_count"] >= 2

        sp = mfg_modeling.split_family_forecast(conn, family_id=fam["family_id"], total_family_qty=4000.0, actor="pytest")
        assert sp["reconciled_sum"] == pytest.approx(4000.0, abs=0.5)
        assert len(sp["splits"]) == fam["variant_count"]

        # Cross-family repack must be rejected
        other_fam = next((f for f in data["families"] if f["family_id"] != fam["family_id"]), None)
        if other_fam and other_fam["variants"]:
            with pytest.raises(ValueError, match="跨产品族"):
                mfg_modeling.execute_repack_transfer(
                    conn,
                    family_id=fam["family_id"],
                    from_sku_id=fam["variants"][0]["sku_id"],
                    to_sku_id=other_fam["variants"][0]["sku_id"],
                    qty=10.0,
                    actor="pytest",
                )


def test_m2_sfg_inventory_upstream_orders_and_valid_v_groups() -> None:
    """M2: 半成品库存账、可排产前道工单、绑定前道产线与真 V 组分流 >= 2。"""
    with db_session() as conn:
        data = mfg_modeling.get_sfg_inventory_and_orders(conn)
        assert len(data["sfg_inventory"]) >= 3
        assert len(data["upstream_work_orders"]) >= 3
        for inv in data["sfg_inventory"]:
            assert inv["upstream_line_code"]
            assert inv["available_qty"] >= 0
        for vg in data["valid_v_groups"]:
            assert vg["downstream_fg_count"] >= 2


def test_m5_m6_m7_aps_enrichment_cip_oee_fefo() -> None:
    """M5/M6/M7: 换线过敏原与共享CIP站排队、OEE三率折算可用产能分母、FEFO硬约束与临期处置。"""
    with db_session() as conn:
        co = mfg_modeling.get_changeover_cip_matrix(conn)
        assert any(r["changeover_type"] == "intra_family" for r in co["rules"])
        assert any(r["changeover_type"] == "allergen_cip" for r in co["rules"])

        oee = mfg_modeling.get_line_oee_summary(conn)
        assert len(oee["lines"]) >= 12
        for ln in oee["lines"]:
            expected = round(ln["oee_availability"] * ln["oee_performance"] * ln["oee_quality"] * 100.0, 1)
            assert ln["oee_pct"] == pytest.approx(expected, abs=0.2)
            assert ln["effective_weekly_hours"] < ln["nominal_weekly_hours"]

        fefo = mfg_modeling.get_fefo_pool_board(conn)
        assert len(fefo["disposal_orders"]) >= 1

        ov = aps.get_aps_overview(conn, factory="all", horizon_days=14, include_alternatives=False)
        ap = ov["active_plan"]
        assert ap["items"][0].get("family_color")
        assert ap["line_summary"][0].get("oee_pct")
        assert "OEE" in str(ap["line_summary"][0].get("load_denominator_label") or "")
        assert isinstance(ap.get("cip_windows"), list)


def test_m13_m14_customer_po_moq_bom_versions_and_genealogy() -> None:
    """M13/M14: 客户主数据、多行PO MOQ/整箱校验、BOM版本生效日锁定在制与批次谱系锁批。"""
    with db_session() as conn:
        board = customer_po_trace.get_customer_po_board(conn)
        assert len(board["customers"]) >= 8
        assert len(board["purchase_orders"]) >= 3

        # Below MOQ must be rejected when auto_round_carton=False
        with pytest.raises(ValueError, match="MOQ"):
            customer_po_trace.create_multiline_po(
                conn,
                customer_code="CUST-YH",
                due_date="2026-12-18",
                lines=[{"sku_id": "SKU-1004", "qty": 15.0}],
                auto_round_carton=False,
                actor="pytest",
            )

        trace = customer_po_trace.get_bom_versions_and_genealogy(conn, sku_id="SKU-1004")
        vers = {v["bom_version"] for v in trace["bom_versions"]}
        assert {"V1.0", "V2.0"}.issubset(vers)
        mo1 = next((m for m in trace["work_order_version_bindings"] if m["mo_id"] == "MO-2612-001"), None)
        assert mo1 is not None and mo1["bom_version_locked"] == "V1.0"
        assert len(trace["batch_genealogy"]) >= 6
        assert len(trace["customer_batch_locks"]) >= 2
