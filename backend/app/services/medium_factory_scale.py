"""v14.0.0 中型快销食品制造企业全量扩容与真实高波动曲线引擎。

设计原则：
1. 100% 增量且幂等（通过 system_seed_flags 标记 `v14_medium_factory_scale_v1`），保留全部既有 26 SKU / L1-L7 / 3 仓 / 历史工单，不破坏任何 v7–v13 回归测试。
2. 全量扩容到年产值 5–10 亿级中型快销食品厂规模：
   - 3 工厂（DG 东莞一厂 / FS 佛山二厂 / SZ 苏州三厂）
   - 12 产线（L1–L12，真实瓶颈冷热分化：84%–95% 高压线 vs 66%–82% 主力线 vs 45%–62% 淡季线）
   - 6 全国分仓（WH-DG / WH-JX / WH-TJ / WH-CD / WH-WH / WH-SY）与完整跨仓运费矩阵
   - 80 SKU（8 大品类，严格 ABC 帕累托分布，含 14 个长尾间歇需求 SKU）
   - 75 原料与包材、220+ BOM 行（真实多 SKU 争抢共用包材/原料）
   - 135+ 14天排程工单、120+ 客户实单、480+ 成品/原料批次（含临期与 QMS 隔离）
3. 彻底解决“数据太平”问题：
   - 对全量 80 SKU 重塑 104 周历史销量与 12 周未来预测曲线：
     年货节 (+85%~+120% 陡峭攀升) → 春节停工深谷 (-55%~-65%) → 复工 V 型反弹 → 618 电商大促与透支回撤
     → 盛夏饮品暴涨 / 礼盒冲调反季回落 → 中秋礼盒爆发 → 双11 脉冲与大促后滑坡，
     全年总盘峰谷比达 4.2x–5.2x，真实还原快销制造业波形与异常扰动。
"""
from __future__ import annotations

import hashlib
import json
import logging
import math
import random
import sqlite3
from datetime import date, timedelta
from typing import Any

from backend.app.db.adapter import table_exists
from backend.app.db.connection import now_iso

_LOG = logging.getLogger(__name__)
SEED_FLAG_KEY = "v14_medium_factory_scale_v1"
BALANCE_SEED_FLAG_KEY = "v14_2_wh_aps_balance_v1"
AS_OF_DATE = date(2026, 12, 7)

# 8 大品类 × 季节性波形参数（月度/周度特征）
# 礼盒/坚果/糖果/冲调: 冬旺夏淡 + 年货/中秋双峰
# 饮料: 夏旺冬淡 + 618/暑期主峰
# 糕点/零食/轻食: 全年双大促（618/双11）+ 年货节主峰
CATEGORY_WAVE_PROFILES: dict[str, dict[str, float]] = {
    "礼盒": {"cny": 3.25, "spring_dip": 0.34, "618": 1.45, "summer": 0.56, "mid_autumn": 2.95, "1111": 1.85, "noise": 0.14},
    "坚果": {"cny": 3.05, "spring_dip": 0.40, "618": 2.15, "summer": 0.68, "mid_autumn": 2.15, "1111": 2.65, "noise": 0.13},
    "糖果": {"cny": 2.65, "spring_dip": 0.42, "618": 1.65, "summer": 0.72, "mid_autumn": 1.55, "1111": 2.10, "noise": 0.12},
    "糕点": {"cny": 2.20, "spring_dip": 0.46, "618": 1.90, "summer": 0.76, "mid_autumn": 2.45, "1111": 2.25, "noise": 0.12},
    "饮料": {"cny": 1.45, "spring_dip": 0.50, "618": 2.45, "summer": 2.55, "mid_autumn": 1.25, "1111": 1.65, "noise": 0.15},
    "零食": {"cny": 2.15, "spring_dip": 0.48, "618": 2.55, "summer": 1.15, "mid_autumn": 1.40, "1111": 2.80, "noise": 0.15},
    "冲调": {"cny": 2.30, "spring_dip": 0.45, "618": 1.80, "summer": 0.58, "mid_autumn": 1.45, "1111": 2.50, "noise": 0.13},
    "轻食": {"cny": 1.35, "spring_dip": 0.58, "618": 2.60, "summer": 1.65, "mid_autumn": 1.15, "1111": 2.70, "noise": 0.16},
}

NEW_FACTORIES: list[tuple[Any, ...]] = [
    ("SZ", "苏州三厂", "江苏省苏州市", "L9/L10/L11/L12", "计划-周", "Asia/Shanghai", "启用"),
]

NEW_LINES: list[tuple[Any, ...]] = [
    ("L7", "L7 烘焙夹心线", "DG", "糕点", "常规班 08:00-18:00", 6, 10.0, 60.0, 130.0, 0.95, 123.5, 20.0, "启用", "酥点/曲奇/夹心饼干柔性专线"),
    ("L8", "L8 坚果炒货线", "FS", "坚果", "早中双班 08:00-20:00", 6, 12.0, 72.0, 134.0, 0.95, 127.3, 25.0, "启用", "烘焙坚果与年货罐装专线"),
    ("L9", "L9 华东礼盒二线", "SZ", "礼盒", "双班连产 07:30-21:30", 6, 14.0, 84.0, 142.0, 0.95, 134.9, 45.0, "启用", "华东年货与中秋大礼盒主力线"),
    ("L10", "L10 轻食代餐线", "SZ", "轻食", "常规班 08:00-18:00", 6, 10.0, 60.0, 116.0, 0.95, 110.2, 20.0, "启用", "谷物杯/蛋白棒柔性小批专线"),
    ("L11", "L11 膨化休闲线", "SZ", "零食", "早中双班 08:00-20:00", 6, 12.0, 72.0, 152.0, 0.95, 144.4, 20.0, "启用", "薯脆/玉米片高频大促产线"),
    ("L12", "L12 无菌冷灌线", "SZ", "饮料", "双班连产 07:30-21:30", 6, 14.0, 84.0, 170.0, 0.94, 159.8, 45.0, "启用", "无菌冷灌茶饮/果汁专线，换味需CIP"),
]

NEW_WAREHOUSES: list[tuple[Any, ...]] = [
    ("WH-CD", "成都西南仓", "RDC", "西南", 24000.0, 12800.0, 1500.0, 1),
    ("WH-WH", "武汉华中仓", "RDC", "华中", 26000.0, 9600.0, 1500.0, 1),
    ("WH-SY", "沈阳东北仓", "RDC", "东北", 18000.0, 16200.0, 1500.0, 1),
]

NEW_FREIGHT: list[tuple[Any, ...]] = [
    ("WH-DG", "WH-CD", 12800.0, 1500.0, 3, 8.53),
    ("WH-DG", "WH-WH", 9600.0, 1500.0, 2, 6.40),
    ("WH-DG", "WH-SY", 16200.0, 1500.0, 4, 10.80),
    ("WH-JX", "WH-WH", 6800.0, 1500.0, 2, 4.53),
    ("WH-JX", "WH-SY", 11200.0, 1500.0, 3, 7.47),
    ("WH-JX", "WH-CD", 11800.0, 1500.0, 3, 7.87),
    ("WH-WH", "WH-CD", 7600.0, 1500.0, 2, 5.07),
    ("WH-TJ", "WH-SY", 6200.0, 1500.0, 1, 4.13),
]

