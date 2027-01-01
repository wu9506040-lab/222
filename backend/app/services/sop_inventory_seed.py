"""S&OP 成品库存看板构建与演示仓/替代料幂等建表种子模块。"""

from __future__ import annotations

import sqlite3
from typing import Any

from backend.app.db.adapter import table_exists
from backend.app.db.connection import now_iso
from backend.app.db.repositories import inventory_repo
from backend.app.db.seed_state import assert_demo_seed_allowed


def _build_inventory_products(conn: sqlite3.Connection, factory: str | None = None) -> list[dict[str, Any]]:
    """成品库存看板：安全库存、近期预测、当前排产、最短剩余保质期与处置建议。"""
    rows = conn.execute(
        """
        SELECT f.sku_id, COALESCE(NULLIF(f.sku_name, ''), s.sku_name, f.sku_id) AS sku_name,
               f.on_hand, f.in_transit, f.safety_stock, f.avg_wk_demand, f.coverage_weeks,
               COALESCE(f.min_shelf_life_days, 90) AS min_shelf_life_days,
               COALESCE(s.unit, '件') AS unit, COALESCE(s.factory_code, '') AS factory_code,
               COALESCE(s.category, '') AS category
        FROM finished_goods_inventory f
        LEFT JOIN skus s ON s.sku_id = f.sku_id
        WHERE (? = 'all' OR s.factory_code = ?)
        ORDER BY (f.on_hand - f.safety_stock) ASC, f.coverage_weeks ASC
        """,
        (factory or "all", factory or "all"),
    ).fetchall()

    # 当前排产量严格取「唯一生效排程表」中真正排上的工单（缺料待排/排不下不计入），并按工厂过滤
    scheduled: dict[str, float] = {}
    sched_rows = conn.execute(
        """
        SELECT sku_id, SUM(plan_qty) AS qty
        FROM active_aps_schedule
        WHERE status = '已排产' AND (? = 'all' OR factory_code = ?)
        GROUP BY sku_id
        """,
        (factory or "all", factory or "all"),
    ).fetchall()
    for r in sched_rows:
        scheduled[str(r["sku_id"])] = float(r["qty"] or 0.0)
    if not scheduled:
        # 兼容尚未发布生效排程的数据库：以已下达且不缺料的工单计划量兜底，避免全表显示 0
        for r in conn.execute(
            """
            SELECT sku_id, SUM(plan_qty) AS qty
            FROM work_orders
            WHERE kitting_status != '缺料' AND (? = 'all' OR factory_code = ?)
            GROUP BY sku_id
            """,
            (factory or "all", factory or "all"),
        ).fetchall():
            scheduled[str(r["sku_id"])] = float(r["qty"] or 0.0)

    out: list[dict[str, Any]] = []
    for r in rows:
        on_hand = float(r["on_hand"] or 0.0)
        safety = float(r["safety_stock"] or 0.0)
        shelf = int(r["min_shelf_life_days"] or 90)
        avg_wk = float(r["avg_wk_demand"] or 0.0)
        cov_wk = float(r["coverage_weeks"] or 0.0)
        if on_hand < safety:
            alert_type = "shortage"
            status_text = "低于安全库存"
            suggestion = f"缺口 {safety - on_hand:,.0f}，建议补排或紧急采购"
        elif shelf <= 30:
            alert_type = "expiry"
            status_text = "临期风险"
            suggestion = f"剩余保质期 {shelf} 天，建议优先出货或促销"
        else:
            alert_type = "ok"
            status_text = "正常"
            suggestion = "水位正常，按计划生产"
        out.append(
            {
                "sku_id": str(r["sku_id"]),
                "sku_name": str(r["sku_name"]),
                "category": str(r["category"]),
                "factory_code": str(r["factory_code"]),
                "unit": str(r["unit"]),
                "stock_qty": round(on_hand, 1),
                "in_transit": round(float(r["in_transit"] or 0.0), 1),
                "safety_stock": round(safety, 1),
                "forecast_qty": round(avg_wk * 4.0, 1),
                "scheduled_qty": round(scheduled.get(str(r["sku_id"]), 0.0), 1),
                "coverage_weeks": round(cov_wk, 1),
                "coverage_days": round(cov_wk * 7.0, 1),
                "min_shelf_life_days": shelf,
                "alert_type": alert_type,
                "status_text": status_text,
                "suggestion": suggestion,
            }
        )
    return out


