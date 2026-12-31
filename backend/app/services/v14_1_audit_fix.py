"""v14.2.0 全站产销平衡、双12/年货季节波形与长历史周期校准（幂等且绝对赋值）。

修复项：
1. 双12（2026-12-07）预测低于平周的倒挂问题：将 2026-12-07 校准为 13.1 万箱明确小波峰（高于 11/30 的 10.25 万与 12/14 的 10.45 万），
   形成「双11高峰 → 节后回落 → 双12小峰 → 短暂回调 → 元旦备货 → 年货爬坡 → 年货高峰 → 节后淡季」的真实快消波形。
2. 历史长周期（2025-01 ~ 2026-10）口径与 80 SKU 中型厂对齐：支持「按月（近6月+未来3月）」「按季（近4季+未来1季）」平滑展示真实历史曲线。
3. 12 条产线标准节拍/净节拍与 4 张产能口径表绝对配平，6 仓库容健康运行。
"""
from __future__ import annotations

import hashlib
import logging
import math
import sqlite3
from typing import Any

from backend.app.db.adapter import column_exists, table_exists
from backend.app.db.connection import now_iso

_LOG = logging.getLogger(__name__)
SEED_FLAG_KEY = "v14_2_audit_recalibration_v4"
WP13_SEED_FLAG_KEY = "v14_2_wp13_master_data_v1"

# WP-13: 工艺模板主数据（Process → Line → SKU 多对多正向建模）
DEFAULT_PROCESSES: list[tuple[str, str, str, float, str]] = [
    ("PROC-CANDY", "糖果熬煮浇注", "糖果", 160.0, "熬糖、浇注成型、冷却脱模与单粒枕包"),
    ("PROC-PASTRY", "糕点烘焙成型", "糕点", 185.0, "和面、包馅成型、隧道炉烘焙与充氮封口"),
    ("PROC-BEV", "饮品灌装杀菌", "饮料", 140.0, "调配杀菌、吹瓶灌装、旋盖套标与装箱"),
    ("PROC-GIFT", "礼盒精装组配", "礼盒", 150.0, "多品分拣装托、精品礼盒封装与外箱贴标"),
    ("PROC-SNACK", "休闲膨化封装", "零食", 145.0, "调味烘烤/膨化、充氮自立袋包装与封箱"),
    ("PROC-POWDER", "冲调研磨灌装", "冲调", 120.0, "谷物微粉研磨、防潮计量灌装与封罐"),
    ("PROC-NUT", "坚果烘烤罐装", "坚果", 220.0, "分级色选、低温烘烤、脱氧罐装与喷码"),
    ("PROC-LIGHT", "轻食谷物成型", "轻食", 125.0, "谷物压缩成型、低温烘焙与小批柔性包装"),
]

# 工艺 ↔ 兼容产线多对多映射（仅配置真实工艺兼容的主线与替代线，杜绝无意义全量笛卡尔积）
DEFAULT_PROCESS_LINE_COMPAT: list[tuple[str, str, int, float, int]] = [
    # (process_code, line_code, priority, eff_factor, is_enabled)
    ("PROC-CANDY", "L1", 1, 1.00, 1),
    ("PROC-CANDY", "L4", 2, 0.82, 1),
    ("PROC-PASTRY", "L2", 1, 1.00, 1),
    ("PROC-PASTRY", "L7", 1, 0.96, 1),
    ("PROC-PASTRY", "L5", 2, 0.84, 1),
    ("PROC-BEV", "L3", 1, 1.00, 1),
    ("PROC-BEV", "L12", 1, 1.05, 1),
    ("PROC-GIFT", "L4", 1, 1.00, 1),
    ("PROC-GIFT", "L9", 1, 1.06, 1),
    ("PROC-GIFT", "L2", 2, 0.80, 1),
    ("PROC-SNACK", "L5", 1, 1.00, 1),
    ("PROC-SNACK", "L11", 1, 1.05, 1),
    ("PROC-SNACK", "L10", 2, 0.85, 1),
    ("PROC-POWDER", "L6", 1, 1.00, 1),
    ("PROC-POWDER", "L10", 2, 0.86, 1),
    ("PROC-NUT", "L8", 1, 1.00, 1),
    ("PROC-NUT", "L5", 2, 0.82, 1),
    ("PROC-NUT", "L9", 3, 0.80, 1),
    ("PROC-LIGHT", "L10", 1, 1.00, 1),
    ("PROC-LIGHT", "L7", 2, 0.85, 1),
    ("PROC-LIGHT", "L11", 3, 0.88, 1),
]