# 54 个新增 SKU（SKU-1027 .. SKU-1080），覆盖 8 大品类 + 严格 ABC 帕累托 + 14 个间歇长尾
# tuple: (sku_id, sku_name, category, main_channel, second_channel, main_line, factory, shelf_life, demand_class, unit_price, avg_wk_base, intermittent_prob)
NEW_SKUS: list[tuple[Any, ...]] = [
    # --- A 类爆款（12 个新增 + 原有 4 个 = 16 个 A 类）---
    ("SKU-1027", "年货臻选坚果礼盒 1680g", "礼盒", "商超", "电商", "L9", "SZ", 180, "A-Y", 158.0, 2650.0, 0.0),
    ("SKU-1028", "每日坚果混合装 750g", "坚果", "电商", "商超", "L8", "FS", 180, "A-X", 118.0, 2480.0, 0.0),
    ("SKU-1029", "炭烧腰果大罐 500g", "坚果", "电商", "经销商", "L8", "FS", 240, "A-Y", 96.0, 1850.0, 0.0),
    ("SKU-1030", "茉莉青提无糖茶 500ml*15", "饮料", "商超", "便利店", "L12", "SZ", 270, "A-Y", 54.0, 2920.0, 0.0),
    ("SKU-1031", "白桃乌龙气泡水 480ml*15", "饮料", "电商", "商超", "L12", "SZ", 270, "A-Y", 58.0, 2540.0, 0.0),
    ("SKU-1032", "海盐芝士蛋黄酥 360g", "糕点", "商超", "电商", "L7", "DG", 90, "A-X", 74.0, 2120.0, 0.0),
    ("SKU-1033", "黄金薯脆原味大包 160g*12", "零食", "电商", "商超", "L11", "SZ", 180, "A-X", 62.0, 2380.0, 0.0),
    ("SKU-1034", "香辣魔芋爽量贩盒 500g", "零食", "电商", "经销商", "L11", "SZ", 180, "A-Y", 48.0, 2240.0, 0.0),
    ("SKU-1035", "金福临门糖果礼罐 800g", "礼盒", "商超", "经销商", "L9", "SZ", 365, "A-Y", 128.0, 2180.0, 0.0),
    ("SKU-1036", "高纤燕麦脆谷物杯 420g", "轻食", "电商", "商超", "L10", "SZ", 270, "A-X", 69.0, 1780.0, 0.0),
    ("SKU-1037", "紫皮开心果年货桶 600g", "坚果", "商超", "电商", "L8", "FS", 240, "A-Y", 136.0, 1960.0, 0.0),
    ("SKU-1038", "冻干生椰拿铁冲饮 20条", "冲调", "电商", "便利店", "L6", "FS", 365, "A-Y", 88.0, 1690.0, 0.0),
    # --- B 类腰部（20 个新增）---
    ("SKU-1039", "黑巧夹心曲奇 320g", "糕点", "商超", "电商", "L7", "DG", 180, "B-X", 64.0, 920.0, 0.0),
    ("SKU-1040", "抹茶红豆夹心饼 280g", "糕点", "电商", "商超", "L7", "DG", 150, "B-Y", 56.0, 780.0, 0.0),
    ("SKU-1041", "琥珀核桃仁 300g", "坚果", "商超", "经销商", "L8", "FS", 180, "B-X", 84.0, 860.0, 0.0),
    ("SKU-1042", "奶香夏威夷果 400g", "坚果", "电商", "商超", "L8", "FS", 240, "B-Y", 92.0, 940.0, 0.0),
    ("SKU-1043", "盐焗巴旦木 400g", "坚果", "经销商", "商超", "L8", "FS", 240, "B-X", 78.0, 810.0, 0.0),
    ("SKU-1044", "福满团圆糕点礼盒 1200g", "礼盒", "商超", "团购", "L9", "SZ", 120, "B-Y", 142.0, 1080.0, 0.0),
    ("SKU-1045", "企业定制新春礼盒 1500g", "礼盒", "团购", "经销商", "L9", "SZ", 150, "B-Z", 168.0, 960.0, 0.0),
    ("SKU-1046", "奇亚籽坚果藕粉 500g", "冲调", "电商", "商超", "L6", "FS", 365, "B-Y", 72.0, 740.0, 0.0),
    ("SKU-1047", "黑芝麻核桃桑葚粉 600g", "冲调", "商超", "电商", "L6", "FS", 365, "B-X", 76.0, 830.0, 0.0),
    ("SKU-1048", "低卡鸡胸肉蛋白棒 12支", "轻食", "电商", "便利店", "L10", "SZ", 180, "B-Y", 82.0, 880.0, 0.0),
    ("SKU-1049", "奇亚籽全麦苏打饼 400g", "轻食", "商超", "电商", "L10", "SZ", 240, "B-X", 52.0, 790.0, 0.0),
    ("SKU-1050", "芝士玉米脆分享装 180g*10", "零食", "商超", "电商", "L11", "SZ", 180, "B-X", 58.0, 960.0, 0.0),
    ("SKU-1051", "藤椒锅巴家庭装 320g", "零食", "经销商", "电商", "L11", "SZ", 180, "B-Y", 46.0, 890.0, 0.0),
    ("SKU-1052", "青柠电解质水 500ml*15", "饮料", "便利店", "商超", "L12", "SZ", 270, "B-Y", 56.0, 1120.0, 0.0),
    ("SKU-1053", "鲜榨NFC橙汁 300ml*12", "饮料", "商超", "便利店", "L12", "SZ", 60, "B-Y", 98.0, 840.0, 0.0),
    ("SKU-1054", "冰糖雪梨润肺饮 450ml*15", "饮料", "经销商", "商超", "L3", "DG", 270, "B-X", 52.0, 760.0, 0.0),
    ("SKU-1055", "爆浆酸奶软糖 260g", "糖果", "电商", "便利店", "L1", "DG", 365, "B-Y", 49.0, 720.0, 0.0),
    ("SKU-1056", "海盐薄荷无糖含片 6盒", "糖果", "便利店", "商超", "L1", "DG", 540, "B-X", 64.0, 680.0, 0.0),
    ("SKU-1057", "咸蛋黄肉松青团 300g", "糕点", "商超", "电商", "L2", "DG", 45, "B-Z", 54.0, 620.0, 0.0),
    ("SKU-1058", "香脆海苔卷礼罐 240g", "零食", "商超", "电商", "L5", "FS", 240, "B-X", 68.0, 750.0, 0.0),
    # --- C 类长尾与间歇型（22 个新增，其中 14 个为真实间歇需求 intermittent_prob > 0.25）---
    ("SKU-1059", "榴莲千层酥限定装 240g", "糕点", "电商", "商超", "L7", "DG", 60, "C-Z", 88.0, 260.0, 0.30),
    ("SKU-1060", "桂花酒酿米糕 300g", "糕点", "商超", "经销商", "L2", "DG", 60, "C-Z", 46.0, 210.0, 0.35),
    ("SKU-1061", "山核桃仁精装罐 220g", "坚果", "团购", "电商", "L8", "FS", 180, "C-Z", 126.0, 240.0, 0.40),
    ("SKU-1062", "芥末味夏威夷果 200g", "坚果", "电商", "便利店", "L8", "FS", 240, "C-Y", 62.0, 290.0, 0.20),
    ("SKU-1063", "碧根果焦糖味 260g", "坚果", "经销商", "商超", "L8", "FS", 240, "C-Y", 74.0, 310.0, 0.15),
    ("SKU-1064", "端午粽香双拼礼盒 1000g", "礼盒", "团购", "商超", "L9", "SZ", 90, "C-Z", 138.0, 190.0, 0.55),
    ("SKU-1065", "中秋流心月饼尊享盒 720g", "礼盒", "团购", "商超", "L4", "DG", 60, "C-Z", 198.0, 280.0, 0.55),
    ("SKU-1066", "喜庆伴手礼糖盒 400g", "礼盒", "团购", "经销商", "L4", "DG", 365, "C-Z", 92.0, 175.0, 0.45),
    ("SKU-1067", "羽衣甘蓝青汁粉 30袋", "轻食", "电商", "便利店", "L10", "SZ", 365, "C-Y", 78.0, 260.0, 0.25),
    ("SKU-1068", "魔芋代餐冷面 6盒", "轻食", "电商", "商超", "L10", "SZ", 180, "C-Z", 64.0, 230.0, 0.35),
    ("SKU-1069", "海盐黑巧能量球 180g", "轻食", "便利店", "电商", "L10", "SZ", 180, "C-Z", 58.0, 180.0, 0.40),
    ("SKU-1070", "咸蛋黄鱼皮脆 150g*8", "零食", "电商", "便利店", "L11", "SZ", 180, "C-Y", 72.0, 270.0, 0.25),
    ("SKU-1071", "烤虾味米果卷 260g", "零食", "经销商", "商超", "L11", "SZ", 240, "C-X", 44.0, 310.0, 0.0),
    ("SKU-1072", "酸辣柠檬无骨凤爪 280g", "零食", "电商", "商超", "L5", "FS", 90, "C-Y", 86.0, 290.0, 0.20),
    ("SKU-1073", "陈皮山楂条 300g", "糖果", "商超", "经销商", "L1", "DG", 270, "C-X", 38.0, 320.0, 0.0),
    ("SKU-1074", "黑糖姜枣软糖 220g", "糖果", "电商", "商超", "L1", "DG", 365, "C-Z", 46.0, 195.0, 0.35),
    ("SKU-1075", "青梅绿茶冷泡饮 500ml*12", "饮料", "便利店", "电商", "L12", "SZ", 180, "C-Z", 58.0, 240.0, 0.40),
    ("SKU-1076", "杨枝甘露果味饮 380ml*12", "饮料", "商超", "便利店", "L12", "SZ", 120, "C-Z", 76.0, 220.0, 0.35),
    ("SKU-1077", "红豆薏米祛湿茶 25包", "冲调", "电商", "商超", "L6", "FS", 365, "C-Y", 54.0, 250.0, 0.20),
    ("SKU-1078", "桂圆红枣枸杞膏 320g", "冲调", "商超", "团购", "L6", "FS", 365, "C-Z", 94.0, 185.0, 0.40),
    ("SKU-1079", "生酮椰子油防弹咖啡 15袋", "冲调", "电商", "便利店", "L6", "FS", 365, "C-Z", 112.0, 140.0, 0.50),
    ("SKU-1080", "低GI荞麦脆片 240g", "轻食", "电商", "商超", "L10", "SZ", 240, "C-Z", 52.0, 165.0, 0.45),
]