_DEFAULT_WAREHOUSES: tuple[dict[str, Any], ...] = (
    {
        "warehouse_code": "WH-DG",
        "warehouse_name": "华南东莞总仓",
        "role": "CDC",
        "region": "华南",
        "capacity_cases": 18000.0,
        "freight_per_truck": 0.0,
        "cases_per_truck": 1500.0,
    },
    {
        "warehouse_code": "WH-JX",
        "warehouse_name": "华东嘉兴中转仓",
        "role": "RDC",
        "region": "华东",
        "capacity_cases": 9500.0,
        "freight_per_truck": 10500.0,
        "cases_per_truck": 1500.0,
    },
    {
        "warehouse_code": "WH-TJ",
        "warehouse_name": "华北天津分仓",
        "role": "RDC",
        "region": "华北",
        "capacity_cases": 7500.0,
        "freight_per_truck": 13800.0,
        "cases_per_truck": 1500.0,
    },
)

_DEFAULT_ALTERNATES: tuple[dict[str, Any], ...] = (
    {
        "material_id": "M-003",
        "alt_material_id": "ALT-M003",
        "alt_material_name": "海南金钻凤梨果馅（已审批替代料）",
        "supplier": "海南绿源果业",
        "available_qty": 650.0,
        "unit": "kg",
        "conversion_ratio": 1.0,
        "cost_delta_pct": 2.4,
        "approved_by": "品控部·王总监",
    },
    {
        "material_id": "M-004",
        "alt_material_id": "ALT-M004",
        "alt_material_name": "国产浓缩果汁基料 B（已审批替代料）",
        "supplier": "广东佳味食品科技",
        "available_qty": 480.0,
        "unit": "kg",
        "conversion_ratio": 1.0,
        "cost_delta_pct": -1.8,
        "approved_by": "品控部·王总监",
    },
    {
        "material_id": "M-002",
        "alt_material_id": "ALT-M002",
        "alt_material_name": "华南特级麦芽糖基料（已审批替代料）",
        "supplier": "广西糖业集团",
        "available_qty": 1800.0,
        "unit": "kg",
        "conversion_ratio": 1.0,
        "cost_delta_pct": 1.5,
        "approved_by": "研发部·李工",
    },
    {
        "material_id": "M-006",
        "alt_material_id": "ALT-M006",
        "alt_material_name": "国产碱化可可粉 A2（已审批替代料）",
        "supplier": "无锡可可原料厂",
        "available_qty": 320.0,
        "unit": "kg",
        "conversion_ratio": 1.0,
        "cost_delta_pct": -3.2,
        "approved_by": "品控部·王总监",
    },
)


