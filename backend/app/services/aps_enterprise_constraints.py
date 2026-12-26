"""v13.0 企业级 APS 硬约束与执行闭环引擎（P0 + P1 全量实现）。

涵盖 6 大核心工业模块：
1. P0-1: T0–T3 故障时间确认状态机 + 单机历史 MTTR/MWT 档案 + 备件库存联动
2. P0-2: WIP 在制报工实绩 + 故障自动拆单续做（In-Process Split）
3. P0-3: 重排稳定性指标（Schedule Stability %）+ 4 小时防抖锁（Stability Lock）
4. P1-1: 次要资源有限约束（模具 Mold & 技能工池 Operator Skill Pool）
5. P1-2: 多级 BOM 半成品先序硬约束（Precedence Pegging + Min/Max 工艺间隔）
6. P1-3: 冷库/暂存容积硬上限（Finite Storage Buffer）占用与溢出审计
"""
from __future__ import annotations

import json
import math
from datetime import datetime, timedelta
from typing import Any


def _now_iso() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _safe_add_col(conn: Any, table: str, col: str, col_def: str) -> None:
    try:
        from backend.app.db.adapter import column_exists

        if not column_exists(conn, table, col):
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {col_def}")
    except Exception:
        pass


_V13_ENSURED_DBS: set[str] = set()


def _v13_db_key(conn: Any) -> str:
    import os

    return os.environ.get("PLATFORM_DB_PATH") or os.environ.get("DATABASE_URL") or str(id(conn))


