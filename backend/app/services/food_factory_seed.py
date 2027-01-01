"""V11 食品快消制造厂真实数据底座升级（14 -> 26 SKU · 104 周真实季节与节令历史 · 全链路严格闭合）。

设计原则：
1. 绝不修改 `数据/` 只读基线资产；所有升级通过幂等增量层完成（system_kv 标记 `v11_food_factory_26sku_v1`）。
2. 完整保留原 14 个核心 SKU（SKU-1001~SKU-1014）、原 40 条商业活动、原 29 张工单与 M-003/M-004/M-009 缺料/替代料主线，
   不破坏任何既有排产、齐套、回滚或隔离区测试行为。
3. 扩充 12 个覆盖全 6 大品类的新 SKU（SKU-1015~SKU-1026），形成主力爆品(AX/AY)、强节令礼盒(AZ)、反季互补品(夏饮/冬烘)、
   平稳常青品(BX)、长尾间歇品(CZ)、新品冷启动(SKU-1022 仅 6 周历史)与停产清库(SKU-1013)完整矩阵。
4. 重构 104 周历史销量波形（修复 9 月中秋暴跌、消除常规周机械平稳、引入月末冲量/月初回落与农历年货节梯度爬坡），
   并同步补足渠道明细、BOM、新原料、多仓效期批次、工艺节拍、商业活动、排产工单、销售订单与 SKU 画像，保证四页单源真值闭合。
"""

from __future__ import annotations

import logging
import math
import random
import sqlite3
import zlib
from collections import defaultdict
from datetime import date, timedelta
from typing import Any

import numpy as np

from backend.app.db.adapter import table_exists
from backend.app.db.connection import now_iso
from backend.app.db.seed_state import assert_demo_seed_allowed
from backend.app.services import seasonal_calendar

_LOG = logging.getLogger(__name__)


V11_SEED_FLAG = "v11_food_factory_26sku_v2"

# 原有 14 个 SKU 的真实食品厂季节形态映射与基准周均规模（保持各品量级与真实业务定位一致）
EXISTING_SKU_ARCHETYPES: dict[str, tuple[str, str]] = {
    # sku_id: (archetype, optional_second_channel)
    "SKU-1001": ("pastry_festive", "经销商"),       # 沙琪玛：糕点主力
    "SKU-1002": ("cny_gift", "经销商"),             # 酥心糖礼盒：年货+中秋礼盒王牌
    "SKU-1003": ("pastry_festive", "商超"),         # 凤梨酥：中秋+年货节令糕点
    "SKU-1004": ("candy_festive", "电商"),          # 果汁软糖
    "SKU-1005": ("evergreen", "商超"),              # 花生酥：常青休闲零食
    "SKU-1006": ("pastry_festive", "商超"),         # 巧克力派
    "SKU-1007": ("summer_drink", "商超"),           # 乳酸菌饮品：夏季旺季短保饮料
    "SKU-1008": ("summer_drink", "商超"),           # 冰糖雪梨：夏季高温旺季饮料
    "SKU-1009": ("cny_gift", "商超"),               # 坚果礼盒：年货礼盒
    "SKU-1010": ("winter_warm", "电商"),            # 芝麻糊：秋冬季暖饮冲调
    "SKU-1011": ("evergreen", "电商"),              # 牛肉粒：常青高毛利零食
    "SKU-1012": ("candy_festive", "经销商"),        # 喜糖散装：婚庆+春节双峰
    "SKU-1013": ("discontinued", ""),               # 奶糖：停产
    "SKU-1014": ("intermittent", ""),               # 手工曲奇：长尾间歇
}

# 新增 12 个真实食品制造厂 SKU（补齐 6 大品类至每类 4~6 个单品，总计 26 SKU）
NEW_SKUS: list[dict[str, Any]] = [
    {
        "sku_id": "SKU-1015",
        "sku_name": "蛋黄酥礼盒 6枚",
        "brand": "智造食坊",
        "category": "糕点",
        "main_channel": "商超",
        "second_channel": "电商",
        "main_channel_share": 0.58,
        "main_line": "L2",
        "factory_code": "DG",
        "shelf_life_days": 60,
        "launch_date": "2023-06-01",
        "demand_class": "A-Y(节令爆品)",
        "owner": "计划-陈",
        "status": "在售",
        "seasonality_amp": 0.48,
        "confidence_band": 0.14,
        "notes": "中秋与年货节双峰核心礼盒装糕点，短保 60 天需紧盯效期",
        "unit_price": 84.50,
        "unit_cost": 52.80,
        "carton_qty": 12,
        "pallet_qty": 48,
        "archetype": "pastry_festive",
        "base_wk_qty": 760.0,
        "line_rate": 152.0,
        "bom": [("M-022", "咸蛋黄肉松馅", "kg", 0.36), ("M-032", "烘焙低筋小麦粉", "kg", 0.22), ("M-029", "彩印精品礼盒外箱", "套", 1.0)],
        "wh_profile": [("WH-DG", 0.45, 19.0, 0.72, 110.0), ("WH-JX", 0.35, 11.2, 0.68, 70.0), ("WH-TJ", 0.20, 21.0, 0.70, 40.0)],
    },
    {
        "sku_id": "SKU-1016",
        "sku_name": "肉松小贝 300g",
        "brand": "智造食坊",
        "category": "糕点",
        "main_channel": "商超",
        "second_channel": "便利店",
        "main_channel_share": 0.62,
        "main_line": "L2",
        "factory_code": "DG",
        "shelf_life_days": 75,
        "launch_date": "2023-09-01",
        "demand_class": "A-X(常青主力)",
        "owner": "计划-陈",
        "status": "在售",
        "seasonality_amp": 0.20,
        "confidence_band": 0.11,
        "notes": "高频复购常青烘焙大单品，商超月末补货节律显著",
        "unit_price": 62.40,
        "unit_cost": 38.90,
        "carton_qty": 16,
        "pallet_qty": 60,
        "archetype": "evergreen",
        "base_wk_qty": 960.0,
        "line_rate": 172.0,
        "bom": [("M-022", "咸蛋黄肉松馅", "kg", 0.28), ("M-032", "烘焙低筋小麦粉", "kg", 0.25), ("M-030", "食品级复合包装膜", "卷", 0.08)],
        "wh_profile": [("WH-DG", 0.46, 22.0, 0.78, 120.0), ("WH-JX", 0.34, 18.5, 0.74, 80.0), ("WH-TJ", 0.20, 20.0, 0.72, 40.0)],
    },
    {
        "sku_id": "SKU-1017",
        "sku_name": "中秋团圆月饼礼盒 720g",
        "brand": "智造礼宴",
        "category": "礼盒",
        "main_channel": "经销商",
        "second_channel": "商超",
        "main_channel_share": 0.64,
        "main_line": "L4",
        "factory_code": "DG",
        "shelf_life_days": 120,
        "launch_date": "2023-05-01",
        "demand_class": "A-Z(强节令)",
        "owner": "计划-林",
        "status": "在售",
        "seasonality_amp": 0.78,
        "confidence_band": 0.18,
        "notes": "极致中秋节令礼盒，8-9 月出厂备货爆发 3 倍以上，冬季仅留少量团购伴手礼",
        "unit_price": 158.00,
        "unit_cost": 96.40,
        "carton_qty": 8,
        "pallet_qty": 36,
        "archetype": "mooncake_gift",
        "base_wk_qty": 460.0,
        "line_rate": 84.0,
        "bom": [("M-023", "月饼莲蓉馅", "kg", 0.55), ("M-029", "彩印精品礼盒外箱", "套", 1.0)],
        "wh_profile": [("WH-DG", 0.48, 28.0, 0.52, 40.0), ("WH-JX", 0.32, 24.0, 0.48, 30.0), ("WH-TJ", 0.20, 26.0, 0.55, 20.0)],
    },
    {
        "sku_id": "SKU-1018",
        "sku_name": "综合年货大礼包 1.5kg",
        "brand": "智造礼宴",
        "category": "礼盒",
        "main_channel": "经销商",
        "second_channel": "电商",
        "main_channel_share": 0.55,
        "main_line": "L4",
        "factory_code": "DG",
        "shelf_life_days": 240,
        "launch_date": "2023-10-01",
        "demand_class": "A-Z(强节令)",
        "owner": "计划-林",
        "status": "在售",
        "seasonality_amp": 0.65,
        "confidence_band": 0.16,
        "notes": "春节年货节梯度爬坡王牌，12 月中旬至春节前 2 周集中冲量",
        "unit_price": 146.00,
        "unit_cost": 92.00,
        "carton_qty": 6,
        "pallet_qty": 32,
        "archetype": "cny_gift",
        "base_wk_qty": 640.0,
        "line_rate": 86.0,
        "bom": [("M-024", "综合坚果干果包", "kg", 0.72), ("M-029", "彩印精品礼盒外箱", "套", 1.0)],
        "wh_profile": [("WH-DG", 0.44, 24.0, 0.82, 160.0), ("WH-JX", 0.36, 9.8, 0.78, 120.0), ("WH-TJ", 0.20, 18.0, 0.76, 60.0)],
    },
    {
        "sku_id": "SKU-1019",
        "sku_name": "薄荷硬糖 180g",
        "brand": "智造甜蜜",
        "category": "糖果",
        "main_channel": "便利店",
        "second_channel": "商超",
        "main_channel_share": 0.60,
        "main_line": "L1",
        "factory_code": "DG",
        "shelf_life_days": 360,
        "launch_date": "2023-03-01",
        "demand_class": "B-X(常青平稳)",
        "owner": "计划-陈",
        "status": "在售",
        "seasonality_amp": 0.16,
        "confidence_band": 0.10,
        "notes": "便利店收银台高频常青单品，全年动销平稳、月末补货节奏清晰",
        "unit_price": 42.80,
        "unit_cost": 25.40,
        "carton_qty": 24,
        "pallet_qty": 72,
        "archetype": "evergreen",
        "base_wk_qty": 480.0,
        "line_rate": 106.0,
        "bom": [("M-025", "薄荷冰片糖浆", "kg", 0.32), ("M-030", "食品级复合包装膜", "卷", 0.06)],
        "wh_profile": [("WH-DG", 0.45, 23.0, 0.84, 60.0), ("WH-JX", 0.33, 21.0, 0.80, 40.0), ("WH-TJ", 0.22, 22.0, 0.78, 30.0)],
    },
    {
        "sku_id": "SKU-1020",
        "sku_name": "高钙牛乳棒棒糖 240g",
        "brand": "智造甜蜜",
        "category": "糖果",
        "main_channel": "商超",
        "second_channel": "电商",
        "main_channel_share": 0.56,
        "main_line": "L1",
        "factory_code": "DG",
        "shelf_life_days": 300,
        "launch_date": "2023-08-01",
        "demand_class": "B-Y(节令常态)",
        "owner": "计划-陈",
        "status": "在售",
        "seasonality_amp": 0.32,
        "confidence_band": 0.13,
        "notes": "亲子渠道秋冬及春节返乡消费主力，年货与六一/中秋均有明显拉升",
        "unit_price": 51.20,
        "unit_cost": 31.10,
        "carton_qty": 20,
        "pallet_qty": 64,
        "archetype": "candy_festive",
        "base_wk_qty": 540.0,
        "line_rate": 98.0,
        "bom": [("M-025", "薄荷冰片糖浆", "kg", 0.28), ("M-030", "食品级复合包装膜", "卷", 0.07)],
        "wh_profile": [("WH-DG", 0.44, 21.0, 0.78, 80.0), ("WH-JX", 0.34, 17.5, 0.76, 50.0), ("WH-TJ", 0.22, 19.5, 0.75, 30.0)],
    },
    {
        "sku_id": "SKU-1021",
        "sku_name": "每日坚果混合装 750g",
        "brand": "智造轻食",
        "category": "零食",
        "main_channel": "电商",
        "second_channel": "商超",
        "main_channel_share": 0.62,
        "main_line": "L5",
        "factory_code": "FS",
        "shelf_life_days": 240,
        "launch_date": "2023-04-01",
        "demand_class": "A-X(常青主力)",
        "owner": "计划-吴",
        "status": "在售",
        "seasonality_amp": 0.26,
        "confidence_band": 0.12,
        "notes": "佛山厂零食线核心爆品，电商大促与年货节双重拉升",
        "unit_price": 89.60,
        "unit_cost": 55.20,
        "carton_qty": 10,
        "pallet_qty": 48,
        "archetype": "evergreen",
        "base_wk_qty": 820.0,
        "line_rate": 84.0,
        "bom": [("M-024", "综合坚果干果包", "kg", 0.58), ("M-030", "食品级复合包装膜", "卷", 0.08)],
        "wh_profile": [("WH-DG", 0.44, 20.0, 0.76, 100.0), ("WH-JX", 0.36, 12.0, 0.74, 80.0), ("WH-TJ", 0.20, 19.0, 0.72, 40.0)],
    },
    {
        "sku_id": "SKU-1022",
        "sku_name": "芥末夏威夷果 160g",
        "brand": "智造轻食",
        "category": "零食",
        "main_channel": "电商",
        "second_channel": "便利店",
        "main_channel_share": 0.68,
        "main_line": "L5",
        "factory_code": "FS",
        "shelf_life_days": 180,
        "launch_date": "2026-10-26",
        "demand_class": "新品(冷启动)",
        "owner": "计划-吴",
        "status": "在售(新品)",
        "seasonality_amp": 0.28,
        "confidence_band": 0.22,
        "notes": "2026 年 10 月底刚上市新口味坚果，历史仅 6 周，按 KB-012 启用同品类类比品预测",
        "unit_price": 54.00,
        "unit_cost": 32.80,
        "carton_qty": 18,
        "pallet_qty": 60,
        "archetype": "evergreen",
        "base_wk_qty": 260.0,
        "line_rate": 76.0,
        "cold_start_weeks": 6,
        "analog_sku_id": "SKU-1021",
        "analog_scale": 0.34,
        "bom": [("M-024", "综合坚果干果包", "kg", 0.32), ("M-030", "食品级复合包装膜", "卷", 0.06)],
        "wh_profile": [("WH-DG", 0.50, 18.0, 0.88, 50.0), ("WH-JX", 0.32, 14.0, 0.86, 30.0), ("WH-TJ", 0.18, 16.0, 0.85, 20.0)],
    },
    {
        "sku_id": "SKU-1023",
        "sku_name": "青梅绿茶 500ml",
        "brand": "智造清饮",
        "category": "饮料",
        "main_channel": "便利店",
        "second_channel": "商超",
        "main_channel_share": 0.55,
        "main_line": "L3",
        "factory_code": "DG",
        "shelf_life_days": 270,
        "launch_date": "2023-03-15",
        "demand_class": "A-Y(夏季旺季)",
        "owner": "计划-林",
        "status": "在售",
        "seasonality_amp": 0.44,
        "confidence_band": 0.14,
        "notes": "典型反季互补大单品：6~8 月高温爆发、冬季自然回落，与冬烘冲调形成产能平衡",
        "unit_price": 46.50,
        "unit_cost": 27.60,
        "carton_qty": 15,
        "pallet_qty": 56,
        "archetype": "summer_drink",
        "base_wk_qty": 920.0,
        "line_rate": 86.0,
        "bom": [("M-026", "浓缩青梅绿茶液", "L", 0.45), ("M-031", "无菌PET饮品瓶坯", "个", 1.0)],
        "wh_profile": [("WH-DG", 0.44, 34.0, 0.68, 60.0), ("WH-JX", 0.34, 25.0, 0.70, 40.0), ("WH-TJ", 0.22, 32.0, 0.66, 30.0)],
    },
    {
        "sku_id": "SKU-1024",
        "sku_name": "电解质椰子水 350ml",
        "brand": "智造清饮",
        "category": "饮料",
        "main_channel": "便利店",
        "second_channel": "电商",
        "main_channel_share": 0.58,
        "main_line": "L3",
        "factory_code": "DG",
        "shelf_life_days": 180,
        "launch_date": "2024-02-01",
        "demand_class": "B-Y(夏季旺季)",
        "owner": "计划-林",
        "status": "在售",
        "seasonality_amp": 0.40,
        "confidence_band": 0.14,
        "notes": "运动与夏季补水增长品，618 及暑期高温显著冲高",
        "unit_price": 58.20,
        "unit_cost": 35.10,
        "carton_qty": 12,
        "pallet_qty": 56,
        "archetype": "summer_drink",
        "base_wk_qty": 640.0,
        "line_rate": 82.0,
        "bom": [("M-027", "泰国椰子原汁", "L", 0.38), ("M-031", "无菌PET饮品瓶坯", "个", 1.0)],
        "wh_profile": [("WH-DG", 0.46, 28.0, 0.72, 50.0), ("WH-JX", 0.34, 22.0, 0.70, 40.0), ("WH-TJ", 0.20, 24.0, 0.68, 25.0)],
    },
    {
        "sku_id": "SKU-1025",
        "sku_name": "燕麦核桃营养粉 500g",
        "brand": "智造暖坊",
        "category": "冲调",
        "main_channel": "商超",
        "second_channel": "电商",
        "main_channel_share": 0.54,
        "main_line": "L6",
        "factory_code": "FS",
        "shelf_life_days": 360,
        "launch_date": "2023-09-01",
        "demand_class": "B-X(秋冬常青)",
        "owner": "计划-吴",
        "status": "在售",
        "seasonality_amp": 0.30,
        "confidence_band": 0.12,
        "notes": "早餐冲调主力品，秋冬季节与春节走亲访友送礼拉升显著",
        "unit_price": 61.80,
        "unit_cost": 37.90,
        "carton_qty": 12,
        "pallet_qty": 52,
        "archetype": "winter_warm",
        "base_wk_qty": 430.0,
        "line_rate": 36.0,
        "bom": [("M-028", "燕麦红糖姜粉基料", "kg", 0.46), ("M-030", "食品级复合包装膜", "卷", 0.07)],
        "wh_profile": [("WH-DG", 0.44, 21.0, 0.80, 60.0), ("WH-JX", 0.34, 18.0, 0.78, 40.0), ("WH-TJ", 0.22, 16.0, 0.76, 30.0)],
    },
    {
        "sku_id": "SKU-1026",
        "sku_name": "姜枣红糖热饮 300g",
        "brand": "智造暖坊",
        "category": "冲调",
        "main_channel": "电商",
        "second_channel": "商超",
        "main_channel_share": 0.60,
        "main_line": "L6",
        "factory_code": "FS",
        "shelf_life_days": 360,
        "launch_date": "2023-10-15",
        "demand_class": "A-Y(冬季旺季)",
        "owner": "计划-吴",
        "status": "在售",
        "seasonality_amp": 0.42,
        "confidence_band": 0.14,
        "notes": "典型冬季反季爆品，11 月至次年 2 月寒潮+年货节销量翻倍，与夏季饮料线完美互补",
        "unit_price": 49.50,
        "unit_cost": 29.20,
        "carton_qty": 16,
        "pallet_qty": 60,
        "archetype": "winter_warm",
        "base_wk_qty": 380.0,
        "line_rate": 34.0,
        "bom": [("M-028", "燕麦红糖姜粉基料", "kg", 0.38), ("M-030", "食品级复合包装膜", "卷", 0.06)],
        "wh_profile": [("WH-DG", 0.45, 19.0, 0.82, 50.0), ("WH-JX", 0.35, 11.0, 0.80, 40.0), ("WH-TJ", 0.20, 14.0, 0.78, 30.0)],
    },
]

