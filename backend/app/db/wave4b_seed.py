"""Wave 4B (M3/M4/M8/M9/M10/M11/M15/M16/M17) 幂等演示账套初始化（位于 db/ 持久化层）。"""

from __future__ import annotations

import datetime as dt
import sqlite3

from backend.app.db.migrations import ensure_v16_wave4b_supply_chain_schema
from backend.app.db.seed_state import assert_demo_seed_allowed


def ensure_wave4b_demo_seeded(conn: sqlite3.Connection) -> None:
    """幂等初始化 Wave 4B 九大供应链与资源扩展演示数据（仅在对应表为空时写入）。"""
    assert_demo_seed_allowed("wave4b_seed.ensure_wave4b_demo_seeded")
    from backend.app.db.adapter import is_readonly_conn

    if is_readonly_conn(conn):
        return
    ensure_v16_wave4b_supply_chain_schema(conn)
    now_iso = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d %H:%M:%S")

    # M3: 经销商渠道库存层（sell-in / sell-out 分离与压货预警）
    if conn.execute("SELECT COUNT(*) FROM dealer_channel_inventory").fetchone()[0] == 0:
        m3_rows = [
            ("DLR-GD-01", "华南嘉丰商贸（总代）", "华南区", "区域总代", "SKU-1004", "果汁软糖 200g", 4800.0, 3900.0, 2100.0, 68.6, "红灯压货", 0.55, now_iso),
            ("DLR-HD-02", "华东瑞联快消经销", "华东区", "一级经销", "SKU-1001", "沙琪玛 480g", 2650.0, 2400.0, 1720.0, 46.2, "黄灯偏高", 0.78, now_iso),
            ("DLR-HB-03", "华北鼎盛商贸", "华北区", "商超配送商", "SKU-1007", "乳酸菌饮品 330ml", 1950.0, 2800.0, 2650.0, 22.1, "正常", 1.0, now_iso),
            ("DLR-XN-04", "西南宏达食品经销", "西南区", "区域总代", "SKU-1006", "巧克力派 6枚", 3420.0, 3100.0, 1850.0, 55.5, "红灯压货", 0.60, now_iso),
            ("DLR-HZ-05", "华中聚源便利连锁", "华中区", "CVS直供", "SKU-1010", "芝麻糊 600g", 1180.0, 1650.0, 1740.0, 20.3, "正常", 1.05, now_iso),
        ]
        for r in m3_rows:
            conn.execute(
                """
                INSERT INTO dealer_channel_inventory
                (dealer_code, dealer_name, region, channel, sku_id, sku_name,
                 channel_on_hand_qty, sell_in_30d_qty, sell_out_30d_qty,
                 channel_dos_days, stuffing_alert_level, suggested_replenish_factor, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(dealer_code, sku_id) DO NOTHING
                """,
                r,
            )

    # M4: 促销全生命周期（弹性 / 增量分离 / 前置备货 / 促后回落 / 赠品入计划）
    if conn.execute("SELECT COUNT(*) FROM promo_lifecycle_campaigns").fetchone()[0] == 0:
        m4_rows = [
            (
                "PRM-202612-01", "双十二全渠道满减大促", "电商+商超KA", "SKU-1004", "果汁软糖 200g",
                "2026-12-10", "2026-12-14", 18.0, 2.1, 4200.0, 1587.6, 2, 22.0,
                "SKU-1012", "荔枝软糖体验装 60g", 0.25, 1447.0, "已生效",
                "前置2周备货，促后W+1透支回落22%，每4盒搭赠1袋体验装入主计划", now_iso,
            ),
            (
                "PRM-202612-02", "年货节礼盒早鸟团购", "商超KA+会员店", "SKU-1001", "沙琪玛 480g",
                "2026-12-18", "2026-12-28", 12.0, 1.65, 5800.0, 1148.4, 3, 15.0,
                "SKU-1010", "芝麻糊随手杯 120g", 0.20, 1390.0, "备货中",
                "提前3周锁产能备货，买5送1随手杯赠品自动计入净需求", now_iso,
            ),
            (
                "PRM-202612-03", "冬日暖饮便利店第二件半价", "CVS便利店", "SKU-1007", "乳酸菌饮品 330ml",
                "2026-12-12", "2026-12-20", 25.0, 1.9, 3600.0, 1710.0, 1, 28.0,
                "", "", 0.0, 0.0, "已生效",
                "高弹性短促，促后预计回落28%，系统自动压减下周补货", now_iso,
            ),
        ]
        for r in m4_rows:
            conn.execute(
                """
                INSERT INTO promo_lifecycle_campaigns
                (campaign_id, campaign_name, channel, sku_id, sku_name, start_date, end_date,
                 discount_pct, price_elasticity, baseline_qty, incremental_uplift_qty,
                 prebuild_weeks, post_promo_dip_pct, gift_sku_id, gift_sku_name,
                 gift_ratio, gift_planned_qty, status, notes, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(campaign_id) DO NOTHING
                """,
                r,
            )

    # M8: 模具/规格件模次计数、寿命上限、换模工时与保养窗口
    if conn.execute("SELECT COUNT(*) FROM tooling_molds").fetchone()[0] == 0:
        m8_rows = [
            ("MLD-CANDY-01", "200g 熊仔软糖浇注模组 A", "L1", "FAM-CANDY", 88500, 100000, 40.0, "2026-12-13 08:00", "2026-12-13 14:00", "待保养预警", "剩余寿命11.5%，周日停机窗口强制大保", now_iso),
            ("MLD-PASTRY-02", "沙琪玛双排切块定型模具", "L2", "FAM-PASTRY", 62400, 120000, 35.0, "2026-12-20 08:00", "2026-12-20 12:00", "在用", "运行平稳，每换克重规格需换模35min", now_iso),
            ("MLD-BEV-03", "330ml PET吹瓶八腔热流道模", "L3", "FAM-BEV", 142000, 150000, 55.0, "2026-12-11 20:00", "2026-12-12 04:00", "临期锁停", "已达94.7%寿命上限，达15万模次自动锁停", now_iso),
            ("MLD-GIFT-04", "节庆礼盒双工位自动折盒模具", "L4", "FAM-GIFT", 31200, 80000, 25.0, "2026-12-27 08:00", "2026-12-27 11:00", "在用", "礼盒专机快换规格件", now_iso),
        ]
        for r in m8_rows:
            conn.execute(
                """
                INSERT INTO tooling_molds
                (mold_id, mold_name, line_code, compatible_family_id, current_shots, max_shots,
                 changeover_min, maintenance_window_start, maintenance_window_end, status, notes, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(mold_id) DO NOTHING
                """,
                r,
            )

    # M9: 人力技能认证与排班约束
    if conn.execute("SELECT COUNT(*) FROM labor_skill_matrix").fetchone()[0] == 0:
        m9_rows = [
            ("L1", "L1 糖果线", "DG", "SKL-COOK-01", "真空熬煮主操认证", 2, 3, "两班倒", 1, "核心工艺岗，每班至少2名持证技师", now_iso),
            ("L2", "L2 糕点线", "DG", "SKL-BAKE-02", "隧道炉温控与HACCP认证", 2, 2, "两班倒", 1, "刚好满编，无冗余替补", now_iso),
            ("L3", "L3 饮料线", "DG", "SKL-ASEPTIC-03", "无菌冷灌装与CIP高级认证", 3, 2, "两班倒", 1, "缺口1人：晚班加开受限，需跨厂借调或排白班", now_iso),
            ("L4", "L4 礼盒线", "DG", "SKL-PACK-04", "多工位包装质检放行员", 2, 4, "长白班", 0, "持证人员充足，可支持旺季加开晚班", now_iso),
            ("L12", "L12 无菌冷灌线", "SZ", "SKL-ASEPTIC-03", "无菌冷灌装与CIP高级认证", 2, 2, "两班倒", 1, "苏州高标无菌车间持证专岗", now_iso),
        ]
        for r in m9_rows:
            conn.execute(
                """
                INSERT INTO labor_skill_matrix
                (line_code, line_name, factory_code, skill_code, skill_name,
                 required_per_shift, certified_headcount, shift_pattern, is_critical, notes, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(line_code, skill_code) DO NOTHING
                """,
                r,
            )

    # M10: 能源/公用工程峰谷电价与蒸汽/冷机并发上限
    if conn.execute("SELECT COUNT(*) FROM utility_constraints").fetchone()[0] == 0:
        m10_rows = [
            ("UTL-DG-PWR", "DG", "电力", "东莞厂区 10kV 峰谷配电主变", 1800.0, "kW", 1.22, 0.74, 0.33, "10:00-12:00, 14:00-19:00", "00:00-08:00", 1640.0, "L1,L2,L3,L4", "高耗能熬煮/杀菌排入谷电可降电费38%", now_iso),
            ("UTL-DG-STM", "DG", "蒸汽", "东莞燃气蒸汽锅炉总管", 12.0, "t/h", 285.0, 260.0, 240.0, "08:00-20:00", "20:00-08:00", 11.4, "L1,L3", "L1熬煮与L3高温杀菌同时满载接近12t/h上限", now_iso),
            ("UTL-FS-CHL", "FS", "冷机", "佛山中央冰水制冷机组", 950.0, "kW冷量", 1.18, 0.72, 0.34, "10:00-19:00", "00:00-08:00", 720.0, "L5,L6,L7", "糖果冷却与巧克力涂层共用冰水环网", now_iso),
            ("UTL-SZ-PWR", "SZ", "电力", "苏州无菌车间双回路配电", 1500.0, "kW", 1.16, 0.71, 0.32, "09:00-11:00, 15:00-20:00", "00:00-08:00", 1180.0, "L10,L11,L12", "无菌冷灌线建议夜班谷电连续运行", now_iso),
        ]
        for r in m10_rows:
            conn.execute(
                """
                INSERT INTO utility_constraints
                (utility_id, factory_code, utility_type, utility_name, max_concurrent_capacity, unit,
                 peak_tariff_yuan, flat_tariff_yuan, valley_tariff_yuan, peak_hours_desc, valley_hours_desc,
                 current_peak_load, bound_lines, notes, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(utility_id) DO NOTHING
                """,
                r,
            )

    # M11: 供应商分级、配额、MOQ/阶梯价与交期波动
    if conn.execute("SELECT COUNT(*) FROM supplier_sourcing_tiers").fetchone()[0] == 0:
        m11_rows = [
            ("M-004", "浓缩果汁基料", "SUP-GZ-01", "广州南果浓缩生物", "主供", 70.0, 1000.0, "kg", 2000.0, 18.5, 5000.0, 17.6, 16.8, 6.0, 1.2, 97.5, "核心战略主供，阶梯价优势明显", now_iso),
            ("M-004", "浓缩果汁基料", "SUP-FJ-02", "福建闽农果浆厂", "备供", 30.0, 500.0, "kg", 1500.0, 19.2, 4000.0, 18.4, 17.8, 9.0, 2.8, 91.0, "交期波动较大(±2.8天)，需加4.6天安全提前期", now_iso),
            ("M-011", "高阻隔复合包装袋", "SUP-DG-03", "东莞彩印软包集团", "主供", 80.0, 5000.0, "个", 20000.0, 0.42, 50000.0, 0.38, 0.35, 5.0, 0.8, 98.8, "本地2小时送达，MOQ 5000个起印", now_iso),
            ("M-016", "进口无水黄油", "SUP-NZ-04", "恒天然华南一级代理", "主供", 100.0, 800.0, "kg", 2000.0, 54.0, 6000.0, 51.5, 49.8, 14.0, 3.5, 93.2, "冷链进口料，建议提前20天锁单防断料", now_iso),
        ]
        for r in m11_rows:
            conn.execute(
                """
                INSERT INTO supplier_sourcing_tiers
                (material_id, material_name, supplier_code, supplier_name, tier_role, quota_split_pct,
                 moq_qty, unit, tier1_max_qty, tier1_price, tier2_max_qty, tier2_price, tier3_price,
                 avg_lead_days, lead_time_std_days, on_time_rate_pct, notes, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(material_id, supplier_code) DO NOTHING
                """,
                r,
            )

    # M15: 联产品/副产品/返工与损耗率
    if conn.execute("SELECT COUNT(*) FROM coproduct_rework_rules").fetchone()[0] == 0:
        m15_rows = [
            ("CPR-001", "SKU-1004", "果汁软糖 200g", "RWK-CANDY-TRIM", "软糖浇注边角回溶糖浆", "可返工回用", 4.5, 85.0, 0.7, "kg", 9.8, "次日同口味批次回溶比例<=5%，回收率85%", now_iso),
            ("CPR-002", "SKU-1001", "沙琪玛 480g", "BYP-CRUMB-01", "沙琪玛切块碎屑副产品", "副产品外卖", 3.2, 60.0, 1.3, "kg", 4.2, "筛分后作为烘焙撒料副产品外售抵减成本", now_iso),
            ("CPR-003", "SKU-1006", "巧克力派 6枚", "RWK-CHOC-COAT", "涂层溢流巧克力回收浆", "联副产品", 2.8, 92.0, 0.2, "kg", 18.5, "恒温过滤后直接回流涂层槽，极低损耗", now_iso),
        ]
        for r in m15_rows:
            conn.execute(
                """
                INSERT INTO coproduct_rework_rules
                (rule_id, main_sku_id, main_sku_name, coproduct_code, coproduct_name,
                 rule_type, output_ratio_pct, rework_recovery_pct, scrap_loss_pct,
                 unit, unit_value_yuan, notes, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(rule_id) DO NOTHING
                """,
                r,
            )

    # M16: 多工厂/多仓调拨网络与在途库存
    if conn.execute("SELECT COUNT(*) FROM inter_plant_transfers").fetchone()[0] == 0:
        m16_rows = [
            ("TRF-202612-01", "FS", "DG", "SKU-1001", "沙琪玛 480g", 1200.0, 1200.0, 1, 1.4, 200.0, "2026-12-09", "在途", "佛山富余产能调拨支援东莞华南KA订单", "计划经理", now_iso),
            ("TRF-202612-02", "SZ", "DG", "SKU-1007", "乳酸菌饮品 330ml", 1800.0, 1800.0, 3, 2.6, 400.0, "2026-12-11", "在途", "苏州冷灌线跨区补货华南冷链仓", "计划经理", now_iso),
            ("TRF-202612-03", "DG", "FS", "SKU-1004", "果汁软糖 200g", 800.0, 0.0, 1, 1.3, 200.0, "2026-12-08", "已签收", "东莞主厂向佛山礼盒包装中心调拨散装内袋", "计划经理", now_iso),
        ]
        for r in m16_rows:
            conn.execute(
                """
                INSERT INTO inter_plant_transfers
                (transfer_id, from_factory, to_factory, sku_id, sku_name, transfer_qty, in_transit_qty,
                 lead_time_days, freight_per_unit_yuan, min_shipment_qty, eta_date, status, notes, created_by, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(transfer_id) DO NOTHING
                """,
                r,
            )

    # M17: 委外加工 / OEM 代工与外协产能
    if conn.execute("SELECT COUNT(*) FROM oem_subcontract_orders").fetchone()[0] == 0:
        m17_rows = [
            ("SUB-202612-01", "OEM-HZ-01", "惠州华美礼盒代工厂", "SKU-1002", "酥心糖礼盒装", "客供主料", 6000.0, 2400.0, 3.8, 18000.0, "2026-12-16", "生产中", "年货节礼盒旺季溢出产能外协，主糖由东莞厂直供", "生产总监", now_iso),
            ("SUB-202612-02", "OEM-ZS-02", "中山康乐饮品代工基地", "SKU-1007", "乳酸菌饮品 330ml", "包工包料", 4500.0, 0.0, 5.2, 15000.0, "2026-12-19", "已下达", "双十二大促饮品线超负荷溢出委外", "生产总监", now_iso),
        ]
        for r in m17_rows:
            conn.execute(
                """
                INSERT INTO oem_subcontract_orders
                (sub_order_id, vendor_code, vendor_name, sku_id, sku_name, supply_mode,
                 plan_qty, completed_qty, unit_process_fee_yuan, monthly_cap_qty,
                 due_date, status, notes, created_by, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(sub_order_id) DO NOTHING
                """,
                r,
            )