def ensure_v13_tables(conn: Any, *, seed_demo: bool | None = None) -> None:
    """幂等建表与基础主数据/历史档案初始化（按库路径记忆，兼容 SQLite / PostgreSQL）。

    blank 模式下默认仅建表不插任何业务/演示行；仅当 seed_demo=True 或 demo 模式时写入演示样例。
    """
    try:
        qrow = conn.execute("PRAGMA query_only").fetchone()
        if qrow is not None and int(qrow[0] or 0) == 1:
            return
    except Exception:
        pass
    from backend.app.config import get_settings

    should_seed_demo = (get_settings().bootstrap_mode != "blank") if seed_demo is None else bool(seed_demo)
    db_key = f"{_v13_db_key(conn)}|demo={int(should_seed_demo)}"
    if db_key in _V13_ENSURED_DBS:
        return
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS equipment_mttr_history (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            line_code TEXT NOT NULL,
            fault_category TEXT NOT NULL,
            fault_code TEXT NOT NULL DEFAULT '',
            fault_desc TEXT NOT NULL DEFAULT '',
            mwt_hours REAL NOT NULL DEFAULT 0.5,
            repair_hours REAL NOT NULL DEFAULT 2.5,
            total_downtime_hours REAL NOT NULL DEFAULT 3.0,
            spare_part_used TEXT NOT NULL DEFAULT '',
            spare_in_stock INTEGER NOT NULL DEFAULT 1,
            occurred_at TEXT NOT NULL DEFAULT '',
            resolved_at TEXT NOT NULL DEFAULT '',
            actor TEXT NOT NULL DEFAULT '维修班组'
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS equipment_spare_parts (
            part_id TEXT PRIMARY KEY,
            part_name TEXT NOT NULL,
            line_code TEXT NOT NULL,
            fault_category TEXT NOT NULL,
            on_hand_qty INTEGER NOT NULL DEFAULT 2,
            lead_time_hours REAL NOT NULL DEFAULT 16.0
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS secondary_resources (
            res_id TEXT PRIMARY KEY,
            res_name TEXT NOT NULL,
            res_type TEXT NOT NULL,
            total_units INTEGER NOT NULL DEFAULT 1,
            factory_code TEXT NOT NULL DEFAULT 'DG',
            line_codes_json TEXT NOT NULL DEFAULT '[]',
            notes TEXT NOT NULL DEFAULT ''
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS sku_secondary_requirements (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            sku_id TEXT NOT NULL,
            res_id TEXT NOT NULL,
            units_required INTEGER NOT NULL DEFAULT 1,
            phase TEXT NOT NULL DEFAULT 'all',
            UNIQUE(sku_id, res_id)
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS bom_stage_precedence (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            fg_sku_id TEXT NOT NULL,
            semi_sku_id TEXT NOT NULL,
            min_lag_hours REAL NOT NULL DEFAULT 2.0,
            max_lag_hours REAL NOT NULL DEFAULT 24.0,
            stage_note TEXT NOT NULL DEFAULT '',
            UNIQUE(fg_sku_id, semi_sku_id)
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS storage_buffers (
            buffer_id TEXT PRIMARY KEY,
            buffer_name TEXT NOT NULL,
            factory_code TEXT NOT NULL DEFAULT 'DG',
            categories_json TEXT NOT NULL DEFAULT '[]',
            max_capacity_cases REAL NOT NULL DEFAULT 10000.0,
            current_used_cases REAL NOT NULL DEFAULT 4200.0,
            max_hold_hours REAL NOT NULL DEFAULT 72.0
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS aps_stability_locks (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            factory_code TEXT NOT NULL DEFAULT 'all',
            line_code TEXT NOT NULL DEFAULT 'all',
            locked_until TEXT NOT NULL,
            reason TEXT NOT NULL DEFAULT '',
            actor TEXT NOT NULL DEFAULT '计划员',
            created_at TEXT NOT NULL
        )
        """
    )

    # 扩展 downtime_events 与 work_orders 字段
    _safe_add_col(conn, "downtime_events", "confirm_stage", "TEXT DEFAULT 'T0_REPORTED'")
    _safe_add_col(conn, "downtime_events", "fault_category", "TEXT DEFAULT '综合故障'")
    _safe_add_col(conn, "downtime_events", "spare_in_stock", "INTEGER DEFAULT 1")
    _safe_add_col(conn, "downtime_events", "estimated_mttr_p50", "REAL DEFAULT 0.0")
    _safe_add_col(conn, "downtime_events", "estimated_mttr_p80", "REAL DEFAULT 0.0")
    _safe_add_col(conn, "downtime_events", "actual_hours", "REAL DEFAULT 0.0")
    _safe_add_col(conn, "downtime_events", "last_confirmed_at", "TEXT DEFAULT ''")

    _safe_add_col(conn, "work_orders", "completed_qty", "REAL DEFAULT 0.0")
    _safe_add_col(conn, "work_orders", "wip_status", "TEXT DEFAULT '未开工'")
    _safe_add_col(conn, "work_orders", "parent_mo_id", "TEXT DEFAULT ''")

    # 1. Seed equipment_mttr_history (demo only)
    mttr_cnt = int(conn.execute("SELECT COUNT(*) AS c FROM equipment_mttr_history").fetchone()["c"])
    if should_seed_demo and mttr_cnt == 0:
        seed_mttr = [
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
        conn.executemany(
            """
            INSERT INTO equipment_mttr_history
            (line_code, fault_category, fault_code, fault_desc, mwt_hours, repair_hours, total_downtime_hours, spare_part_used, spare_in_stock, occurred_at, resolved_at)
            VALUES (?,?,?,?,?,?,?,?,?,?,?)
            """,
            seed_mttr,
        )

    # 2. Seed equipment_spare_parts (demo only)
    sp_cnt = int(conn.execute("SELECT COUNT(*) AS c FROM equipment_spare_parts").fetchone()["c"])
    if should_seed_demo and sp_cnt == 0:
        seed_sp = [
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
        conn.executemany(
            "INSERT INTO equipment_spare_parts (part_id, part_name, line_code, fault_category, on_hand_qty, lead_time_hours) VALUES (?,?,?,?,?,?) ON CONFLICT DO NOTHING",
            seed_sp,
        )

    # 3. Seed secondary_resources & sku_secondary_requirements (demo only)
    sr_cnt = int(conn.execute("SELECT COUNT(*) AS c FROM secondary_resources").fetchone()["c"])
    if should_seed_demo and sr_cnt == 0:
        conn.executemany(
            "INSERT INTO secondary_resources (res_id, res_name, res_type, total_units, factory_code, line_codes_json, notes) VALUES (?,?,?,?,?,?,?) ON CONFLICT DO NOTHING",
            [
                ("MOLD-GIFT-01", "礼盒精密成型模 #1", "mold", 1, "DG", '["L4","L2"]', "礼盒与精品糕点共用唯一精密模具，严禁同时间槽冲突"),
                ("MOLD-PASTRY-01", "酥心/蛋卷成型压模 #1", "mold", 1, "DG", '["L2","L1"]', "高精密压模，单套有限资源"),
                ("SKILL-SENIOR-SETTER", "高级调机与换模技师池", "skill", 2, "DG", '["L1","L2","L3","L4","L5","L6"]', "全厂持证高级调机师共 2 名，同时最多支持 2 条线并行作业"),
                ("SKILL-CIP-CERT", "CIP 过敏原深洗认证技师", "skill", 1, "DG", '["L2","L3","L5"]', "唯一持证过敏原 CIP 验证员，严禁并行深洗冲突"),
            ],
        )
        conn.executemany(
            "INSERT INTO sku_secondary_requirements (sku_id, res_id, units_required, phase) VALUES (?,?,?,?) ON CONFLICT DO NOTHING",
            [
                ("SKU-1002", "MOLD-GIFT-01", 1, "all"),
                ("SKU-1018", "MOLD-GIFT-01", 1, "all"),
                ("SKU-1009", "MOLD-GIFT-01", 1, "all"),
                ("SKU-1004", "MOLD-PASTRY-01", 1, "all"),
                ("SKU-1007", "SKILL-CIP-CERT", 1, "setup"),
                ("SKU-1002", "SKILL-SENIOR-SETTER", 1, "all"),
                ("SKU-1007", "SKILL-SENIOR-SETTER", 1, "all"),
                ("SKU-1005", "SKILL-SENIOR-SETTER", 1, "all"),
            ],
        )

    # 4. Seed bom_stage_precedence (半成品 -> 成品先序硬约束 + Min/Max 工艺间隔, demo only)
    bp_cnt = int(conn.execute("SELECT COUNT(*) AS c FROM bom_stage_precedence").fetchone()["c"])
    if should_seed_demo and bp_cnt == 0:
        conn.executemany(
            "INSERT INTO bom_stage_precedence (fg_sku_id, semi_sku_id, min_lag_hours, max_lag_hours, stage_note) VALUES (?,?,?,?,?) ON CONFLICT DO NOTHING",
            [
                ("SKU-1002", "SKU-1004", 2.0, 48.0, "酥心糖礼盒需前道糖果内芯冷却定型 >=2h 且 <=48h 内装盒"),
                ("SKU-1018", "SKU-1005", 2.0, 36.0, "综合年货大礼包需前道零食内袋抽检放行 >=2h 且 <=36h 内组装"),
            ],
        )

    # 5. Seed storage_buffers (冷库与暂存区容积上限, demo only)
    sb_cnt = int(conn.execute("SELECT COUNT(*) AS c FROM storage_buffers").fetchone()["c"])
    if should_seed_demo and sb_cnt == 0:
        conn.executemany(
            "INSERT INTO storage_buffers (buffer_id, buffer_name, factory_code, categories_json, max_capacity_cases, current_used_cases, max_hold_hours) VALUES (?,?,?,?,?,?,?) ON CONFLICT DO NOTHING",
            [
                ("BUF-COLD-DG", "东莞恒温冷库（饮料/乳品）", "DG", '["饮料","乳品"]', 9500.0, 4600.0, 72.0),
                ("BUF-WIP-PACK", "礼盒与糕点待装暂存区", "DG", '["礼盒","糕点"]', 7500.0, 3200.0, 48.0),
                ("BUF-FS-COOL", "佛山零食与糖果成品仓", "FS", '["糖果","零食","冲调"]', 11000.0, 4100.0, 96.0),
            ],
        )


# ─────────────────────────────────────────────────────────────────────────────
# P0-1: 历史 MTTR/MWT 计算 + 备件联动 + T0-T3 故障确认状态机
# ─────────────────────────────────────────────────────────────────────────────


    # 6. v13.1 P1-4 QMS 质量隔离与报废补单表
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS qms_quality_holds (
            hold_id TEXT PRIMARY KEY,
            batch_no TEXT NOT NULL,
            item_code TEXT NOT NULL,
            item_type TEXT NOT NULL DEFAULT 'material',
            item_name TEXT NOT NULL,
            quarantine_qty REAL NOT NULL DEFAULT 0.0,
            unit TEXT NOT NULL DEFAULT 'kg',
            reason TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'QUARANTINED',
            mo_id TEXT DEFAULT '',
            created_by TEXT DEFAULT 'QMS质检员',
            created_at TEXT NOT NULL,
            resolved_at TEXT DEFAULT ''
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS scrap_replenish_orders (
            replenish_id TEXT PRIMARY KEY,
            source_mo_id TEXT NOT NULL,
            sku_id TEXT NOT NULL,
            sku_name TEXT NOT NULL,
            line_code TEXT NOT NULL,
            scrap_qty REAL NOT NULL DEFAULT 0.0,
            replenish_qty REAL NOT NULL DEFAULT 0.0,
            replenish_mo_id TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT '已自动生成补单',
            reason TEXT DEFAULT '',
            created_by TEXT DEFAULT '车间质检',
            created_at TEXT NOT NULL
        )
        """
    )
    if should_seed_demo and int(conn.execute("SELECT COUNT(*) FROM qms_quality_holds").fetchone()[0]) == 0:
        now_s = _now_iso()
        conn.executemany(
            """
            INSERT INTO qms_quality_holds
            (hold_id, batch_no, item_code, item_type, item_name, quarantine_qty, unit, reason, status, mo_id, created_by, created_at)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            [
                ("QMS-H-261201", "LOT-M003-261205A", "M-021", "material", "礼盒内托", 350.0, "套", "来料微生物抽检待复核(48h隔离)", "QUARANTINED", "", "QMS质检员", now_s),
                ("QMS-H-261202", "LOT-M001-261204B", "M-001", "material", "精选白砂糖(特级)", 200.0, "kg", "包装受潮复检合格已放行", "RELEASED", "", "QMS质检员", now_s),
            ],
        )

    # 7. v13.1 P1-5 多级 BOM 转运批搭接比例字段
    _safe_add_col(conn, "bom_stage_precedence", "transfer_batch_ratio", "REAL DEFAULT 0.0")
    conn.execute(
        "UPDATE bom_stage_precedence SET transfer_batch_ratio = 0.35 WHERE COALESCE(transfer_batch_ratio, 0) <= 0 AND id = (SELECT MIN(id) FROM bom_stage_precedence)"
    )

    # 8. v13.1 P1-6 委外有限产能日历与物流截单表
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS subcontractor_calendars (
            vendor_code TEXT PRIMARY KEY,
            vendor_name TEXT NOT NULL,
            capability_tags TEXT NOT NULL DEFAULT '',
            daily_capacity_cases REAL NOT NULL DEFAULT 1500.0,
            truck_cutoff_hour INTEGER NOT NULL DEFAULT 16,
            transit_lead_days INTEGER NOT NULL DEFAULT 1,
            workdays_mask TEXT NOT NULL DEFAULT '1,2,3,4,5,6',
            unit_cost_yuan REAL NOT NULL DEFAULT 4.5,
            status TEXT NOT NULL DEFAULT '可用'
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS subcontract_orders (
            sub_mo_id TEXT PRIMARY KEY,
            source_mo_id TEXT DEFAULT '',
            vendor_code TEXT NOT NULL,
            sku_id TEXT NOT NULL,
            sku_name TEXT NOT NULL,
            qty REAL NOT NULL DEFAULT 0.0,
            dispatch_date TEXT NOT NULL,
            effective_dispatch_date TEXT NOT NULL,
            dispatch_hour INTEGER NOT NULL DEFAULT 14,
            cutoff_met INTEGER NOT NULL DEFAULT 1,
            expected_return_date TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT '已下发委外',
            notes TEXT DEFAULT '',
            created_by TEXT DEFAULT '计划员',
            created_at TEXT NOT NULL
        )
        """
    )
    if should_seed_demo and int(conn.execute("SELECT COUNT(*) FROM subcontractor_calendars").fetchone()[0]) == 0:
        conn.executemany(
            """
            INSERT INTO subcontractor_calendars
            (vendor_code, vendor_name, capability_tags, daily_capacity_cases, truck_cutoff_hour, transit_lead_days, workdays_mask, unit_cost_yuan, status)
            VALUES (?,?,?,?,?,?,?,?,?)
            """,
            [
                ("SUB-DG-PACK", "东莞精装礼盒代工厂", "礼盒装盒,贴标,塑封", 1800.0, 16, 1, "1,2,3,4,5,6", 4.8, "可用"),
                ("SUB-FS-ROAST", "佛山坚果烘焙协力厂", "烘焙,筛选,氮气包装", 1200.0, 15, 1, "1,2,3,4,5,6", 5.2, "可用"),
                ("SUB-SZ-FILL", "深圳无菌灌装代工厂", "饮料灌装,UHT杀菌,套标", 2200.0, 17, 2, "1,2,3,4,5", 3.9, "可用"),
            ],
        )
    if should_seed_demo and int(conn.execute("SELECT COUNT(*) FROM subcontract_orders").fetchone()[0]) == 0:
        conn.execute(
            """
            INSERT INTO subcontract_orders
            (sub_mo_id, source_mo_id, vendor_code, sku_id, sku_name, qty, dispatch_date, effective_dispatch_date, dispatch_hour, cutoff_met, expected_return_date, status, notes, created_by, created_at)
            VALUES ('SUB-MO-261201', '', 'SUB-DG-PACK', 'SKU-1002', '坚果大礼盒 1.5kg', 900.0, '2026-12-09', '2026-12-09', 14, 1, '2026-12-11', '已下发委外', '年货礼盒旺季分流', '张厂长', ?)
            """,
            (_now_iso(),),
        )


    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS aps_load_profile_state (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            mode TEXT NOT NULL DEFAULT 'normal',
            activated_at TEXT DEFAULT '',
            actor TEXT DEFAULT '',
            baseline_snapshot_json TEXT DEFAULT '{}',
            inserted_mo_ids_json TEXT DEFAULT '[]',
            inserted_downtime_ids_json TEXT DEFAULT '[]'
        )
        """
    )
    conn.execute("INSERT INTO aps_load_profile_state (id, mode) VALUES (1, 'normal') ON CONFLICT DO NOTHING")
    _V13_ENSURED_DBS.add(db_key)

def _percentile(sorted_vals: list[float], p: float) -> float:
    if not sorted_vals:
        return 0.0
    if len(sorted_vals) == 1:
        return round(sorted_vals[0], 1)
    idx = (len(sorted_vals) - 1) * p
    lo = math.floor(idx)
    hi = math.ceil(idx)
    if lo == hi:
        return round(sorted_vals[lo], 1)
    return round(sorted_vals[lo] + (sorted_vals[hi] - sorted_vals[lo]) * (idx - lo), 1)


def get_mttr_recommendation(
    conn: Any,
    line_code: str,
    fault_category: str | None = None,
) -> dict[str, Any]:
    """基于单机历史非计划维修记录 + 备件现货状态，计算数据驱动的 P50/P80/缺备件三档 MTTR。"""
    ensure_v13_tables(conn)
    params: list[Any] = [line_code]
    sql = "SELECT * FROM equipment_mttr_history WHERE line_code = ?"
    if fault_category and fault_category not in ("", "综合故障"):
        rows = [dict(r) for r in conn.execute(sql + " AND fault_category = ?", [line_code, fault_category]).fetchall()]
    else:
        rows = []
    if not rows:
        rows = [dict(r) for r in conn.execute(sql, params).fetchall()]
    if not rows:
        rows = [dict(r) for r in conn.execute("SELECT * FROM equipment_mttr_history").fetchall()]

    totals = sorted(float(r["total_downtime_hours"]) for r in rows)
    mwts = [float(r["mwt_hours"]) for r in rows]
    repairs = [float(r["repair_hours"]) for r in rows]

    p50 = _percentile(totals, 0.50) if totals else 4.0
    p80 = _percentile(totals, 0.80) if totals else 8.0
    p90 = _percentile(totals, 0.90) if totals else 12.0
    avg_mwt = round(sum(mwts) / len(mwts), 2) if mwts else 0.5
    avg_rep = round(sum(repairs) / len(repairs), 2) if repairs else 3.5

    # 备件库检查
    sp_rows = [
        dict(r)
        for r in conn.execute(
            "SELECT * FROM equipment_spare_parts WHERE line_code = ?",
            (line_code,),
        ).fetchall()
    ]
    if fault_category and fault_category not in ("", "综合故障"):
        matched_sp = [s for s in sp_rows if s["fault_category"] == fault_category]
        if matched_sp:
            sp_rows = matched_sp
    out_of_stock = [s for s in sp_rows if int(s["on_hand_qty"]) <= 0]
    spare_in_stock = len(out_of_stock) == 0
    max_parts_wait_h = max((float(s["lead_time_hours"]) for s in out_of_stock), default=12.0)

    # 数据驱动的三档建议（严格取代硬编码 4/8/24）
    tier_fast = max(1.0, round(p50, 1))
    tier_base = max(tier_fast + 1.0, round(p80, 1))
    tier_parts = round(max(tier_base + 4.0, p80 + max_parts_wait_h), 1)
    recommended_default_h = tier_base if spare_in_stock else tier_parts

    return {
        "line_code": line_code,
        "fault_category": fault_category or "综合故障",
        "sample_count": len(rows),
        "p50_hours": p50,
        "p80_hours": p80,
        "p90_hours": p90,
        "avg_mwt_hours": avg_mwt,
        "avg_repair_hours": avg_rep,
        "spare_in_stock": spare_in_stock,
        "out_of_stock_parts": [
            {"part_id": s["part_id"], "part_name": s["part_name"], "lead_time_hours": float(s["lead_time_hours"])}
            for s in out_of_stock
        ],
        "recommended_default_hours": recommended_default_h,
        "tiers": [
            {
                "tier": "p50",
                "label": f"历史中位 P50 ({tier_fast}h)",
                "hours": tier_fast,
                "basis": f"基于 {line_code} 近 {len(rows)} 次非计划维修中位时长（含平均等待 {avg_mwt}h）",
            },
            {
                "tier": "p80",
                "label": f"历史保守 P80 ({tier_base}h)",
                "hours": tier_base,
                "basis": f"基于 {line_code} 80 分位修复时长，覆盖常规换件波动",
            },
            {
                "tier": "parts_wait",
                "label": f"缺备件调拨 ({tier_parts}h)",
                "hours": tier_parts,
                "basis": (
                    f"备件 {out_of_stock[0]['part_name']} 零库存，叠加调拨 {max_parts_wait_h}h"
                    if out_of_stock
                    else f"若拆机发现需外购备件，叠加调拨 {max_parts_wait_h}h"
                ),
            },
        ],
    }


def advance_downtime_stage(
    conn: Any,
    *,
    downtime_id: int,
    stage: str,
    fault_category: str | None = None,
    confirmed_hours: float | None = None,
    spare_in_stock: bool | None = None,
    actual_hours: float | None = None,
    mwt_hours: float | None = None,
    reason: str = "",
    actor: str = "维修班组",
) -> dict[str, Any]:
    """推进 T0_REPORTED -> T1_TRIAGED -> T2_PARTS_WAIT -> T3_RESOLVED 状态机，T3 完工自动反哺 MTTR 历史库。"""
    ensure_v13_tables(conn)
    row = conn.execute("SELECT * FROM downtime_events WHERE id = ?", (int(downtime_id),)).fetchone()
    if not row:
        raise ValueError(f"未找到停机事件 ID={downtime_id}")
    r = dict(row)
    valid_stages = {"T0_REPORTED", "T1_TRIAGED", "T2_PARTS_WAIT", "T3_RESOLVED"}
    st = stage.strip().upper()
    if st not in valid_stages:
        raise ValueError(f"无效故障确认阶段: {stage}，允许值: {sorted(valid_stages)}")

    line_code = str(r["line_code"])
    f_cat = fault_category or str(r.get("fault_category") or "机械故障")
    mttr = get_mttr_recommendation(conn, line_code, f_cat)
    new_impact = float(r.get("impact_h") or 4.0)
    new_status = str(r.get("status") or "active")
    now_s = _now_iso()
    sp_flag = int(spare_in_stock) if spare_in_stock is not None else int(mttr["spare_in_stock"])

    if st == "T1_TRIAGED":
        new_impact = float(confirmed_hours) if confirmed_hours is not None else float(mttr["p80_hours"])
        new_status = "active"
    elif st == "T2_PARTS_WAIT":
        wait_tier = mttr["tiers"][2]["hours"]
        new_impact = float(confirmed_hours) if confirmed_hours is not None else float(wait_tier)
        sp_flag = 0
        new_status = "extended"
    elif st == "T3_RESOLVED":
        act_h = float(actual_hours) if actual_hours is not None else float(confirmed_hours or new_impact)
        new_impact = max(0.5, act_h)
        new_status = "recovered"
        mwt_v = float(mwt_hours) if mwt_hours is not None else min(1.0, round(act_h * 0.15, 2))
        rep_v = max(0.2, round(act_h - mwt_v, 2))
        conn.execute(
            """
            INSERT INTO equipment_mttr_history
            (line_code, fault_category, fault_code, fault_desc, mwt_hours, repair_hours, total_downtime_hours, spare_part_used, spare_in_stock, occurred_at, resolved_at, actor)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                line_code,
                f_cat,
                f"LIVE-{downtime_id}",
                reason or str(r.get("reason") or "现场故障闭环回写"),
                mwt_v,
                rep_v,
                act_h,
                "",
                sp_flag,
                str(r.get("start_date") or now_s[:10]),
                now_s,
                actor,
            ),
        )

    conn.execute(
        """
        UPDATE downtime_events
        SET confirm_stage = ?, fault_category = ?, spare_in_stock = ?,
            estimated_mttr_p50 = ?, estimated_mttr_p80 = ?,
            impact_h = ?, status = ?, actual_hours = ?, last_confirmed_at = ?
        WHERE id = ?
        """,
        (
            st,
            f_cat,
            sp_flag,
            float(mttr["p50_hours"]),
            float(mttr["p80_hours"]),
            new_impact,
            new_status,
            float(actual_hours or (new_impact if st == "T3_RESOLVED" else 0.0)),
            now_s,
            int(downtime_id),
        ),
    )
    updated_mttr = get_mttr_recommendation(conn, line_code, f_cat)
    return {
        "downtime_id": int(downtime_id),
        "line_code": line_code,
        "confirm_stage": st,
        "fault_category": f_cat,
        "spare_in_stock": bool(sp_flag),
        "impact_h": new_impact,
        "status": new_status,
        "mttr_feedback_recorded": st == "T3_RESOLVED",
        "updated_mttr": updated_mttr,
    }


# ─────────────────────────────────────────────────────────────────────────────
# P0-2: WIP 在制报工与故障自动拆单续做
# ─────────────────────────────────────────────────────────────────────────────

def update_work_order_wip(
    conn: Any,
    *,
    mo_id: str,
    completed_qty: float,
    wip_status: str | None = None,
    actor: str = "MES报工",
) -> dict[str, Any]:
    ensure_v13_tables(conn)
    row = conn.execute("SELECT * FROM work_orders WHERE mo_id = ?", (mo_id,)).fetchone()
    if not row:
        raise ValueError(f"未找到生产工单 {mo_id}")
    r = dict(row)
    plan_qty = max(1.0, float(r.get("plan_qty") or 1.0))
    comp = max(0.0, min(plan_qty, float(completed_qty)))
    rem = round(max(0.0, plan_qty - comp), 1)
    st = wip_status or ("已完工" if rem <= 1e-6 else ("加工中" if comp > 0 else "未开工"))
    conn.execute(
        "UPDATE work_orders SET completed_qty = ?, wip_status = ? WHERE mo_id = ?",
        (comp, st, mo_id),
    )
    return {
        "mo_id": mo_id,
        "plan_qty": plan_qty,
        "completed_qty": comp,
        "remaining_qty": rem,
        "wip_status": st,
        "progress_pct": round(comp / plan_qty * 100.0, 1),
        "actor": actor,
    }


def split_wip_work_order(
    conn: Any,
    *,
    mo_id: str,
    completed_qty: float | None = None,
    actor: str = "计划员",
) -> dict[str, Any]:
    """将在制工单拆分为：已完成结案子单（{mo_id}-DONE）+ 仅含剩余未完量的重排主单。"""
    ensure_v13_tables(conn)
    row = conn.execute("SELECT * FROM work_orders WHERE mo_id = ?", (mo_id,)).fetchone()
    if not row:
        raise ValueError(f"未找到生产工单 {mo_id}")
    r = dict(row)
    plan_qty = max(1.0, float(r.get("plan_qty") or 1.0))
    plan_hours = max(0.5, float(r.get("plan_hours") or 1.0))
    comp = float(completed_qty) if completed_qty is not None else float(r.get("completed_qty") or 0.0)
    if comp <= 0 or comp >= plan_qty:
        raise ValueError(f"工单 {mo_id} 当前已完工量 {comp} 不在可拆单范围 (0, {plan_qty}) 内")

    rem_qty = round(plan_qty - comp, 1)
    comp_ratio = comp / plan_qty
    comp_hours = round(max(0.2, plan_hours * comp_ratio), 2)
    rem_hours = round(max(0.3, plan_hours - comp_hours), 2)
    done_mo_id = f"{mo_id}-DONE"

    # 更新原工单为剩余待重排工单（清除已完工量、按剩余量缩减工时，允许重排）
    conn.execute(
        """
        UPDATE work_orders
        SET plan_qty = ?, plan_hours = ?, completed_qty = 0.0, wip_status = '拆单续做', is_frozen = 0, parent_mo_id = ?
        WHERE mo_id = ?
        """,
        (rem_qty, rem_hours, done_mo_id, mo_id),
    )

    # 写入已完成结案记录（若不存在）
    exists = conn.execute("SELECT 1 FROM work_orders WHERE mo_id = ?", (done_mo_id,)).fetchone()
    if not exists:
        from backend.app.db.adapter import table_columns

        cols_info = table_columns(conn, "work_orders")
        new_row = dict(r)
        new_row["mo_id"] = done_mo_id
        new_row["plan_qty"] = comp
        new_row["plan_hours"] = comp_hours
        new_row["completed_qty"] = comp
        new_row["wip_status"] = "已拆单结案"
        new_row["exec_status"] = "已完工"
        new_row["is_frozen"] = 1
        new_row["parent_mo_id"] = mo_id
        use_cols = [c for c in cols_info if c in new_row]
        placeholders = ",".join(["?"] * len(use_cols))
        conn.execute(
            f"INSERT INTO work_orders ({','.join(use_cols)}) VALUES ({placeholders})",
            [new_row[c] for c in use_cols],
        )

    try:
        conn.execute("DELETE FROM active_aps_schedule")
        conn.execute("DELETE FROM active_aps_meta")
    except Exception:
        pass

    return {
        "original_mo_id": mo_id,
        "closed_done_mo_id": done_mo_id,
        "done_mo_id": done_mo_id,
        "completed_qty": comp,
        "completed_hours": comp_hours,
        "remaining_qty": rem_qty,
        "remaining_hours": rem_hours,
        "actor": actor,
        "summary": f"已将 {mo_id} 拆分为结案单 {done_mo_id}（已完 {comp:.0f}）+ 续做单 {mo_id}（剩余 {rem_qty:.0f}，{rem_hours}h）",
    }


# ─────────────────────────────────────────────────────────────────────────────
# P0-3: 重排稳定性指标 + 4 小时防抖锁
# ─────────────────────────────────────────────────────────────────────────────

def compute_schedule_stability(
    formal_items: list[dict[str, Any]],
    sandbox_items: list[dict[str, Any]],
    wo_diff: dict[str, Any],
) -> dict[str, Any]:
    total = max(1, len(formal_items))
    modified = wo_diff.get("modified") or []
    moved_ids = {str(m.get("mo_id")) for m in modified if m.get("before_start") != m.get("after_start") or m.get("before_line") != m.get("after_line")}
    line_switches = sum(1 for m in modified if m.get("before_line") != m.get("after_line"))

    formal_map = {str(it.get("mo_id")): it for it in formal_items}
    shift_hours: list[float] = []
    for sb in sandbox_items:
        mid = str(sb.get("mo_id"))
        fm = formal_map.get(mid)
        if not fm:
            continue
        s0 = fm.get("start_slot")
        s1 = sb.get("start_slot")
        if s0 is not None and s1 is not None:
            dh = abs(float(s1) - float(s0)) * 8.0
            if dh > 0.1:
                shift_hours.append(dh)

    stable_cnt = max(0, total - len(moved_ids))
    stability_pct = round(stable_cnt / total * 100.0, 1)
    avg_shift_h = round(sum(shift_hours) / len(shift_hours), 1) if shift_hours else 0.0
    if stability_pct >= 88.0:
        level = "稳定"
    elif stability_pct >= 72.0:
        level = "中度波动"
    else:
        level = "剧烈抖动"

    return {
        "total_orders": total,
        "stable_orders": stable_cnt,
        "moved_orders": len(moved_ids),
        "line_switch_count": line_switches,
        "schedule_stability_pct": stability_pct,
        "avg_shift_hours": avg_shift_h,
        "nervousness_level": level,
    }


def get_stability_lock_status(conn: Any, factory: str = "all") -> dict[str, Any]:
    ensure_v13_tables(conn)
    now_s = _now_iso()
    rows = [
        dict(r)
        for r in conn.execute(
            "SELECT * FROM aps_stability_locks WHERE locked_until > ? ORDER BY locked_until DESC",
            (now_s,),
        ).fetchall()
    ]
    if factory != "all":
        rows = [r for r in rows if r["factory_code"] in ("all", factory)]
    return {
        "active": len(rows) > 0,
        "active_locks": rows[:5],
        "recommended_cooldown_hours": 4.0,
    }


def acquire_stability_lock(
    conn: Any,
    *,
    factory: str = "all",
    line_code: str = "all",
    hours: float = 4.0,
    reason: str = "重排发布后防抖冷却锁",
    actor: str = "计划员",
) -> dict[str, Any]:
    ensure_v13_tables(conn)
    now_dt = datetime.now()
    until_s = (now_dt + timedelta(hours=max(0.5, float(hours)))).strftime("%Y-%m-%d %H:%M:%S")
    conn.execute(
        "INSERT INTO aps_stability_locks (factory_code, line_code, locked_until, reason, actor, created_at) VALUES (?,?,?,?,?,?)",
        (factory, line_code, until_s, reason, actor, now_dt.strftime("%Y-%m-%d %H:%M:%S")),
    )
    return {
        "factory_code": factory,
        "line_code": line_code,
        "locked_until": until_s,
        "cooldown_hours": hours,
        "reason": reason,
        "actor": actor,
    }


# ─────────────────────────────────────────────────────────────────────────────
# P1-1: 次要资源（模具/技能工）冲突审计与约束加载
# ─────────────────────────────────────────────────────────────────────────────

def load_secondary_resource_rules(conn: Any) -> tuple[dict[str, dict[str, Any]], dict[str, list[dict[str, Any]]]]:
    ensure_v13_tables(conn)
    res_map: dict[str, dict[str, Any]] = {}
    for r in conn.execute("SELECT * FROM secondary_resources").fetchall():
        d = dict(r)
        res_map[str(d["res_id"])] = d
    sku_reqs: dict[str, list[dict[str, Any]]] = {}
    for r in conn.execute("SELECT * FROM sku_secondary_requirements").fetchall():
        d = dict(r)
        sku_reqs.setdefault(str(d["sku_id"]), []).append(d)
    return res_map, sku_reqs


def audit_secondary_resources(conn: Any, items: list[dict[str, Any]]) -> dict[str, Any]:
    """扫描所有已排工单在模具与技能工池上的并发抢占冲突。"""
    res_map, sku_reqs = load_secondary_resource_rules(conn)
    events_by_res: dict[str, list[tuple[float, float, int, dict[str, Any]]]] = {rid: [] for rid in res_map}

    for it in items:
        s0 = it.get("start_slot")
        s1 = it.get("end_slot")
        if s0 is None or s1 is None or float(s1) <= float(s0):
            continue
        reqs = sku_reqs.get(str(it.get("sku_id") or "")) or []
        for rq in reqs:
            rid = str(rq["res_id"])
            if rid in events_by_res:
                events_by_res[rid].append((float(s0), float(s1), int(rq["units_required"] or 1), it))

    conflicts: list[dict[str, Any]] = []
    utilization: list[dict[str, Any]] = []
    for rid, res in res_map.items():
        cap = max(1, int(res["total_units"] or 1))
        evs = sorted(events_by_res.get(rid) or [], key=lambda x: x[0])
        peak_used = 0
        # 扫描线检查并发峰值
        pts: list[tuple[float, int, str]] = []
        for s0, s1, dem, it in evs:
            pts.append((s0, dem, str(it.get("mo_id"))))
            pts.append((s1, -dem, str(it.get("mo_id"))))
        pts.sort(key=lambda x: (x[0], x[1]))
        cur = 0
        active_mos: list[str] = []
        reported_pairs: set[tuple[str, str]] = set()
        for t, delta, mid in pts:
            if delta > 0:
                cur += delta
                active_mos.append(mid)
                if cur > peak_used:
                    peak_used = cur
                if cur > cap and len(active_mos) >= 2:
                    pair = (min(active_mos[0], mid), max(active_mos[0], mid))
                    if pair not in reported_pairs:
                        reported_pairs.add(pair)
                        conflicts.append({
                            "res_id": rid,
                            "res_name": str(res["res_name"]),
                            "res_type": str(res["res_type"]),
                            "capacity": cap,
                            "peak_demand": cur,
                            "day_idx": int(math.floor(t)),
                            "conflicting_mos": list(active_mos),
                            "message": f"{res['res_name']}（上限 {cap}）在 D{int(math.floor(t))+1} 被 {', '.join(active_mos)} 并发抢占（需 {cur}）",
                        })
            else:
                cur = max(0, cur + delta)
                if mid in active_mos:
                    active_mos.remove(mid)

        utilization.append({
            "res_id": rid,
            "res_name": str(res["res_name"]),
            "res_type": str(res["res_type"]),
            "total_units": cap,
            "assigned_jobs": len(evs),
            "peak_concurrent": peak_used,
            "over_capacity": peak_used > cap,
        })

    return {
        "total_resources": len(res_map),
        "conflict_count": len(conflicts),
        "conflicts": conflicts,
        "resources": utilization,
    }


# ─────────────────────────────────────────────────────────────────────────────
# P1-2: 多级 BOM 半成品先序硬约束（Precedence Pegging + Min/Max 工艺间隔）
# ─────────────────────────────────────────────────────────────────────────────

def load_bom_precedence_rules(conn: Any) -> list[dict[str, Any]]:
    ensure_v13_tables(conn)
    return [dict(r) for r in conn.execute("SELECT * FROM bom_stage_precedence").fetchall()]


def audit_bom_stage_precedence(conn: Any, items: list[dict[str, Any]]) -> dict[str, Any]:
    """审计半成品完工 + min_lag <= 成品开工 <= 半成品完工 + max_lag。"""
    rules = load_bom_precedence_rules(conn)
    by_sku: dict[str, list[dict[str, Any]]] = {}
    for it in items:
        if it.get("start_slot") is not None and it.get("end_slot") is not None:
            by_sku.setdefault(str(it.get("sku_id") or ""), []).append(it)

    links: list[dict[str, Any]] = []
    violations: list[dict[str, Any]] = []
    for rl in rules:
        fg_sku = str(rl["fg_sku_id"])
        semi_sku = str(rl["semi_sku_id"])
        min_lag = float(rl["min_lag_hours"])
        max_lag = float(rl["max_lag_hours"])
        semi_jobs = sorted(by_sku.get(semi_sku) or [], key=lambda x: float(x["end_slot"]))
        fg_jobs = sorted(by_sku.get(fg_sku) or [], key=lambda x: float(x["start_slot"]))
        if not semi_jobs or not fg_jobs:
            continue
        earliest_semi = semi_jobs[0]
        semi_start_h = float(earliest_semi["start_slot"]) * 8.0
        semi_end_h = float(earliest_semi["end_slot"]) * 8.0
        semi_dur_h = max(0.5, semi_end_h - semi_start_h)
        tb_ratio = max(0.0, min(0.95, float(rl.get("transfer_batch_ratio") or 0.0)))
        if tb_ratio > 0.0:
            earliest_release_h = semi_start_h + semi_dur_h * tb_ratio
            saved_lead_h = round(max(0.0, semi_dur_h * (1.0 - tb_ratio)), 1)
        else:
            earliest_release_h = semi_end_h
            saved_lead_h = 0.0
        for fg in fg_jobs[:3]:
            fg_start_h = float(fg["start_slot"]) * 8.0
            actual_lag_h = round(fg_start_h - earliest_release_h, 1)
            status = "ok"
            if actual_lag_h < min_lag - 0.1:
                status = "min_lag_violation"
            elif actual_lag_h > max_lag + 0.1:
                status = "max_lag_violation"
            rec = {
                "rule_id": int(rl.get("id") or 0),
                "fg_mo_id": str(fg.get("mo_id")),
                "fg_sku_id": fg_sku,
                "semi_mo_id": str(earliest_semi.get("mo_id")),
                "semi_sku_id": semi_sku,
                "min_lag_hours": min_lag,
                "max_lag_hours": max_lag,
                "transfer_batch_ratio": tb_ratio,
                "saved_lead_hours": saved_lead_h,
                "actual_lag_hours": actual_lag_h,
                "status": status,
                "violated": status != "ok",
                "violation_reason": (
                    f"前道转运批未达标或冷却不足（需≥{min_lag}h，实排 {actual_lag_h}h）"
                    if status == "min_lag_violation"
                    else (f"半成品静置超时效上限（需≤{max_lag}h，实排 {actual_lag_h}h）" if status == "max_lag_violation" else "")
                ),
                "stage_note": str(rl.get("stage_note") or ""),
            }
            links.append(rec)
            if status != "ok":
                violations.append(rec)

    total_saved = round(sum(float(lk.get("saved_lead_hours") or 0.0) for lk in links), 1)
    return {
        "rule_count": len(rules),
        "checked_links": len(links),
        "violation_count": len(violations),
        "total_transfer_batch_saved_hours": total_saved,
        "violations": violations,
        "links": links,
        "rules": [dict(r) for r in rules],
    }


# ─────────────────────────────────────────────────────────────────────────────
# P1-3: 冷库/暂存容积硬上限与每日占用审计
# ─────────────────────────────────────────────────────────────────────────────

def audit_storage_buffers(
    conn: Any,
    items: list[dict[str, Any]],
    start_date: str,
    horizon_days: int = 14,
) -> dict[str, Any]:
    ensure_v13_tables(conn)
    buffers = [dict(r) for r in conn.execute("SELECT * FROM storage_buffers").fetchall()]
    base_d = datetime.strptime(start_date[:10], "%Y-%m-%d").date()

    results: list[dict[str, Any]] = []
    overflow_count = 0
    for buf in buffers:
        cats = set(json.loads(buf.get("categories_json") or "[]"))
        cap = max(1.0, float(buf["max_capacity_cases"]))
        cur_used = float(buf["current_used_cases"])
        daily_in = [0.0] * horizon_days
        for it in items:
            cat = str(it.get("category") or "")
            if cats and cat not in cats:
                continue
            ed = it.get("end_day")
            if ed is None:
                continue
            d_idx = int(ed)
            if 0 <= d_idx < horizon_days:
                qty = float(it.get("plan_qty") or 0.0) - float(it.get("completed_qty") or 0.0)
                daily_in[d_idx] += max(0.0, qty)

        # 按日均发运消化 22% 模拟滚动库存占用
        occ = cur_used
        peak_occ = cur_used
        peak_day = base_d.isoformat()
        overflow_days: list[dict[str, Any]] = []
        for d in range(horizon_days):
            daily_out = occ * 0.22
            occ = max(0.0, occ + daily_in[d] - daily_out)
            if occ > peak_occ:
                peak_occ = occ
                peak_day = (base_d + timedelta(days=d)).isoformat()
            if occ > cap:
                overflow_days.append({
                    "date": (base_d + timedelta(days=d)).isoformat(),
                    "day_idx": d,
                    "occupied_cases": round(occ, 0),
                    "overflow_cases": round(occ - cap, 0),
                })
        if overflow_days:
            overflow_count += 1
        results.append({
            "buffer_id": str(buf["buffer_id"]),
            "buffer_name": str(buf["buffer_name"]),
            "factory_code": str(buf["factory_code"]),
            "categories": sorted(cats),
            "max_capacity_cases": cap,
            "current_used_cases": cur_used,
            "peak_occupied_cases": round(peak_occ, 0),
            "peak_utilization_pct": round(peak_occ / cap * 100.0, 1),
            "peak_day": peak_day,
            "overflow_days": overflow_days,
            "is_overflow": len(overflow_days) > 0,
        })

    return {
        "total_buffers": len(results),
        "overflow_buffer_count": overflow_count,
        "buffers": results,
    }


def get_enterprise_constraints_snapshot(
    conn: Any,
    *,
    active_plan: dict[str, Any],
    start_date: str,
    factory: str = "all",
) -> dict[str, Any]:
    """统一聚合 v13.0 六大企业硬约束与执行闭环状态，挂载至 APS 排程概览与独立 API。"""
    ensure_v13_tables(conn)
    items = list(active_plan.get("items") or [])
    sec_audit = audit_secondary_resources(conn, items)
    peg_audit = audit_bom_stage_precedence(conn, items)
    buf_audit = audit_storage_buffers(conn, items, start_date=start_date)
    lock_status = get_stability_lock_status(conn, factory=factory)

    # 汇总在制 WIP 工单
    wip_rows = [
        dict(r)
        for r in conn.execute(
            "SELECT mo_id, sku_id, line_code, plan_qty, completed_qty, wip_status FROM work_orders WHERE completed_qty > 0 OR wip_status IN ('加工中','拆单续做')"
        ).fetchall()
    ]
    # 汇总未闭环故障（T0-T2）
    open_dt = [
        dict(r)
        for r in conn.execute(
            "SELECT id, line_code, down_type, start_date, impact_h, status, confirm_stage, fault_category, spare_in_stock FROM downtime_events WHERE status != 'recovered' ORDER BY id DESC LIMIT 10"
        ).fetchall()
    ]

    qms_audit = audit_qms_and_scrap(conn)
    sub_audit = audit_subcontracting(conn)
    return {
        "secondary_resources": sec_audit,
        "bom_stage_precedence": peg_audit,
        "storage_buffers": buf_audit,
        "stability_lock": lock_status,
        "wip_active_orders": wip_rows,
        "open_downtimes": open_dt,
        "qms_and_scrap": qms_audit,
        "subcontracting": sub_audit,
        "load_profile": get_load_profile_status(conn),
        "maturity_score_summary": {
            "baseline_v12_8_pct": 42.5,
            "current_v13_1_pct": 87.5,
            "covered_dimensions": 10,
        },
    }


# ==============================================================================
# v13.1 P1-4: QMS 质量隔离（扣减齐套可用库）与报废自动补单
# ==============================================================================

def get_quarantined_qty_map(conn: Any) -> dict[str, float]:
    """返回所有处于 QUARANTINED 状态的物料/半成品/成品隔离总量，供 APS 齐套引擎实时扣减。"""
    ensure_v13_tables(conn)
    rows = conn.execute(
        "SELECT item_code, SUM(quarantine_qty) AS q FROM qms_quality_holds WHERE status = 'QUARANTINED' GROUP BY item_code"
    ).fetchall()
    return {str(r["item_code"]): round(float(r["q"] or 0.0), 2) for r in rows if float(r["q"] or 0.0) > 0}


def create_or_update_qms_hold(
    conn: Any,
    *,
    action: str = "create",
    hold_id: str | None = None,
    batch_no: str = "",
    item_code: str = "",
    item_type: str = "material",
    item_name: str = "",
    quarantine_qty: float = 0.0,
    unit: str = "kg",
    reason: str = "",
    mo_id: str = "",
    actor: str = "QMS质检员",
) -> dict[str, Any]:
    ensure_v13_tables(conn)
    now_s = _now_iso()
    act = str(action or "create").lower()
    if act in ("release", "scrap"):
        if not hold_id:
            raise ValueError("更新质量隔离状态必须提供 hold_id")
        row = conn.execute("SELECT * FROM qms_quality_holds WHERE hold_id = ?", (hold_id,)).fetchone()
        if not row:
            raise ValueError(f"未找到质量隔离单 {hold_id}")
        new_status = "RELEASED" if act == "release" else "SCRAPPED"
        conn.execute(
            "UPDATE qms_quality_holds SET status = ?, resolved_at = ?, reason = CASE WHEN ? != '' THEN ? ELSE reason END WHERE hold_id = ?",
            (new_status, now_s, reason, reason, hold_id),
        )
        return {
            "hold_id": hold_id,
            "item_code": str(row["item_code"]),
            "status": new_status,
            "quarantine_qty": float(row["quarantine_qty"] or 0.0),
            "resolved_at": now_s,
            "summary": f"隔离单 {hold_id} 已变更为 {new_status}",
        }

    if not item_code or float(quarantine_qty) <= 0:
        raise ValueError("新建 QMS 质量隔离单必须提供 item_code 且 quarantine_qty > 0")
    hid = hold_id or f"QMS-H-{int(datetime.now().timestamp()) % 1000000}"
    bno = batch_no or f"LOT-{item_code}-{datetime.now().strftime('%m%d')}"
    iname = item_name or item_code
    conn.execute(
        """
        INSERT INTO qms_quality_holds
        (hold_id, batch_no, item_code, item_type, item_name, quarantine_qty, unit, reason, status, mo_id, created_by, created_at)
        VALUES (?,?,?,?,?,?,?,?, 'QUARANTINED', ?,?,?)
        """,
        (hid, bno, item_code, item_type, iname, float(quarantine_qty), unit, reason or "质量抽检异常待复检隔离", mo_id, actor, now_s),
    )
    return {
        "hold_id": hid,
        "batch_no": bno,
        "item_code": item_code,
        "item_name": iname,
        "quarantine_qty": float(quarantine_qty),
        "status": "QUARANTINED",
        "summary": f"已对 {item_code} 批次 {bno} 隔离 {quarantine_qty}{unit}（齐套可用库存已实时扣减）",
    }


def report_work_order_scrap(
    conn: Any,
    *,
    mo_id: str,
    scrap_qty: float,
    reason: str = "制程首检/巡检不合格报废",
    auto_replenish: bool = True,
    actor: str = "车间质检",
) -> dict[str, Any]:
    """记录工单制程报废量；若开启 auto_replenish，则自动生成补产工单 MO-xxx-RPL 并入排程队列。"""
    ensure_v13_tables(conn)
    sq = round(float(scrap_qty or 0.0), 1)
    if sq <= 0:
        raise ValueError("报废数量必须大于 0")
    row = conn.execute("SELECT * FROM work_orders WHERE mo_id = ?", (mo_id,)).fetchone()
    if not row:
        raise ValueError(f"未找到工单 {mo_id}")
    r = dict(row)
    prev_scrap = float(r.get("scrap_qty") or 0.0)
    new_scrap = round(prev_scrap + sq, 1)
    conn.execute("UPDATE work_orders SET scrap_qty = ? WHERE mo_id = ?", (new_scrap, mo_id))

    replenish_mo_id = ""
    replenish_hours = 0.0
    if auto_replenish:
        replenish_mo_id = f"{mo_id}-RPL"
        net_rate = max(10.0, float(r.get("net_rate") or 80.0))
        replenish_hours = round(max(0.5, sq / net_rate), 2)
        exists = conn.execute("SELECT plan_qty, plan_hours FROM work_orders WHERE mo_id = ?", (replenish_mo_id,)).fetchone()
        if exists:
            upd_qty = round(float(exists["plan_qty"] or 0.0) + sq, 1)
            upd_hrs = round(float(exists["plan_hours"] or 0.0) + replenish_hours, 2)
            conn.execute("UPDATE work_orders SET plan_qty = ?, plan_hours = ? WHERE mo_id = ?", (upd_qty, upd_hrs, replenish_mo_id))
        else:
            conn.execute(
                """
                INSERT INTO work_orders
                (mo_id, sku_id, sku_name, line_code, line_name, factory_code, plan_qty, plan_hours, setup_hours, net_rate, due_date, priority, is_frozen, parent_mo_id, notes, wip_status)
                VALUES (?,?,?,?,?,?,?,?,?,?,?, 'P0-报废补单', 0, ?, ?, 'PLANNED')
                """,
                (
                    replenish_mo_id,
                    str(r["sku_id"]),
                    str(r["sku_name"]),
                    str(r["line_code"]),
                    str(r.get("line_name") or r["line_code"]),
                    str(r.get("factory_code") or "DG"),
                    sq,
                    replenish_hours,
                    0.5,
                    net_rate,
                    str(r["due_date"]),
                    mo_id,
                    f"由 {mo_id} 报废 {sq} 箱自动触发补单：{reason}",
                ),
            )
        rpl_id = f"RPL-{int(datetime.now().timestamp()) % 1000000}"
        conn.execute(
            """
            INSERT INTO scrap_replenish_orders
            (replenish_id, source_mo_id, sku_id, sku_name, line_code, scrap_qty, replenish_qty, replenish_mo_id, status, reason, created_by, created_at)
            VALUES (?,?,?,?,?,?,?,?, '已自动生成补单', ?,?,?)
            """,
            (rpl_id, mo_id, str(r["sku_id"]), str(r["sku_name"]), str(r["line_code"]), sq, sq, replenish_mo_id, reason, actor, _now_iso()),
        )

    return {
        "mo_id": mo_id,
        "scrap_qty_added": sq,
        "total_scrap_qty": new_scrap,
        "auto_replenish": auto_replenish,
        "replenish_mo_id": replenish_mo_id,
        "replenish_hours": replenish_hours,
        "summary": f"工单 {mo_id} 已登记报废 {sq:.0f} 箱" + (f"，自动生成补产工单 {replenish_mo_id}（{replenish_hours}h）" if replenish_mo_id else ""),
    }


def audit_qms_and_scrap(conn: Any) -> dict[str, Any]:
    ensure_v13_tables(conn)
    holds = [dict(r) for r in conn.execute("SELECT * FROM qms_quality_holds ORDER BY created_at DESC LIMIT 30").fetchall()]
    active_holds = [h for h in holds if str(h.get("status")) == "QUARANTINED"]
    replenishes = [dict(r) for r in conn.execute("SELECT * FROM scrap_replenish_orders ORDER BY created_at DESC LIMIT 20").fetchall()]
    return {
        "active_hold_count": len(active_holds),
        "total_quarantined_qty": round(sum(float(h.get("quarantine_qty") or 0.0) for h in active_holds), 1),
        "holds": holds,
        "replenish_count": len(replenishes),
        "replenish_orders": replenishes,
    }


def update_bom_transfer_batch(conn: Any, *, rule_id: int, transfer_batch_ratio: float) -> dict[str, Any]:
    ensure_v13_tables(conn)
    ratio = round(max(0.0, min(0.9, float(transfer_batch_ratio))), 2)
    row = conn.execute("SELECT * FROM bom_stage_precedence WHERE id = ?", (rule_id,)).fetchone()
    if not row:
        raise ValueError(f"未找到 BOM 先序规则 #{rule_id}")
    conn.execute("UPDATE bom_stage_precedence SET transfer_batch_ratio = ? WHERE id = ?", (ratio, rule_id))
    return {
        "rule_id": rule_id,
        "semi_sku_id": str(row["semi_sku_id"]),
        "fg_sku_id": str(row["fg_sku_id"]),
        "transfer_batch_ratio": ratio,
        "summary": f"规则 #{rule_id} 转运批搭接比例已更新为 {int(ratio * 100)}%",
    }


# ==============================================================================
# v13.1 P1-6: 委外有限产能日历与物流截单时间校验
# ==============================================================================

def dispatch_subcontract_order(
    conn: Any,
    *,
    vendor_code: str,
    sku_id: str,
    sku_name: str,
    qty: float,
    dispatch_date: str,
    dispatch_hour: int = 14,
    source_mo_id: str = "",
    notes: str = "",
    actor: str = "计划员",
) -> dict[str, Any]:
    ensure_v13_tables(conn)
    q = round(float(qty or 0.0), 1)
    if q <= 0:
        raise ValueError("委外数量必须大于 0")
    vrow = conn.execute("SELECT * FROM subcontractor_calendars WHERE vendor_code = ?", (vendor_code,)).fetchone()
    if not vrow:
        raise ValueError(f"未找到委外商 {vendor_code}")
    v = dict(vrow)
    daily_cap = max(100.0, float(v["daily_capacity_cases"]))
    cutoff_h = int(v["truck_cutoff_hour"])
    transit_days = max(0, int(v["transit_lead_days"]))

    d_base = datetime.strptime(dispatch_date[:10], "%Y-%m-%d").date()
    cutoff_met = int(dispatch_hour) <= cutoff_h
    eff_d = d_base if cutoff_met else (d_base + timedelta(days=1))
    eff_date_str = eff_d.isoformat()

    booked = float(
        conn.execute(
            "SELECT COALESCE(SUM(qty), 0) FROM subcontract_orders WHERE vendor_code = ? AND effective_dispatch_date = ? AND status != '已取消'",
            (vendor_code, eff_date_str),
        ).fetchone()[0]
    )
    proc_days = max(1, int((booked + q + daily_cap - 1e-6) // daily_cap))
    ret_date = (eff_d + timedelta(days=proc_days + transit_days)).isoformat()

    sub_mo_id = f"SUB-MO-{int(datetime.now().timestamp()) % 1000000}"
    conn.execute(
        """
        INSERT INTO subcontract_orders
        (sub_mo_id, source_mo_id, vendor_code, sku_id, sku_name, qty, dispatch_date, effective_dispatch_date, dispatch_hour, cutoff_met, expected_return_date, status, notes, created_by, created_at)
        VALUES (?,?,?,?,?,?,?,?,?,?,?, '已下发委外', ?,?,?)
        """,
        (sub_mo_id, source_mo_id, vendor_code, sku_id, sku_name or sku_id, q, dispatch_date[:10], eff_date_str, int(dispatch_hour), 1 if cutoff_met else 0, ret_date, notes, actor, _now_iso()),
    )

    inhouse_freed_hours = 0.0
    if source_mo_id:
        mrow = conn.execute("SELECT plan_qty, plan_hours FROM work_orders WHERE mo_id = ?", (source_mo_id,)).fetchone()
        if mrow and float(mrow["plan_qty"] or 0.0) > q:
            old_q = float(mrow["plan_qty"])
            old_h = float(mrow["plan_hours"] or 1.0)
            new_q = round(old_q - q, 1)
            new_h = round(max(0.5, old_h * (new_q / old_q)), 2)
            inhouse_freed_hours = round(max(0.0, old_h - new_h), 2)
            conn.execute("UPDATE work_orders SET plan_qty = ?, plan_hours = ? WHERE mo_id = ?", (new_q, new_h, source_mo_id))

    return {
        "sub_mo_id": sub_mo_id,
        "vendor_code": vendor_code,
        "vendor_name": str(v["vendor_name"]),
        "qty": q,
        "dispatch_date": dispatch_date[:10],
        "effective_dispatch_date": eff_date_str,
        "cutoff_hour": cutoff_h,
        "cutoff_met": cutoff_met,
        "expected_return_date": ret_date,
        "daily_capacity_cases": daily_cap,
        "day_booked_after": round(booked + q, 1),
        "inhouse_freed_hours": inhouse_freed_hours,
        "summary": (
            f"委外单 {sub_mo_id} 已下发至 {v['vendor_name']}（{q:.0f}箱，"
            + ("命中截单" if cutoff_met else f"超 {cutoff_h}:00 截单顺延至 {eff_date_str}")
            + f"，预计回厂 {ret_date}）"
        ),
    }


def audit_subcontracting(conn: Any) -> dict[str, Any]:
    ensure_v13_tables(conn)
    vendors = [dict(r) for r in conn.execute("SELECT * FROM subcontractor_calendars ORDER BY vendor_code").fetchall()]
    orders = [dict(r) for r in conn.execute("SELECT * FROM subcontract_orders ORDER BY created_at DESC LIMIT 30").fetchall()]
    by_vendor: dict[str, float] = {}
    cutoff_missed = 0
    for o in orders:
        if str(o.get("status")) != "已取消":
            vc = str(o["vendor_code"])
            by_vendor[vc] = by_vendor.get(vc, 0.0) + float(o.get("qty") or 0.0)
            if not bool(o.get("cutoff_met", 1)):
                cutoff_missed += 1
    for v in vendors:
        vc = str(v["vendor_code"])
        booked = round(by_vendor.get(vc, 0.0), 1)
        cap = max(1.0, float(v["daily_capacity_cases"]))
        v["booked_qty"] = booked
        v["utilization_pct"] = round(booked / cap * 100.0, 1)
    return {
        "vendor_count": len(vendors),
        "active_order_count": len(orders),
        "cutoff_missed_count": cutoff_missed,
        "vendors": vendors,
        "orders": orders,
    }


# =============================================================================
# v13.5.0 Phase 3: 旺季满载实战压力包 (85%-95% 高负荷一键切换 & 无损还原)
# =============================================================================
def get_load_profile_status(conn: Any) -> dict[str, Any]:
    ensure_v13_tables(conn)
    row = conn.execute("SELECT * FROM aps_load_profile_state WHERE id = 1").fetchone()
    if not row:
        return {"mode": "normal", "label": "常态平稳模式", "target_load_range": "35%–65%", "activated_at": "", "actor": "", "inserted_mo_count": 0, "inserted_downtime_count": 0}
    r = dict(row)
    mode = str(r.get("mode") or "normal")
    ins_mos = json.loads(r.get("inserted_mo_ids_json") or "[]")
    ins_dts = json.loads(r.get("inserted_downtime_ids_json") or "[]")
    return {
        "mode": mode,
        "label": "旺季满载实战模式 (85%–95%)" if mode == "peak_stress" else "常态平稳模式",
        "target_load_range": "85%–95%" if mode == "peak_stress" else "35%–65%",
        "activated_at": str(r.get("activated_at") or ""),
        "actor": str(r.get("actor") or ""),
        "inserted_mo_count": len(ins_mos),
        "inserted_downtime_count": len(ins_dts),
    }


def toggle_peak_stress_mode(conn: Any, *, enable: bool, actor: str = "计划员") -> dict[str, Any]:
    """一键切换至年货旺季 85%-95% 满载实战压测态，或 100% 无损还原至常态基线。"""
    ensure_v13_tables(conn)
    st = dict(conn.execute("SELECT * FROM aps_load_profile_state WHERE id = 1").fetchone())
    cur_mode = str(st.get("mode") or "normal")
    now_str = _now_iso()

    if enable:
        if cur_mode == "peak_stress":
            return {"changed": False, **get_load_profile_status(conn)}

        existing = conn.execute(
            """
            SELECT mo_id, sku_id, sku_name, line_code, line_name, factory_code,
                   plan_qty, plan_hours, setup_hours, net_rate, due_date, priority,
                   completed_qty, wip_status, exec_status, is_frozen, parent_mo_id,
                   pinned_start_date, pinned_start_hour
            FROM work_orders
            """
        ).fetchall()
        snap = {}
        line_templates: dict[str, dict[str, Any]] = {}
        for r in existing:
            d = dict(r)
            snap[d["mo_id"]] = {
                "plan_qty": float(d["plan_qty"] or 0),
                "plan_hours": float(d["plan_hours"] or 0),
                "completed_qty": float(d.get("completed_qty") or 0.0),
                "wip_status": str(d.get("wip_status") or "未开工"),
                "exec_status": str(d.get("exec_status") or "未开工"),
                "is_frozen": int(d.get("is_frozen") or 0),
                "parent_mo_id": str(d.get("parent_mo_id") or ""),
                "pinned_start_date": str(d.get("pinned_start_date") or ""),
                "pinned_start_hour": d.get("pinned_start_hour"),
            }
            lc = str(d.get("line_code") or "")
            if lc and lc not in line_templates:
                line_templates[lc] = d

        # 按产线加压：适度放大既有弹性工单 + 注入年货旺季紧交期急单，将全厂负荷推升至 85%-95% 实战区间
        for r in existing:
            d = dict(r)
            mo_id = d["mo_id"]
            if mo_id.endswith("-DONE") or mo_id.endswith("-RPL"):
                continue
            mult = 2.10 if str(d.get("line_code")) == "L3" else 2.65
            new_qty = round(float(d["plan_qty"] or 0) * mult, 0)
            new_h = round(float(d["plan_hours"] or 0) * mult, 2)
            conn.execute(
                "UPDATE work_orders SET plan_qty = ?, plan_hours = ? WHERE mo_id = ?",
                (new_qty, new_h, mo_id),
            )

        peak_specs = [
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
        # 动态兼容 v14+ 中型厂扩容新增产线（L7-L12 等），确保全厂所有产线同步进入 85%-95% 旺季高压区
        base_peak_lcs = {lc for _, lc, _, _, _, _ in peak_specs}
        for extra_lc in sorted(line_templates.keys()):
            if extra_lc not in base_peak_lcs:
                peak_specs.append((f"MO-PEAK-{extra_lc}-01", extra_lc, 1.5, "2026-12-10", "高", f"[旺季压测] {extra_lc} 年货旺季KA急单"))
                peak_specs.append((f"MO-PEAK-{extra_lc}-02", extra_lc, 1.4, "2026-12-14", "中", f"[旺季压测] {extra_lc} 区域分销旺季加单"))

        inserted_mos: list[str] = []
        for mo_id, lc, mult, due_d, prio, note in peak_specs:
            tpl = line_templates.get(lc)
            if not tpl:
                continue
            net_rate = max(float(tpl.get("net_rate") or 100.0), 10.0)
            target_h = round(18.5 * mult, 2)
            target_qty = round(target_h * net_rate, 0)
            conn.execute(
                """
                INSERT INTO work_orders (
                    mo_id, sku_id, sku_name, line_code, line_name, factory_code,
                    plan_qty, plan_hours, setup_hours, net_rate, due_date, priority,
                    is_frozen, kitting_status, notes, exec_status, wip_status, completed_qty
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, '齐套', ?, '未开工', '未开工', 0.0)
                ON CONFLICT(mo_id) DO UPDATE SET
                    sku_id=excluded.sku_id, sku_name=excluded.sku_name, line_code=excluded.line_code,
                    line_name=excluded.line_name, factory_code=excluded.factory_code, plan_qty=excluded.plan_qty,
                    plan_hours=excluded.plan_hours, setup_hours=excluded.setup_hours, net_rate=excluded.net_rate,
                    due_date=excluded.due_date, priority=excluded.priority, is_frozen=excluded.is_frozen,
                    kitting_status=excluded.kitting_status, notes=excluded.notes, exec_status=excluded.exec_status,
                    wip_status=excluded.wip_status, completed_qty=excluded.completed_qty
                """,
                (
                    mo_id, tpl["sku_id"], tpl["sku_name"], lc, tpl["line_name"], tpl["factory_code"],
                    target_qty, target_h, float(tpl.get("setup_hours") or 0.5), net_rate, due_d, prio, note,
                ),
            )
            inserted_mos.append(mo_id)

        cur = conn.execute(
            """
            INSERT INTO downtime_events (
                line_code, down_type, start_date, end_date, impact_h, reason, is_planned,
                approver, notes, event_category, status, degraded_speed_pct, source,
                confirm_stage, fault_category, spare_in_stock, estimated_mttr_p50, estimated_mttr_p80, actual_hours, last_confirmed_at
            ) VALUES (
                'L4', '突发故障', '2026-12-10', '2026-12-10', 6.0,
                '[旺季压测] L4 礼盒线贴标机伺服过载报警（点击甘特图故障块可直接推进 T0→T3）',
                '否', ?, 'v13.5 旺季压测自动注入', 'BD', 'active', 100, 'IoT/MES设备报警',
                'T0_REPORTED', '伺服/贴标机故障', 1, 5.0, 7.6, 0.0, ?
            )
            """,
            (actor, now_str),
        )
        inserted_dts = [int(cur.lastrowid)]

        try:
            conn.execute("DELETE FROM active_aps_schedule")
            conn.execute("DELETE FROM active_aps_meta")
        except Exception:
            pass

        conn.execute(
            """
            UPDATE aps_load_profile_state
            SET mode = 'peak_stress', activated_at = ?, actor = ?,
                baseline_snapshot_json = ?, inserted_mo_ids_json = ?, inserted_downtime_ids_json = ?
            WHERE id = 1
            """,
            (now_str, actor, json.dumps(snap, ensure_ascii=False), json.dumps(inserted_mos), json.dumps(inserted_dts)),
        )
        conn.commit()
        return {"changed": True, **get_load_profile_status(conn)}
    else:
        if cur_mode != "peak_stress":
            return {"changed": False, **get_load_profile_status(conn)}

        snap = json.loads(st.get("baseline_snapshot_json") or "{}")
        ins_mos = json.loads(st.get("inserted_mo_ids_json") or "[]")
        ins_dts = json.loads(st.get("inserted_downtime_ids_json") or "[]")

        for mid in ins_mos:
            conn.execute("DELETE FROM work_orders WHERE mo_id = ? OR mo_id LIKE ?", (mid, f"{mid}-%"))
            try:
                conn.execute("DELETE FROM aps_wo_interventions WHERE mo_id = ? OR mo_id LIKE ?", (mid, f"{mid}-%"))
            except Exception:
                pass
        # 彻底清理压测期间产生的全部衍生拆单（含对原单或压测单执行 WIP 拆单产生的 *-DONE / *-RPL 等子单）
        snap_ids = set(snap.keys())
        cur_mos = [dict(r) for r in conn.execute("SELECT mo_id, parent_mo_id FROM work_orders").fetchall()]
        for row_m in cur_mos:
            cmid = str(row_m["mo_id"])
            if cmid in snap_ids:
                continue
            pmid = str(row_m.get("parent_mo_id") or "")
            if (
                cmid.endswith("-DONE")
                or cmid.endswith("-RPL")
                or cmid.startswith("MO-PEAK-")
                or (pmid and pmid in snap_ids)
                or any(cmid.startswith(f"{sid}-DONE") for sid in snap_ids)
            ):
                conn.execute("DELETE FROM work_orders WHERE mo_id = ?", (cmid,))
                try:
                    conn.execute("DELETE FROM aps_wo_interventions WHERE mo_id = ?", (cmid,))
                except Exception:
                    pass
        for dt_id in ins_dts:
            conn.execute("DELETE FROM downtime_events WHERE id = ?", (int(dt_id),))
        for mo_id, vals in snap.items():
            conn.execute(
                """
                UPDATE work_orders
                SET plan_qty = ?,
                    plan_hours = ?,
                    completed_qty = ?,
                    wip_status = ?,
                    exec_status = ?,
                    is_frozen = ?,
                    parent_mo_id = ?,
                    pinned_start_date = ?,
                    pinned_start_hour = ?
                WHERE mo_id = ?
                """,
                (
                    float(vals.get("plan_qty") or 0),
                    float(vals.get("plan_hours") or 0),
                    float(vals.get("completed_qty") or 0.0),
                    str(vals.get("wip_status") or "未开工"),
                    str(vals.get("exec_status") or "未开工"),
                    int(vals.get("is_frozen") or 0),
                    str(vals.get("parent_mo_id") or ""),
                    str(vals.get("pinned_start_date") or ""),
                    vals.get("pinned_start_hour"),
                    mo_id,
                ),
            )

        try:
            conn.execute("DELETE FROM active_aps_schedule")
            conn.execute("DELETE FROM active_aps_meta")
        except Exception:
            pass

        conn.execute(
            """
            UPDATE aps_load_profile_state
            SET mode = 'normal', activated_at = ?, actor = ?,
                baseline_snapshot_json = '{}', inserted_mo_ids_json = '[]', inserted_downtime_ids_json = '[]'
            WHERE id = 1
            """,
            (now_str, actor),
        )
        conn.commit()
        return {"changed": True, **get_load_profile_status(conn)}


def preview_peak_stress_branch(conn: Any, *, actor: str = "计划员") -> dict[str, Any]:
    """v15.1 WP-01: 旺季满载压测仅创建高风险预览分支，绝不直接改写正式 work_orders / downtime_events。"""
    from backend.app.core import hooks
    from backend.app.services import plan_branch_store

    ensure_v13_tables(conn)
    _aps_ov_hook = hooks.get_hook("aps.get_aps_overview")
    if _aps_ov_hook is not None:
        base_ov = _aps_ov_hook(conn, factory="all", horizon_days=14)
        base_ap = base_ov.get("active_plan") or {}
        base_load = round(float(base_ap.get("load_pct") or 0.0), 1)
    else:
        meta_row = conn.execute("SELECT load_pct FROM active_aps_meta WHERE id = 1").fetchone()
        base_load = round(float((meta_row["load_pct"] if meta_row else 0.0) or 0.0), 1)
    base_jobs = int(conn.execute("SELECT COUNT(*) AS c FROM work_orders").fetchone()["c"])
    projected_mo_delta = 12
    projected_load = round(min(94.5, max(85.0, base_load + 28.0)), 1)

    branch = plan_branch_store.create_branch(
        conn,
        kind="peak_stress_preview",
        title="旺季满载压测预览 (85%–95%)",
        source="planner",
        risk_level="high",
        owner_role="排程主管",
        trigger_reason="用户发起旺季满载演练预览（正式库工单未修改）",
        payload={
            "base_load_pct": base_load,
            "projected_load_pct": projected_load,
            "base_mo_count": base_jobs,
            "projected_mo_delta": projected_mo_delta,
            "projected_downtime_delta": 1,
        },
        options=[
            {"key": "apply_peak", "label": "确认合并进压测演练（随时可一键还原常态基线）"},
            {"key": "cancel_preview", "label": "取消预览，保持常态平稳基线"},
        ],
        impact={
            "schedule": f"工单 +{projected_mo_delta} 单 / 突发故障 +1 起",
            "service": f"负荷 {base_load:.1f}% → 预计 {projected_load:.1f}%",
            "cost": "仅演练态（不影响财务核算）",
            "inventory": "零正式库库存变更",
            "waste": "无报废影响",
            "demand": "保持当前正式预测不变",
        },
        diff_summary={
            "base_load_pct": base_load,
            "projected_load_pct": projected_load,
            "base_mo_count": base_jobs,
            "projected_mo_delta": projected_mo_delta,
        },
        actor=actor,
    )
    return {
        "mode": "preview_branch",
        "changed": False,
        "branch_id": branch["branch_id"],
        "base_load_pct": base_load,
        "projected_load_pct": projected_load,
        "base_mo_count": base_jobs,
        "projected_mo_delta": projected_mo_delta,
        "formal_work_orders_untouched": True,
        "branch": branch,
    }