# 47 种新增原料与包材（M-035 .. M-081，彻底避开 food_factory_seed.py 已占用的 M-022..M-032，制造真实的跨 SKU 共享争抢）
NEW_MATERIALS: list[tuple[Any, ...]] = [
    ("M-035", "椰浆粉(高脂)", "原料", "kg", "海南椰岛原料", 8, 1200.0, 500.0, 1550.0, 0.0, ""),
    ("M-036", "赤藓糖醇代糖", "原料", "kg", "山东生物发酵厂", 7, 4000.0, 1500.0, 4800.0, 0.0, ""),
    ("M-037", "安溪乌龙茶浓缩液", "原料", "kg", "福建茶业萃取", 7, 2200.0, 800.0, 1850.0, 1600.0, "2026-12-11"),
    ("M-038", "茉莉花茶浸提液", "原料", "kg", "横州花茶原料", 7, 2000.0, 800.0, 2400.0, 0.0, ""),
    ("M-039", "白桃NFC浓缩汁", "原料", "kg", "山东果浆厂", 9, 1800.0, 600.0, 980.0, 1400.0, "2026-12-13"),
    ("M-040", "咸鸭蛋黄(海鸭蛋)", "原料", "kg", "广西北部湾蛋品", 6, 1500.0, 500.0, 1100.0, 1200.0, "2026-12-10"),
    ("M-041", "新西兰安佳黄油", "原料", "kg", "上海乳品贸易", 12, 1600.0, 500.0, 1950.0, 0.0, ""),
    ("M-042", "比利时黑巧克力币", "原料", "kg", "上海可可贸易", 14, 1000.0, 400.0, 1180.0, 0.0, ""),
    ("M-043", "宇治抹茶粉", "原料", "kg", "杭州茶粉精研", 10, 450.0, 200.0, 520.0, 0.0, ""),
    ("M-044", "澳洲燕麦压片", "原料", "kg", "张家口燕麦厂", 8, 3500.0, 1200.0, 4100.0, 0.0, ""),
    ("M-045", "分离乳清蛋白粉", "原料", "kg", "上海运动营养原料", 12, 1200.0, 400.0, 880.0, 900.0, "2026-12-14"),
    ("M-046", "魔芋精粉", "原料", "kg", "四川魔芋基地", 7, 2600.0, 1000.0, 3100.0, 0.0, ""),
    ("M-047", "马铃薯雪花全粉", "原料", "kg", "内蒙古薯业集团", 9, 4500.0, 2000.0, 5200.0, 0.0, ""),
    ("M-048", "海苔烤片(头水)", "原料", "kg", "连云港海产", 10, 800.0, 300.0, 960.0, 0.0, ""),
    ("M-049", "奇亚籽原料", "原料", "kg", "广州健康谷物", 10, 900.0, 300.0, 1150.0, 0.0, ""),
    ("M-050", "黑芝麻烘焙熟粉", "原料", "kg", "江西芝麻油厂", 7, 1500.0, 600.0, 1800.0, 0.0, ""),
    ("M-051", "藕粉原浆干粉", "原料", "kg", "湖北洪湖莲藕", 8, 1200.0, 500.0, 1400.0, 0.0, ""),
    ("M-052", "年货烫金大礼盒彩箱", "包材", "个", "苏州华美彩印", 9, 6000.0, 3000.0, 3800.0, 5000.0, "2026-12-12"),
    ("M-053", "马口铁年货浮雕礼罐", "包材", "个", "东莞精工制罐", 11, 5000.0, 2000.0, 4200.0, 3500.0, "2026-12-14"),
    ("M-054", "PET 500ml 无菌瓶胚", "包材", "个", "苏州紫江包装", 6, 45000.0, 20000.0, 52000.0, 0.0, ""),
    ("M-055", "38mm 无菌防盗瓶盖", "包材", "个", "苏州紫江包装", 6, 48000.0, 20000.0, 55000.0, 0.0, ""),
    ("M-056", "铝箔充氮自立拉链袋", "包材", "个", "佛山彩印软包", 7, 35000.0, 15000.0, 41000.0, 0.0, ""),
    ("M-057", "食品级透明吸塑内托", "包材", "个", "东莞吸塑制品", 5, 30000.0, 10000.0, 36000.0, 0.0, ""),
    ("M-058", "充氮复合卷膜(膨化)", "包材", "kg", "昆山复合软包", 8, 3200.0, 1000.0, 3900.0, 0.0, ""),
    ("M-059", "五层瓦楞外运纸箱(大)", "包材", "个", "东莞裕同纸箱", 4, 15000.0, 5000.0, 18500.0, 0.0, ""),
    ("M-060", "防潮脱氧剂小包", "包材", "个", "广州保鲜科技", 5, 80000.0, 30000.0, 95000.0, 0.0, ""),
    ("M-061", "热收缩标贴膜", "包材", "kg", "无锡标签印刷", 6, 1800.0, 600.0, 2200.0, 0.0, ""),
    ("M-062", "山楂原浆", "原料", "kg", "山东临沂果业", 7, 1400.0, 500.0, 1650.0, 0.0, ""),
    ("M-063", "云南古法黑糖", "原料", "kg", "云南红糖厂", 8, 1100.0, 400.0, 1300.0, 0.0, ""),
    ("M-064", "藤椒麻辣调味油", "原料", "kg", "四川眉山调味", 7, 1600.0, 600.0, 1950.0, 0.0, ""),
    ("M-065", "脱骨鸡爪半成品(冷链)", "半成品", "kg", "山东禽业加工", 6, 900.0, 400.0, 1050.0, 0.0, ""),
    ("M-066", "榴莲冻肉泥(泰国金枕)", "原料", "kg", "广州冷链进口", 12, 600.0, 200.0, 480.0, 500.0, "2026-12-15"),
    ("M-067", "红豆沙馅料", "半成品", "kg", "东莞馅料车间", 5, 2200.0, 800.0, 2600.0, 0.0, ""),
    ("M-068", "全麦低筋面粉", "原料", "kg", "河南面粉集团", 6, 3600.0, 1500.0, 4200.0, 0.0, ""),
    ("M-069", "电解质矿盐复合粉", "原料", "kg", "江苏食品配料", 8, 800.0, 300.0, 960.0, 0.0, ""),
    ("M-070", "青梅浓缩原汁", "原料", "kg", "广东普宁青梅", 7, 900.0, 300.0, 1100.0, 0.0, ""),
    ("M-071", "芒果NFC果浆", "原料", "kg", "海南热带果浆", 9, 1000.0, 400.0, 1250.0, 0.0, ""),
    ("M-072", "宁夏枸杞干果", "原料", "kg", "中宁枸杞合作社", 9, 700.0, 250.0, 880.0, 0.0, ""),
    ("M-073", "羽衣甘蓝冻干粉", "原料", "kg", "山东蔬果冻干", 10, 500.0, 200.0, 620.0, 0.0, ""),
    ("M-074", "鸡胸肉松半成品", "半成品", "kg", "福建肉品加工", 7, 1100.0, 400.0, 1300.0, 0.0, ""),
    ("M-075", "冷链保温泡沫箱", "包材", "个", "苏州冷链包装", 5, 6000.0, 2000.0, 7400.0, 0.0, ""),
    ("M-076", "越南带皮腰果仁", "原料", "kg", "广西坚果供应链", 12, 3200.0, 1000.0, 2600.0, 1800.0, "2026-12-13"),
    ("M-077", "新疆阿克苏开心果仁", "原料", "kg", "新疆果业直供", 14, 2800.0, 1000.0, 1450.0, 2200.0, "2026-12-15"),
    ("M-078", "美国加州巴旦木仁", "原料", "kg", "宁波进口坚果商", 15, 2500.0, 800.0, 3100.0, 0.0, ""),
    ("M-079", "澳洲夏威夷果仁", "原料", "kg", "深圳跨境农产", 14, 1800.0, 600.0, 1200.0, 1500.0, "2026-12-14"),
    ("M-080", "云南薄壳核桃仁", "原料", "kg", "大理核桃基地", 10, 2000.0, 800.0, 2400.0, 0.0, ""),
    ("M-081", "冻干咖啡萃取粉", "原料", "kg", "云南咖农精加工", 10, 900.0, 300.0, 620.0, 800.0, "2026-12-12"),
]

# 品类 -> 核心共享物料映射（制造真实齐套争抢；WP-13 已彻底避开 M-029..M-032 碰撞料号）
CATEGORY_BOM_MAP: dict[str, list[tuple[str, float]]] = {
    "礼盒": [("M-052", 1.0), ("M-053", 0.5), ("M-057", 2.0), ("M-059", 0.25), ("M-060", 2.0)],
    "坚果": [("M-076", 0.22), ("M-077", 0.16), ("M-078", 0.20), ("M-056", 2.0), ("M-060", 2.0)],
    "饮料": [("M-054", 12.0), ("M-055", 12.0), ("M-036", 0.18), ("M-037", 0.25), ("M-061", 0.04)],
    "糕点": [("M-068", 0.35), ("M-041", 0.12), ("M-040", 0.10), ("M-057", 2.0), ("M-059", 0.20)],
    "零食": [("M-047", 0.28), ("M-046", 0.18), ("M-064", 0.08), ("M-058", 0.06), ("M-059", 0.20)],
    "糖果": [("M-036", 0.24), ("M-062", 0.15), ("M-056", 2.0), ("M-059", 0.20)],
    "冲调": [("M-081", 0.14), ("M-035", 0.20), ("M-050", 0.18), ("M-056", 2.0), ("M-059", 0.20)],
    "轻食": [("M-044", 0.30), ("M-045", 0.14), ("M-049", 0.08), ("M-068", 0.22), ("M-056", 2.0)],
}


def _seasonal_multiplier(wk_date: date, category: str, channel: str, sku_hash: int) -> float:
    """生成真实快销食品强季节性 + 大促脉冲 + 透支回撤波形。"""
    prof = CATEGORY_WAVE_PROFILES.get(category, CATEGORY_WAVE_PROFILES["零食"])
    m, d = wk_date.month, wk_date.day
    doy = wk_date.timetuple().tm_yday

    # 1. 基础年度余弦趋势（夏季饮料高 / 冬季礼盒冲调高）
    if category in ("饮料", "轻食"):
        base_season = 1.0 + 0.32 * math.sin(2 * math.pi * (doy - 105) / 365.0)
    else:
        base_season = 1.0 - 0.22 * math.sin(2 * math.pi * (doy - 105) / 365.0)

    mult = base_season

    # 2. 年货节备货强脉冲（12月15日 – 1月28日，峰值在 1 月中下旬）
    if (m == 12 and d >= 14) or (m == 1 and d <= 28):
        if m == 12:
            ramp = (d - 13) / 18.0  # 0.05 -> 1.0
            peak_weight = 0.25 + 0.45 * ramp
        elif d <= 20:
            peak_weight = 0.72 + 0.28 * (d / 20.0)  # 冲顶 1.0
        else:
            peak_weight = 0.85
        mult = max(mult, 1.0 + (prof["cny"] - 1.0) * peak_weight)

    # 3. 春节停工与节后清库深谷（2月1日 – 2月18日）
    elif m == 2 and d <= 18:
        mult = prof["spring_dip"] * (0.94 + 0.12 * ((sku_hash % 7) / 6.0))

    # 4. 节后复工补库 V 型反弹（2月19日 – 3月10日）
    elif (m == 2 and d >= 19) or (m == 3 and d <= 10):
        mult = max(mult, 0.92 + 0.18 * ((d if m == 3 else (d - 18)) / 10.0))

    # 5. 618 电商大促脉冲（5月25日 – 6月18日）+ 透支回撤（6月19日 – 7月3日）
    elif (m == 5 and d >= 25) or (m == 6 and d <= 18):
        ch_boost = 1.22 if channel == "电商" else 0.92
        peak_618 = 1.0 + (prof["618"] * ch_boost - 1.0) * (0.65 if m == 5 else 1.0)
        mult = max(mult, peak_618)
    elif (m == 6 and d >= 19) or (m == 7 and d <= 3):
        mult *= 0.74  # 大促后消费透支回撤

    # 6. 盛夏高温期（7月4日 – 8月18日）
    elif (m == 7 and d >= 4) or (m == 8 and d <= 18):
        mult = prof["summer"]

    # 7. 中秋礼盒爆发（8月20日 – 9月20日）+ 节后回落（9月21日 – 10月6日）
    elif (m == 8 and d >= 20) or (m == 9 and d <= 20):
        ramp = 0.65 if m == 8 else (1.0 if d <= 12 else 0.78)
        mult = max(mult, 1.0 + (prof["mid_autumn"] - 1.0) * ramp)
    elif (m == 9 and d >= 21) or (m == 10 and d <= 6):
        mult *= 0.76

    # 8. 双11 囤货大促（10月26日 – 11月15日）+ 节后滑坡（11月16日 – 11月30日）
    elif (m == 10 and d >= 26) or (m == 11 and d <= 15):
        ch_boost = 1.20 if channel == "电商" else 0.94
        ramp = 0.70 if m == 10 else (1.0 if d <= 11 else 0.80)
        mult = max(mult, 1.0 + (prof["1111"] * ch_boost - 1.0) * ramp)
    elif m == 11 and d >= 16:
        mult *= 0.78

    return max(0.25, mult)