# 新增丰沛原料（M-022..M-032 专用于 V11 26-SKU 基线，独立于 M-003/M-004/M-009/M-021 缺料测试链路；
# v14 中型厂扩容物料统一从 M-035+ 编号，严禁复用 M-029..M-032 导致跨品类编码碰撞）
NEW_MATERIALS: list[dict[str, Any]] = [
    {"id": "M-022", "name": "咸蛋黄肉松馅", "type": "核心馅料", "unit": "kg", "supplier": "高邮蛋品实业", "lt": 7, "oh": 6800.0, "ss": 2200.0, "it": 1500.0, "eta": "2026-12-11", "moq": 1000.0},
    {"id": "M-023", "name": "月饼莲蓉馅", "type": "核心馅料", "unit": "kg", "supplier": "湘潭莲业", "lt": 10, "oh": 4200.0, "ss": 1500.0, "it": 800.0, "eta": "2026-12-12", "moq": 800.0},
    {"id": "M-024", "name": "综合坚果干果包", "type": "核心原料", "unit": "kg", "supplier": "临安坚果供应链", "lt": 12, "oh": 9600.0, "ss": 3200.0, "it": 2400.0, "eta": "2026-12-11", "moq": 1200.0},
    {"id": "M-025", "name": "薄荷冰片糖浆", "type": "核心基料", "unit": "kg", "supplier": "广州香精糖业", "lt": 7, "oh": 4500.0, "ss": 1400.0, "it": 1000.0, "eta": "2026-12-10", "moq": 600.0},
    {"id": "M-026", "name": "浓缩青梅绿茶液", "type": "核心基料", "unit": "L", "supplier": "福建茶饮原液", "lt": 9, "oh": 5200.0, "ss": 1800.0, "it": 1200.0, "eta": "2026-12-11", "moq": 800.0},
    {"id": "M-027", "name": "泰国椰子原汁", "type": "核心基料", "unit": "L", "supplier": "海南椰品进口", "lt": 14, "oh": 4100.0, "ss": 1400.0, "it": 1000.0, "eta": "2026-12-12", "moq": 600.0},
    {"id": "M-028", "name": "燕麦红糖姜粉基料", "type": "核心原料", "unit": "kg", "supplier": "内蒙古谷物精磨", "lt": 10, "oh": 5400.0, "ss": 1800.0, "it": 1200.0, "eta": "2026-12-11", "moq": 800.0},
    {"id": "M-029", "name": "彩印精品礼盒外箱", "type": "包材", "unit": "套", "supplier": "东莞彩印包装", "lt": 7, "oh": 18500.0, "ss": 6000.0, "it": 5000.0, "eta": "2026-12-10", "moq": 3000.0},
    {"id": "M-030", "name": "食品级复合包装膜", "type": "包材", "unit": "卷", "supplier": "佛山新材薄膜", "lt": 5, "oh": 2600.0, "ss": 800.0, "it": 600.0, "eta": "2026-12-10", "moq": 200.0},
    {"id": "M-031", "name": "无菌PET饮品瓶坯", "type": "包材", "unit": "个", "supplier": "佛山塑业", "lt": 7, "oh": 24000.0, "ss": 8000.0, "it": 6000.0, "eta": "2026-12-10", "moq": 5000.0},
    {"id": "M-032", "name": "烘焙低筋小麦粉", "type": "核心原料", "unit": "kg", "supplier": "东莞益海粮油", "lt": 5, "oh": 8500.0, "ss": 2600.0, "it": 2000.0, "eta": "2026-12-10", "moq": 1500.0},
]

# 为扩充后 26 SKU 配套的新增商业活动（8 条已采纳 + 2 条待审核）
NEW_DEMAND_EVENTS: list[dict[str, Any]] = [
    {
        "event_id": "E41", "event_type": "促销", "sku_id": "SKU-1015", "sku_name": "蛋黄酥礼盒 6枚",
        "weeks": [("2026-12-14", 240.0), ("2026-12-21", 280.0)],
        "owner": "运营-周", "reason": "双12 与圣诞档期蛋黄酥礼盒商超端架主推", "source": "商超提报", "status": "已采纳",
    },
    {
        "event_id": "E42", "event_type": "大单", "sku_id": "SKU-1018", "sku_name": "综合年货大礼包 1.5kg",
        "weeks": [("2027-01-11", 420.0), ("2027-01-18", 680.0), ("2027-01-25", 520.0)],
        "owner": "销售-吴", "reason": "华南华东 14 家政企客户年货大礼包团购签约", "source": "大客户团购", "status": "已采纳",
    },
    {
        "event_id": "E43", "event_type": "促销", "sku_id": "SKU-1016", "sku_name": "肉松小贝 300g",
        "weeks": [("2026-12-28", 260.0), ("2027-01-04", 220.0)],
        "owner": "运营-周", "reason": "元旦跨年商超爆品堆头与直播间满减联动", "source": "电商提报", "status": "已采纳",
    },
    {
        "event_id": "E44", "event_type": "促销", "sku_id": "SKU-1021", "sku_name": "每日坚果混合装 750g",
        "weeks": [("2027-01-18", 480.0), ("2027-01-25", 420.0)],
        "owner": "运营-周", "reason": "天猫京东年货节主会场每日坚果坑位锁定", "source": "平台大促", "status": "已采纳",
    },
    {
        "event_id": "E45", "event_type": "促销", "sku_id": "SKU-1026", "sku_name": "姜枣红糖热饮 300g",
        "weeks": [("2026-12-14", 180.0), ("2027-01-04", 210.0), ("2027-01-11", 190.0)],
        "owner": "运营-李", "reason": "寒潮降温季抖音达人专场冬季暖饮投放", "source": "电商提报", "status": "已采纳",
    },
    {
        "event_id": "E46", "event_type": "上新", "sku_id": "SKU-1022", "sku_name": "芥末夏威夷果 160g",
        "weeks": [("2026-12-21", 140.0), ("2026-12-28", 160.0)],
        "owner": "市场-赵", "reason": "便利店首批 600 家门店新品陈列铺货", "source": "新品上市", "status": "已采纳",
    },
    {
        "event_id": "E47", "event_type": "大单", "sku_id": "SKU-1020", "sku_name": "高钙牛乳棒棒糖 240g",
        "weeks": [("2027-01-11", 220.0), ("2027-01-18", 280.0)],
        "owner": "销售-吴", "reason": "区域经销商春节返乡亲子糖果专柜备货单", "source": "经销商提报", "status": "已采纳",
    },
    {
        "event_id": "E48", "event_type": "促销", "sku_id": "SKU-1018", "sku_name": "综合年货大礼包 1.5kg",
        "weeks": [("2027-02-08", -260.0), ("2027-02-15", -220.0)],
        "owner": "计划-林", "reason": "年货节大促后渠道透支自然回落修正", "source": "计划员校正", "status": "已采纳",
    },
    {
        "event_id": "E49", "event_type": "促销", "sku_id": "SKU-1025", "sku_name": "燕麦核桃营养粉 500g",
        "weeks": [("2027-01-18", 240.0), ("2027-01-25", 200.0)],
        "owner": "运营-李", "reason": "春节孝心礼盒组合装加档提报（待审批）", "source": "商超提报", "status": "待审核",
    },
    {
        "event_id": "E50", "event_type": "竞品", "sku_id": "SKU-1023", "sku_name": "青梅绿茶 500ml",
        "weeks": [("2027-01-04", -120.0), ("2027-01-11", -120.0)],
        "owner": "销售-吴", "reason": "竞品冬季餐饮渠道低价清库分流评估（待审批）", "source": "市场情报", "status": "待审核",
    },
]