CATEGORY_TO_PROCESS: dict[str, str] = {
    "糖果": "PROC-CANDY",
    "糕点": "PROC-PASTRY",
    "饮料": "PROC-BEV",
    "礼盒": "PROC-GIFT",
    "零食": "PROC-SNACK",
    "冲调": "PROC-POWDER",
    "坚果": "PROC-NUT",
    "轻食": "PROC-LIGHT",
}

# WP-13: 重编号后的坚果/咖啡原料主数据（彻底消除与 food_factory_seed.py M-029..M-032 的编码碰撞）
WP13_RENUMBERED_MATERIALS: list[tuple[Any, ...]] = [
    ("M-076", "越南带皮腰果仁", "原料", "kg", "广西坚果供应链", 12, 3200.0, 1000.0, 2600.0, 1800.0, "2026-12-13"),
    ("M-077", "新疆阿克苏开心果仁", "原料", "kg", "新疆果业直供", 14, 2800.0, 1000.0, 1450.0, 2200.0, "2026-12-15"),
    ("M-078", "美国加州巴旦木仁", "原料", "kg", "宁波进口坚果商", 15, 2500.0, 800.0, 3100.0, 0.0, ""),
    ("M-079", "澳洲夏威夷果仁", "原料", "kg", "深圳跨境农产", 14, 1800.0, 600.0, 1200.0, 1500.0, "2026-12-14"),
    ("M-080", "云南薄壳核桃仁", "原料", "kg", "大理核桃基地", 10, 2000.0, 800.0, 2400.0, 0.0, ""),
    ("M-081", "冻干咖啡萃取粉", "原料", "kg", "云南咖农精加工", 10, 900.0, 300.0, 620.0, 800.0, "2026-12-12"),
]

# 明确需要避开的碰撞料号（原 food_factory_seed.py 占用 M-029..M-032；饮料 PET 瓶 M-013/M-031/M-054）
_NUT_COLLIDING_MATS = ("M-029", "M-030", "M-031", "M-032", "M-013", "M-054")
_GIFT_FORBIDDEN_MATS = ("M-031", "M-013", "M-054", "M-055", "M-026", "M-027")

# 近 8 周历史真实销量目标（含双11高峰、节后回落、双12前预热）
TARGET_HISTORY_WEEK_TOTALS: dict[str, float] = {
    "2026-10-12": 94500.0,
    "2026-10-19": 101200.0,
    "2026-10-26": 109800.0,
    "2026-11-02": 120500.0,
    "2026-11-09": 138000.0,  # 双11高峰
    "2026-11-16": 86500.0,   # 双11后明显回落
    "2026-11-23": 93500.0,   # 稳步回暖
    "2026-11-30": 102500.0,  # 双12前预热
}

# 未来 12 周预测基线目标（双12明确小波峰 -> 节后回调 -> 元旦备货 -> 年货高峰 -> 春节后回落）
TARGET_FUTURE_WEEK_TOTALS: dict[str, float] = {
    "2026-12-07": 131000.0,  # 双12大促明确波峰（高于11/30与12/14）
    "2026-12-14": 104500.0,  # 双12后短暂回调
    "2026-12-21": 119000.0,  # 元旦备货启动
    "2026-12-28": 128500.0,  # 元旦备货冲刺
    "2027-01-04": 140000.0,  # 年货爬坡
    "2027-01-11": 151500.0,  # 年货爬坡
    "2027-01-18": 162500.0,  # 年货高峰（触发局部瓶颈缺口）
    "2027-01-25": 143000.0,  # 年货收官
    "2027-02-01": 92000.0,   # 春节周回落
    "2027-02-08": 84500.0,   # 节后淡季谷底
    "2027-02-15": 96500.0,   # 节后补货回暖
    "2027-02-22": 106000.0,  # 常规复工恢复
}

# 按当前 80 SKU 高峰需求（2027-01-18）设定的目标产线高峰负荷比
TARGET_PEAK_LOAD_RATIO: dict[str, float] = {
    "L6": 1.11,
    "L8": 1.09,
    "L1": 1.06,
    "L9": 1.04,
    "L11": 0.95,
    "L7": 0.93,
    "L5": 0.90,
    "L10": 0.87,
    "L12": 0.84,
    "L4": 0.81,
    "L3": 0.77,
    "L2": 0.72,
}

TARGET_WAREHOUSE_CAPACITY: dict[str, float] = {
    "WH-DG": 92000.0,
    "WH-JX": 48000.0,
    "WH-TJ": 40000.0,
    "WH-WH": 26000.0,
    "WH-CD": 18000.0,
    "WH-SY": 13000.0,
}