def _deterministic_rng(key: str) -> random.Random:
    seed = int(hashlib.md5(key.encode("utf-8")).hexdigest()[:8], 16)
    return random.Random(seed)


def _ensure_seed_flags_table(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS system_seed_flags (
            flag_key TEXT PRIMARY KEY,
            applied_at TEXT NOT NULL DEFAULT ''
        )
        """
    )


def _has_seed_flag(conn: sqlite3.Connection, flag_key: str) -> bool:
    _ensure_seed_flags_table(conn)
    row = conn.execute(
        "SELECT 1 FROM system_seed_flags WHERE flag_key = ?", (flag_key,)
    ).fetchone()
    return row is not None


def _set_seed_flag(conn: sqlite3.Connection, flag_key: str) -> None:
    _ensure_seed_flags_table(conn)
    conn.execute(
        """
        INSERT INTO system_seed_flags (flag_key, applied_at) VALUES (?, ?)
        ON CONFLICT(flag_key) DO UPDATE SET applied_at = excluded.applied_at
        """,
        (flag_key, now_iso()),
    )


def ensure_v14_medium_factory_scale(conn: sqlite3.Connection) -> dict[str, Any]:
    """幂等执行 v14.0.0 中型厂规模扩容与全量 80 SKU 高波动波形重构，并独立激活 v14.2 6仓/APS均衡校准。"""
    _ensure_seed_flags_table(conn)
    if _has_seed_flag(conn, SEED_FLAG_KEY):
        bal_applied = ensure_v14_2_warehouse_and_aps_balance(conn)
        return {
            "applied": False,
            "already_seeded": True,
            "flag": SEED_FLAG_KEY,
            "balance_flag": BALANCE_SEED_FLAG_KEY,
            "balance_applied": bal_applied,
        }

    # 1. 扩容工厂（2 -> 3）与产线（7 -> 12）
    for f in NEW_FACTORIES:
        conn.execute(
            """
            INSERT OR IGNORE INTO factories
            (factory_code, factory_name, location, lines_text, planner, timezone, status)
            VALUES (?,?,?,?,?,?,?)
            """,
            f,
        )
    # 升级 L7 名称为真实烘焙夹心线
    conn.execute(
        """
        UPDATE production_lines
        SET line_name = 'L7 烘焙夹心线', category = '糕点', hours_per_day = 10.0, weekly_hours = 60.0,
            std_rate = 130.0, net_rate = 123.5, notes = '酥点/曲奇/夹心饼干柔性专线'
        WHERE line_code = 'L7'
        """
    )
    for ln in NEW_LINES:
        conn.execute(
            """
            INSERT OR IGNORE INTO production_lines
            (line_code, line_name, factory_code, category, shift_text, workdays_per_wk,
             hours_per_day, weekly_hours, std_rate, eff_ratio, net_rate, changeover_min,
             status, notes)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            ln,
        )

    # 更新工厂产线汇总文本
    conn.execute("UPDATE factories SET lines_text = 'L1/L2/L3/L4/L7' WHERE factory_code = 'DG'")
    conn.execute("UPDATE factories SET lines_text = 'L5/L6/L8' WHERE factory_code = 'FS'")

    # 2. 扩容分仓网络（3 -> 6）与运费矩阵
    for wh in NEW_WAREHOUSES:
        conn.execute(
            """
            INSERT OR IGNORE INTO warehouses
            (warehouse_code, warehouse_name, role, region, capacity_cases, freight_per_truck, cases_per_truck, is_active)
            VALUES (?,?,?,?,?,?,?,?)
            """,
            wh,
        )
    for fr in NEW_FREIGHT:
        conn.execute(
            """
            INSERT OR IGNORE INTO freight_matrix
            (from_warehouse_code, to_warehouse_code, freight_per_truck, cases_per_truck, lead_time_days, unit_freight_yuan)
            VALUES (?,?,?,?,?,?)
            """,
            fr,
        )

    # 3. 扩容原料与包材（28 -> 75）
    for m in NEW_MATERIALS:
        mid, mname, mtype, unit, sup, lt, ss, moq, on_hand, in_transit, eta = m
        conn.execute(
            """
            INSERT OR IGNORE INTO materials
            (material_id, material_name, unit, supplier, lead_time_days, safety_stock, moq, notes)
            VALUES (?,?,?,?,?,?,?,?)
            """,
            (mid, mname, unit, sup, lt, ss, moq, f"v14中型厂标准{mtype}"),
        )
        gap = 0.0
        status = "缺口预警" if (on_hand < ss * 0.85) else ("在途补齐" if in_transit > 0 else "充足")
        conn.execute(
            """
            INSERT OR IGNORE INTO material_inventory
            (material_id, material_name, material_type, unit, on_hand, safety_stock, in_transit,
             eta_date, lead_time_days, supplier, plan_week_demand, plan_week_gap, status,
             jan_gross_demand, jan_net_gap, time_risk, min_shelf_life_days, notes, moq)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                mid, mname, mtype, unit, on_hand, ss, in_transit, eta, lt, sup,
                round(ss * 0.65, 1), round(gap, 1), status, round(ss * 2.4, 1), round(gap * 1.4, 1),
                "在途ETA可控" if eta else "正常", 180 if mtype == "原料" else 365, "", moq,
            ),
        )

    # 4. 扩容 SKU（26 -> 80）+ 产线节拍 + 模型选择 + BOM + 分仓库存 + 批次
    wh_list = [
        ("WH-DG", "华南东莞总仓", 0.30),
        ("WH-JX", "华东嘉兴中转仓", 0.24),
        ("WH-TJ", "华北天津分仓", 0.14),
        ("WH-WH", "武汉华中仓", 0.13),
        ("WH-CD", "成都西南仓", 0.11),
        ("WH-SY", "沈阳东北仓", 0.08),
    ]
    mat_name_map = {
        str(r[0]): (str(r[1]), str(r[2]))
        for r in conn.execute("SELECT material_id, material_name, unit FROM materials").fetchall()
    }
    mat_type_map = {str(m[0]): str(m[2]) for m in NEW_MATERIALS}
    line_rate_map = {
        str(r[0]): (str(r[1]), float(r[2]))
        for r in conn.execute("SELECT line_code, line_name, net_rate FROM production_lines").fetchall()
    }

    has_inv_lots = table_exists(conn, "inventory_lots")
    intermittent_map: dict[str, float] = {}
    base_wk_map: dict[str, float] = {}
    for row in NEW_SKUS:
        sid, sname, cat, ch1, ch2, line_c, fac, sl, dcls, price, avg_wk, inter_p = row
        intermittent_map[sid] = inter_p
        base_wk_map[sid] = avg_wk
        cost = round(price * 0.64, 2)
        conn.execute(
            """
            INSERT OR IGNORE INTO skus
            (sku_id, sku_name, brand, category, main_channel, second_channel, main_channel_share,
             main_line, factory_code, unit, shelf_life_days, launch_date, demand_class, owner,
             status, seasonality_amp, confidence_band, notes, unit_price, unit_cost, carton_qty,
             gross_margin, pallet_qty)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                sid, sname, "小智蜂食品", cat, ch1, ch2, 0.68, line_c, fac, "箱", sl,
                "2024-03-01", dcls, "计划-周" if fac == "SZ" else "计划-林", "在售",
                220.0 if cat in ("礼盒", "坚果", "饮料") else 160.0, 0.14, "",
                price, cost, 24, 0.36, 50,
            ),
        )
        l_net = line_rate_map.get(line_c, (line_c, 110.0))[1]
        sid_hash = int(hashlib.md5(sid.encode("utf-8")).hexdigest()[:4], 16)
        conn.execute(
            """
            INSERT INTO sku_line_rates (sku_id, line_code, net_rate, eff_factor, is_primary, updated_at)
            VALUES (?,?,?,?,1,?)
            ON CONFLICT(sku_id, line_code) DO NOTHING
            """,
            (sid, line_c, round(l_net * (0.92 + (sid_hash % 15) * 0.01), 1), 0.95, now_iso()),
        )
        sel_model = "Croston-SBA" if inter_p >= 0.30 else ("LightGBM" if dcls.startswith("A") else "XGBoost")
        wape_b = round(14.5 + (hash(sid) % 90) * 0.1, 1)
        wape_e = round(max(6.2, wape_b - 3.6), 1)
        conn.execute(
            """
            INSERT OR IGNORE INTO sku_model_selection
            (sku_id, sku_name, selected_model, wape_baseline, wape_with_events, fva, mae,
             runner_up_model, runner_up_wape, selection_reason, history_weeks,
             bias_baseline, bias_with_events, degrade_note, notes)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                sid, sname, sel_model, wape_b, wape_e, round(wape_b - wape_e, 1),
                round(avg_wk * wape_e / 100.0, 1), "ETS-Seasonal", round(wape_b + 2.4, 1),
                "间歇零销量占比高，自动切换 Croston-SBA" if inter_p >= 0.30 else "强季节+大促脉冲场景树模型回测最优",
                104, 1.8, -0.4, "", "",
            ),
        )
        # BOM 行
        for mid, usage in CATEGORY_BOM_MAP.get(cat, CATEGORY_BOM_MAP["零食"]):
            if mid in mat_name_map:
                mname, munit = mat_name_map[mid]
                mtype = mat_type_map.get(mid, "原料")
                conn.execute(
                    """
                    INSERT OR IGNORE INTO bom_items
                    (sku_id, sku_name, material_id, material_name, unit, usage_per_unit, scrap_rate, notes, parent_code, child_type, stage_name)
                    VALUES (?,?,?,?,?,?,?,?,?,?,?)
                    """,
                    (sid, sname, mid, mname, munit, usage, 0.015, "v14中型厂标准BOM", "", mtype, "主线装配"),
                )

        # 库存冷热极化：A类部分紧缺(0.45~0.9周)，B类均衡(1.4~2.8周)，C类部分偏高(3.2~5.5周)
        rng = _deterministic_rng(f"inv-{sid}")
        if dcls.startswith("A"):
            cov_wk = rng.uniform(0.48, 1.35)
        elif dcls.startswith("B"):
            cov_wk = rng.uniform(1.25, 2.85)
        else:
            cov_wk = rng.uniform(2.20, 5.40)
        on_hand_total = round(avg_wk * cov_wk, 0)
        in_transit_total = round(avg_wk * (0.45 if cov_wk < 1.1 else 0.15), 0)
        ss_total = round(avg_wk * (1.35 if dcls.startswith("A") else 1.05), 0)
        min_sl = max(18, int(sl * rng.uniform(0.28, 0.82)))
        inv_status = "不足1周" if cov_wk < 1.0 else ("偏高积压" if cov_wk > 4.0 else "健康")
        conn.execute(
            """
            INSERT OR IGNORE INTO finished_goods_inventory
            (sku_id, sku_name, on_hand, in_transit, safety_stock, avg_wk_demand, coverage_weeks, min_shelf_life_days, status, notes)
            VALUES (?,?,?,?,?,?,?,?,?,?)
            """,
            (sid, sname, on_hand_total, in_transit_total, ss_total, avg_wk, round(cov_wk, 2), min_sl, inv_status, ""),
        )
        for wh_code, wh_name, wh_share in wh_list:
            # 刻意制造区域冷热分化（总仓偏多，东北/西南易缺货）
            skew = 1.25 if wh_code == "WH-DG" else (0.72 if wh_code in ("WH-CD", "WH-SY") else 1.0)
            w_oh = round(on_hand_total * wh_share * skew, 0)
            w_it = round(in_transit_total * wh_share, 0)
            w_ss = round(ss_total * wh_share, 0)
            conn.execute(
                """
                INSERT OR IGNORE INTO sku_warehouse_split (sku_id, warehouse_code, warehouse_name, share)
                VALUES (?,?,?,?)
                """,
                (sid, wh_code, wh_name, wh_share),
            )
            conn.execute(
                """
                INSERT OR IGNORE INTO warehouse_sku_stock
                (warehouse_code, sku_id, on_hand, in_transit, safety_stock, avg_wk_demand, min_shelf_life_days, total_shelf_life_days)
                VALUES (?,?,?,?,?,?,?,?)
                """,
                (wh_code, sid, w_oh, w_it, w_ss, round(avg_wk * wh_share, 1), min_sl, sl),
            )
            # 3 个主力仓生成批次
            if wh_code in ("WH-DG", "WH-JX", "WH-WH") and w_oh > 0 and has_inv_lots:
                mfg_d = AS_OF_DATE - timedelta(days=int(sl - min_sl))
                exp_d = mfg_d + timedelta(days=sl)
                lot_no = f"LOT-{sid[-4:]}-{wh_code[-2:]}"
                conn.execute(
                    """
                    INSERT INTO inventory_lots
                    (lot_id, sku_id, warehouse_code, lot_no, mfg_date, expire_date, qty, qc_status, release_available_at, source_mo, updated_at)
                    VALUES (?,?,?,?,?,?,?,?,?,?,?)
                    ON CONFLICT(lot_id) DO NOTHING
                    """,
                    (f"L-{sid}-{wh_code}", sid, wh_code, lot_no, mfg_d.isoformat(), exp_d.isoformat(), w_oh, "released", mfg_d.isoformat(), "", now_iso()),
                )

    # 给既有 26 个 SKU 补齐 3 个新增分仓的 sku_warehouse_split / warehouse_sku_stock
    existing_skus = conn.execute(
        "SELECT sku_id, sku_name, category, main_channel, shelf_life_days, unit_price, demand_class FROM skus ORDER BY sku_id"
    ).fetchall()
    for r in existing_skus:
        sid = str(r[0])
        if sid <= "SKU-1026":
            fg = conn.execute(
                "SELECT on_hand, in_transit, safety_stock, avg_wk_demand, min_shelf_life_days FROM finished_goods_inventory WHERE sku_id = ?",
                (sid,),
            ).fetchone()
            if fg:
                oh, it, ss, awd, msl = float(fg[0] or 0), float(fg[1] or 0), float(fg[2] or 0), float(fg[3] or 400), int(fg[4] or 90)
                sl_days = int(r[4] or 180)
                for wh_code, wh_name, wh_share in [("WH-WH", "武汉华中仓", 0.12), ("WH-CD", "成都西南仓", 0.10), ("WH-SY", "沈阳东北仓", 0.08)]:
                    conn.execute(
                        "INSERT OR IGNORE INTO sku_warehouse_split (sku_id, warehouse_code, warehouse_name, share) VALUES (?,?,?,?)",
                        (sid, wh_code, wh_name, wh_share),
                    )
                    conn.execute(
                        """
                        INSERT OR IGNORE INTO warehouse_sku_stock
                        (warehouse_code, sku_id, on_hand, in_transit, safety_stock, avg_wk_demand, min_shelf_life_days, total_shelf_life_days)
                        VALUES (?,?,?,?,?,?,?,?)
                        """,
                        (wh_code, sid, round(oh * wh_share, 0), round(it * wh_share, 0), round(ss * wh_share, 0), round(awd * wh_share, 1), msl, sl_days),
                    )

    # 5. 彻底重塑全量 80 SKU 的 104 周历史销量 + 12 周未来预测曲线（解决“数据太平”）
    # 获取既有 104 周起始日列表
    hist_weeks_rows = conn.execute(
        "SELECT DISTINCT week_start FROM sales_history ORDER BY week_start"
    ).fetchall()
    hist_dates = [date.fromisoformat(str(r[0])[:10]) for r in hist_weeks_rows]
    if len(hist_dates) < 104:
        first_wk = AS_OF_DATE - timedelta(weeks=104)
        hist_dates = [first_wk + timedelta(weeks=i) for i in range(104)]

    # 估算既有 26 SKU 的周均基准量（保留每个 SKU 的真实体量层级）
    for r in existing_skus:
        sid = str(r[0])
        if sid not in base_wk_map:
            row_avg = conn.execute(
                "SELECT AVG(actual_qty) FROM sales_history WHERE sku_id = ?", (sid,)
            ).fetchone()
            base_wk_map[sid] = max(180.0, float(row_avg[0] or 650.0))
            intermittent_map[sid] = 0.0

    # 清空并重构 sales_history（80 SKU × 104 周 = 8,320 行，干净、高波动、强区分度）
    conn.execute("DELETE FROM sales_history")
    hist_batch: list[tuple[Any, ...]] = []
    sku_stats: dict[str, list[float]] = {}
    for r in existing_skus:
        sid, sname, cat, ch, _sl, price, dcls = str(r[0]), str(r[1]), str(r[2]), str(r[3]), int(r[4] or 180), float(r[5] or 60.0), str(r[6] or "B-X")
        base_q = base_wk_map.get(sid, 500.0)
        inter_p = intermittent_map.get(sid, 0.0)
        rng = _deterministic_rng(f"hist-v14-{sid}")
        sku_hash = int(hashlib.md5(sid.encode("utf-8")).hexdigest()[:6], 16)
        prof = CATEGORY_WAVE_PROFILES.get(cat, CATEGORY_WAVE_PROFILES["零食"])
        series: list[float] = []

        for idx, wk in enumerate(hist_dates):
            wk_end = wk + timedelta(days=6)
            # 同比增长趋势（2026 较 2025 温和增长 +6%~+12%）
            trend = 0.94 + 0.14 * (idx / max(1, len(hist_dates) - 1))
            mult = _seasonal_multiplier(wk, cat, ch, sku_hash)
            noise = rng.gauss(1.0, prof["noise"])

            # 偶发直播/达人单周脉冲（约 4% 概率 +45%~+75%）
            live_spike = rng.uniform(1.45, 1.75) if rng.random() < 0.04 else 1.0
            # 长尾间歇零销量周
            if inter_p > 0 and mult < 1.35 and rng.random() < inter_p:
                raw_q = 0.0
            else:
                raw_q = max(0.0, round(base_q * trend * mult * noise * live_spike, 0))

            # 真实断货截断（高峰周 6% 概率发生 2–4 天断货）
            stockout_days = 0
            uncensored_q = raw_q
            actual_q = raw_q
            q_flag = "正常"
            anom_note = ""
            if mult >= 1.65 and raw_q > 200 and rng.random() < 0.06:
                stockout_days = rng.randint(2, 4)
                uncensored_q = round(raw_q * (1.0 + stockout_days * 0.12), 0)
                q_flag = "断货截断"
                anom_note = f"旺季断货{stockout_days}天，已反推未截断真实需求"
            elif sid == "SKU-1010" and idx == 20:
                actual_q = 0.0
                raw_q = 0.0
                q_flag = "退货负值已清洗"
                anom_note = "原值 -120 退货冲销负值已清洗归零，保留可追溯审计痕迹"
            elif live_spike > 1.4:
                q_flag = "大促脉冲"
                anom_note = "直播/渠道大促单周脉冲"

            disc = 0.12 if (mult >= 1.8 and ch == "电商") else (0.06 if mult >= 1.6 else 0.0)
            series.append(actual_q)
            hist_batch.append(
                (
                    wk.isoformat(), wk_end.isoformat(), sid, sname, cat, ch,
                    round(actual_q * 1.03, 0), raw_q, 0.0, actual_q, stockout_days,
                    '否', q_flag, anom_note, uncensored_q, "B20261207-V14", price, disc, round(actual_q * 0.96, 0),
                )
            )
        sku_stats[sid] = series

    conn.executemany(
        """
        INSERT INTO sales_history
        (week_start, week_end, sku_id, sku_name, category, channel, order_qty, raw_qty,
         clean_adj, actual_qty, stockout_days, is_duplicate, quality_flag, anomaly_note,
         uncensored_qty, clean_batch_id, unit_price, discount_rate, channel_sellout_qty)
        VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
        """,
        hist_batch,
    )

    # 6. 重构未来 12 周预测基线 forecast_baseline（保留最新版本，强年货波峰 -> 春节深谷 -> 复工反弹）
    latest_ver_row = conn.execute("SELECT MAX(version) FROM forecast_baseline").fetchone()
    latest_ver = str(latest_ver_row[0] or "v20261207")
    future_weeks = [AS_OF_DATE + timedelta(weeks=i) for i in range(12)]
    conn.execute("DELETE FROM forecast_baseline WHERE version = ?", (latest_ver,))

    model_map = {
        str(r[0]): (str(r[1]), float(r[2] or 10.5))
        for r in conn.execute("SELECT sku_id, selected_model, wape_with_events FROM sku_model_selection").fetchall()
    }
    fc_batch: list[tuple[Any, ...]] = []
    fc_12w_totals: dict[str, float] = {}
    for r in existing_skus:
        sid, sname, cat, ch = str(r[0]), str(r[1]), str(r[2]), str(r[3])
        base_q = base_wk_map.get(sid, 500.0) * 1.08  # 2027 同比基数
        sku_hash = int(hashlib.md5(sid.encode("utf-8")).hexdigest()[:6], 16)
        sel_m, wape = model_map.get(sid, ("XGBoost", 10.8))
        tot_12w = 0.0
        for w_idx, wk in enumerate(future_weeks):
            wk_end = wk + timedelta(days=6)
            mult = _seasonal_multiplier(wk, cat, ch, sku_hash)
            # 轻微的 SKU 个性化相位波动，避免完全同步
            phase = 1.0 + 0.06 * math.sin(w_idx * 1.1 + (sku_hash % 10))
            p50 = max(15.0, round(base_q * mult * phase, 1))
            # 不确定性带宽随预测步长与旺季峰度自然张开（10% -> 24%）
            spread = min(0.26, 0.10 + w_idx * 0.011 + (0.04 if mult > 1.8 else 0.0))
            p10 = max(5.0, round(p50 * (1.0 - spread), 1))
            p90 = round(p50 * (1.0 + spread * 1.15), 1)
            tot_12w += p50
            fc_batch.append(
                (
                    latest_ver, wk.isoformat(), wk_end.isoformat(), wk.strftime("%Y-%m"),
                    sid, sname, cat, ch, p50, p10, p90, "P10-P90", sel_m, 104, wape,
                    "v14强季节与大促波形基线",
                )
            )
        fc_12w_totals[sid] = round(tot_12w, 1)

    conn.executemany(
        """
        INSERT INTO forecast_baseline
        (version, week_start, week_end, month_key, sku_id, sku_name, category, main_channel,
         baseline_qty, ci_lower, ci_upper, ci_level, selected_model, history_weeks, backtest_wape, notes)
        VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
        """,
        fc_batch,
    )

    # 同步刷新所有 80 SKU 的 sku_profiles（真实 CV 与 12 周汇总）
    for r in existing_skus:
        sid, sname, cat, ch = str(r[0]), str(r[1]), str(r[2]), str(r[3])
        ser = sku_stats.get(sid, [500.0])
        mean_v = sum(ser) / max(1, len(ser))
        var_v = sum((x - mean_v) ** 2 for x in ser) / max(1, len(ser))
        cv_v = round(math.sqrt(var_v) / max(1.0, mean_v), 3)
        zero_share = round(sum(1 for x in ser if x <= 0.0) / max(1, len(ser)), 3)
        sel_m, wape = model_map.get(sid, ("XGBoost", 10.8))
        fg = conn.execute("SELECT coverage_weeks FROM finished_goods_inventory WHERE sku_id = ?", (sid,)).fetchone()
        cov_w = float(fg[0]) if fg else 1.5
        facts = {
            "history_weeks": len(ser),
            "avg_weekly_sales": round(mean_v, 1),
            "sales_cv": cv_v,
            "zero_week_share": zero_share,
            "stockout_weeks": 2 if mean_v > 1200 else 0,
            "selected_model": sel_m,
            "backtest_wape_baseline": round(wape + 3.2, 1),
            "backtest_wape_with_events": wape,
            "fva": 3.2,
            "adopted_event_count": 2,
            "inventory_coverage_weeks": cov_w,
            "forecast_12w_total": fc_12w_totals.get(sid, 0.0),
        }
        tags = [cat, "高波动强季节" if cv_v >= 0.45 else "常规波动"]
        if zero_share >= 0.2:
            tags.append("间歇型需求")
        if cov_w < 1.0:
            tags.append("低库存预警")
        conn.execute(
            """
            INSERT INTO sku_profiles
            (profile_id, sku_id, profile_version, batch_id, facts_json, ai_summary, manual_notes,
             risk_explanation, tags_json, review_status, human_verified, generated_by, generated_at)
            VALUES (?,?,?,?,?,?,?,?,?,?,?, 'v14-scale-engine', ?)
            ON CONFLICT(profile_id, profile_version) DO UPDATE SET
                sku_id=excluded.sku_id, batch_id=excluded.batch_id, facts_json=excluded.facts_json,
                ai_summary=excluded.ai_summary, manual_notes=excluded.manual_notes,
                risk_explanation=excluded.risk_explanation, tags_json=excluded.tags_json,
                review_status=excluded.review_status, human_verified=excluded.human_verified,
                generated_by=excluded.generated_by, generated_at=excluded.generated_at
            """,
            (
                f"PROF-{sid}", sid, 1, "B20261207-V14", json.dumps(facts, ensure_ascii=False),
                f"{sname}（{cat} / 主渠道{ch}）：周均实绩 {round(mean_v)} 箱（波动率 CV={cv_v}），未来 12 周预测 {round(fc_12w_totals.get(sid, 0))} 箱，优选 {sel_m}。",
                "",
                "成品库存覆盖不足 1 周，叠加年货节起量存在断货风险" if cov_w < 1.0 else "库存水位可控，关注年货波峰备货节奏",
                json.dumps(tags, ensure_ascii=False), "unseen", 0, now_iso(),
            ),
        )

    # 7. 扩容 14 天排程工单（45 -> 135 笔，铺满 12 条线且真实冷热分化）+ 客户实单（42 -> 120 笔）
    customers = [
        ("天猫旗舰店", "电商"), ("京东自营", "电商"), ("抖音官方直播间", "电商"),
        ("沃尔玛华南区", "商超"), ("永辉全国集采", "商超"), ("大润发华东区", "商超"),
        ("山姆会员店", "商超"), ("美宜佳便利", "便利店"), ("全家华东区", "便利店"),
        ("广州百货经销", "经销商"), ("苏州年货团购大客户", "团购"), ("成都西南大区经销", "经销商"),
    ]
    # 针对 12 条产线生成精准冷热分化的新增工单（每条线安排 6~10 笔，使瓶颈线 84–95%，主力线 68–82%，淡季线 45–62%）
    target_line_jobs: list[tuple[str, str, str, int, float, str]] = [
        # (line_code, factory, category, job_count, avg_hours_per_job, kitting_mix)
        ("L1", "DG", "糖果", 4, 8.5, "齐套"),
        ("L2", "DG", "糕点", 5, 11.5, "齐套"),
        ("L3", "DG", "饮料", 5, 11.0, "齐套"),
        ("L5", "FS", "零食", 5, 10.5, "齐套"),
        ("L6", "FS", "冲调", 4, 9.0, "齐套"),
        ("L7", "DG", "糕点", 7, 10.2, "齐套"),
        ("L8", "FS", "坚果", 12, 10.8, "部分缺料"),
        ("L9", "SZ", "礼盒", 14, 11.5, "部分缺料"),
        ("L10", "SZ", "轻食", 7, 8.8, "齐套"),
        ("L11", "SZ", "零食", 11, 10.4, "齐套"),
        ("L12", "SZ", "饮料", 12, 11.8, "齐套"),
    ]

    skus_by_line: dict[str, list[tuple[str, str, float]]] = {}
    for r in conn.execute("SELECT sku_id, sku_name, main_line FROM skus WHERE sku_id >= 'SKU-1027' ORDER BY sku_id").fetchall():
        lc = str(r[2])
        net_r = line_rate_map.get(lc, (lc, 110.0))[1]
        skus_by_line.setdefault(lc, []).append((str(r[0]), str(r[1]), net_r))

    mo_seq = 1
    so_seq = 1
    for lc, fac, _cat, cnt, avg_h, kit_mode in target_line_jobs:
        l_name, l_rate = line_rate_map.get(lc, (lc, 110.0))
        pool = skus_by_line.get(lc) or [("SKU-1027", "年货臻选坚果礼盒 1680g", 134.9)]
        for i in range(cnt):
            sid, sname, net_r = pool[i % len(pool)]
            mo_id = f"MO-V14-{lc}-{mo_seq:03d}"
            mo_seq += 1
            plan_h = round(avg_h * (0.85 + (i % 4) * 0.10), 1)
            plan_q = round(plan_h * net_r, 0)
            due_offset = 3 + ((i * 2 + hash(lc)) % 11)  # D4 .. D14 分布
            due_d = (AS_OF_DATE + timedelta(days=due_offset)).isoformat()
            prio = "高" if (i % 3 == 0 or lc in ("L4", "L8", "L9", "L12")) else "中"
            is_short = (kit_mode == "部分缺料" and i % 4 == 1)
            kitting = "齐套"
            eta_d = (AS_OF_DATE + timedelta(days=5)).isoformat() if is_short else ""
            short_det = "年货烫金彩箱/开心果仁在途，预计D6到料解锁" if is_short else ""
            conn.execute(
                """
                INSERT OR IGNORE INTO work_orders
                (mo_id, sku_id, sku_name, line_code, line_name, factory_code, plan_qty, plan_hours,
                 setup_hours, net_rate, due_date, priority, is_frozen, kitting_status, shortage_detail,
                 mat_demand_total, mat_gap_total, max_gap_ratio, freeze_note, notes)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    mo_id, sid, sname, lc, l_name, fac, plan_q, plan_h, 0.35, net_r, due_d, prio, 0,
                    kitting, short_det, round(plan_q * 1.15, 1), round(plan_q * 0.18, 1) if is_short else 0.0,
                    0.18 if is_short else 0.0, "", "v14中型厂年货波峰排产工单",
                ),
            )
            # 同步挂接客户实单
            if so_seq <= 80:
                cust, ch = customers[(so_seq - 1) % len(customers)]
                so_id = f"SO-V14-{so_seq:03d}"
                so_seq += 1
                conn.execute(
                    """
                    INSERT OR IGNORE INTO sales_orders
                    (order_id, customer, channel, sku_id, sku_name, qty, unit, order_date, due_date,
                     priority, order_type, status, linked_mo, notes, shipped_qty, shipped_at)
                    VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                    """,
                    (
                        so_id, cust, ch, sid, sname, round(plan_q * 0.72, 0), "箱",
                        (AS_OF_DATE - timedelta(days=2)).isoformat(), due_d, prio,
                        "年货集采" if prio == "高" else "常规补货", "已排产", mo_id,
                        "v14中型厂客户实单", 0.0, "",
                    ),
                )

    # 8. 为新增 3 条关键产线补充班次与 2 个新增模具/技能工池（增强多厂硬约束真实感）
    for sh in [
        ("班次", "L8坚果双班", "L8", "16:00-20:00", "是", "生效", "佛山二厂年货坚果旺季延长中班（叠加早班合计12h/日）"),
        ("班次", "L9华东礼盒连班", "L9", "16:00-22:00", "是", "生效", "苏州三厂华东礼盒主力中班（叠加早班合计14h/日）"),
        ("班次", "L12无菌冷灌双班", "L12", "16:00-22:00", "是", "生效", "苏州三厂无菌茶饮冷灌中班（叠加早班合计14h/日）"),
    ]:
        conn.execute(
            """
            INSERT OR IGNORE INTO shifts_calendar (item_type, name, scope, time_span, overtime_ok, status, notes)
            VALUES (?,?,?,?,?,?,?)
            """,
            sh,
        )

    # 同步中型厂 8 周营收目标基线，避免沿用旧 26 SKU 小厂目标导致达成率失真
    ts_now = now_iso()
    conn.execute(
        "INSERT INTO system_kv (k, val, updated_at) VALUES ('target:revenue_8w', '88000000', ?) ON CONFLICT(k) DO UPDATE SET val=excluded.val, updated_at=excluded.updated_at",
        (ts_now,),
    )
    conn.execute(
        "INSERT INTO system_kv (k, val, updated_at) VALUES ('target:gross_profit_8w', '31500000', ?) ON CONFLICT(k) DO UPDATE SET val=excluded.val, updated_at=excluded.updated_at",
        (ts_now,),
    )
    _set_seed_flag(conn, SEED_FLAG_KEY)
    conn.commit()
    bal_applied = ensure_v14_2_warehouse_and_aps_balance(conn)
    return {
        "applied": True,
        "flag": SEED_FLAG_KEY,
        "balance_flag": BALANCE_SEED_FLAG_KEY,
        "balance_applied": bal_applied,
        "factories": conn.execute("SELECT COUNT(*) FROM factories").fetchone()[0],
        "lines": conn.execute("SELECT COUNT(*) FROM production_lines").fetchone()[0],
        "warehouses": conn.execute("SELECT COUNT(*) FROM warehouses").fetchone()[0],
        "skus": conn.execute("SELECT COUNT(*) FROM skus").fetchone()[0],
        "materials": conn.execute("SELECT COUNT(*) FROM materials").fetchone()[0],
        "work_orders": conn.execute("SELECT COUNT(*) FROM work_orders").fetchone()[0],
        "sales_orders": conn.execute("SELECT COUNT(*) FROM sales_orders").fetchone()[0],
        "sales_history": conn.execute("SELECT COUNT(*) FROM sales_history").fetchone()[0],
    }