# 新增 12 张齐套排产工单（全部齐套，且 L1 新工单交期 >= 12-18 避免干扰 L1 首周插槽回填测试）
NEW_WORK_ORDERS: list[dict[str, Any]] = [
    {"mo_id": "MO-2612-101", "sku_id": "SKU-1015", "line": "L2", "fac": "DG", "qty": 760.0, "due": "2026-12-13", "prio": "高"},
    {"mo_id": "MO-2612-102", "sku_id": "SKU-1016", "line": "L2", "fac": "DG", "qty": 980.0, "due": "2026-12-16", "prio": "高"},
    {"mo_id": "MO-2612-103", "sku_id": "SKU-1017", "line": "L4", "fac": "DG", "qty": 320.0, "due": "2026-12-18", "prio": "中"},
    {"mo_id": "MO-2612-104", "sku_id": "SKU-1018", "line": "L4", "fac": "DG", "qty": 780.0, "due": "2026-12-14", "prio": "高"},
    {"mo_id": "MO-2612-105", "sku_id": "SKU-1019", "line": "L1", "fac": "DG", "qty": 520.0, "due": "2026-12-18", "prio": "中"},
    {"mo_id": "MO-2612-106", "sku_id": "SKU-1020", "line": "L1", "fac": "DG", "qty": 620.0, "due": "2026-12-19", "prio": "中"},
    {"mo_id": "MO-2612-107", "sku_id": "SKU-1021", "line": "L5", "fac": "FS", "qty": 860.0, "due": "2026-12-12", "prio": "高"},
    {"mo_id": "MO-2612-108", "sku_id": "SKU-1022", "line": "L5", "fac": "FS", "qty": 320.0, "due": "2026-12-17", "prio": "中"},
    {"mo_id": "MO-2612-109", "sku_id": "SKU-1023", "line": "L3", "fac": "DG", "qty": 680.0, "due": "2026-12-15", "prio": "中"},
    {"mo_id": "MO-2612-110", "sku_id": "SKU-1024", "line": "L3", "fac": "DG", "qty": 520.0, "due": "2026-12-19", "prio": "中"},
    {"mo_id": "MO-2612-111", "sku_id": "SKU-1025", "line": "L6", "fac": "FS", "qty": 460.0, "due": "2026-12-14", "prio": "中"},
    {"mo_id": "MO-2612-112", "sku_id": "SKU-1026", "line": "L6", "fac": "FS", "qty": 440.0, "due": "2026-12-17", "prio": "高"},
]

# 产线能力按 26 SKU 真实体量校准（保持 L1 既有节拍与工单槽位测试 100% 一致；L2/L4 启早中双班使常规周负荷 80–90%、双12/年货节高峰局部突破 105–120% 触发排产张力）
LINE_CAPACITY_CALIBRATION: dict[str, dict[str, Any]] = {
    "L2": {"std_rate": 210.0, "eff_ratio": 0.95, "net_rate": 199.5, "workdays_per_wk": 6, "hours_per_day": 14.0},
    "L3": {"std_rate": 96.0, "eff_ratio": 0.94, "net_rate": 90.24, "workdays_per_wk": 6, "hours_per_day": 10.5},
    "L4": {"std_rate": 124.0, "eff_ratio": 0.95, "net_rate": 117.8, "workdays_per_wk": 6, "hours_per_day": 12.0},
    "L5": {"std_rate": 112.0, "eff_ratio": 0.95, "net_rate": 106.4, "workdays_per_wk": 6, "hours_per_day": 10.0},
    "L6": {"std_rate": 48.0, "eff_ratio": 0.96, "net_rate": 46.08, "workdays_per_wk": 6, "hours_per_day": 9.5},
}

# 幂等目标工艺节拍（避免重复乘倍导致漂移；保护 L1 既有测试节拍不动）
TARGET_ROUTING_RATES: dict[tuple[str, str], float] = {
    ("SKU-1001", "L2"): 225.0,
    ("SKU-1002", "L2"): 205.0,
    ("SKU-1003", "L2"): 175.0,
    ("SKU-1006", "L2"): 195.0,
    ("SKU-1014", "L2"): 155.0,
    ("SKU-1015", "L2"): 200.0,
    ("SKU-1016", "L2"): 220.0,
    ("SKU-1007", "L3"): 148.0,
    ("SKU-1008", "L3"): 105.0,
    ("SKU-1023", "L3"): 106.0,
    ("SKU-1024", "L3"): 98.0,
    ("SKU-1002", "L4"): 140.0,
    ("SKU-1005", "L4"): 135.0,
    ("SKU-1009", "L4"): 98.0,
    ("SKU-1017", "L4"): 120.0,
    ("SKU-1018", "L4"): 125.0,
    ("SKU-1011", "L5"): 96.0,
    ("SKU-1005", "L5"): 90.0,
    ("SKU-1021", "L5"): 104.0,
    ("SKU-1022", "L5"): 94.0,
    ("SKU-1010", "L6"): 38.0,
    ("SKU-1025", "L6"): 44.0,
    ("SKU-1026", "L6"): 42.0,
}


