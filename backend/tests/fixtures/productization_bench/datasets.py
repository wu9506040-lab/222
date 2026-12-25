"""4 套对抗性原生模拟数据集（不迁就内部表结构，专门暴露交付断点）。

- SUITE_1_BEVERAGE_KINGDEE: 陌生饮品厂 + 金蝶风格中文乱表头 + 混用箱/瓶/盒（箱规藏在品名）
- SUITE_2_HARDWARE_YONYOU: 离散五金厂 + 用友/MES 表头 + PCS/套 + 无保质期 & 9999 往返校验
- SUITE_3_DIRTY_ADVERSARIAL: 极端脏数据地雷包（¥千分位/混杂日期/重复行/未知单位/负毛利/非法厂码）
- SUITE_4_HOLDOUT_COSMETICS: 独立盲测第 4 行业（美妆护肤，未来基准日 2028-05-01，零硬编码泄漏校验）
"""

from __future__ import annotations

from typing import Any

SUITE_1_BEVERAGE_KINGDEE: dict[str, Any] = {
    "enterprise": {
        "enterprise_name": "星澜植物饮品有限公司",
        "industry_pack_id": "fmcg_food",
        "as_of_date": "2027-03-01",
        "base_uom": "箱",
    },
    "policy_doc_text": (
        "我司为植物蛋白饮品企业，商超客户要求发货剩余保质期不少于 65%，电商不少于 50%。"
        "A线切换含坚果燕麦奶前必须做 60 分钟 CIP 深度清洗。旺季每天最多加班 2 小时，不开放周末加班。"
    ),
    "raw_kingdee_headers": ["存货编码", "品名规格", "核算单位", "默认产线", "发货工厂", "销售单价", "单位成本", "保质期(天)"],
    "raw_kingdee_sku_rows": [
        {"存货编码": "SP-8801", "品名规格": "厚椰乳饮品 245ml×24瓶/箱", "核算单位": "箱", "默认产线": "LX1", "发货工厂": "PLANT-HZ", "销售单价": "¥86.00", "单位成本": "52.40", "保质期(天)": "270"},
        {"存货编码": "SP-8802", "品名规格": "燕麦奶 250ml×12盒/箱", "核算单位": "盒", "默认产线": "LX1", "发货工厂": "PLANT-HZ", "销售单价": "5.50", "单位成本": "3.10", "保质期(天)": "180"},
        {"存货编码": "SP-8803", "品名规格": "杨枝甘露 330ml×15瓶/箱", "核算单位": "瓶", "默认产线": "LX2", "发货工厂": "PLANT-HZ", "销售单价": "6.80", "单位成本": "4.20", "保质期(天)": "90"},
        {"存货编码": "SP-8804", "品名规格": "气泡苏打水 500ml×12瓶/箱", "核算单位": "箱", "默认产线": "LX2", "发货工厂": "PLANT-HZ", "销售单价": "¥38.00", "单位成本": "24.00", "保质期(天)": "365"},
    ],
    "factories": [
        {"factory_code": "PLANT-HZ", "factory_name": "杭州饮品基地", "location": "浙江省杭州市", "planner": "周航"},
    ],
    "warehouses": [
        {"warehouse_code": "CK-HZ", "warehouse_name": "杭州总仓", "role": "CDC", "region": "华东", "capacity_cases": 25000},
        {"warehouse_code": "CK-SH", "warehouse_name": "上海前置仓", "role": "RDC", "region": "华东", "capacity_cases": 15000},
    ],
    "channels": [
        {"channel_name": "精品商超", "channel_type": "KA", "shelf_life_ratio": 0.65},
        {"channel_name": "即时零售", "channel_type": "ECOM", "shelf_life_ratio": 0.50},
    ],
    "production_lines": [
        {"line_code": "LX1", "line_name": "LX1 无菌灌装线", "factory_code": "PLANT-HZ", "category": "植物饮品", "net_rate": 180.0, "hours_per_day": 12.0},
        {"line_code": "LX2", "line_name": "LX2 含气灌装线", "factory_code": "PLANT-HZ", "category": "气泡饮品", "net_rate": 220.0, "hours_per_day": 12.0},
    ],
}