SHIFT_12H_SEED_FLAG_KEY = "v14_3_12h_shift_0800_2000"


def ensure_v14_3_12h_shift_standard(conn: sqlite3.Connection) -> bool:
    """全厂统一 12 小时工作制（早上 08:00 至晚上 20:00）幂等迁移。"""
    if _has_seed_flag(conn, SHIFT_12H_SEED_FLAG_KEY):
        return False
    conn.execute(
        """
        UPDATE production_lines
        SET hours_per_day = 12.0
        WHERE COALESCE(status, '启用') != '停用'
        """
    )
    conn.execute(
        """
        UPDATE shifts_calendar
        SET name = '标准长白班 (12h)',
            time_span = '08:00-20:00',
            scope = '全部产线',
            status = '生效',
            notes = '全厂统一 12 小时工作制（早上 08:00 至晚上 20:00）'
        WHERE item_type = '班次' AND (id = 1 OR name LIKE '早班%' OR name LIKE '标准长白班%')
        """
    )
    conn.execute(
        """
        UPDATE shifts_calendar
        SET status = '未启用',
            notes = '已并入 08:00-20:00 长白班；仅在加班方案中启用'
        WHERE item_type = '班次' AND (name LIKE '中班%' OR name IN ('L8坚果双班', 'L9华东礼盒连班', 'L12无菌冷灌双班'))
        """
    )
    conn.execute(
        """
        UPDATE shifts_calendar
        SET time_span = '20:00-08:00',
            status = '未启用',
            notes = '夜间 20:00-08:00 默认不排产（仅在加班方案中启用）'
        WHERE item_type = '班次' AND name LIKE '夜班%'
        """
    )
    conn.execute(
        """
        UPDATE shifts_calendar
        SET time_span = '12h'
        WHERE item_type = '日历例外' AND time_span = '8h'
        """
    )
    try:
        conn.execute(
            """
            UPDATE line_weekly_calendar
            SET available_hours = ROUND(
                12.0 * COALESCE((SELECT workdays_per_wk FROM production_lines pl WHERE pl.line_code = line_weekly_calendar.line_code), 6),
                1
            )
            WHERE available_hours > 0
            """
        )
    except Exception as exc:
        _LOG.debug("line_weekly_calendar 12h sync skipped: %s", exc)
    conn.execute("DELETE FROM active_aps_meta")
    conn.execute("DELETE FROM active_aps_schedule")
    _set_seed_flag(conn, SHIFT_12H_SEED_FLAG_KEY)
    return True