def _reconstruct_existing_104w_history(conn: sqlite3.Connection, hist_dates: list[date]) -> dict[str, int]:
    """重构既有 14 SKU 的 104 周自然销量波形（保留断货/重复/清洗留痕，彻底修复 9 月中秋暴跌与机械平直）。"""
    rows = conn.execute(
        """
        SELECT id, week_start, sku_id, sku_name, category, channel, actual_qty, raw_qty, order_qty,
               stockout_days, is_duplicate, quality_flag, unit_price, discount_rate
        FROM sales_history
        ORDER BY sku_id, week_start, id
        """
    ).fetchall()

    sku_meta = {
        str(r["sku_id"]): dict(r)
        for r in conn.execute("SELECT * FROM skus").fetchall()
    }
    # 统计每个已有 SKU 在各周的总实绩均值（仅取正常非重复正销量周）
    sku_wk_sums: dict[str, dict[str, float]] = defaultdict(lambda: defaultdict(float))
    existing_pairs: set[tuple[str, str, str]] = set()
    for r in rows:
        if str(r["is_duplicate"] or "否") != "否":
            continue
        sid = str(r["sku_id"])
        ws = str(r["week_start"])[:10]
        ch = str(r["channel"] or "商超")
        existing_pairs.add((sid, ws, ch))
        if int(r["stockout_days"] or 0) == 0 and float(r["actual_qty"] or 0.0) > 0:
            sku_wk_sums[sid][ws] += float(r["actual_qty"] or 0.0)

    sku_base_mean: dict[str, float] = {}
    for sid, wk_map in sku_wk_sums.items():
        vals = [v for v in wk_map.values() if v > 0]
        sku_base_mean[sid] = float(np.mean(vals)) if vals else 400.0

    # 先按渠道收集每个 (sku, week) 当前已有渠道数，决定分渠占比
    sku_channels: dict[str, list[str]] = defaultdict(list)
    for r in rows:
        if str(r["is_duplicate"] or "否") != "否":
            continue
        sid = str(r["sku_id"])
        ch = str(r["channel"] or "商超")
        if ch not in sku_channels[sid]:
            sku_channels[sid].append(ch)

    # 给只有单一渠道的主力 SKU 补充第二渠道，提升渠道维度真实密度
    extra_channel_rows: list[tuple[Any, ...]] = []
    updated = 0

    first_d = hist_dates[0]
    span_days = max(1, (hist_dates[-1] - first_d).days)

    # 按 id 更新已有正常行
    for r in rows:
        sid = str(r["sku_id"])
        if str(r["is_duplicate"] or "否") != "否":
            continue
        qflag = str(r["quality_flag"] or "正常")
        so_days = int(r["stockout_days"] or 0)
        old_act = float(r["actual_qty"] or 0.0)
        if so_days > 0 or qflag not in ("正常", ""):
            # 保留断货、负值归零、异常平滑等清洗教学与测试样例
            continue
        arch, sec_ch = EXISTING_SKU_ARCHETYPES.get(sid, ("standard", ""))
        if arch in ("discontinued", "intermittent"):
            continue
        if old_act <= 0:
            continue

        ws_str = str(r["week_start"])[:10]
        try:
            d = date.fromisoformat(ws_str)
        except ValueError:
            continue
        ch = str(r["channel"] or "商超")
        s_info = sku_meta.get(sid, {})
        cat = str(s_info.get("category") or r["category"] or "零食")
        main_share = float(s_info.get("main_channel_share") or 0.62)
        main_ch = str(s_info.get("main_channel") or ch)

        # 该 SKU 是否将由单渠道拆分为双渠道
        has_single = len(sku_channels.get(sid, [])) == 1 and bool(sec_ch) and sec_ch != ch
        if has_single:
            ch_share = main_share
        elif len(sku_channels.get(sid, [])) >= 2:
            ch_share = main_share if ch == main_ch else (1.0 - main_share) / max(1, len(sku_channels[sid]) - 1)
        else:
            ch_share = 1.0

        base_mean = sku_base_mean.get(sid, old_act)
        # 年度自然成长 (+5.5% 两年缓慢抬升) + 真实食品厂节令/月末波动 + 确定性业务随机扰动 (±5.5%)
        prog = (d - first_d).days / span_days
        growth = 0.965 + 0.065 * prog
        mult = seasonal_calendar.realistic_sku_weekly_multiplier(d, category=cat, archetype=arch, channel=ch)
        rng = random.Random(zlib.crc32(f"v11|{sid}|{ch}|{ws_str}".encode("utf-8")))
        jitter = max(0.84, min(1.18, rng.gauss(1.0, 0.052)))
        new_qty = float(round(max(20.0, base_mean * ch_share * growth * mult * jitter), 0))

        conn.execute(
            """
            UPDATE sales_history
            SET actual_qty = ?, raw_qty = ?, order_qty = ?, channel_sellout_qty = ?, uncensored_qty = ?
            WHERE id = ?
            """,
            (new_qty, new_qty, new_qty, new_qty, new_qty, int(r["id"])),
        )
        updated += 1

        # 如果原为单渠道，追加对应第二渠道记录，保持总量级真实且渠道分布饱满
        if has_single and (sid, ws_str, sec_ch) not in existing_pairs:
            existing_pairs.add((sid, ws_str, sec_ch))
            sec_share = max(0.20, 1.0 - main_share)
            mult2 = seasonal_calendar.realistic_sku_weekly_multiplier(d, category=cat, archetype=arch, channel=sec_ch)
            rng2 = random.Random(zlib.crc32(f"v11|{sid}|{sec_ch}|{ws_str}".encode("utf-8")))
            jitter2 = max(0.84, min(1.18, rng2.gauss(1.0, 0.055)))
            sec_qty = float(round(max(15.0, base_mean * sec_share * growth * mult2 * jitter2), 0))
            we_str = (d + timedelta(days=6)).isoformat()
            price = float(s_info.get("unit_price") or r["unit_price"] or 50.0)
            disc = float(r["discount_rate"] or 1.0)
            extra_channel_rows.append(
                (
                    ws_str, we_str, sid, str(s_info.get("sku_name") or r["sku_name"]), cat, sec_ch,
                    sec_qty, sec_qty, 0.0, sec_qty, 0, "否", "正常", "", sec_qty,
                    "HIST-V11-CH", round(price, 2), disc, sec_qty,
                )
            )

    if extra_channel_rows:
        conn.executemany(
            """
            INSERT INTO sales_history
            (week_start, week_end, sku_id, sku_name, category, channel, order_qty, raw_qty, clean_adj,
             actual_qty, stockout_days, is_duplicate, quality_flag, anomaly_note, uncensored_qty,
             clean_batch_id, unit_price, discount_rate, channel_sellout_qty)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            extra_channel_rows,
        )
    return {"updated_existing_rows": updated, "added_second_channel_rows": len(extra_channel_rows)}


def _seed_new_skus_full_chain(conn: sqlite3.Connection, hist_dates: list[date], future_weeks: list[str]) -> dict[str, int]:
    """插入 12 个新 SKU 及其全链路关联表（主数据/104周分渠历史/新原料/BOM/成品库存/节拍/工艺/活动/因子/工单/订单）。"""
    ts = now_iso()
    first_d = hist_dates[0]
    span_days = max(1, (hist_dates[-1] - first_d).days)

    # 1) 新增原料与原料库存
    for m in NEW_MATERIALS:
        conn.execute(
            """
            INSERT OR IGNORE INTO materials (material_id, material_name, unit, supplier, lead_time_days, safety_stock, moq, notes)
            VALUES (?,?,?,?,?,?,?,?)
            """,
            (m["id"], m["name"], m["unit"], m["supplier"], m["lt"], m["ss"], m["moq"], "V11 食品厂全品类扩充原料"),
        )
        conn.execute(
            """
            INSERT OR IGNORE INTO material_inventory
            (material_id, material_name, material_type, unit, on_hand, safety_stock, in_transit, eta_date,
             lead_time_days, supplier, plan_week_demand, plan_week_gap, status, jan_gross_demand, jan_net_gap,
             time_risk, notes, moq, min_shelf_life_days)
            VALUES (?,?,?,?,?,?,?,?,?,?,0,0,'充足',0,0,'正常','V11 丰沛库存原料',?,180)
            """,
            (m["id"], m["name"], m["type"], m["unit"], m["oh"], m["ss"], m["it"], m["eta"], m["lt"], m["supplier"], m["moq"]),
        )

    # 2) 新增 SKU 主数据 + 104 周分渠道历史 + BOM + 节拍 + 成品库存 + 类比映射
    hist_batch: list[tuple[Any, ...]] = []
    sku_inserted = 0
    for spec in NEW_SKUS:
        sid = spec["sku_id"]
        gross_margin = round((spec["unit_price"] - spec["unit_cost"]) / max(spec["unit_price"], 1.0), 4)
        cur = conn.execute(
            """
            INSERT OR IGNORE INTO skus
            (sku_id, sku_name, brand, category, main_channel, second_channel, main_channel_share, main_line,
             factory_code, unit, shelf_life_days, launch_date, demand_class, owner, status,
             seasonality_amp, confidence_band, notes, unit_price, unit_cost, carton_qty, gross_margin, pallet_qty)
            VALUES (?,?,?,?,?,?,?,?,?,'箱',?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                sid, spec["sku_name"], spec["brand"], spec["category"],
                spec["main_channel"], spec["second_channel"], spec["main_channel_share"], spec["main_line"],
                spec["factory_code"], spec["shelf_life_days"], spec["launch_date"], spec["demand_class"],
                spec["owner"], spec["status"], spec["seasonality_amp"], spec["confidence_band"],
                spec["notes"], spec["unit_price"], spec["unit_cost"], spec["carton_qty"], gross_margin, spec["pallet_qty"],
            ),
        )
        if cur.rowcount:
            sku_inserted += 1

        # 类比品映射（新品冷启动）
        if spec.get("analog_sku_id"):
            try:
                conn.execute(
                    """
                    INSERT INTO sku_analog_map (sku_id, analog_sku_id, scale_factor, updated_at)
                    VALUES (?,?,?,?)
                    ON CONFLICT(sku_id) DO UPDATE SET
                        analog_sku_id=excluded.analog_sku_id,
                        scale_factor=excluded.scale_factor,
                        updated_at=excluded.updated_at
                    """,
                    (sid, spec["analog_sku_id"], float(spec.get("analog_scale", 0.35)), ts),
                )
            except Exception as exc:
                _LOG.warning("food_factory_seed sku_analog_map upsert failed for %s: %s", sid, exc)

        # BOM 配方
        existing_bom = int(conn.execute("SELECT COUNT(*) FROM bom_items WHERE sku_id = ?", (sid,)).fetchone()[0])
        if existing_bom == 0:
            for mat_id, mat_name, mat_unit, usage in spec["bom"]:
                conn.execute(
                    """
                    INSERT INTO bom_items
                    (sku_id, sku_name, material_id, material_name, unit, usage_per_unit, notes, parent_code, child_type, scrap_rate, stage_name)
                    VALUES (?,?,?,?,?,?,'单耗为每 1 箱成品用量','','原料',0.02,'后道包装')
                    """,
                    (sid, spec["sku_name"], mat_id, mat_name, mat_unit, usage),
                )

        # SKU 产线标准节拍
        conn.execute(
            """
            INSERT INTO sku_line_rates (sku_id, line_code, net_rate, eff_factor, is_primary, updated_at)
            VALUES (?,?,?,1.0,1,?)
            ON CONFLICT(sku_id, line_code) DO UPDATE SET
                net_rate=excluded.net_rate,
                eff_factor=excluded.eff_factor,
                is_primary=excluded.is_primary,
                updated_at=excluded.updated_at
            """,
            (sid, spec["main_line"], float(spec["line_rate"]), ts),
        )

        # 工艺路线
        existing_rt = int(conn.execute("SELECT COUNT(*) FROM routing_operations WHERE sku_id = ?", (sid,)).fetchone()[0])
        if existing_rt == 0:
            conn.execute(
                """
                INSERT INTO routing_operations
                (sku_id, op_seq, op_name, line_code, std_rate, wait_after_hours, notes, station_count, aux_resource, max_wait_hours, crew_count, mold_count, is_primary)
                VALUES (?,1,'标准制程与自动装盒封箱',?,?,0.5,'V11 标准食品工艺路线',1,'',4.0,6,1,1)
                """,
                (sid, spec["main_line"], float(spec["line_rate"])),
            )

        # 成品库存总表
        base_wk = float(spec["base_wk_qty"])
        on_hand_tot = round(base_wk * 2.8, 0)
        in_transit_tot = round(base_wk * 0.35, 0)
        ss_tot = round(base_wk * 1.15, 0)
        cov_wks = round(on_hand_tot / max(base_wk, 1.0), 2)
        conn.execute(
            """
            INSERT OR IGNORE INTO finished_goods_inventory
            (sku_id, sku_name, on_hand, in_transit, safety_stock, avg_wk_demand, coverage_weeks, status, notes, min_shelf_life_days)
            VALUES (?,?,?,?,?,?,?,'正常','V11 全品类扩充库存',?)
            """,
            (sid, spec["sku_name"], on_hand_tot, in_transit_tot, ss_tot, base_wk, cov_wks, max(30, int(spec["shelf_life_days"] * 0.33))),
        )

        # 历史销量（新品冷启动仅生成末 N 周，其余生成完整 104 周 × 2 渠道）
        existing_hist = int(conn.execute("SELECT COUNT(*) FROM sales_history WHERE sku_id = ?", (sid,)).fetchone()[0])
        if existing_hist == 0:
            cold_n = int(spec.get("cold_start_weeks") or 0)
            target_dates = hist_dates[-cold_n:] if cold_n > 0 else hist_dates
            chs = [
                (spec["main_channel"], float(spec["main_channel_share"])),
                (spec["second_channel"], round(1.0 - float(spec["main_channel_share"]), 4)),
            ]
            for idx_d, d in enumerate(target_dates):
                ws_str = d.isoformat()
                we_str = (d + timedelta(days=6)).isoformat()
                if cold_n > 0:
                    # 新品上市前 6 周铺货爬坡（0.72 -> 1.15）
                    growth = 0.72 + 0.43 * (idx_d / max(1, cold_n - 1))
                else:
                    prog = (d - first_d).days / span_days
                    growth = 0.94 + 0.09 * prog
                for ch_name, ch_share in chs:
                    mult = seasonal_calendar.realistic_sku_weekly_multiplier(
                        d, category=spec["category"], archetype=spec["archetype"], channel=ch_name
                    )
                    rng = random.Random(zlib.crc32(f"v11new|{sid}|{ch_name}|{ws_str}".encode("utf-8")))
                    jitter = max(0.84, min(1.18, rng.gauss(1.0, 0.055)))
                    qty = float(round(max(12.0, base_wk * ch_share * growth * mult * jitter), 0))
                    hist_batch.append(
                        (
                            ws_str, we_str, sid, spec["sku_name"], spec["category"], ch_name,
                            qty, qty, 0.0, qty, 0, "否", "正常", "", qty,
                            "HIST-V11-26SKU", float(spec["unit_price"]), 1.0, qty,
                        )
                    )

    if hist_batch:
        conn.executemany(
            """
            INSERT INTO sales_history
            (week_start, week_end, sku_id, sku_name, category, channel, order_qty, raw_qty, clean_adj,
             actual_qty, stockout_days, is_duplicate, quality_flag, anomaly_note, uncensored_qty,
             clean_batch_id, unit_price, discount_rate, channel_sellout_qty)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            hist_batch,
        )

    # 3) 商业活动与周度拆解
    ev_inserted = 0
    for ev in NEW_DEMAND_EVENTS:
        exists = conn.execute("SELECT 1 FROM demand_events WHERE event_id = ?", (ev["event_id"],)).fetchone()
        if exists:
            continue
        wks = ev["weeks"]
        total_imp = round(sum(q for _, q in wks), 1)
        conn.execute(
            """
            INSERT INTO demand_events
            (event_id, event_type, sku_id, sku_name, start_week, end_week, total_impact, owner, reason, created_at, source, status, notes)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                ev["event_id"], ev["event_type"], ev["sku_id"], ev["sku_name"],
                wks[0][0], wks[-1][0], total_imp, ev["owner"], ev["reason"], ts,
                ev["source"], ev["status"], "V11 全品类扩充商业活动",
            ),
        )
        for ws, dq in wks:
            we = (date.fromisoformat(ws) + timedelta(days=6)).isoformat()
            conn.execute(
                """
                INSERT INTO event_weekly_impacts (event_id, week_start, week_end, sku_id, delta_qty, status, event_type, notes)
                VALUES (?,?,?,?,?,?,?,?)
                """,
                (ev["event_id"], ws, we, ev["sku_id"], dq, ev["status"], ev["event_type"], ev["reason"]),
            )
        ev_inserted += 1

    # 4) 新增 SKU 因子贡献（确保 1 月年货节高峰周净因子贡献为正，消除原先年货节因子负向倒挂）
    fac_rows: list[tuple[Any, ...]] = []
    if future_weeks:
        # 仅在尚未写入过 SKU-1015 因子贡献时补齐
        has_new_fac = int(conn.execute("SELECT COUNT(*) FROM factor_contributions WHERE sku_id = 'SKU-1015'").fetchone()[0])
        if has_new_fac == 0:
            promo_map = [
                ("SKU-1015", "蛋黄酥礼盒 6枚", "促销", "营销", {"2026-12-14": 120.0, "2027-01-11": 160.0, "2027-01-18": 220.0, "2027-01-25": 180.0}),
                ("SKU-1016", "肉松小贝 300g", "渠道铺货", "渠道", {"2026-12-07": 90.0, "2026-12-14": 110.0, "2027-01-04": 120.0, "2027-01-18": 140.0}),
                ("SKU-1018", "综合年货大礼包 1.5kg", "直播投放", "营销", {"2026-12-14": 160.0, "2027-01-11": 240.0, "2027-01-18": 360.0, "2027-01-25": 310.0}),
                ("SKU-1021", "每日坚果混合装 750g", "直播投放", "营销", {"2026-12-14": 150.0, "2027-01-18": 260.0, "2027-01-25": 220.0}),
                ("SKU-1026", "姜枣红糖热饮 300g", "促销", "营销", {"2026-12-14": 80.0, "2027-01-04": 90.0, "2027-01-18": 110.0}),
            ]
            for sid, sname, fname, ftype, wk_dict in promo_map:
                for ws, dq in wk_dict.items():
                    if ws in future_weeks:
                        fac_rows.append((ws, sid, sname, fname, ftype, dq, "正向" if dq >= 0 else "负向", "V11 全品类营销与渠道驱动因子"))
            if fac_rows:
                conn.executemany(
                    """
                    INSERT INTO factor_contributions (week_start, sku_id, sku_name, factor_name, factor_type, delta_qty, direction, notes)
                    VALUES (?,?,?,?,?,?,?,?)
                    """,
                    fac_rows,
                )

    # 5) 产线能力按 26 SKU 真实体量校准（只校准未来周历与 L2/L4/L5/L6 主表，绝不碰历史周历与 L1/L3）
    for lc, cfg in LINE_CAPACITY_CALIBRATION.items():
        weekly_h = cfg["workdays_per_wk"] * cfg["hours_per_day"]
        conn.execute(
            """
            UPDATE production_lines
            SET std_rate = ?, eff_ratio = ?, net_rate = ?, workdays_per_wk = ?, hours_per_day = ?, weekly_hours = ?
            WHERE line_code = ?
            """,
            (cfg["std_rate"], cfg["eff_ratio"], cfg["net_rate"], cfg["workdays_per_wk"], cfg["hours_per_day"], weekly_h, lc),
        )
        # 仅更新 >= 2026-12-07 的未来计划周历，不动任何历史周历（保护审计回归测试）
        rows_cal = conn.execute(
            "SELECT id, available_hours, base_workdays, holiday_off_days, planned_downtime_h, unplanned_down_h FROM line_weekly_calendar WHERE line_code = ? AND week_start >= '2026-12-07'",
            (lc,),
        ).fetchall()
        for rc in rows_cal:
            base_wd = max(int(rc["base_workdays"] or 6), int(cfg["workdays_per_wk"])) if lc == "L6" else int(rc["base_workdays"] or cfg["workdays_per_wk"])
            hol_off = int(rc["holiday_off_days"] or 0)
            act_wd = max(0, base_wd - hol_off)
            plan_dt = float(rc["planned_downtime_h"] or 0.0)
            unplan_dt = float(rc["unplanned_down_h"] or 0.0)
            avail_h = max(0.0, round(act_wd * float(cfg["hours_per_day"]) - plan_dt - unplan_dt, 2))
            eff_cap = round(avail_h * cfg["net_rate"], 1)
            theo_cap = round(avail_h * cfg["std_rate"], 1)
            conn.execute(
                """
                UPDATE line_weekly_calendar
                SET base_workdays = ?, actual_workdays = ?, available_hours = ?,
                    std_rate = ?, eff_ratio = ?, net_rate = ?, theoretical_cap = ?, effective_cap = ?
                WHERE id = ?
                """,
                (base_wd, act_wd, avail_h, cfg["std_rate"], cfg["eff_ratio"], cfg["net_rate"], theo_cap, eff_cap, int(rc["id"])),
            )
    # 幂等刷新 L2/L3/L4/L5/L6 目标工艺节拍（保护 L1 既有测试节拍不动，绝不重复乘倍）
    for (sid_r, lc_r), target_r in TARGET_ROUTING_RATES.items():
        conn.execute(
            "UPDATE sku_line_rates SET net_rate = ? WHERE sku_id = ? AND line_code = ?",
            (target_r, sid_r, lc_r),
        )
        conn.execute(
            "UPDATE routing_operations SET std_rate = ? WHERE sku_id = ? AND line_code = ?",
            (target_r, sid_r, lc_r),
        )

    # 6) 新增 12 张齐套排产工单 + 配套销售订单
    line_names = {
        str(r["line_code"]): str(r["line_name"])
        for r in conn.execute("SELECT line_code, line_name FROM production_lines").fetchall()
    }
    sku_spec_map = {s["sku_id"]: s for s in NEW_SKUS}
    wo_inserted = 0
    for idx_w, wo in enumerate(NEW_WORK_ORDERS, start=1):
        if conn.execute("SELECT 1 FROM work_orders WHERE mo_id = ?", (wo["mo_id"],)).fetchone():
            continue
        sp = sku_spec_map[wo["sku_id"]]
        rate = float(sp["line_rate"])
        hours = round(wo["qty"] / max(rate, 1.0), 2)
        conn.execute(
            """
            INSERT INTO work_orders
            (mo_id, sku_id, sku_name, line_code, line_name, factory_code, plan_qty, plan_hours, setup_hours,
             net_rate, due_date, priority, is_frozen, kitting_status, shortage_detail, mat_demand_total,
             mat_gap_total, max_gap_ratio, freeze_note, notes, material_eta_date)
            VALUES (?,?,?,?,?,?,?,?,0.25,?,?,?,0,'齐套','',?,0.0,0.0,'','V11 全品类扩充齐套工单','2026-12-07')
            """,
            (
                wo["mo_id"], wo["sku_id"], sp["sku_name"], wo["line"], line_names.get(wo["line"], wo["line"]),
                wo["fac"], wo["qty"], hours, rate, wo["due"], wo["prio"], wo["qty"],
            ),
        )
        so_id = f"SO-2612-{100 + idx_w}"
        if not conn.execute("SELECT 1 FROM sales_orders WHERE order_id = ?", (so_id,)).fetchone():
            conn.execute(
                """
                INSERT INTO sales_orders
                (order_id, customer, channel, sku_id, sku_name, qty, unit, order_date, due_date, priority, order_type, status, linked_mo, notes)
                VALUES (?,?,?,?,?,?,'箱','2026-12-04',?,?,'常规补货','已确认',?,'V11 全品类配套订单')
                """,
                (so_id, f"{sp['main_channel']}核心客户", sp["main_channel"], wo["sku_id"], sp["sku_name"], round(wo["qty"] * 0.72, 0), wo["due"], wo["prio"], wo["mo_id"]),
            )
        wo_inserted += 1

    # 7) 同步多仓占比、分仓效期库存与成品批次表
    wh_defaults = (("WH-DG", "华南东莞总仓", 0.45), ("WH-JX", "华东嘉兴中转仓", 0.35), ("WH-TJ", "华北天津分仓", 0.20))
    for spec in NEW_SKUS:
        sid = spec["sku_id"]
        for wh_code, wh_name, share in wh_defaults:
            conn.execute(
                "INSERT OR IGNORE INTO sku_warehouse_split (sku_id, warehouse_code, warehouse_name, share) VALUES (?,?,?,?)",
                (sid, wh_code, wh_name, share),
            )
        base_wk = float(spec["base_wk_qty"])
        total_life = int(spec["shelf_life_days"])
        for wh_code, dem_share, target_dos, life_ratio, extra_it in spec["wh_profile"]:
            wk_d = round(base_wk * dem_share, 1)
            daily_d = wk_d / 7.0
            oh_val = round(max(60.0, daily_d * target_dos), 0)
            ss_val = round(max(80.0, daily_d * 8.0), 0)
            it_val = round(extra_it, 0)
            rem_life = max(14, int(total_life * life_ratio))
            conn.execute(
                """
                INSERT INTO warehouse_sku_stock
                (warehouse_code, sku_id, on_hand, in_transit, safety_stock, avg_wk_demand, min_shelf_life_days, total_shelf_life_days)
                VALUES (?,?,?,?,?,?,?,?)
                ON CONFLICT(warehouse_code, sku_id) DO UPDATE SET
                    on_hand=excluded.on_hand,
                    in_transit=excluded.in_transit,
                    safety_stock=excluded.safety_stock,
                    avg_wk_demand=excluded.avg_wk_demand,
                    min_shelf_life_days=excluded.min_shelf_life_days,
                    total_shelf_life_days=excluded.total_shelf_life_days
                """,
                (wh_code, sid, oh_val, it_val, ss_val, wk_d, rem_life, total_life),
            )
            # 仅当成品批次表已启用（非空，如旧库已产生真实入库/放行记录）时才同步补齐新 SKU 批次；
            # 空表态保持为空，让库存工作台与发货首次初始化按 warehouse_sku_stock 统一生成全部 26 SKU 批次，避免漏掉老 14 SKU。
            has_existing_batches = int(
                conn.execute(
                    "SELECT COUNT(*) FROM finished_goods_batches WHERE sku_id <= 'SKU-1014'"
                ).fetchone()[0]
            )
            if has_existing_batches > 0:
                batch_no = f"LOT-{sid.replace('SKU-', '')}-{wh_code.replace('WH-', '')}-01"
                anchor_d = date(2026, 12, 7)
                exp_d = anchor_d + timedelta(days=rem_life)
                prod_d = exp_d - timedelta(days=total_life)
                try:
                    conn.execute(
                        """
                        INSERT OR IGNORE INTO finished_goods_batches
                        (batch_no, sku_id, sku_name, mo_id, line_code, warehouse_code, production_date, expiry_date,
                         total_shelf_life_days, qty, remaining_qty, status, qa_release_at, qa_checked_at, created_at, updated_at)
                        VALUES (?,?,?,'',?,?,?,?,?,?,?,'已放行',?,?,?,?)
                        """,
                        (
                            batch_no, sid, spec["sku_name"], spec["main_line"], wh_code,
                            prod_d.isoformat(), exp_d.isoformat(), total_life, oh_val, oh_val,
                            ts, ts, ts, ts,
                        ),
                    )
                except Exception as exc:
                    _LOG.warning("food_factory_seed finished_goods_batches seed skipped for %s/%s: %s", sid, wh_code, exc)

    # 重校准 3 仓容量上限，保持合理饱和度（东莞 ~76%、嘉兴 ~66%、天津 ~89%）
    target_sat = {"WH-DG": 0.76, "WH-JX": 0.66, "WH-TJ": 0.89}
    for wcode, sat in target_sat.items():
        row_u = conn.execute("SELECT SUM(on_hand) AS u FROM warehouse_sku_stock WHERE warehouse_code = ?", (wcode,)).fetchone()
        used = float(row_u["u"] or 0.0) if row_u else 0.0
        if used > 0:
            cap = round(max(6000.0, used / sat) / 100.0) * 100.0
            conn.execute("UPDATE warehouses SET capacity_cases = ? WHERE warehouse_code = ?", (cap, wcode))

    # 同步刷新所有 SKU 的 finished_goods_inventory 总表（以 warehouse_sku_stock 为唯一真值）
    for spec in NEW_SKUS:
        sid = spec["sku_id"]
        agg = conn.execute(
            "SELECT SUM(on_hand) AS oh, SUM(in_transit) AS it, SUM(safety_stock) AS ss, SUM(avg_wk_demand) AS wd FROM warehouse_sku_stock WHERE sku_id = ?",
            (sid,),
        ).fetchone()
        if agg and agg["oh"] is not None:
            oh = float(agg["oh"])
            wd = max(1.0, float(agg["wd"] or spec["base_wk_qty"]))
            conn.execute(
                "UPDATE finished_goods_inventory SET on_hand = ?, in_transit = ?, safety_stock = ?, avg_wk_demand = ?, coverage_weeks = ? WHERE sku_id = ?",
                (oh, float(agg["it"] or 0.0), float(agg["ss"] or 0.0), wd, round(oh / wd, 2), sid),
            )

    return {
        "new_skus": sku_inserted,
        "new_hist_rows": len(hist_batch),
        "new_events": ev_inserted,
        "new_work_orders": wo_inserted,
    }