def _seasonal_hist_target(week_start: str) -> float:
    """为 2026-10-12 之前的历史周生成与 80 SKU 中型厂同口径的真实季节波形（9.0万~13.8万/周）。"""
    mm = int(week_start[5:7])
    dd = int(week_start[8:10])
    # 基础日销 10.2万/周，叠加春节(1月)、618(6月)、中秋(9月)、双11(11月)真实波峰与淡季波谷
    base = 102000.0
    if mm == 1:
        base = 132000.0 if dd <= 22 else 118000.0
    elif mm == 2:
        base = 86000.0 if dd <= 15 else 95000.0
    elif mm in (3, 4):
        base = 96000.0 + (mm - 3) * 3500.0
    elif mm == 5:
        base = 105000.0
    elif mm == 6:
        base = 124000.0 if dd <= 20 else 101000.0  # 618大促
    elif mm in (7, 8):
        base = 94000.0 + (mm - 7) * 4000.0  # 夏季微淡
    elif mm == 9:
        base = 122000.0 if dd <= 22 else 104000.0  # 中秋备货
    elif mm == 10:
        base = 98000.0
    elif mm == 11:
        base = 134000.0 if dd <= 15 else 95000.0  # 去年双11
    elif mm == 12:
        base = 126000.0 if dd <= 14 else 118000.0  # 去年双12+元旦
    # 加入轻量周度自然波动（±4%）
    wave = 1.0 + 0.04 * math.sin((mm * 4 + dd / 7.0) * 1.3)
    return round(base * wave, 0)