DINGFENG_BRAND_SEED_FLAG_KEY = "v14_6_dingfeng_branding"
PREBUILD_6W_SEED_FLAG_KEY = "v14_5_prebuild_6w"


def ensure_v14_5_prebuild_6w(conn: sqlite3.Connection) -> bool:
    """将默认旺季提前备库窗口从 2 周放宽至 6 周（符合年货节提前 4–6 周备货规律，仍严守效期 <=1/3 与仓容红线）。"""
    if _has_seed_flag(conn, PREBUILD_6W_SEED_FLAG_KEY):
        return False
    try:
        rows = conn.execute("SELECT id, policy_json FROM planning_policies").fetchall()
        for r in rows:
            try:
                p = json.loads(r["policy_json"] or "{}")
            except Exception:
                continue
            if int(p.get("peak_prebuild_weeks", 2)) <= 2:
                p["peak_prebuild_weeks"] = 6
                conn.execute(
                    "UPDATE planning_policies SET policy_json = ? WHERE id = ?",
                    (json.dumps(p, ensure_ascii=False), r["id"]),
                )
    except Exception as exc:
        _LOG.debug("ensure_v14_5_prebuild_6w skipped: %s", exc)
    _set_seed_flag(conn, PREBUILD_6W_SEED_FLAG_KEY)
    return True