def _recompute_all_sku_baselines_in_place(conn: sqlite3.Connection) -> dict[str, Any]:
    """用升级后的日历锁定多模型引擎，在当前生效版本（及历史比对版本）上为全部 26 SKU 原地重算真实基线与扇形置信带。"""
    from backend.app.services import forecasting

    ent = conn.execute("SELECT active_version, active_batch_id, as_of_date FROM enterprise_config WHERE id = 1").fetchone()
    active_ver = str(ent["active_version"]) if (ent and ent["active_version"]) else "v1.0"
    active_batch = str(ent["active_batch_id"]) if (ent and ent["active_batch_id"]) else "B20261207-03"

    wk_axis = [
        (str(r["week_start"]), str(r["week_end"]), str(r["month_key"]))
        for r in conn.execute(
            "SELECT DISTINCT week_start, week_end, month_key FROM forecast_baseline WHERE version = ? ORDER BY week_start",
            (active_ver,),
        ).fetchall()
    ]
    if not wk_axis:
        return {"updated": 0}
    future_dates = [date.fromisoformat(ws[:10]) for ws, _, _ in wk_axis]
    horizon = len(wk_axis)

    hist_by_sku: dict[str, list[tuple[str, float]]] = defaultdict(list)
    for r in conn.execute(
        """
        SELECT sku_id, week_start,
               SUM(COALESCE(uncensored_qty, actual_qty, 0)) AS qty,
               SUM(stockout_days) AS stockout_days
        FROM sales_history
        WHERE is_duplicate = '否'
        GROUP BY sku_id, week_start
        ORDER BY sku_id, week_start
        """
    ).fetchall():
        if int(r["stockout_days"] or 0) >= 5 and float(r["qty"] or 0.0) <= 0:
            continue
        if float(r["qty"] or 0.0) < 0:
            continue
        hist_by_sku[str(r["sku_id"])].append((str(r["week_start"])[:10], float(r["qty"] or 0.0)))

    sku_rows = conn.execute("SELECT * FROM skus ORDER BY sku_id").fetchall()
    peers_by_cat: dict[str, list[np.ndarray]] = defaultdict(list)
    peers_by_sku: dict[str, np.ndarray] = {}
    for s in sku_rows:
        sid = str(s["sku_id"])
        pts = hist_by_sku.get(sid, [])
        if len(pts) >= 24 and str(s["status"]) != "停产":
            arr = np.array([v for _, v in pts], dtype=float)
            peers_by_cat[str(s["category"])].append(arr)
            peers_by_sku[sid] = arr

    analog_rows = {
        str(r["sku_id"]): dict(r)
        for r in conn.execute("SELECT * FROM sku_analog_map").fetchall()
    } if table_exists(conn, "sku_analog_map") else {}

    core_candidates = ("Prophet", "Holt-Winters", "SARIMA", "LightGBM", "XGBoost")
    updated = 0
    core_wapes: list[float] = []

    for s in sku_rows:
        sid = str(s["sku_id"])
        sname = str(s["sku_name"])
        cat = str(s["category"])
        ch = str(s["main_channel"])
        band = float(s["confidence_band"] or 0.14)
        status = str(s["status"] or "在售")
        pts = hist_by_sku.get(sid, [])
        y = np.array([v for _, v in pts], dtype=float)
        h_dates = [date.fromisoformat(w) for w, _ in pts]
        hist_wks = len(y)
        zero_share = float(np.mean(y <= 0)) if hist_wks > 0 else 1.0
        peer_curves = peers_by_cat.get(cat, [])

        if status == "停产":
            best_model, best_wape, best_mae = "停产置0", 0.0, 0.0
            runner_up, runner_wape = "—", None
            reason = "停产 SKU 预测强制置 0"
            preds = np.zeros(horizon, dtype=float)
            eff_band = 0.0
            bias_base = 0.0
        elif hist_wks < 8:
            amap = analog_rows.get(sid) or {}
            analog_id = str(amap.get("analog_sku_id") or "")
            scale_f = float(amap.get("scale_factor") or 1.0)
            if analog_id and analog_id in peers_by_sku:
                # 借成熟类比品季节波形，按新品近 4 周实绩标定水平
                ref_curve = peers_by_sku[analog_id]
                ref_dates_pts = hist_by_sku.get(analog_id, [])
                ref_dates = [date.fromisoformat(w) for w, _ in ref_dates_pts]
                if len(ref_curve) >= 52 and len(ref_dates) == len(ref_curve):
                    ref_pred = forecasting._predict_prophet_style(ref_curve, horizon, hist_dates=ref_dates, future_dates=future_dates)
                    ref_recent = float(np.mean(ref_curve[-min(6, len(ref_curve)) :])) or 1.0
                    cur_recent = float(np.mean(y[-min(4, len(y)) :])) if len(y) > 0 else ref_recent * scale_f
                    preds = np.maximum(0.0, ref_pred * (cur_recent / ref_recent))
                else:
                    preds = forecasting._predict_analogous(y, [ref_curve * scale_f], horizon)
                analog_note = f"指定类比品 {analog_id}"
            else:
                preds = forecasting._predict_analogous(y, peer_curves, horizon)
                analog_note = "同品类成熟类比品"
            best_model = "类比品"
            best_wape, best_mae = forecasting._backtest_model(y, "类比品", peer_curves, hist_dates=h_dates)
            runner_up, runner_wape = "Holt-Winters", forecasting._backtest_model(y, "Holt-Winters", peer_curves, hist_dates=h_dates)[0]
            reason = f"历史仅 {hist_wks} 周（<8周），按 KB-012 启用类比品冷启动（{analog_note}）"
            eff_band = 0.16
            bias_base = 0.0
        elif zero_share >= 0.5:
            c_wape, c_mae = forecasting._backtest_model(y, "Croston", peer_curves, hist_dates=h_dates)
            if c_wape <= 45.0:
                best_model = "Croston"
                best_wape, best_mae = c_wape, c_mae
                runner_up, runner_wape = "Naive", forecasting._backtest_model(y, "Naive", peer_curves, hist_dates=h_dates)[0]
                reason = f"零销量周占比 {zero_share:.0%} ≥ 50%，按 KB-013 启用 Croston 间歇模型"
                preds = forecasting._forecast_with_model(y, "Croston", horizon, peer_curves, hist_dates=h_dates, future_dates=future_dates)
                eff_band = 0.24
            else:
                fb_scores: list[tuple[float, float, str]] = [(c_wape, c_mae, "Croston")]
                for m in core_candidates:
                    w, ma = forecasting._backtest_model(y, m, peer_curves, hist_dates=h_dates)
                    fb_scores.append((w, ma, m))
                fb_scores.sort(key=lambda x: (x[0], x[1]))
                best_wape, best_mae, best_model = fb_scores[0]
                runner_wape, _, runner_up = fb_scores[1]
                reason = f"零销量周占比 {zero_share:.0%}，Croston 回测误差偏高({c_wape}%)，已自动熔断择优切换为 {best_model} (WAPE={best_wape}%)"
                preds = forecasting._forecast_with_model(y, best_model, horizon, peer_curves, hist_dates=h_dates, future_dates=future_dates)
                eff_band = 0.22
            bias_base = 0.0
        else:
            scores: list[tuple[float, float, str]] = []
            for m in core_candidates:
                w, ma = forecasting._backtest_model(y, m, peer_curves, hist_dates=h_dates)
                scores.append((w, ma, m))
            scores.sort(key=lambda x: (x[0], x[1]))
            best_wape, best_mae, best_model = scores[0]
            runner_wape, _, runner_up = scores[1]
            reason = f"V11 日历锁定多模型滚动回测择优：{best_model} WAPE={best_wape}% 优于 {runner_up}({runner_wape}%)"
            preds = forecasting._forecast_with_model(y, best_model, horizon, peer_curves, hist_dates=h_dates, future_dates=future_dates)
            # 若选中的模型对强节令品振幅偏低，与日历锁定 Prophet 做 70/30 温和集成，杜绝基线退化成横线
            mean_p = float(np.mean(preds)) if len(preds) else 0.0
            if mean_p > 0 and float(np.std(preds)) / mean_p < 0.035 and len(y) >= 52:
                p_season = forecasting._predict_prophet_style(y, horizon, hist_dates=h_dates, future_dates=future_dates)
                preds = 0.35 * preds + 0.65 * p_season
            eff_band = min(0.14, max(0.06, band * 0.60))
            split_n = 4
            val_pred = forecasting._forecast_with_model(
                y[:-split_n], best_model, split_n, peer_curves, hist_dates=h_dates[:-split_n], future_dates=h_dates[-split_n:]
            )
            denom = float(np.sum(np.abs(y[-split_n:])))
            bias_base = round(float(np.sum(val_pred - y[-split_n:]) / denom) * 100.0, 1) if denom > 1e-6 else 0.0
            core_wapes.append(best_wape)

        conn.execute(
            """
            INSERT INTO sku_model_selection
            (sku_id, sku_name, selected_model, wape_baseline, wape_with_events, fva, mae,
             runner_up_model, runner_up_wape, selection_reason, history_weeks,
             bias_baseline, bias_with_events, degrade_note, notes)
            VALUES (?,?,?,?,NULL,NULL,?,?,?,?,?,?,NULL,'','V11 真实季节分解与多模型赛马校准')
            ON CONFLICT(sku_id) DO UPDATE SET
                sku_name=excluded.sku_name, selected_model=excluded.selected_model,
                wape_baseline=excluded.wape_baseline, mae=excluded.mae,
                runner_up_model=excluded.runner_up_model, runner_up_wape=excluded.runner_up_wape,
                selection_reason=excluded.selection_reason, history_weeks=excluded.history_weeks,
                bias_baseline=excluded.bias_baseline, notes=excluded.notes
            """,
            (sid, sname, best_model, best_wape, best_mae, runner_up, runner_wape, reason, hist_wks, bias_base),
        )

        # 写入活跃版本的 12 周基线（带自然扇形扩张置信带）
        for idx, (wk_s, wk_e, m_key) in enumerate(wk_axis):
            pt = round(float(preds[idx]), 1)
            step_band = min(0.36, eff_band * math.sqrt(1.0 + 0.14 * idx)) if eff_band > 0 else 0.0
            lo = round(max(0.0, pt * (1.0 - step_band)), 1)
            hi = round(pt * (1.0 + step_band), 1)
            conn.execute(
                """
                INSERT INTO forecast_baseline
                (version, week_start, week_end, month_key, sku_id, sku_name, category, main_channel,
                 baseline_qty, ci_lower, ci_upper, ci_level, selected_model, history_weeks, backtest_wape, notes)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,'80%',?,?,?,?)
                ON CONFLICT(version, sku_id, week_start) DO UPDATE SET
                    week_end=excluded.week_end, month_key=excluded.month_key, sku_name=excluded.sku_name,
                    category=excluded.category, main_channel=excluded.main_channel,
                    baseline_qty=excluded.baseline_qty, ci_lower=excluded.ci_lower, ci_upper=excluded.ci_upper,
                    selected_model=excluded.selected_model, history_weeks=excluded.history_weeks,
                    backtest_wape=excluded.backtest_wape, notes=excluded.notes
                """,
                (active_ver, wk_s, wk_e, m_key, sid, sname, cat, ch, pt, lo, hi, best_model, hist_wks, best_wape, "V11 日历锁定多模型基线"),
            )
            updated += 1

    # 更新当前版本元信息与目标经营额（匹配 26 SKU 真实体量）
    avg_wape = round(float(np.mean(core_wapes)), 1) if core_wapes else 7.2
    conn.execute(
        "UPDATE forecast_versions SET scope_text = ?, baseline_wape = ? WHERE version = ?",
        (f"{len(sku_rows)} SKU × {horizon} 周", avg_wape, active_ver),
    )

    # 清理旧 14-SKU 口径在 sop_consensus / target:* 留下的过期全局汇总缓存，让其自动从 26 SKU 实时重算
    conn.execute("DELETE FROM sop_consensus WHERE version = ? AND sku_id = 'ALL'", (active_ver,))
    conn.execute("DELETE FROM system_kv WHERE k IN ('target:gross_profit_8w', 'target:revenue_8w')")

    # 刷新全量 26 SKU 画像档案（若为首次建库初始化，保持初始画像版本严格为 v1）
    from backend.app.services import profiles

    p_stat = conn.execute(
        "SELECT COUNT(*) AS c, COALESCE(MAX(profile_version), 0) AS mx, SUM(CASE WHEN review_status != 'unseen' THEN 1 ELSE 0 END) AS rev FROM sku_profiles"
    ).fetchone()
    if p_stat and int(p_stat["mx"] or 0) <= 1 and int(p_stat["rev"] or 0) == 0:
        conn.execute("DELETE FROM sku_profiles")
        conn.execute("DELETE FROM sku_profile_revisions")
        profiles.generate_profiles_for_batch(conn, active_batch, generated_by="seed-bootstrap")
    else:
        profiles.generate_profiles_for_batch(conn, active_batch, generated_by="v11-food-factory-upgrade")
    return {"version": active_ver, "sku_count": len(sku_rows), "updated_rows": updated, "avg_wape": avg_wape}


