"""Wave 4B (M3/M4/M8/M9/M10/M11/M15/M16/M17) 供应链与行业通用化回归测试。"""

from __future__ import annotations

import pytest

from backend.app.db.connection import db_session
from backend.app.services import plant_resources_mfg, supply_chain_channel


def test_m3_m4_channel_stuffing_and_promo_lifecycle() -> None:
    """M3 经销商压货预警 + M4 促销全生命周期弹性/前置备货/赠品入计划。"""
    with db_session() as conn:
        m3 = supply_chain_channel.get_dealer_channel_board(conn)
        assert m3["summary"]["total_records"] >= 5
        assert m3["summary"]["red_alert_count"] >= 2

        res = supply_chain_channel.upsert_dealer_channel_inventory(
            conn,
            dealer_code="DLR-TEST-99",
            dealer_name="华南测试经销",
            region="华南区",
            channel="区域总代",
            sku_id="SKU-1004",
            channel_on_hand_qty=6000.0,
            sell_in_30d_qty=4500.0,
            sell_out_30d_qty=2400.0,
            actor="pytest",
        )
        assert res["stuffing_alert_level"] == "红灯压货"
        assert res["suggested_replenish_factor"] < 0.7

        m4 = supply_chain_channel.get_promo_lifecycle_board(conn)
        assert m4["summary"]["campaign_count"] >= 3
        assert m4["summary"]["total_gift_planned_qty"] > 0

        created = supply_chain_channel.create_promo_lifecycle_campaign(
            conn,
            campaign_name="元旦测试满减",
            channel="电商",
            sku_id="SKU-1004",
            start_date="2026-12-28",
            end_date="2027-01-03",
            discount_pct=20.0,
            price_elasticity=2.0,
            baseline_qty=2000.0,
            prebuild_weeks=2,
            post_promo_dip_pct=25.0,
            gift_sku_id="SKU-1012",
            gift_ratio=0.2,
            actor="pytest",
        )
        assert created["incremental_uplift_qty"] == pytest.approx(800.0, abs=0.1)
        assert created["gift_planned_qty"] == pytest.approx(560.0, abs=0.1)


def test_m8_m9_m10_m15_plant_resources_and_coproduct() -> None:
    """M8 模具模次与保养复位 + M9 技能缺口 + M10 峰谷电与蒸汽上限 + M15 联副产品返工。"""
    with db_session() as conn:
        molds = plant_resources_mfg.get_tooling_molds_board(conn)
        assert molds["summary"]["total_molds"] >= 4
        assert molds["summary"]["maintenance_alert_count"] >= 2
        upd = plant_resources_mfg.record_mold_shots_or_maintenance(
            conn, mold_id="MLD-CANDY-01", add_shots=12000, actor="pytest"
        )
        assert upd["status"] == "已锁停(超寿命)"
        rst = plant_resources_mfg.record_mold_shots_or_maintenance(
            conn, mold_id="MLD-CANDY-01", reset_maintenance=True, actor="pytest"
        )
        assert rst["current_shots"] == 0 and rst["status"] == "在用"

        skills = plant_resources_mfg.get_labor_skills_board(conn)
        assert skills["summary"]["total_roles"] >= 5
        assert skills["summary"]["gap_role_count"] >= 1

        utl = plant_resources_mfg.get_utility_constraints_board(conn)
        assert utl["summary"]["total_utilities"] >= 4
        assert utl["summary"]["tight_alert_count"] >= 2

        cpr = plant_resources_mfg.get_coproduct_rework_board(conn)
        assert cpr["total_count"] >= 3


def test_m11_m16_m17_sourcing_transfers_and_subcontract() -> None:
    """M11 供应商阶梯价试算 + M16 多厂调拨起运量校验与签收 + M17 委外产能上限校验。"""
    with db_session() as conn:
        sups = supply_chain_channel.get_supplier_sourcing_board(conn)
        assert sups["total_count"] >= 4
        quote = supply_chain_channel.quote_supplier_tier_price(
            conn, material_id="M-004", order_qty=4000.0
        )
        assert len(quote["quotes"]) == 2
        assert quote["total_spend_yuan"] > 0

        with pytest.raises(ValueError, match="起运量"):
            supply_chain_channel.create_inter_plant_transfer(
                conn, from_factory="FS", to_factory="DG", sku_id="SKU-1001",
                transfer_qty=50.0, min_shipment_qty=200.0, actor="pytest",
            )
        trf = supply_chain_channel.create_inter_plant_transfer(
            conn, from_factory="FS", to_factory="DG", sku_id="SKU-1001",
            transfer_qty=500.0, lead_time_days=2, actor="pytest",
        )
        assert trf["status"] == "在途"
        rcv = supply_chain_channel.receive_inter_plant_transfer(
            conn, transfer_id=trf["transfer_id"], actor="pytest"
        )
        assert rcv["status"] == "已签收"

        sub_board = supply_chain_channel.get_subcontract_board(conn)
        assert sub_board["summary"]["order_count"] >= 2
        with pytest.raises(ValueError, match="产能上限"):
            supply_chain_channel.create_subcontract_order(
                conn, vendor_code="OEM-TEST", vendor_name="测试代工厂", sku_id="SKU-1002",
                supply_mode="客供主料", plan_qty=25000.0, unit_process_fee_yuan=4.0,
                monthly_cap_qty=20000.0, due_date="2026-12-25", actor="pytest",
            )