def ensure_inventory_health_seeded(conn: sqlite3.Connection, *, force_demo_seed: bool = False) -> None:
    """幂等建表（WP-D3：严格禁止版本号变更时 DELETE 重造客户库存，仅允许 demo_pack 显式安装）。"""
    assert_demo_seed_allowed("sop_inventory_seed.ensure_inventory_health_seeded")
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS warehouses (
            warehouse_code TEXT PRIMARY KEY,
            warehouse_name TEXT NOT NULL,
            role TEXT NOT NULL DEFAULT 'RDC',
            region TEXT NOT NULL DEFAULT '',
            capacity_cases REAL NOT NULL DEFAULT 10000,
            freight_per_truck REAL NOT NULL DEFAULT 10000,
            cases_per_truck REAL NOT NULL DEFAULT 1500,
            is_active INTEGER NOT NULL DEFAULT 1
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS warehouse_sku_stock (
            warehouse_code TEXT NOT NULL,
            sku_id TEXT NOT NULL,
            on_hand REAL NOT NULL DEFAULT 0,
            in_transit REAL NOT NULL DEFAULT 0,
            safety_stock REAL NOT NULL DEFAULT 0,
            avg_wk_demand REAL NOT NULL DEFAULT 0,
            min_shelf_life_days INTEGER NOT NULL DEFAULT 90,
            total_shelf_life_days INTEGER NOT NULL DEFAULT 180,
            PRIMARY KEY (warehouse_code, sku_id)
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS material_alternates (
            material_id TEXT PRIMARY KEY,
            alt_material_id TEXT NOT NULL,
            alt_material_name TEXT NOT NULL,
            supplier TEXT NOT NULL DEFAULT '',
            available_qty REAL NOT NULL DEFAULT 0,
            unit TEXT NOT NULL DEFAULT 'kg',
            conversion_ratio REAL NOT NULL DEFAULT 1.0,
            cost_delta_pct REAL NOT NULL DEFAULT 0.0,
            is_enabled INTEGER NOT NULL DEFAULT 0,
            approved_by TEXT NOT NULL DEFAULT '品控部',
            updated_at TEXT NOT NULL DEFAULT ''
        )
        """
    )

    if not force_demo_seed:
        return

    wh_cnt = int(conn.execute("SELECT COUNT(*) AS c FROM warehouses").fetchone()["c"])
    if wh_cnt == 0:
        for wh in _DEFAULT_WAREHOUSES:
            inventory_repo.insert_warehouse(
                conn,
                warehouse_code=wh["warehouse_code"],
                warehouse_name=wh["warehouse_name"],
                role=wh["role"],
                region=wh["region"],
                capacity_cases=wh["capacity_cases"],
                freight_per_truck=wh["freight_per_truck"],
                cases_per_truck=wh["cases_per_truck"],
                is_active=1,
            )

    # 幂等版本控制：确保全网 3 仓 5 色健康度与仓容饱和度始终符合 V3.0 年货旺季黄金主线口径
    seed_ver_tag = "20261215-v3-golden"
    meta_tbl = table_exists(conn, "meta")
    cur_ver = ""
    if meta_tbl:
        m_row = conn.execute("SELECT value FROM meta WHERE key = 'v3_golden_seed_ver'").fetchone()
        if m_row:
            cur_ver = str(m_row["value"] or "")

    ws_cnt = int(conn.execute("SELECT COUNT(*) AS c FROM warehouse_sku_stock").fetchone()["c"])
    if ws_cnt == 0:
        fg_rows = conn.execute(
            """
            SELECT f.sku_id, f.on_hand, f.in_transit, f.safety_stock, f.avg_wk_demand,
                   COALESCE(s.shelf_life_days, 180) AS shelf_life_days,
                   COALESCE(s.category, '') AS category
            FROM finished_goods_inventory f
            LEFT JOIN skus s ON s.sku_id = f.sku_id
            ORDER BY f.sku_id
            """
        ).fetchall()

        # 标杆工厂 5 色健康度演示结构（从账套种子模块读取，消除运行时 SKU 硬编码）
        from backend.app.services.food_factory_seed import get_demo_warehouse_plan_specs
        wh_used_totals = {"WH-DG": 0.0, "WH-JX": 0.0, "WH-TJ": 0.0}
        for idx, r in enumerate(fg_rows):
            sid = str(r["sku_id"])
            base_it = float(r["in_transit"] or 0.0)
            base_wk = max(160.0, float(r["avg_wk_demand"] or 0.0))
            total_life = max(90, int(r["shelf_life_days"] or 180))
            plan_specs = get_demo_warehouse_plan_specs(sid, idx)

            for wh_code, dem_share, target_dos, life_ratio, extra_it in plan_specs:
                wk_d = round(base_wk * dem_share, 1)
                daily_d = wk_d / 7.0
                oh_val = round(max(60.0, daily_d * target_dos), 0)
                ss_val = round(max(100.0, daily_d * 8.0), 0)
                it_val = round(base_it * dem_share + extra_it, 0)
                rem_life = max(14, int(total_life * life_ratio))
                wh_used_totals[wh_code] = wh_used_totals.get(wh_code, 0.0) + oh_val
                inventory_repo.upsert_warehouse_stock(
                    conn,
                    warehouse_code=wh_code,
                    sku_id=sid,
                    on_hand=oh_val,
                    in_transit=it_val,
                    safety_stock=ss_val,
                    avg_wk_demand=wk_d,
                    min_shelf_life_days=rem_life,
                    total_shelf_life_days=total_life,
                    preserve_positive_demand=False,
                )

        # 按标杆工厂真实仓容饱和度校准仓容上限（东莞 ~76%、嘉兴 ~64%、天津 ~92% 偏高预警）
        target_sat = {"WH-DG": 0.76, "WH-JX": 0.64, "WH-TJ": 0.92}
        for wcode, sat in target_sat.items():
            used = wh_used_totals.get(wcode, 0.0)
            if used > 0:
                cap = round(max(4000.0, used / sat) / 100.0) * 100.0
                inventory_repo.update_warehouse_capacity(conn, wcode, cap)

        if meta_tbl:
            conn.execute(
                """
                INSERT INTO meta (key, value, updated_at) VALUES ('v3_golden_seed_ver', ?, ?)
                ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at
                """,
                (seed_ver_tag, now_iso()),
            )

    alt_cnt = int(conn.execute("SELECT COUNT(*) AS c FROM material_alternates").fetchone()["c"])
    if alt_cnt == 0:
        ts = now_iso()
        for alt in _DEFAULT_ALTERNATES:
            from backend.app.db.repositories import mfg_engineering_repo
            mfg_engineering_repo.insert_material_alternate_ignore(
                conn,
                material_id=alt["material_id"],
                alt_material_id=alt["alt_material_id"],
                alt_material_name=alt["alt_material_name"],
                supplier=alt["supplier"],
                available_qty=alt["available_qty"],
                unit=alt["unit"],
                conversion_ratio=alt["conversion_ratio"],
                cost_delta_pct=alt["cost_delta_pct"],
                approved_by=alt["approved_by"],
                updated_at=ts,
                is_enabled=0,
            )