def ensure_v11_food_factory_foundation(conn: sqlite3.Connection) -> dict[str, Any]:
    """幂等执行 V11 食品制造厂真实数据底盘升级（14 -> 26 SKU + 104 周真实季节波形 + 日历锁定多模型基线）。"""
    assert_demo_seed_allowed("food_factory_seed.ensure_v11_food_factory_foundation")
    flag = conn.execute("SELECT val FROM system_kv WHERE k = ?", (V11_SEED_FLAG,)).fetchone()
    if flag and str(flag["val"] or "") == "1":
        return {"changed": False}

    # 确定 104 周统一历史周轴（锚定到活跃版本首预测周的上一周）
    ent = conn.execute("SELECT active_version FROM enterprise_config WHERE id = 1").fetchone()
    active_ver = str(ent["active_version"]) if (ent and ent["active_version"]) else "v1.0"
    fut_rows = conn.execute(
        "SELECT DISTINCT week_start FROM forecast_baseline WHERE version = ? ORDER BY week_start",
        (active_ver,),
    ).fetchall()
    if not fut_rows:
        return {"changed": False, "reason": "no_forecast_axis"}
    future_weeks = [str(r["week_start"])[:10] for r in fut_rows]
    last_hist = date.fromisoformat(future_weeks[0]) - timedelta(days=7)
    hist_dates = [last_hist - timedelta(days=7 * i) for i in range(103, -1, -1)]

    # 1) 重构原有 14 SKU 的 104 周真实季节波形 + 补足双渠道
    r_hist = _reconstruct_existing_104w_history(conn, hist_dates)
    # 2) 扩充 12 个新 SKU 及其全链路关联数据
    r_new = _seed_new_skus_full_chain(conn, hist_dates, future_weeks)
    # 3) 用升级后的日历锁定多模型引擎原地重算全部 26 SKU 统计基线与扇形置信带
    r_base = _recompute_all_sku_baselines_in_place(conn)

    stamp = now_iso()
    if flag:
        conn.execute("UPDATE system_kv SET val = '1', updated_at = ? WHERE k = ?", (stamp, V11_SEED_FLAG))
    else:
        conn.execute("INSERT INTO system_kv (k, val, updated_at) VALUES (?, '1', ?)", (V11_SEED_FLAG, stamp))

    try:
        from backend.app.db.cache import bump_write_version

        bump_write_version(conn)
    except Exception as exc:
        _LOG.warning("ensure_v11_food_factory_foundation bump_write_version failed: %s", exc)
    return {"changed": True, "history_rebuilt": r_hist, "expansion": r_new, "baseline": r_base}


# ─────────────────────────────────────────────────────────────────────────────
# Wave 13–14 统一收口：食品标杆账套默认配置与种子预设（与运行时核心引擎解耦）
# ─────────────────────────────────────────────────────────────────────────────

DEFAULT_ENTERPRISE_PROFILE: dict[str, Any] = {
    "enterprise_name": "东莞鼎峰食品有限公司",
    "industry_tpl": "食品饮料",
    "planning_mode": "MTS 为主 + 礼盒 MTO",
    "planning_cycle": "周滚动 + 月度 S&OP",
    "timezone": "Asia/Shanghai",
    "as_of_date": "2026-12-07",
    "active_batch_id": "B20261207-03",
    "active_version": "v1.0",
    "active_sop_scene": "S1 加班扩能",
    "active_aps_plan": "方案C",
    "default_factory_code": "DG",
    "default_sku_id": "SKU-1002",
    "default_sku_name": "酥心糖礼盒 500g",
    "default_line_code": "L4",
    "default_line_name": "L4 礼盒线",
    "east_china_factory_tokens": ("苏州", "上海", "嘉兴", "杭州", "浙江", "江苏", "SZ"),
}


def build_aps_w2_seed_orders(week_start: date) -> list[tuple[Any, ...]]:
    assert_demo_seed_allowed("food_factory_seed.build_aps_w2_seed_orders")
    return [
        ("MO-2612-W201", "SKU-1004", "果汁软糖 200g", "L1", "L1 糖果线", "DG", 1480.0, 15.0, 0.5, 98.8, (week_start + timedelta(days=10)).isoformat(), "高", 0, "齐套", "", "第二周弹性滚动补库"),
        ("MO-2612-W207", "SKU-1012", "喜糖散装 5kg", "L1", "L1 糖果线", "DG", 1620.0, 16.4, 0.5, 98.8, (week_start + timedelta(days=13)).isoformat(), "中", 0, "齐套", "", "年货节糖果备货"),
        ("MO-2612-W202", "SKU-1001", "沙琪玛 480g", "L2", "L2 糕点线", "DG", 2250.0, 19.7, 0.75, 114.0, (week_start + timedelta(days=10)).isoformat(), "急", 0, "齐套", "", "双旦礼盒大促第二批备货"),
        ("MO-2612-W208", "SKU-1006", "巧克力派 6枚", "L2", "L2 糕点线", "DG", 1580.0, 13.9, 1.5, 114.0, (week_start + timedelta(days=13)).isoformat(), "高", 0, "齐套", "", "可可过敏原产线含 CIP 清洗"),
        ("MO-2612-W203", "SKU-1007", "乳酸菌饮品 330ml", "L3", "L3 饮料线", "DG", 1560.0, 19.8, 1.5, 78.96, (week_start + timedelta(days=11)).isoformat(), "高", 0, "齐套", "", "跨口味生产含无菌 CIP 深度清洗"),
        ("MO-2612-W204", "SKU-1002", "酥心糖礼盒 500g", "L4", "L4 礼盒线", "DG", 1280.0, 19.8, 1.0, 64.6, (week_start + timedelta(days=12)).isoformat(), "急", 0, "齐套", "", "春节礼盒第二批预备货"),
        ("MO-2612-W205", "SKU-1005", "花生酥 250g", "L5", "L5 零食线", "FS", 980.0, 16.4, 1.5, 59.85, (week_start + timedelta(days=11)).isoformat(), "中", 0, "齐套", "", "华东分仓坚果补货含 CIP 清洗"),
        ("MO-2612-W206", "SKU-1008", "坚果藕粉 500g", "L6", "L6 冲调线", "FS", 310.0, 18.0, 1.5, 12.48, (week_start + timedelta(days=13)).isoformat(), "中", 0, "齐套", "", "冬季冲调常备补库"),
    ]


def build_aps_default_downtime_event(pm_date: str) -> dict[str, Any]:
    assert_demo_seed_allowed("food_factory_seed.build_aps_default_downtime_event")
    return {
        "event_id": "DT-PM-V301",
        "line_code": "L2",
        "line_name": "L2 糕点线",
        "factory_code": "DG",
        "down_type": "计划保养",
        "start_date": pm_date,
        "end_date": pm_date,
        "impact_h": 4.0,
        "reason": "烘焙炉温校准与 CIP 预防性保养",
    }