def ensure_v14_6_dingfeng_branding(conn: sqlite3.Connection) -> bool:
    """将演示企业与三座工厂名称统一迁移为鼎峰食品（幂等）。"""
    if _has_seed_flag(conn, DINGFENG_BRAND_SEED_FLAG_KEY):
        return False
    conn.execute(
        "UPDATE enterprise_config SET enterprise_name = '东莞鼎峰食品有限公司' WHERE id = 1"
    )
    for fc, fn in (
        ("DG", "鼎峰东莞一厂"),
        ("FS", "鼎峰佛山二厂"),
        ("SZ", "鼎峰苏州三厂"),
    ):
        conn.execute(
            "UPDATE factories SET factory_name = ? WHERE factory_code = ?",
            (fn, fc),
        )
    _set_seed_flag(conn, DINGFENG_BRAND_SEED_FLAG_KEY)
    return True


def ensure_v14_2_warehouse_and_aps_balance(conn: sqlite3.Connection) -> bool:
    """v14.2 独立幂等校准（flag: `v14_2_wh_aps_balance_v1`）：
    1) 避免 6 仓全红余量为 0：让华南东莞总仓(WH-DG)、武汉华中仓(WH-WH)、华北天津分仓(WH-TJ)及部分成都西南仓(WH-CD)
       保持健康安全水位与正可调拨余量（满足 max_transferable > 0 且库容健康），同时保留华东嘉兴/沈阳东北真实缺货场景；
    2) 修复 L8/L9/L12 班次重叠导致日可用工时虚高，将 14 天全厂平均负荷校准至 68%–85% 真实忙碌水位且周五(2026-12-18)不空转；
    3) 升级全厂年度大修（downtime_events id=1）文案为 12 条产线，并按产线最大日班次上限+加班窗动态设定 impact_h，
       100% 覆盖 L2/L9/L12 等 14h–16h 双班产线全天班次。
    """
    ensure_v14_3_12h_shift_standard(conn)
    ensure_v14_6_dingfeng_branding(conn)
    ensure_v14_5_prebuild_6w(conn)
    if _has_seed_flag(conn, BALANCE_SEED_FLAG_KEY):
        return False

    conn.execute("CREATE TABLE IF NOT EXISTS system_kv (k TEXT PRIMARY KEY, val TEXT, updated_at TEXT)")

    # 1. Calibrate 6-warehouse transferable surplus (must exceed max(ss*1.05, avg_wk_demand*2.0) for positive surplus)
    # 保留 2 款爆品在总仓 WH-DG 的真实紧缺态（WH-WH / WH-TJ 仍可调拨支援），确保单仓模式 (single_warehouse=true) 仍有真实断货预警
    # 全仓箱数统一取整（ROUND(..., 0)），彻底根除跨品类加总与全厂合计之间的 1 箱舍入尾差
    conn.execute(
        """
        UPDATE warehouse_sku_stock
        SET on_hand = ROUND(
                CASE
                    WHEN on_hand >= (CASE WHEN safety_stock * 1.65 >= avg_wk_demand * 2.32 THEN safety_stock * 1.65 ELSE avg_wk_demand * 2.32 END)
                    THEN on_hand
                    ELSE (CASE WHEN safety_stock * 1.65 >= avg_wk_demand * 2.32 THEN safety_stock * 1.65 ELSE avg_wk_demand * 2.32 END)
                END, 0),
            in_transit = ROUND(CASE WHEN in_transit >= avg_wk_demand * 0.35 THEN in_transit ELSE avg_wk_demand * 0.35 END, 0)
        WHERE warehouse_code = 'WH-DG'
          AND sku_id NOT IN ('SKU-1027', 'SKU-1032')
        """
    )
    conn.execute(
        """
        UPDATE warehouse_sku_stock
        SET on_hand = ROUND(CASE WHEN on_hand <= safety_stock * 0.45 THEN on_hand ELSE safety_stock * 0.45 END, 0)
        WHERE warehouse_code = 'WH-DG'
          AND sku_id IN ('SKU-1027', 'SKU-1032')
        """
    )
    conn.execute(
        """
        UPDATE warehouse_sku_stock
        SET on_hand = ROUND(
                CASE
                    WHEN on_hand >= (CASE WHEN safety_stock * 1.58 >= avg_wk_demand * 2.24 THEN safety_stock * 1.58 ELSE avg_wk_demand * 2.24 END)
                    THEN on_hand
                    ELSE (CASE WHEN safety_stock * 1.58 >= avg_wk_demand * 2.24 THEN safety_stock * 1.58 ELSE avg_wk_demand * 2.24 END)
                END, 0),
            in_transit = ROUND(CASE WHEN in_transit >= avg_wk_demand * 0.30 THEN in_transit ELSE avg_wk_demand * 0.30 END, 0)
        WHERE warehouse_code = 'WH-WH'
        """
    )
    conn.execute(
        """
        UPDATE warehouse_sku_stock
        SET on_hand = ROUND(
                CASE
                    WHEN on_hand >= (CASE WHEN safety_stock * 1.54 >= avg_wk_demand * 2.18 THEN safety_stock * 1.54 ELSE avg_wk_demand * 2.18 END)
                    THEN on_hand
                    ELSE (CASE WHEN safety_stock * 1.54 >= avg_wk_demand * 2.18 THEN safety_stock * 1.54 ELSE avg_wk_demand * 2.18 END)
                END, 0),
            in_transit = ROUND(CASE WHEN in_transit >= avg_wk_demand * 0.25 THEN in_transit ELSE avg_wk_demand * 0.25 END, 0)
        WHERE warehouse_code = 'WH-TJ'
        """
    )
    conn.execute(
        """
        UPDATE warehouse_sku_stock
        SET on_hand = ROUND(
                CASE
                    WHEN on_hand >= (CASE WHEN safety_stock * 1.50 >= avg_wk_demand * 2.14 THEN safety_stock * 1.50 ELSE avg_wk_demand * 2.14 END)
                    THEN on_hand
                    ELSE (CASE WHEN safety_stock * 1.50 >= avg_wk_demand * 2.14 THEN safety_stock * 1.50 ELSE avg_wk_demand * 2.14 END)
                END, 0)
        WHERE warehouse_code = 'WH-CD' AND (CAST(REPLACE(sku_id, 'SKU-', '') AS INTEGER) % 2) = 1
        """
    )
    conn.execute("UPDATE warehouse_sku_stock SET on_hand = ROUND(on_hand, 0), in_transit = ROUND(in_transit, 0)")
    # Ensure healthy warehouse remaining capacity (saturation < 80% on at least 4–5 of 6 warehouses)
    wh_target_sat = {
        "WH-DG": 0.72,
        "WH-WH": 0.68,
        "WH-TJ": 0.74,
        "WH-CD": 0.65,
        "WH-SY": 0.56,
    }
    for wh_code, sat_target in wh_target_sat.items():
        used_row = conn.execute(
            "SELECT COALESCE(SUM(on_hand), 0.0) FROM warehouse_sku_stock WHERE warehouse_code = ?",
            (wh_code,),
        ).fetchone()
        cap_row = conn.execute(
            "SELECT COALESCE(capacity_cases, 10000.0) FROM warehouses WHERE warehouse_code = ?",
            (wh_code,),
        ).fetchone()
        if used_row and cap_row:
            used_qty = float(used_row[0] or 0.0)
            cur_cap = float(cap_row[0] or 10000.0)
            desired_cap = round((used_qty / sat_target) / 1000.0) * 1000.0
            if desired_cap > cur_cap:
                conn.execute(
                    "UPDATE warehouses SET capacity_cases = ? WHERE warehouse_code = ?",
                    (desired_cap, wh_code),
                )

    # 2. 统一全厂排产工作制为 12 小时/天（早上 08:00 至晚上 20:00）
    conn.execute(
        """
        UPDATE production_lines
        SET hours_per_day = 12.0
        WHERE COALESCE(status, '启用') != '停用'
        """
    )
    conn.execute(
        """
        UPDATE shifts_calendar
        SET name = '标准长白班 (12h)',
            time_span = '08:00-20:00',
            scope = '全部产线',
            status = '生效',
            notes = '全厂统一 12 小时工作制（早上 08:00 至晚上 20:00）'
        WHERE item_type = '班次' AND (id = 1 OR name LIKE '早班%' OR name LIKE '标准长白班%')
        """
    )
    conn.execute(
        """
        UPDATE shifts_calendar
        SET status = '未启用',
            notes = '已并入 08:00-20:00 长白班；仅在加班方案中启用'
        WHERE item_type = '班次' AND (name LIKE '中班%' OR name IN ('L8坚果双班', 'L9华东礼盒连班', 'L12无菌冷灌双班'))
        """
    )
    conn.execute(
        """
        UPDATE shifts_calendar
        SET time_span = '20:00-08:00',
            status = '未启用',
            notes = '夜间 20:00-08:00 默认不排产（仅在加班方案中启用）'
        WHERE item_type = '班次' AND name LIKE '夜班%'
        """
    )
    conn.execute(
        """
        UPDATE shifts_calendar
        SET time_span = '12h'
        WHERE item_type = '日历例外' AND time_span = '8h'
        """
    )
    conn.execute(
        """
        UPDATE shifts_calendar
        SET scope = '全部产线',
            time_span = '全天停机',
            notes = '全厂 12 条产线年度大修，不可加班'
        WHERE id = 5 AND name LIKE '2026-12-19%'
        """
    )
    # 同步 line_weekly_calendar 周可用工时（12h/天 × 每周工作日）
    try:
        conn.execute(
            """
            UPDATE line_weekly_calendar
            SET available_hours = ROUND(
                12.0 * COALESCE((SELECT workdays_per_wk FROM production_lines pl WHERE pl.line_code = line_weekly_calendar.line_code), 6),
                1
            )
            WHERE available_hours > 0 AND available_hours < 72.0
            """
        )
    except Exception as exc:
        _LOG.debug("line_weekly_calendar 12h sync skipped: %s", exc)

    # 3. Update downtime_events id=1: 12-line overhaul copy & dynamic full-shift impact_h covering double-shift lines
    max_hpd_row = conn.execute(
        "SELECT COALESCE(MAX(hours_per_day), 14.0) FROM production_lines WHERE COALESCE(status, '启用') != '停用'"
    ).fetchone()
    max_hpd = float(max_hpd_row[0] or 14.0) if max_hpd_row else 14.0
    ot_cap = 2.0
    try:
        ot_row = conn.execute(
            "SELECT value_num FROM aps_constraints WHERE item_name = '加班工时上限' AND COALESCE(is_enabled, 1) = 1"
        ).fetchone()
        if ot_row and ot_row[0] is not None:
            ot_cap = max(0.0, float(ot_row[0]))
    except Exception as exc:
        _LOG.warning("ensure_v14_2_warehouse_and_aps_balance read ot_cap failed: %s", exc)
    full_shift_impact_h = max(16.0, round(max_hpd + ot_cap, 1))
    conn.execute(
        """
        UPDATE downtime_events
        SET impact_h = ?,
            reason = '全厂 12 条产线年度大修，全线各停 1 天（覆盖单双班全班次）',
            notes = '已在 12 月产能中扣减，100% 覆盖 L2/L9/L12 等 14h–16h 双班产线全天班次'
        WHERE id = 1
        """,
        (full_shift_impact_h,),
    )

    # 4. Calibrate elastic work orders per line so 14-day APS average load lands in 68%-85% (~73%-76%)
    #    with authentic bottleneck differentiation and non-empty Friday (2026-12-18)
    line_scale_map = {
        "L1": 1.38,
        "L2": 1.35,
        "L3": 1.05,
        "L4": 2.35,
        "L5": 1.28,
        "L6": 2.60,
        "L7": 1.62,
        "L8": 1.95,
        "L9": 1.48,
        "L10": 1.55,
        "L11": 1.52,
        "L12": 1.25,
    }
    for lc, mult in line_scale_map.items():
        conn.execute(
            """
            UPDATE work_orders
            SET plan_qty = ROUND(plan_qty * ?, 0),
                plan_hours = ROUND(
                    CASE
                        WHEN (CASE WHEN plan_hours * ? >= 2.5 THEN plan_hours * ? ELSE 2.5 END) <= 20.0
                        THEN (CASE WHEN plan_hours * ? >= 2.5 THEN plan_hours * ? ELSE 2.5 END)
                        ELSE 20.0
                    END, 1)
            WHERE line_code = ? AND is_frozen = 0 AND kitting_status = '齐套' AND mo_id NOT LIKE 'MO-REPL-%'
            """,
            (mult, mult, mult, mult, mult, lc),
        )
    conn.execute(
        """
        UPDATE work_orders
        SET plan_qty = ROUND(plan_qty * 1.42, 0),
            plan_hours = ROUND(
                CASE
                    WHEN (CASE WHEN plan_hours * 1.42 >= 2.5 THEN plan_hours * 1.42 ELSE 2.5 END) <= 18.0
                    THEN (CASE WHEN plan_hours * 1.42 >= 2.5 THEN plan_hours * 1.42 ELSE 2.5 END)
                    ELSE 18.0
                END, 1)
        WHERE line_code NOT IN ('L1','L2','L3','L4','L5','L6','L7','L8','L9','L10','L11','L12')
          AND is_frozen = 0 AND kitting_status = '齐套' AND mo_id NOT LIKE 'MO-REPL-%'
        """
    )
    # 5. Proportionally calibrate shared packaging bag M-011 on_hand after L1/L2 work_orders scaling (1.38x)
    #    so originally non-short packaging (12,000 vs 9,430) does not falsely block MO-2612-003 after M-004 is expedited,
    #    while staying below safety_stock (20,000) to preserve its low-safety-stock status.
    conn.execute(
        """
        UPDATE material_inventory
        SET on_hand = ROUND(CASE WHEN on_hand >= 16560.0 THEN on_hand ELSE 16560.0 END, 1)
        WHERE material_id = 'M-011'
        """
    )

    conn.execute("DELETE FROM active_aps_meta")
    conn.execute("DELETE FROM active_aps_schedule")
    _set_seed_flag(conn, BALANCE_SEED_FLAG_KEY)
    conn.execute(
        """
        INSERT INTO system_kv (k, val, updated_at) VALUES ('v14_2_wh_aps_balance', '1', ?)
        ON CONFLICT(k) DO UPDATE SET val=excluded.val, updated_at=excluded.updated_at
        """,
        (now_iso(),),
    )
    conn.commit()
    return True