def ensure_wp13_master_data_schema(conn: sqlite3.Connection) -> None:
    """WP-13 幂等建表/加列：processes、process_line_compat、sku_line_rates.is_enabled、channel_shelf_life_rules。"""
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS processes (
            process_code TEXT PRIMARY KEY,
            process_name TEXT NOT NULL,
            category TEXT NOT NULL,
            default_rate REAL NOT NULL DEFAULT 100.0,
            notes TEXT NOT NULL DEFAULT ''
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS process_line_compat (
            process_code TEXT NOT NULL,
            line_code TEXT NOT NULL,
            priority INTEGER NOT NULL DEFAULT 1,
            eff_factor REAL NOT NULL DEFAULT 1.0,
            is_enabled INTEGER NOT NULL DEFAULT 1,
            PRIMARY KEY (process_code, line_code)
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS sku_line_rates (
            sku_id TEXT NOT NULL,
            line_code TEXT NOT NULL,
            net_rate REAL NOT NULL DEFAULT 60.0,
            eff_factor REAL NOT NULL DEFAULT 1.0,
            is_primary INTEGER NOT NULL DEFAULT 0,
            is_enabled INTEGER NOT NULL DEFAULT 1,
            updated_at TEXT NOT NULL DEFAULT '',
            PRIMARY KEY (sku_id, line_code)
        )
        """
    )
    if not column_exists(conn, "sku_line_rates", "is_enabled"):
        conn.execute("ALTER TABLE sku_line_rates ADD COLUMN is_enabled INTEGER NOT NULL DEFAULT 1")
    try:
        from backend.app.services import shelf_life

        shelf_life.ensure_channel_shelf_life_rules_table(conn)
    except Exception as exc:
        _LOG.warning("ensure_wp13_master_data_schema channel_shelf_life_rules skipped: %s", exc)


def _sku_eff_spread(index: int, total: int, sku_id: str) -> float:
    """为同一产线下的多个 SKU 生成围绕 1.0 对称分布的差异化工艺效率系数 [0.85, 1.15]。"""
    if total <= 1:
        h = int(hashlib.md5(sku_id.encode("utf-8")).hexdigest()[:4], 16)
        return round(0.94 + (h % 13) * 0.01, 3)
    # 按 SKU 位置对称分布在 0.86 .. 1.14，保持产线平均节拍接近 1.0 且每个单品节拍严格互异
    span = 0.28
    val = 0.86 + span * (index / max(1, total - 1))
    # 微调 0.003~0.007 避免相邻 SKU 四舍五入后撞车
    jitter = ((int(hashlib.md5(sku_id.encode("utf-8")).hexdigest()[:4], 16) % 5) - 2) * 0.003
    return round(max(0.82, min(1.18, val + jitter)), 3)


def ensure_v14_2_wp13_master_data(conn: sqlite3.Connection) -> bool:
    """WP-13 独立幂等迁移（flag: `v14_2_wp13_master_data_v1`），同时兼容全新库与存量库：
    1. 建立 processes + process_line_compat 正向主数据模型，废除全线抹平与 0.88x 假笛卡尔积；
    2. 为全部 80/80 SKU × 12 条产线（L1..L12）写入真实差异化主/兼容替代线节拍（确保每线 COUNT(DISTINCT net_rate) > 1）；
    3. 清洗 medium_factory_scale.py 与 food_factory_seed.py 的 M-029..M-032 物料编码碰撞（坚果/礼盒 0 关联 PET 瓶或碰撞料）；
    4. 统一 inventory_lots 状态口径（released/qc_hold）与 material_alternates 替代料单一真值源。
    """
    ensure_wp13_master_data_schema(conn)
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS system_seed_flags (
            flag_key TEXT PRIMARY KEY,
            applied_at TEXT NOT NULL DEFAULT ''
        )
        """
    )
    row = conn.execute(
        "SELECT 1 FROM system_seed_flags WHERE flag_key = ?",
        (WP13_SEED_FLAG_KEY,),
    ).fetchone()
    if row is not None:
        return False

    # 1. 播种工艺模板与工艺↔产线兼容关系
    for p in DEFAULT_PROCESSES:
        conn.execute(
            """
            INSERT INTO processes (process_code, process_name, category, default_rate, notes)
            VALUES (?,?,?,?,?)
            ON CONFLICT(process_code) DO UPDATE SET
                process_name=excluded.process_name,
                category=excluded.category,
                default_rate=excluded.default_rate,
                notes=excluded.notes
            """,
            p,
        )

    existing_lines = {
        str(r["line_code"]): {
            "line_name": str(r["line_name"] or r["line_code"]),
            "category": str(r["category"] or ""),
            "net_rate": max(10.0, float(r["net_rate"] or 100.0)),
            "eff_ratio": max(0.5, float(r["eff_ratio"] or 0.95)),
        }
        for r in conn.execute(
            "SELECT line_code, line_name, category, net_rate, eff_ratio FROM production_lines"
        ).fetchall()
    }
    for proc_code, lc, prio, eff_f, enabled in DEFAULT_PROCESS_LINE_COMPAT:
        if lc in existing_lines:
            conn.execute(
                """
                INSERT INTO process_line_compat (process_code, line_code, priority, eff_factor, is_enabled)
                VALUES (?,?,?,?,?)
                ON CONFLICT(process_code, line_code) DO UPDATE SET
                    priority=excluded.priority,
                    eff_factor=excluded.eff_factor,
                    is_enabled=excluded.is_enabled
                """,
                (proc_code, lc, prio, eff_f, enabled),
            )

    # 2. 为全部 SKU（80/80）生成真实差异化主产线节拍 + 基于 process_line_compat 的兼容替代线节拍
    sku_rows = conn.execute(
        "SELECT sku_id, sku_name, category, main_line, status FROM skus ORDER BY sku_id"
    ).fetchall()
    compat_by_proc: dict[str, list[tuple[str, int, float, int]]] = {}
    for cr in conn.execute(
        "SELECT process_code, line_code, priority, eff_factor, is_enabled FROM process_line_compat ORDER BY process_code, priority ASC, line_code ASC"
    ).fetchall():
        compat_by_proc.setdefault(str(cr["process_code"]), []).append(
            (str(cr["line_code"]), int(cr["priority"] or 1), float(cr["eff_factor"] or 1.0), int(cr["is_enabled"] or 1))
        )

    skus_by_main_line: dict[str, list[sqlite3.Row]] = {}
    for sr in sku_rows:
        ml = str(sr["main_line"] or "").strip()
        if not ml or ml not in existing_lines:
            # 按品类兜底到兼容主线
            pc = CATEGORY_TO_PROCESS.get(str(sr["category"] or ""), "PROC-SNACK")
            compat_list = compat_by_proc.get(pc) or []
            ml = compat_list[0][0] if compat_list else (next(iter(existing_lines.keys()), "L1"))
        skus_by_main_line.setdefault(ml, []).append(sr)

    has_routing = table_exists(conn, "routing_operations")
    used_rates_by_line: dict[str, set[float]] = {}

    for ml, group in skus_by_main_line.items():
        linfo = existing_lines.get(ml)
        if not linfo:
            continue
        base_net = float(linfo["net_rate"])
        line_eff_ratio = float(linfo["eff_ratio"])
        used_rates = used_rates_by_line.setdefault(ml, set())
        n_group = len(group)
        for idx, sr in enumerate(group):
            sid = str(sr["sku_id"])
            cat = str(sr["category"] or "")
            eff_f = _sku_eff_spread(idx, n_group, sid)
            net_r = round(max(10.0, base_net * eff_f), 1)
            # 保证同产线内不同 SKU 节拍不因四舍五入撞值
            step = 0.5
            while net_r in used_rates:
                net_r = round(net_r + step, 1)
                step = -step if step > 0 else (-step + 0.5)
            used_rates.add(net_r)
            actual_eff = round(net_r / max(base_net, 1.0), 3)
            is_enabled = 0 if str(sr["status"] or "") == "停产" else 1
            conn.execute(
                """
                INSERT INTO sku_line_rates (sku_id, line_code, net_rate, eff_factor, is_primary, is_enabled, updated_at)
                VALUES (?,?,?,?,1,?,?)
                ON CONFLICT(sku_id, line_code) DO UPDATE SET
                    net_rate=excluded.net_rate,
                    eff_factor=excluded.eff_factor,
                    is_primary=1,
                    is_enabled=excluded.is_enabled,
                    updated_at=excluded.updated_at
                """,
                (sid, ml, net_r, actual_eff, is_enabled, now_iso()),
            )
            if has_routing:
                std_r = round(net_r / max(line_eff_ratio, 0.5), 1)
                conn.execute(
                    "UPDATE routing_operations SET std_rate = ? WHERE sku_id = ? AND line_code = ?",
                    (std_r, sid, ml),
                )

            # 为该 SKU 写入基于 process_line_compat 的兼容替代线（最多 2 条合法工艺兼容替代线）
            proc_code = CATEGORY_TO_PROCESS.get(cat, "")
            alt_added = 0
            for alt_lc, _prio, compat_eff, compat_en in compat_by_proc.get(proc_code, []):
                if alt_lc == ml or alt_lc not in existing_lines or not compat_en:
                    continue
                if alt_added >= 2:
                    break
                alt_base = float(existing_lines[alt_lc]["net_rate"])
                alt_eff = round(max(0.65, min(1.12, actual_eff * compat_eff)), 3)
                alt_net = round(max(10.0, alt_base * alt_eff), 1)
                alt_used = used_rates_by_line.setdefault(alt_lc, set())
                while alt_net in alt_used:
                    alt_net = round(alt_net + 0.4, 1)
                alt_used.add(alt_net)
                conn.execute(
                    """
                    INSERT INTO sku_line_rates (sku_id, line_code, net_rate, eff_factor, is_primary, is_enabled, updated_at)
                    VALUES (?,?,?,?,0,?,?)
                    ON CONFLICT(sku_id, line_code) DO UPDATE SET
                        net_rate=excluded.net_rate,
                        eff_factor=excluded.eff_factor,
                        is_primary=0,
                        is_enabled=excluded.is_enabled,
                        updated_at=excluded.updated_at
                    """,
                    (sid, alt_lc, alt_net, alt_eff, is_enabled, now_iso()),
                )
                alt_added += 1

    # 3. 解决物料编码碰撞（补齐 M-076..M-081 坚果/咖啡原料并清洗坚果/礼盒 BOM 错误碰撞关联）
    for mid, mname, mtype, unit, sup, lt, ss, moq, on_hand, in_transit, eta in WP13_RENUMBERED_MATERIALS:
        conn.execute(
            """
            INSERT OR IGNORE INTO materials
            (material_id, material_name, unit, supplier, lead_time_days, safety_stock, moq, notes)
            VALUES (?,?,?,?,?,?,?,?)
            """,
            (mid, mname, unit, sup, lt, ss, moq, f"v14.2 WP-13 重编号{mtype}（避开 M-029..M-032 碰撞）"),
        )
        status = "缺口预警" if (on_hand < ss * 0.85) else ("在途补齐" if in_transit > 0 else "充足")
        conn.execute(
            """
            INSERT OR IGNORE INTO material_inventory
            (material_id, material_name, material_type, unit, on_hand, safety_stock, in_transit,
             eta_date, lead_time_days, supplier, plan_week_demand, plan_week_gap, status,
             jan_gross_demand, jan_net_gap, time_risk, min_shelf_life_days, notes, moq)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,0,?,?,0,?,180,'',?)
            """,
            (
                mid, mname, mtype, unit, on_hand, ss, in_transit, eta, lt, sup,
                round(ss * 0.65, 1), status, round(ss * 2.4, 1),
                "在途ETA可控" if eta else "正常", moq,
            ),
        )

    # 清洗全部坚果品类 SKU 的碰撞 BOM 行（删除误关联的 M-029..M-032 / PET 瓶，并补回真实坚果仁 M-076..M-078）
    nut_skus = conn.execute("SELECT sku_id, sku_name FROM skus WHERE category = '坚果'").fetchall()
    nut_core_bom = [
        ("M-076", "越南带皮腰果仁", "kg", 0.22),
        ("M-077", "新疆阿克苏开心果仁", "kg", 0.16),
        ("M-078", "美国加州巴旦木仁", "kg", 0.20),
    ]
    placeholders_nut = ",".join("?" for _ in _NUT_COLLIDING_MATS)
    for nr in nut_skus:
        sid = str(nr["sku_id"])
        sname = str(nr["sku_name"] or sid)
        conn.execute(
            f"DELETE FROM bom_items WHERE sku_id = ? AND material_id IN ({placeholders_nut})",
            (sid, *_NUT_COLLIDING_MATS),
        )
        for mid, mname, unit, usage in nut_core_bom:
            exists = conn.execute(
                "SELECT 1 FROM bom_items WHERE sku_id = ? AND material_id = ?",
                (sid, mid),
            ).fetchone()
            if exists is None:
                conn.execute(
                    """
                    INSERT INTO bom_items
                    (sku_id, sku_name, material_id, material_name, unit, usage_per_unit, scrap_rate, notes, parent_code, child_type, stage_name)
                    VALUES (?,?,?,?,?,?,0.015,'v14.2 WP-13 坚果标准BOM（已消除编码碰撞）','','原料','主线装配')
                    """,
                    (sid, sname, mid, mname, unit, usage),
                )

    # 清洗礼盒品类 SKU 中任何误关联 PET 瓶或饮料原液的异常 BOM 行
    placeholders_gift = ",".join("?" for _ in _GIFT_FORBIDDEN_MATS)
    conn.execute(
        f"""
        DELETE FROM bom_items
        WHERE sku_id IN (SELECT sku_id FROM skus WHERE category = '礼盒')
          AND material_id IN ({placeholders_gift})
        """,
        _GIFT_FORBIDDEN_MATS,
    )

    # 4. 统一 inventory_lots 状态枚举与 material_alternates 替代料单一真值源
    if table_exists(conn, "inventory_lots"):
        conn.execute("UPDATE inventory_lots SET qc_status = 'released' WHERE qc_status IN ('放行', '已放行')")
        conn.execute("UPDATE inventory_lots SET qc_status = 'qc_hold' WHERE qc_status IN ('待检', '待放行')")

    if table_exists(conn, "alt_bom_rules") and table_exists(conn, "material_alternates"):
        for ar in conn.execute(
            "SELECT primary_material_id, alt_material_id, alt_material_name, unit_cost_delta_yuan FROM alt_bom_rules"
        ).fetchall():
            conn.execute(
                """
                INSERT INTO material_alternates
                (material_id, alt_material_id, alt_material_name, supplier, available_qty, unit, conversion_ratio, cost_delta_pct, is_enabled, approved_by, updated_at)
                VALUES (?,?,?,'合并自alt_bom_rules',5000.0,'kg',1.0,?,0,'WP-13统一迁移',?)
                ON CONFLICT(material_id) DO NOTHING
                """,
                (
                    str(ar["primary_material_id"]),
                    str(ar["alt_material_id"]),
                    str(ar["alt_material_name"]),
                    float(ar["unit_cost_delta_yuan"] or 0.0),
                    now_iso(),
                ),
            )

    conn.execute(
        """
        INSERT INTO system_seed_flags (flag_key, applied_at) VALUES (?, ?)
        ON CONFLICT(flag_key) DO UPDATE SET applied_at = excluded.applied_at
        """,
        (WP13_SEED_FLAG_KEY, now_iso()),
    )
    return True


def ensure_v14_1_audit_recalibration(conn: sqlite3.Connection) -> bool:
    """幂等执行 v14.2.0 绝对口径数据校准（含双12波峰、长历史对齐及 WP-13 主数据重构）。"""
    row = conn.execute(
        "SELECT 1 FROM system_seed_flags WHERE flag_key = ?",
        (SEED_FLAG_KEY,),
    ).fetchone()
    if row is not None:
        return ensure_v14_2_wp13_master_data(conn)

    # Step 1: 校准未来 12 周预测基线（修复双12最低点倒挂，同步缩放 ci_lower/ci_upper）
    for ws, target_total in TARGET_FUTURE_WEEK_TOTALS.items():
        cur_row = conn.execute(
            "SELECT SUM(CASE WHEN baseline_qty > 0 THEN baseline_qty ELSE 0 END) AS s FROM forecast_baseline WHERE week_start = ? AND version = 'v1.0'",
            (ws,),
        ).fetchone()
        cur_sum = float((cur_row["s"] if cur_row else 0.0) or 0.0)
        if cur_sum <= 0:
            continue
        ratio = target_total / cur_sum
        conn.execute(
            """
            UPDATE forecast_baseline
            SET baseline_qty = ROUND(baseline_qty * ?, 1),
                ci_lower = ROUND(COALESCE(ci_lower, baseline_qty * 0.85) * ?, 1),
                ci_upper = ROUND(COALESCE(ci_upper, baseline_qty * 1.15) * ?, 1)
            WHERE week_start = ? AND version = 'v1.0' AND baseline_qty > 0
            """,
            (ratio, ratio, ratio, ws),
        )

    # Step 2: 读取参考周日历并按校准后的 2027-01-18 高峰需求绝对反推 12 条产线标准/净节拍
    ref_weeks = conn.execute(
        """
        SELECT week_start, week_end, base_workdays, holiday_off_days, month_key
        FROM line_weekly_calendar
        WHERE line_code = 'L1'
        ORDER BY week_start
        """
    ).fetchall()

    peak_rows = conn.execute(
        """
        SELECT s.main_line AS line_code, SUM(f.baseline_qty) AS fcst_qty
        FROM forecast_baseline f
        JOIN skus s ON s.sku_id = f.sku_id
        WHERE f.week_start = '2027-01-18' AND f.version = 'v1.0'
        GROUP BY s.main_line
        """
    ).fetchall()
    peak_by_line = {str(r["line_code"]): float(r["fcst_qty"] or 0.0) for r in peak_rows}

    line_rows = conn.execute(
        """
        SELECT line_code, line_name, factory_code, shift_text, hours_per_day, workdays_per_wk, eff_ratio, net_rate
        FROM production_lines
        ORDER BY line_code
        """
    ).fetchall()
    for lr in line_rows:
        lc = str(lr["line_code"])
        fcst_peak = peak_by_line.get(lc, 0.0)
        if fcst_peak <= 0:
            continue
        target_ratio = TARGET_PEAK_LOAD_RATIO.get(lc, 0.88)
        h_per_day = max(6.0, float(lr["hours_per_day"] or 10.0))
        d_per_wk = max(5, int(lr["workdays_per_wk"] or 6))
        wk_hours = h_per_day * d_per_wk
        eff_ratio = max(0.5, float(lr["eff_ratio"] or 0.95))
        new_net = round((fcst_peak / target_ratio) / wk_hours, 1)
        new_std = round(new_net / eff_ratio, 1)

        conn.execute(
            "UPDATE production_lines SET std_rate = ?, net_rate = ? WHERE line_code = ?",
            (new_std, new_net, lc),
        )
        # WP-13: 废除按产线统一抹平 sku_line_rates 与 routing_operations 的错误逻辑；
        # 单品差异化节拍由 ensure_v14_2_wp13_master_data() 按 Process → Line → SKU 正向建模维护。

        existing_cnt = int(
            conn.execute("SELECT COUNT(*) FROM line_weekly_calendar WHERE line_code = ?", (lc,)).fetchone()[0]
        )
        if existing_cnt == 0 and ref_weeks:
            for rw in ref_weeks:
                actual_wd = max(1, int(rw["base_workdays"] or d_per_wk) - int(rw["holiday_off_days"] or 0))
                avail_h = round(actual_wd * h_per_day, 1)
                conn.execute(
                    """
                    INSERT INTO line_weekly_calendar (
                        factory_code, line_code, line_name, week_start, week_end, shift_text,
                        hours_per_day, base_workdays, holiday_off_days, actual_workdays,
                        planned_downtime_h, unplanned_down_h, available_hours,
                        std_rate, eff_ratio, net_rate, theoretical_cap, effective_cap, month_key, notes
                    ) VALUES (?,?,?,?,?,?,?,?,?,?,0,0,?,?,?,?,?,?,?,'v14.2 自动补齐周日历')
                    """,
                    (
                        str(lr["factory_code"]),
                        lc,
                        str(lr["line_name"]),
                        str(rw["week_start"]),
                        str(rw["week_end"]),
                        str(lr["shift_text"] or "常规班"),
                        h_per_day,
                        int(rw["base_workdays"] or d_per_wk),
                        int(rw["holiday_off_days"] or 0),
                        actual_wd,
                        avail_h,
                        new_std,
                        eff_ratio,
                        new_net,
                        round(avail_h * new_std, 1),
                        round(avail_h * new_net, 1),
                        str(rw["month_key"]),
                    ),
                )
        else:
            conn.execute(
                """
                UPDATE line_weekly_calendar
                SET hours_per_day = ?,
                    available_hours = CASE
                        WHEN base_workdays > 0 AND actual_workdays >= 0 AND actual_workdays < base_workdays
                            THEN ROUND(actual_workdays * ?, 2)
                        ELSE available_hours
                    END,
                    std_rate = ?,
                    net_rate = ?,
                    theoretical_cap = ROUND(
                        (CASE
                            WHEN base_workdays > 0 AND actual_workdays >= 0 AND actual_workdays < base_workdays
                                THEN actual_workdays * ?
                            ELSE available_hours
                        END) * ?, 1),
                    effective_cap = ROUND(
                        (CASE
                            WHEN base_workdays > 0 AND actual_workdays >= 0 AND actual_workdays < base_workdays
                                THEN actual_workdays * ?
                            ELSE available_hours
                        END) * ?, 1)
                WHERE line_code = ?
                """,
                (h_per_day, h_per_day, new_std, new_net, h_per_day, new_std, h_per_day, new_net, lc),
            )

    # Step 3: 校准全部历史周销量（含近8周精细波形 + 2025~2026年历史月季同口径）
    hist_weeks_all = [
        str(r[0])
        for r in conn.execute(
            "SELECT DISTINCT week_start FROM sales_history WHERE is_duplicate = '否' ORDER BY week_start"
        ).fetchall()
    ]
    for ws in hist_weeks_all:
        target_total = TARGET_HISTORY_WEEK_TOTALS.get(ws) or _seasonal_hist_target(ws)
        cur_sum_row = conn.execute(
            "SELECT SUM(CASE WHEN actual_qty > 0 THEN actual_qty ELSE 0 END) AS s FROM sales_history WHERE week_start = ? AND is_duplicate = '否'",
            (ws,),
        ).fetchone()
        cur_sum = float((cur_sum_row["s"] if cur_sum_row else 0.0) or 0.0)
        if cur_sum <= 0:
            continue
        ratio = target_total / cur_sum
        conn.execute(
            """
            UPDATE sales_history
            SET actual_qty = ROUND(actual_qty * ?, 1),
                order_qty = ROUND(order_qty * ?, 1),
                raw_qty = ROUND(raw_qty * ?, 1),
                uncensored_qty = ROUND(uncensored_qty * ?, 1)
            WHERE week_start = ? AND is_duplicate = '否' AND actual_qty > 0
            """,
            (ratio, ratio, ratio, ratio, ws),
        )

    # Step 4: 校准 2026-11-30 报工汇总
    wo_rep_sum_row = conn.execute(
        "SELECT SUM(actual_qty) AS s FROM work_order_reports WHERE week_start = '2026-11-30'"
    ).fetchone()
    wo_rep_sum = float((wo_rep_sum_row["s"] if wo_rep_sum_row else 0.0) or 0.0)
    if wo_rep_sum > 0:
        rep_scale = 99400.0 / wo_rep_sum
        conn.execute(
            """
            UPDATE work_order_reports
            SET actual_qty = ROUND(actual_qty * ?, 0),
                plan_qty = ROUND(plan_qty * ?, 0),
                achieve_rate = ROUND(CASE WHEN plan_qty > 0 THEN actual_qty / plan_qty * 100.0 ELSE 100.0 END, 1)
            WHERE week_start = '2026-11-30'
            """,
            (rep_scale, rep_scale),
        )

    # Step 5: 扩容 6 仓健康库容（单调只扩不缩，避免覆盖 medium_factory_scale 已按 <80% 校准的库容）
    for wh_code, cap in TARGET_WAREHOUSE_CAPACITY.items():
        conn.execute(
            "UPDATE warehouses SET capacity_cases = CASE WHEN capacity_cases > ? THEN capacity_cases ELSE ? END WHERE warehouse_code = ?",
            (cap, cap, wh_code),
        )

    conn.execute(
        """
        INSERT INTO system_seed_flags (flag_key, applied_at) VALUES (?, ?)
        ON CONFLICT(flag_key) DO UPDATE SET applied_at = excluded.applied_at
        """,
        (SEED_FLAG_KEY, now_iso()),
    )
    ensure_v14_2_wp13_master_data(conn)
    return True