DEFAULT_ROUTING_OPS: list[tuple[str, int, str, str, float, float, str]] = [
    ("SKU-1002", 1, "前道坚果焙烤配料", "L2", 120.0, 1.0, "前道烘焙后需冷却静置1h"),
    ("SKU-1002", 2, "后道礼盒装盒封箱", "L4", 95.0, 0.0, "依赖前道完工后开工"),
    ("SKU-1005", 1, "前道什锦内袋封装", "L1", 130.0, 0.5, "前道内袋封装静置0.5h"),
    ("SKU-1005", 2, "后道礼盒组合装盒", "L4", 95.0, 0.0, "依赖前道完工后开工"),
    ("SKU-1001", 1, "前道烘焙拌糖", "L2", 120.0, 2.0, "沙琪玛烘焙拌糖后静置冷却2h再切块"),
    ("SKU-1001", 2, "后道切块包装", "L2", 110.0, 0.0, "静置冷却完成后切块包装"),
    ("SKU-1007", 1, "前道发酵配料", "L3", 115.0, 4.0, "乳酸菌发酵配料后质检静置4h"),
    ("SKU-1007", 2, "后道灌装封口", "L3", 120.0, 0.0, "质检放行后灌装封口"),
]

DEFAULT_SECONDARY_RESOURCES: list[tuple[Any, ...]] = [
    ("MOLD-GIFT-01", "礼盒精密成型模 #1", "mold", 1, "DG", '["L4","L2"]', "礼盒与精品糕点共用唯一精密模具，严禁同时间槽冲突"),
    ("MOLD-PASTRY-01", "酥心/蛋卷成型压模 #1", "mold", 1, "DG", '["L2","L1"]', "高精密压模，单套有限资源"),
    ("SKILL-SENIOR-SETTER", "高级调机与换模技师池", "skill", 2, "DG", '["L1","L2","L3","L4","L5","L6"]', "全厂持证高级调机师共 2 名，同时最多支持 2 条线并行作业"),
    ("SKILL-CIP-CERT", "CIP 过敏原深洗认证技师", "skill", 1, "DG", '["L2","L3","L5"]', "唯一持证过敏原 CIP 验证员，严禁并行深洗冲突"),
]

DEFAULT_SKU_SECONDARY_REQS: list[tuple[Any, ...]] = [
    ("SKU-1002", "MOLD-GIFT-01", 1, "all"),
    ("SKU-1018", "MOLD-GIFT-01", 1, "all"),
    ("SKU-1009", "MOLD-GIFT-01", 1, "all"),
    ("SKU-1004", "MOLD-PASTRY-01", 1, "all"),
    ("SKU-1007", "SKILL-CIP-CERT", 1, "setup"),
    ("SKU-1002", "SKILL-SENIOR-SETTER", 1, "all"),
    ("SKU-1007", "SKILL-SENIOR-SETTER", 1, "all"),
    ("SKU-1005", "SKILL-SENIOR-SETTER", 1, "all"),
]

DEFAULT_BOM_STAGE_PRECEDENCE: list[tuple[Any, ...]] = [
    ("SKU-1002", "SKU-1004", 2.0, 48.0, "酥心糖礼盒需前道糖果内芯冷却定型 >=2h 且 <=48h 内装盒"),
    ("SKU-1018", "SKU-1005", 2.0, 36.0, "综合年货大礼包需前道零食内袋抽检放行 >=2h 且 <=36h 内组装"),
]

DEFAULT_STORAGE_BUFFERS: list[tuple[Any, ...]] = [
    ("BUF-COLD-DG", "东莞恒温冷库（饮料/乳品）", "DG", '["饮料","乳品"]', 9500.0, 4600.0, 72.0),
    ("BUF-WIP-PACK", "礼盒与糕点待装暂存区", "DG", '["礼盒","糕点"]', 7500.0, 3200.0, 48.0),
    ("BUF-FS-COOL", "佛山零食与糖果成品仓", "FS", '["糖果","零食","冲调"]', 11000.0, 4100.0, 96.0),
]

DEFAULT_SUBCONTRACT_ORDER_SEED: tuple[Any, ...] = (
    "SUB-MO-261201", "", "SUB-DG-PACK", "SKU-1002", "坚果大礼盒 1.5kg",
    900.0, "2026-12-09", "2026-12-09", 14, 1, "2026-12-11", "已下发委外",
    "年货礼盒旺季分流", "张厂长",
)

DEFAULT_SKU_UNIT_CONVERSIONS: list[tuple[str, str, str, float, str]] = [
    ("SKU-1002", "箱", "盒", round(1.0 / 12.0, 6), "1箱=12盒"),
    ("SKU-1004", "箱", "袋", round(1.0 / 24.0, 6), "1箱=24袋"),
    ("SKU-1007", "箱", "瓶", 0.025, "1箱=40瓶"),
    ("SKU-1001", "箱", "板", 40.0, "1板=40箱"),
]

DEFAULT_MDM_MAPPINGS: list[tuple[str, str, str, str, str]] = [
    ("sku", "SKU-1001", "金蝶ERP", "KD-TG-001", "经典奶糖标准装"),
    ("sku", "SKU-1002", "金蝶ERP", "KD-LH-002", "高端年货坚果礼盒"),
    ("sku", "SKU-1002", "抖音OMS", "DY-6901002", "过年坚果大红礼盒装"),
    ("sku", "SKU-1002", "车间MES", "MES-JGLH-02", "L4坚果礼盒成品"),
    ("sku", "SKU-1005", "金蝶ERP", "KD-LH-005", "什锦年货组合礼盒"),
    ("material", "M-001", "金蝶ERP", "MAT-HT-001", "进口核桃仁原料"),
    ("material", "M-003", "金蝶ERP", "MAT-LH-BOX", "烫金礼盒彩箱"),
    ("line", "L4", "车间MES", "LINE-PACK-04", "华东礼盒自动化包装4线"),
]

DEFAULT_SKU_ALIAS_PAIRS: tuple[tuple[str, str], ...] = (
    ("喜糖", "SKU-1012"), ("酥心糖礼盒", "SKU-1002"), ("酥心糖", "SKU-1002"), ("坚果礼盒", "SKU-1009"),
    ("沙琪玛", "SKU-1001"), ("凤梨酥", "SKU-1003"), ("软糖", "SKU-1004"), ("乳酸菌", "SKU-1005"),
    ("雪梨", "SKU-1006"), ("巧克力派", "SKU-1007"), ("牛肉干", "SKU-1008"), ("花生酥", "SKU-1010"),
    ("芝麻糊", "SKU-1011"), ("曲奇", "SKU-1013"), ("芒果干", "SKU-1014"),
)


def get_demo_warehouse_plan_specs(sid: str, idx: int) -> list[tuple[str, float, float, float, float]]:
    """标杆食品账套多仓健康度演示分布（供 sop 初始化演示仓网时调用）。"""
    assert_demo_seed_allowed("food_factory_seed.get_demo_warehouse_plan_specs")
    if sid in ("SKU-1002", "SKU-1009"):
        return [
            ("WH-DG", 0.44, 25.0, 0.76, 180.0),
            ("WH-JX", 0.36, 4.2, 0.72, 120.0),
            ("WH-TJ", 0.20, 20.0, 0.70, 60.0),
        ]
    if sid == "SKU-1003":
        return [
            ("WH-DG", 0.44, 22.0, 0.74, 120.0),
            ("WH-JX", 0.36, 4.6, 0.68, 90.0),
            ("WH-TJ", 0.20, 10.8, 0.70, 40.0),
        ]
    if sid == "SKU-1004":
        return [
            ("WH-DG", 0.44, 4.4, 0.72, 90.0),
            ("WH-JX", 0.36, 22.5, 0.74, 110.0),
            ("WH-TJ", 0.20, 10.5, 0.70, 40.0),
        ]
    if sid == "SKU-1005":
        return [
            ("WH-DG", 0.42, 18.0, 0.24, 0.0),
            ("WH-JX", 0.35, 16.5, 0.27, 0.0),
            ("WH-TJ", 0.23, 19.5, 0.64, 30.0),
        ]
    if sid == "SKU-1006":
        return [
            ("WH-DG", 0.44, 17.0, 0.28, 0.0),
            ("WH-JX", 0.34, 21.0, 0.74, 60.0),
            ("WH-TJ", 0.22, 11.2, 0.72, 40.0),
        ]
    if sid in ("SKU-1007", "SKU-1008"):
        return [
            ("WH-DG", 0.44, 46.0, 0.56, 80.0),
            ("WH-JX", 0.34, 21.5 if sid == "SKU-1007" else 11.0, 0.66, 50.0),
            ("WH-TJ", 0.22, 48.0, 0.50, 30.0),
        ]
    if idx % 2 == 0:
        return [
            ("WH-DG", 0.45, 22.0, 0.78, 120.0),
            ("WH-JX", 0.33, 11.5, 0.75, 80.0),
            ("WH-TJ", 0.22, 23.0, 0.72, 50.0),
        ]
    return [
        ("WH-DG", 0.45, 23.0, 0.80, 110.0),
        ("WH-JX", 0.33, 21.0, 0.76, 70.0),
        ("WH-TJ", 0.22, 24.0, 0.74, 40.0),
    ]


ENTERPRISE_ROLLOUT_SAMPLES: dict[str, dict[str, Any]] = {
    "skus": {
        "sample_rows": [
            ["SKU-1001", "沙琪玛经典装 500g", "糕点", "箱", "68.0", "180", "L2", "135.0"],
            ["SKU-1004", "果汁软糖 200g", "糖果", "箱", "54.0", "365", "L1", "110.7"],
        ],
        "dirty_sample_csv": (
            "sku_id,sku_name,category,unit,unit_price,shelf_life_days,main_line,net_rate\n"
            "SKU-1001,沙琪玛经典装 500g,糕点,箱,68.0,180,L2,135.0\n"
            "SKU-1001,重复编码沙琪玛,糕点,箱,68.0,180,L2,135.0\n"
            "SKU-9901,异常负保质期软糖,糖果,箱,-12.0,0,L99,0\n"
        ),
    },
    "bom": {
        "sample_rows": [
            ["SKU-1001", "M-001", "高筋面粉 25kg", "0.45", "1.5", "M-001-ALT", "1"],
            ["SKU-1004", "M-003", "浓缩果汁原浆", "0.28", "2.0", "M-003-ALT", "1"],
        ],
        "dirty_sample_csv": (
            "sku_id,material_id,material_name,qty_per_unit,scrap_rate_pct,alt_material_id,bom_level\n"
            "SKU-1001,M-001,高筋面粉 25kg,0.45,1.5,M-001-ALT,1\n"
            "SKU-NOT-EXIST,M-002,孤儿成品引用,0.30,1.0,,1\n"
            "SKU-1004,SKU-1004,自引用死循环物料,-0.5,2.0,,1\n"
        ),
    },
    "lines_calendars": {
        "sample_rows": [
            ["L1", "L1 糖果线", "东莞一厂", "8.0", "4.0", "MOLD-CANDY-A", ""],
            ["L4", "L4 礼盒线", "东莞一厂", "12.0", "4.0", "MOLD-GIFT-01", "华南协力包装厂"],
        ],
        "dirty_sample_csv": (
            "line_code,line_name,factory,hours_per_day,max_ot_hours,mold_pool,subcontract_vendor\n"
            "L1,L1 糖果线,东莞一厂,8.0,4.0,MOLD-CANDY-A,\n"
            "L1,重复产线L1,东莞一厂,28.0,-2.0,MOLD-CANDY-A,\n"
        ),
    },
    "inventory_batches": {
        "sample_rows": [
            ["WH-DG", "SKU-1001", "B20261201-01", "1800", "400", "0", "2026-12-09", "2027-05-30"],
            ["WH-JX", "SKU-1004", "B20261202-04", "620", "0", "120", "2026-12-10", "2027-11-30"],
        ],
        "dirty_sample_csv": (
            "warehouse_code,sku_id,batch_no,on_hand_qty,in_transit_qty,qms_hold_qty,eta_date,expiry_date\n"
            "WH-DG,SKU-1001,B20261201-01,1800,400,0,2026-12-09,2027-05-30\n"
            "WH-JX,SKU-1004,B20261202-04,-50,0,120,2026/99/99,2026-01-01\n"
        ),
    },
    "orders_workorders": {
        "sample_rows": [
            ["MO-2612-801", "SKU-1001", "L2", "1200", "300", "2026-12-08", "2026-12-11", "高"],
            ["MO-2612-802", "SKU-1004", "L1", "950", "0", "2026-12-09", "2026-12-13", "中"],
        ],
        "dirty_sample_csv": (
            "mo_id,sku_id,line_code,plan_qty,completed_qty,start_date,due_date,priority\n"
            "MO-2612-801,SKU-1001,L2,1200,300,2026-12-08,2026-12-11,高\n"
            "MO-2612-802,SKU-1004,L88,-200,500,2026-12-15,2026-12-10,高\n"
        ),
    },
}


# ── Wave 15 统一收口：食品标杆账套产线默认映射与演示种子 ─────────────────────

DEFAULT_LINE_POWER_KW: dict[str, float] = {
    "L1": 85.0,
    "L2": 145.0,
    "L3": 120.0,
    "L4": 65.0,
    "L5": 110.0,
    "L6": 90.0,
    "L7": 135.0,
    "L8": 150.0,
    "L9": 75.0,
    "L10": 95.0,
    "L11": 115.0,
    "L12": 130.0,
}

DEFAULT_CORE_LINE_CODES: tuple[str, ...] = ("L1", "L2", "L3", "L4", "L5", "L6")
DEFAULT_FALLBACK_LINE_LIST: list[str] = ["L1", "L2", "L3", "L4"]
DEFAULT_FIRST_LINE_CODE: str = "L1"
DEFAULT_BOTTLENECK_FALLBACK_LINE: str = "L2"
DEFAULT_PDM_MONITORED_LINE: str = "L3"
DEFAULT_PEGGING_ASSEMBLY_LINES: tuple[str, ...] = ("L4",)