SUITE_2_HARDWARE_YONYOU: dict[str, Any] = {
    "enterprise": {
        "enterprise_name": "华锐精密五金制造有限公司",
        "industry_pack_id": "discrete_mfg",
        "as_of_date": "2027-01-04",
        "base_uom": "件",
    },
    "policy_doc_text": (
        "我司为精密五金冲压与组装厂，无保质期管理，按件/套计量。"
        "换型涉及模具更换（约 30 分钟调机），不需要食品 CIP 清洗。禁止周末加班，每日最多加班 3 小时。"
    ),
    "raw_yonyou_headers": ["料号", "存货名称", "单位", "机台", "工厂", "单价", "成本", "保质期"],
    "factories": [
        {"factory_code": "PLT-SZ", "factory_name": "苏州精密一厂", "location": "江苏省苏州市", "planner": "赵工"},
    ],
    "warehouses": [
        {"warehouse_code": "WH-RAW", "warehouse_name": "原材料库", "role": "RM", "region": "华东", "capacity_cases": 50000},
        {"warehouse_code": "WH-FG", "warehouse_name": "成品总库", "role": "CDC", "region": "华东", "capacity_cases": 40000},
    ],
    "channels": [
        {"channel_name": "主机厂直供", "channel_type": "B2B", "shelf_life_ratio": 0.0},
        {"channel_name": "经销备件", "channel_type": "DIST", "shelf_life_ratio": 0.0},
    ],
    "production_lines": [
        {"line_code": "MC-01", "line_name": "MC-01 高速冲压线", "factory_code": "PLT-SZ", "category": "冲压件", "net_rate": 320.0, "hours_per_day": 12.0},
        {"line_code": "MC-02", "line_name": "MC-02 精密组装线", "factory_code": "PLT-SZ", "category": "组装套", "net_rate": 160.0, "hours_per_day": 12.0},
    ],
    "skus": [
        {"sku_id": "HW-301", "sku_name": "不锈钢铰链支架", "category": "冲压件", "main_line": "MC-01", "factory_code": "PLT-SZ", "unit": "PCS", "shelf_life_days": None, "unit_price": 18.5, "unit_cost": 11.2},
        {"sku_id": "HW-302", "sku_name": "滑轨导轨总成", "category": "组装套", "main_line": "MC-02", "factory_code": "PLT-SZ", "unit": "套", "shelf_life_days": 9999, "unit_price": 126.0, "unit_cost": 82.0},
        {"sku_id": "HW-303", "sku_name": "冷轧板固定卡扣 12PCS/套", "category": "冲压件", "main_line": "MC-01", "factory_code": "PLT-SZ", "unit": "PCS", "shelf_life_days": None, "unit_price": 4.2, "unit_cost": 2.3},
    ],
    "materials": [
        {"material_id": "MAT-ST01", "material_name": "304 不锈钢卷材", "unit": "kg", "on_hand": 8500.0, "safety_stock": 2000.0},
        {"material_id": "MAT-BL02", "material_name": "高强度滚动钢珠", "unit": "PCS", "on_hand": 40000.0, "safety_stock": 8000.0},
    ],
    "bom_items": [
        {"sku_id": "HW-301", "material_id": "MAT-ST01", "qty_per_unit": 0.45, "unit": "kg"},
        {"sku_id": "HW-302", "material_id": "MAT-BL02", "qty_per_unit": 12.0, "unit": "PCS"},
    ],
    "weekly_sales_count": 12,
}

SUITE_3_DIRTY_ADVERSARIAL: list[dict[str, Any]] = [
    {"sku_id": "DRT-01", "sku_name": "清仓测试品 24袋/箱", "category": "日用", "main_line": "L1", "factory_code": "GOOD", "unit": "箱", "unit_price": "¥1,280.50", "unit_cost": "1,400.00", "date": "2027/3/1"},
    {"sku_id": "DRT-01", "sku_name": "清仓测试品 24袋/箱", "category": "日用", "main_line": "L1", "factory_code": "GOOD", "unit": "箱", "unit_price": "¥1,280.50", "unit_cost": "1,400.00", "date": "2027/3/1"},
    {"sku_id": "DRT-02", "sku_name": "未知单位零件", "category": "日用", "main_line": "L1", "factory_code": "GOOD", "unit": "打", "unit_price": "50", "unit_cost": "30", "date": "2027.03.01"},
    {"sku_id": "DRT-03", "sku_name": "托盘装大货", "category": "日用", "main_line": "L1", "factory_code": "GOOD", "unit": "托", "unit_price": "800", "unit_cost": "500", "date": "2027-03-02"},
    {"sku_id": "DRT-04", "sku_name": "非法工厂品", "category": "日用", "main_line": "NO_LINE", "factory_code": "GHOST-FAC", "unit": "箱", "unit_price": "20", "unit_cost": "10", "date": "2027-03-03"},
    {"sku_id": "DRT-05", "sku_name": "缺少单价品", "category": "日用", "main_line": "", "factory_code": "GOOD", "unit": "箱", "unit_price": "abc", "unit_cost": "10", "date": "2027-03-04"},
]

