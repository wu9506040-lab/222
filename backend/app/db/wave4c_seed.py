"""Wave 4C (M18/M19/M22/M23/M24/M25) 幂等演示账套初始化（位于 db/ 持久化层）。"""

from __future__ import annotations

import datetime as dt
import sqlite3

from backend.app.db.migrations import ensure_v16_wave4c_enterprise_ext_schema
from backend.app.db.seed_state import assert_demo_seed_allowed


def ensure_wave4c_demo_seeded(conn: sqlite3.Connection) -> None:
    """幂等初始化 Wave 4C 六大经营与合规扩展演示数据。"""
    assert_demo_seed_allowed("wave4c_seed.ensure_wave4c_demo_seeded")
    from backend.app.db.adapter import is_readonly_conn

    if is_readonly_conn(conn):
        return
    ensure_v16_wave4c_enterprise_ext_schema(conn)
    now_iso = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d %H:%M:%S")

    # M18: 质量检验、MRB 评审处置与客诉 8D 闭环
    if conn.execute("SELECT COUNT(*) FROM quality_mrb_records").fetchone()[0] == 0:
        m18_rows = [
            ("MRB-202612-01", "FQC", "LOT-261205-1004", "SKU-1004", "果汁软糖 200g", 280.0, "DEF-SEAL", "背封热合偏移 1.8mm（抽检 3%）", "待评审", "CMP-202612-09", "纵封加热棒热电偶漂移，已标定", "QA扣留中", "质量主管", now_iso),
            ("MRB-202612-02", "IQC", "LOT-M-016-2612", "SKU-1006", "巧克力派 6枚", 150.0, "DEF-TEMP", "进口黄油冷链到货超温 (+11℃)", "退供应商", "", "冷链车温控探头异常，已拒收索赔", "已处置闭环", "IQC检验员", now_iso),
            ("MRB-202612-03", "IPQC", "LOT-261206-1007", "SKU-1007", "乳酸菌饮品 330ml", 420.0, "DEF-BRIX", "糖度偏低 0.4 Brix（仍在企标下限）", "降级特采", "", "调配罐二次补糖校正，经总监特采放行电商渠道", "已处置闭环", "QA经理", now_iso),
        ]
        for r in m18_rows:
            conn.execute(
                """
                INSERT INTO quality_mrb_records
                (mrb_id, inspect_stage, batch_no, sku_id, sku_name, hold_qty, defect_code,
                 defect_desc, mrb_disposition, complaint_ref, root_cause_8d, status, actor, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(mrb_id) DO NOTHING
                """,
                r,
            )

    # M19: 财务标准成本 vs 实际成本差异与边际贡献台账
    if conn.execute("SELECT COUNT(*) FROM sku_cost_variance_ledger").fetchone()[0] == 0:
        m19_rows = [
            ("SKU-1004", "果汁软糖 200g", "DG", 18.2, 4.6, 5.4, 1.8, 31.4, 48.0, 12500.0, "高频换线导致实际能耗超标 +1.4元/箱", now_iso),
            ("SKU-1001", "沙琪玛 480g", "DG", 22.5, 5.2, 6.1, 1.2, 34.2, 56.0, 9800.0, "大批量连续排产，实际单位成本节约 -0.8元/箱", now_iso),
            ("SKU-1007", "乳酸菌饮品 330ml", "SZ", 14.8, 6.4, 4.9, 2.3, 30.8, 39.5, 16400.0, "PET包材涨价叠加冷链能耗，毛利率跌破25%红线", now_iso),
            ("SKU-1002", "酥心糖礼盒装", "DG", 36.0, 14.5, 9.8, 1.7, 63.5, 118.0, 5200.0, "高毛利节庆礼盒，边际贡献核心引擎", now_iso),
        ]
        for r in m19_rows:
            conn.execute(
                """
                INSERT INTO sku_cost_variance_ledger
                (sku_id, sku_name, factory_code, std_material_cost, std_pack_cost,
                 std_labor_overhead, std_changeover_energy, actual_unit_cost,
                 selling_price_yuan, monthly_sales_qty, notes, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(sku_id) DO NOTHING
                """,
                r,
            )

    # M22: 新品上市 NPI 爬坡与老品退市 EOL 切换
    if conn.execute("SELECT COUNT(*) FROM npi_eol_lifecycle").fetchone()[0] == 0:
        m22_rows = [
            ("NPI-202612-01", "NPI新品", "SKU-1088", "0糖西柚电解质气泡饮 500ml", "", "2026-12-20", 35.0, 85.0, 91.5, 4500.0, 0.0, "爬坡中", "W1按35%产能爬坡，试产良率91.5%，首批KA铺货4500箱", now_iso),
            ("NPI-202612-02", "NPI新品", "SKU-1089", "低GI奇亚籽黑巧代餐棒", "", "2027-01-05", 25.0, 75.0, 89.0, 2800.0, 0.0, "试产验证", "新模具调试完成，等待中试稳定性放行", now_iso),
            ("EOL-202612-01", "EOL退市", "SKU-1052", "老版柠檬味汽水 500ml", "SKU-1088", "2026-12-31", 0.0, 0.0, 98.0, 0.0, 48600.0, "清尾中", "12月底停产切换至SKU-1088，剩余旧版彩膜包材呆滞风险 ¥48,600", now_iso),
        ]
        for r in m22_rows:
            conn.execute(
                """
                INSERT INTO npi_eol_lifecycle
                (lifecycle_id, lifecycle_type, sku_id, sku_name, replacement_sku_id, milestone_date,
                 ramp_up_pct_w1, ramp_up_pct_w4, trial_yield_pct, initial_launch_qty,
                 eol_remaining_mat_yuan, status, notes, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(lifecycle_id) DO NOTHING
                """,
                r,
            )

    # M23: 物流发运装车配载、冷链温区与干线时效
    if conn.execute("SELECT COUNT(*) FROM logistics_dispatch_loads").fetchone()[0] == 0:
        m23_rows = [
            ("LD-202612-01", "东莞主厂 → 永辉华南冷链总仓", "顺丰冷运专线", "冷藏(2-8℃)", 45.0, 41.2, 14.0, 12.6, 12, "2026-12-09", "已发车", "满载率91.6%，全程双探头温控回传", now_iso),
            ("LD-202612-02", "东莞主厂 → 山姆深圳/广州会员店", "京东物流干线", "阴凉(15-20℃)", 58.0, 52.8, 18.0, 15.9, 18, "2026-12-10", "装车中", "巧克力与礼盒专线，防化温控发运", now_iso),
            ("LD-202612-03", "苏州分厂 → 华东大润发区域仓", "中通快运整车", "常温", 60.0, 34.5, 18.0, 9.8, 24, "2026-12-11", "待配载", "当前满载率仅57.5%，建议拼入FS调拨货提升至85%+", now_iso),
        ]
        for r in m23_rows:
            conn.execute(
                """
                INSERT INTO logistics_dispatch_loads
                (load_id, route_desc, carrier_name, temp_zone, truck_capacity_cbm, loaded_cbm,
                 truck_capacity_tons, loaded_tons, sla_hours, dispatch_date, status, notes, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(load_id) DO NOTHING
                """,
                r,
            )

    # M24: 设备预防性维护 PM 计划、MTBF/MTTR 与关键备件库存
    if conn.execute("SELECT COUNT(*) FROM equipment_pm_spares").fetchone()[0] == 0:
        m24_rows = [
            ("EQ-L1-COOK", "L1 真空熬煮糖锅主机", "L1", "DG", 30, "2026-12-13", 4.0, 480.0, 2.2, "耐高温机械密封件", 3, 2, "正常", now_iso),
            ("EQ-L3-ASEP", "L3 无菌冷灌装旋盖一体机", "L3", "DG", 21, "2026-12-10", 6.0, 310.0, 3.8, "无菌伺服阀芯套件", 1, 3, "缺备件预警", now_iso),
            ("EQ-L2-OVEN", "L2 燃气隧道烘焙炉", "L2", "DG", 45, "2026-12-20", 5.0, 560.0, 2.0, "红外燃烧器点火电极", 4, 2, "正常", now_iso),
            ("EQ-L12-CIP", "L12 全自动双罐 CIP 清洗站", "L12", "SZ", 30, "2026-12-14", 3.5, 420.0, 1.8, "电导率在线传感器探头", 1, 2, "缺备件预警", now_iso),
        ]
        for r in m24_rows:
            conn.execute(
                """
                INSERT INTO equipment_pm_spares
                (equip_id, equip_name, line_code, factory_code, pm_cycle_days, next_pm_date,
                 pm_downtime_hours, mtbf_hours, mttr_hours, critical_spare_name,
                 spare_on_hand, spare_safety_min, status, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(equip_id) DO NOTHING
                """,
                r,
            )

    # M25: ESG 碳足迹核算、能耗强度与合规证照台账
    if conn.execute("SELECT COUNT(*) FROM esg_carbon_ledger").fetchone()[0] == 0:
        m25_rows = [
            ("ESG-DG-202611", "DG", "2026-11", 42.5, 118.4, 8.6, 22.0, 17.5, "HACCP/ISO22000 有效", "2027-06-30", "屋顶光伏绿电占比22%，单位碳强度略高于目标1.2kg", now_iso),
            ("ESG-FS-202611", "FS", "2026-11", 18.2, 64.0, 5.2, 31.5, 17.5, "排污许可 90天内到期", "2027-02-15", "佛山冷机变频改造完成，碳强度15.8kg优于目标", now_iso),
            ("ESG-SZ-202611", "SZ", "2026-11", 24.0, 92.6, 6.9, 38.0, 17.5, "ISO22000/绿色工厂 有效", "2027-09-30", "苏州采购绿证占比38%，碳强度达标", now_iso),
        ]
        for r in m25_rows:
            conn.execute(
                """
                INSERT INTO esg_carbon_ledger
                (record_id, factory_code, period_month, scope1_gas_tco2e, scope2_elec_tco2e,
                 output_k_cases, green_power_pct, target_intensity_kg,
                 compliance_cert_status, cert_expiry_date, notes, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(record_id) DO NOTHING
                """,
                r,
            )