DEFAULT_ORCHESTRATOR_ROUTING_MAP: dict[str, list[str]] = {
    "L4": ["L2", "L1"],
    "L2": ["L5", "L1"],
    "L3": ["L6"],
    "L5": ["L2"],
}
DEFAULT_ORCHESTRATOR_SHARED_LINES: list[str] = ["L1", "L2", "L4"]

DEFAULT_EQUIPMENT_FAULTS_SEED: list[tuple[Any, ...]] = [
    ("L1", "机械故障", "F-L1-M01", "熬糖锅搅拌轴承卡滞", 0.5, 3.0, 3.5, "SP-BRG-01", 1, "2026-11-03 09:10", "2026-11-03 12:40"),
    ("L1", "传感器故障", "F-L1-S02", "光电计数探头漂移", 0.3, 1.2, 1.5, "SP-SEN-01", 1, "2026-11-12 14:00", "2026-11-12 15:30"),
    ("L1", "模具异常", "F-L1-D01", "浇注模口堵塞清理", 0.5, 2.5, 3.0, "SP-NOZ-01", 1, "2026-11-21 10:20", "2026-11-21 13:20"),
    ("L2", "机械故障", "F-L2-M01", "隧道炉网带跑偏张紧", 0.8, 4.2, 5.0, "SP-BLT-02", 1, "2026-11-05 08:30", "2026-11-05 13:30"),
    ("L2", "电气故障", "F-L2-E01", "温控变频器过流报障", 1.0, 5.5, 6.5, "SP-INV-02", 1, "2026-11-14 11:00", "2026-11-14 17:30"),
    ("L2", "模具异常", "F-L2-D02", "成型压模顶针断裂", 1.5, 6.5, 8.0, "SP-PIN-02", 0, "2026-11-26 09:00", "2026-11-26 17:00"),
    ("L3", "CIP泵故障", "F-L3-C01", "CIP回流泵机械密封渗漏", 0.6, 3.4, 4.0, "SP-SEAL-03", 1, "2026-11-08 07:45", "2026-11-08 11:45"),
    ("L3", "电气故障", "F-L3-E02", "灌装伺服驱动器报错", 0.8, 4.2, 5.0, "SP-SRV-03", 1, "2026-11-19 13:15", "2026-11-19 18:15"),
    ("L3", "传感器故障", "F-L3-S01", "液位雷达失灵校准", 0.4, 1.6, 2.0, "SP-LVL-03", 1, "2026-11-29 10:00", "2026-11-29 12:00"),
    ("L4", "机械故障", "F-L4-M01", "礼盒折页吸盘气缸漏气", 0.5, 2.5, 3.0, "SP-CYL-04", 1, "2026-11-02 08:20", "2026-11-02 11:20"),
    ("L4", "模具异常", "F-L4-D01", "礼盒精密成型模定位销磨损", 1.0, 5.0, 6.0, "SP-MLD-04", 1, "2026-11-11 09:30", "2026-11-11 15:30"),
    ("L4", "电气故障", "F-L4-E01", "贴标视觉检测主控板故障", 2.0, 8.0, 10.0, "SP-CAM-04", 0, "2026-11-23 08:00", "2026-11-23 18:00"),
    ("L4", "机械故障", "F-L4-M02", "封箱皮带断裂更换", 0.5, 3.5, 4.0, "SP-BLT-04", 1, "2026-12-01 13:00", "2026-12-01 17:00"),
    ("L5", "机械故障", "F-L5-M01", "多头秤料斗弹簧疲劳", 0.5, 2.0, 2.5, "SP-SPR-05", 1, "2026-11-10 10:00", "2026-11-10 12:30"),
    ("L5", "电气故障", "F-L5-E01", "立式包装机热封温控失常", 0.8, 3.7, 4.5, "SP-HTR-05", 1, "2026-11-25 14:10", "2026-11-25 18:40"),
    ("L6", "机械故障", "F-L6-M01", "螺杆计量给料卡死", 0.6, 2.9, 3.5, "SP-SCR-06", 1, "2026-11-15 09:00", "2026-11-15 12:30"),
    ("L6", "传感器故障", "F-L6-S01", "金属检测机误报标定", 0.4, 1.6, 2.0, "SP-MET-06", 1, "2026-11-28 15:00", "2026-11-28 17:00"),
]

DEFAULT_SPARE_PARTS_SEED: list[tuple[Any, ...]] = [
    ("SP-CYL-04", "礼盒线吸盘气缸总成", "L4", "机械故障", 3, 12.0),
    ("SP-MLD-04", "礼盒精密定位销组件", "L4", "模具异常", 2, 16.0),
    ("SP-CAM-04", "贴标视觉检测主控板", "L4", "电气故障", 0, 18.0),
    ("SP-BLT-02", "糕点隧道炉耐高温网带", "L2", "机械故障", 2, 14.0),
    ("SP-PIN-02", "糕点成型压模顶针套件", "L2", "模具异常", 0, 16.0),
    ("SP-SEAL-03", "CIP泵机械密封件", "L3", "CIP泵故障", 4, 8.0),
    ("SP-SRV-03", "灌装伺服驱动模块", "L3", "电气故障", 1, 20.0),
    ("SP-BRG-01", "熬糖搅拌耐温轴承", "L1", "机械故障", 3, 12.0),
    ("SP-HTR-05", "立式包装热封加热棒", "L5", "电气故障", 5, 6.0),
    ("SP-SCR-06", "螺杆计量耐磨衬套", "L6", "机械故障", 2, 12.0),
]

DEFAULT_PEAK_PRESSURE_ORDERS_SEED: list[tuple[Any, ...]] = [
    ("MO-PEAK-L4-01", "L4", 1.5, "2026-12-09", "高", "[旺季压测] 京东年货节礼盒首波急单"),
    ("MO-PEAK-L4-02", "L4", 1.6, "2026-12-11", "高", "[旺季压测] 山姆年货礼盒备货单"),
    ("MO-PEAK-L4-03", "L4", 1.4, "2026-12-14", "中", "[旺季压测] 区域经销商礼盒加单"),
    ("MO-PEAK-L2-01", "L2", 1.5, "2026-12-10", "高", "[旺季压测] 商超烘焙礼盒旺季补单"),
    ("MO-PEAK-L2-02", "L2", 1.4, "2026-12-13", "高", "[旺季压测] 抖音年货直播糕点急单"),
    ("MO-PEAK-L1-01", "L1", 1.4, "2026-12-11", "中", "[旺季压测] 喜糖软糖年货散装加单"),
    ("MO-PEAK-L1-02", "L1", 1.3, "2026-12-15", "中", "[旺季压测] 华北KA糖果促销单"),
    ("MO-PEAK-L3-01", "L3", 1.2, "2026-12-12", "高", "[旺季压测] 宴席乳酸菌饮品急单"),
    ("MO-PEAK-L5-01", "L5", 1.5, "2026-12-10", "高", "[旺季压测] 年货坚果零食组合急单"),
    ("MO-PEAK-L5-02", "L5", 1.4, "2026-12-14", "中", "[旺季压测] 便利店渠道零食补货单"),
    ("MO-PEAK-L6-01", "L6", 1.5, "2026-12-11", "高", "[旺季压测] 礼盒配套冲调饮品急单"),
    ("MO-PEAK-L6-02", "L6", 1.4, "2026-12-15", "中", "[旺季压测] 冬季热饮冲调旺季单"),
]


# ── Wave 16 统一收口：食品标杆账套品类业务预设（品类价/保质期/设备/季节/天气/事件默认）──

FOOD_PREMIUM_CATEGORY_TOKEN: str = "礼盒"
FOOD_MOLD_EXTRA_CATEGORIES: tuple[str, ...] = ("糕点", "糖果", "礼盒")
FOOD_EQUIP_BY_CATEGORY: dict[str, str] = {
    "糕点": "隧道烤炉 + 枕式包装机 + 金检机",
    "糖果": "熬糖锅 + 浇注成型线 + 金检机",
    "礼盒": "自动装盒机 + 封箱线 + 金检机",
    "饮料": "UHT 杀菌机 + 无菌灌装机 + 金检机",
    "冲调": "混合制粒机 + 粉剂包装机 + 金检机",
    "零食": "烘烤线 + 内袋封装机 + 金检机",
}
FOOD_HEAVY_CHANGEOVER_KEYWORDS: tuple[str, ...] = ("换模", "礼盒", "大换")

FOOD_STAGE_SEGMENT_RULES: tuple[tuple[tuple[str, ...], tuple[str, str, str], tuple[float, float, float]], ...] = (
    (("糖", "零食"), ("前道熬糖/拌料", "冷却成型/静置", "高速枕包/装盒"), (0.38, 0.24, 0.38)),
    (("饮料", "冲调"), ("前道配料/杀菌", "保温/理化抽检", "无菌灌装/贴标"), (0.35, 0.25, 0.40)),
    (("礼盒",), ("内袋分装/备料", "质检/称重复核", "礼盒装配/塑封"), (0.36, 0.20, 0.44)),
)
FOOD_STAGE_SEGMENT_DEFAULT: tuple[tuple[str, str, str], tuple[float, float, float]] = (
    ("前道和面/烘焙", "冷却静置/检重", "成品包装/装箱"),
    (0.40, 0.22, 0.38),
)

DEFAULT_PRICE_BY_CATEGORY: dict[str, tuple[float, float]] = {
    "糕点": (72.0, 46.0),
    "礼盒": (138.0, 92.0),
    "糖果": (46.0, 29.0),
    "零食": (38.0, 23.0),
    "饮料": (52.0, 31.0),
    "其他": (56.0, 35.0),
}

DEFAULT_SKU_TOTAL_SHELF_LIFE_DAYS: dict[str, int] = {
    "礼盒": 90,
    "糕点": 90,
    "饮料": 120,
    "糖果": 270,
    "零食": 180,
    "冲调": 360,
}

FOOD_WEATHER_CATEGORIES: tuple[str, ...] = ("饮料", "冲调", "礼盒", "糕点", "糖果", "零食")
FOOD_WEATHER_CATEGORY_LABELS: dict[str, str] = {c: c for c in FOOD_WEATHER_CATEGORIES}
FOOD_WEATHER_DEFAULT_CATEGORIES: list[str] = ["饮料"]
FOOD_WEATHER_HOT_CATEGORIES: list[str] = ["饮料", "冲调"]
FOOD_WEATHER_RAIN_CATEGORIES: list[str] = ["礼盒", "糕点", "糖果", "零食"]

FOOD_EVENT_BASKET_PROMPT_CATS: str = '"礼盒"|"糖果"|"糕点"|"零食"|"冲调"|"饮料"|"all"'
FOOD_EVENT_COST_DEFAULT_CATS: dict[str, list[str]] = {
    "default": ["糖果", "糕点", "零食"],
    "sugar": ["糖果", "糕点", "饮料"],
    "packaging": ["饮料", "礼盒", "零食"],
    "logistics": ["礼盒", "糕点", "饮料"],
}
FOOD_EVENT_FESTIVE_TOKENS: tuple[str, ...] = ("年货", "春节", "大促", "礼盒")
FOOD_MATERIAL_TRAY_TOKENS: tuple[str, ...] = ("内托", "礼盒")

FOOD_FACTOR_CNY_CATEGORIES: list[str] = ["礼盒", "糕点", "糖果", "零食"]
FOOD_FACTOR_SEASON_CATEGORIES: list[str] = ["饮料", "冲调"]

FOOD_FEATURE_APPLIES_TO: dict[str, list[str]] = {
    "aps_material_kitting": ["通用", "食品饮料", "礼盒"],
    "aps_mold_tooling": ["礼盒", "糕点", "离散/注塑"],
    "aps_cold_storage": ["冷链", "饮料乳品", "礼盒"],
    "evt_big_order": ["B2B团购", "礼盒", "通用"],
    "evt_weather_signal": ["饮料", "冷饮", "冲调"],
}


def compute_food_category_seasonal_mult(
    category: str,
    *,
    heat: float,
    cny_p: float,
    cny_d: float,
    ma_p: float,
    nd: float,
    d11: float,
    d12: float,
    p618: float,
    me: float,
    ch_ec: float,
    ch_me: float,
) -> float:
    """标杆食品账套各品类季节性乘数（从 seasonal_calendar 解耦）。"""
    if category == "礼盒":
        return 0.88 + 0.72 * cny_p - 0.25 * cny_d + 0.56 * ma_p + 0.24 * d11 * ch_ec + 0.22 * d12 + 0.12 * p618 * ch_ec + 0.06 * me * ch_me
    if category == "糕点":
        return 0.94 + 0.38 * cny_p - 0.20 * cny_d + 0.34 * ma_p + 0.20 * d11 * ch_ec + 0.17 * d12 + 0.14 * p618 * ch_ec + 0.08 * me * ch_me
    if category == "糖果":
        return 0.93 - 0.08 * heat + 0.46 * cny_p - 0.22 * cny_d + 0.28 * ma_p + 0.18 * nd + 0.18 * d11 * ch_ec + 0.15 * d12 + 0.07 * me * ch_me
    if category == "饮料":
        return 0.99 + 0.30 * heat + 0.18 * p618 * ch_ec + 0.14 * nd + 0.08 * cny_p - 0.14 * cny_d + 0.06 * me * ch_me
    if category == "冲调":
        return 1.00 - 0.24 * heat + 0.30 * cny_p - 0.16 * cny_d + 0.16 * ma_p + 0.15 * d12 + 0.14 * d11 * ch_ec + 0.07 * me * ch_me
    return 0.95 + 0.28 * cny_p - 0.16 * cny_d + 0.22 * ma_p + 0.22 * d11 * ch_ec + 0.16 * d12 + 0.16 * p618 * ch_ec + 0.08 * me * ch_me