SUITE_4_HOLDOUT_COSMETICS: dict[str, Any] = {
    "enterprise": {
        "enterprise_name": "清岚生物护肤科技有限公司",
        "industry_pack_id": "cosmetics_mfg",
        "as_of_date": "2028-05-01",
        "base_uom": "支",
    },
    "custom_industry_pack": {
        "pack_id": "cosmetics_mfg",
        "label": "美妆护肤精益制造",
        "short_label": "美妆护肤",
        "description": "面向精华、面霜、洁面乳等需灌装清场、批号效期与电商大促协同的护肤企业。",
        "calendar_profile": "cn_ecommerce",
        "has_shelf_life": True,
        "default_uom": {
            "base_uom": "支",
            "base_unit": "支",
            "scale_uom": "万支",
            "scale_divisor": 10000,
            "currency_symbol": "¥",
            "currency_scale_label": "万元",
            "truck_uom_label": "支/车",
        },
        "default_capabilities": {
            "cap_transit_drp": True,
            "cap_lot_lifecycle": True,
            "cap_release_gate": True,
            "cap_soft_peg": True,
            "cap_execution_loop": True,
            "cap_secondary_resources": False,
            "cap_periodic_reset": True,
            "cap_campaign_lot": True,
            "cap_allocation": True,
            "cap_multilevel_bom": True,
        },
        "default_params": {
            "release_gate_hours": 24,
            "periodic_reset_interval_hours": 10,
            "periodic_reset_duration_hours": 0.75,
            "soft_peg_ttl_hours": 12,
            "mold_pool_capacity": 2,
            "crew_pool_capacity": 16,
        },
        "terminology": {
            "periodic_reset": "灌装清场消毒",
            "release_gate": "妆品稳定性放行",
            "lot_lifecycle": "批号效期 FEFO",
            "channel_eligibility": "渠道效期允收",
            "workshop_suffix": "无尘灌装车间",
            "changeover_clean": "香型/料体清罐",
            "kitting_order": "礼盒套组拼装",
            "intel_radar_subtitle": "玻尿酸/烟酰胺原料波动、美妆监管与大促节奏",
            "equiv_unit_label": "等效支数",
            "shelf_life_label": "保质期",
            "changeover_label": "清罐换型",
            "sample_category_hint": "精华 / 面霜 / 洁面",
            "pack_unit_label": "中箱",
            "shortage_label": "包材/原料缺料",
        },
        "category_shelf_life_days": {"精华": 1095, "面霜": 1095, "洁面": 730},
        "weather_category_rules": [
            {"category": "面霜", "direction": "cold_boost", "delta_pct_per_5c": 8.0, "label": "降温保湿需求抬升"},
            {"category": "精华", "direction": "uv_boost", "delta_pct_per_5c": 6.0, "label": "换季修护需求抬升"},
        ],
        "default_routing_templates": {
            "default": [
                {"op_seq": 1, "op_name": "乳化配制", "wait_after_hours": 1.0, "station_count": 1},
                {"op_seq": 2, "op_name": "无尘灌装", "wait_after_hours": 0.5, "station_count": 2},
                {"op_seq": 3, "op_name": "贴标塑封", "wait_after_hours": 0.0, "station_count": 1},
            ]
        },
        "event_category_keywords": {"大促": "promo", "上新": "new_launch", "直播": "promo"},
        "material_synonyms": {"玻尿酸": "原料", "玻璃瓶": "包材", "泵头": "包材"},
        "default_holidays": [],
        "intel_queries": ["美妆护肤原料价格波动"],
    },
    "factories": [
        {"factory_code": "FAC-CS", "factory_name": "广州无尘基地", "location": "广东省广州市", "planner": "林妍"},
    ],
    "warehouses": [
        {"warehouse_code": "STORE-A", "warehouse_name": "华南美妆总仓", "role": "CDC", "region": "华南", "capacity_cases": 80000},
    ],
    "channels": [
        {"channel_name": "品牌旗舰店", "channel_type": "ECOM", "shelf_life_ratio": 0.6},
    ],
    "production_lines": [
        {"line_code": "FILL-01", "line_name": "FILL-01 无尘灌装线", "factory_code": "FAC-CS", "category": "精华", "net_rate": 400.0, "hours_per_day": 12.0},
    ],
    "skus": [
        {"sku_id": "COS-901", "sku_name": "修护精华液 30ml", "category": "精华", "main_line": "FILL-01", "factory_code": "FAC-CS", "unit": "支", "shelf_life_days": 1095, "unit_price": 198.0, "unit_cost": 46.0},
        {"sku_id": "COS-902", "sku_name": "神经酰胺面霜 50g", "category": "面霜", "main_line": "FILL-01", "factory_code": "FAC-CS", "unit": "支", "shelf_life_days": 1095, "unit_price": 159.0, "unit_cost": 38.0},
        {"sku_id": "COS-903", "sku_name": "氨基酸洁面套组", "category": "洁面", "main_line": "FILL-01", "factory_code": "FAC-CS", "unit": "套", "shelf_life_days": 730, "unit_price": 128.0, "unit_cost": 32.0},
    ],
    "unit_conversions": [
        {"sku_id": "*", "unit_name": "套", "factor_to_base": 2.0, "notes": "1套=2支"},
    ],
}
