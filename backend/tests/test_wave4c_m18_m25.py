"""Wave 4C (M18/M19/M22/M23/M24/M25) 经营与合规扩展回归测试。"""

from __future__ import annotations

import pytest

from backend.app.db.connection import db_session
from backend.app.services import enterprise_ext_models


def test_m18_m19_m22_quality_cost_and_npi_eol() -> None:
    """M18 质量MRB闭环 + M19 成本差异与低毛利预警 + M22 NPI/EOL 生命周期。"""
    with db_session() as conn:
        m18 = enterprise_ext_models.get_quality_mrb_board(conn)
        assert m18["summary"]["total_records"] >= 3
        assert m18["summary"]["pending_hold_count"] >= 1
        dec = enterprise_ext_models.decide_quality_mrb(
            conn, mrb_id="MRB-202612-01", mrb_disposition="返工", actor="pytest"
        )
        assert dec["status"] == "已处置闭环"

        m19 = enterprise_ext_models.get_cost_variance_board(conn)
        assert m19["summary"]["sku_count"] >= 4
        assert m19["summary"]["low_margin_alert_count"] >= 1
        upd = enterprise_ext_models.update_sku_actual_cost(
            conn, sku_id="SKU-1007", actual_unit_cost=28.0, selling_price_yuan=40.0, actor="pytest"
        )
        assert upd["gross_margin_pct"] == pytest.approx(30.0, abs=0.1)

        m22 = enterprise_ext_models.get_npi_eol_board(conn)
        assert m22["summary"]["npi_count"] >= 2
        assert m22["summary"]["eol_obsolete_risk_yuan"] > 0


def test_m23_m24_m25_logistics_pm_and_esg() -> None:
    """M23 物流装车满载率 + M24 设备PM备件缺口 + M25 ESG碳强度核算。"""
    with db_session() as conn:
        m23 = enterprise_ext_models.get_logistics_loads_board(conn)
        assert m23["summary"]["total_loads"] >= 3
        assert m23["summary"]["low_fill_alert_count"] >= 1
        disp = enterprise_ext_models.dispatch_logistics_load(
            conn, load_id="LD-202612-03", actor="pytest"
        )
        assert disp["status"] == "已发车"

        m24 = enterprise_ext_models.get_equipment_pm_board(conn)
        assert m24["summary"]["total_equipments"] >= 4
        assert m24["summary"]["spare_shortage_count"] >= 2
        pm = enterprise_ext_models.complete_equipment_pm(
            conn, equip_id="EQ-L3-ASEP", restock_spares=3, actor="pytest"
        )
        assert pm["status"] == "正常"

        m25 = enterprise_ext_models.get_esg_carbon_board(conn)
        assert m25["summary"]["total_tco2e"] > 0
        assert m25["summary"]["over_target_factory_count"] >= 1
        rec = enterprise_ext_models.upsert_esg_carbon_record(
            conn,
            factory_code="DG",
            period_month="2026-12",
            scope1_gas_tco2e=38.0,
            scope2_elec_tco2e=105.0,
            output_k_cases=9.0,
            green_power_pct=28.0,
            actor="pytest",
        )
        assert rec["total_tco2e"] == pytest.approx(143.0, abs=0.1)
