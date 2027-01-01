"""库存核心三表（material_inventory / warehouse_sku_stock / finished_goods_inventory）唯一写入仓储。

Wave 4 限界上下文收口：
消除全部业务服务对原料库存、分仓库存与成品汇总库存表的散落 INSERT/UPDATE，
提供带列名白名单校验与语义化库存增减的统一仓储入口。
"""

from __future__ import annotations

import sqlite3
from typing import Any, Mapping


def _table_columns(conn: sqlite3.Connection, table: str) -> set[str]:
    from backend.app.db.adapter import table_columns

    return set(table_columns(conn, table))


# ── 1. material_inventory ────────────────────────────────────────────────────


def update_material_fields(
    conn: sqlite3.Connection,
    material_id: str,
    fields: Mapping[str, Any],
) -> int:
    allowed = _table_columns(conn, "material_inventory")
    cols = [str(c) for c in fields.keys()]
    invalid = [c for c in cols if c not in allowed]
    if invalid:
        raise ValueError(f"material_inventory 非法列名：{invalid}")
    if not cols:
        return 0
    set_sql = ", ".join(f"{c} = ?" for c in cols)
    cur = conn.execute(
        f"UPDATE material_inventory SET {set_sql} WHERE material_id = ?",
        tuple(fields[c] for c in cols) + (str(material_id),),
    )
    return int(cur.rowcount or 0)


def add_material_in_transit(
    conn: sqlite3.Connection,
    material_id: str,
    delta_qty: float,
    eta_date: str,
) -> int:
    cur = conn.execute(
        """
        UPDATE material_inventory
        SET in_transit = COALESCE(in_transit, 0) + ?,
            eta_date = CASE WHEN COALESCE(eta_date, '') = '' OR eta_date > ? THEN ? ELSE eta_date END
        WHERE material_id = ?
        """,
        (round(float(delta_qty), 1), str(eta_date), str(eta_date), str(material_id)),
    )
    return int(cur.rowcount or 0)


def subtract_material_in_transit(
    conn: sqlite3.Connection,
    material_id: str,
    delta_qty: float,
) -> int:
    cur = conn.execute(
        "UPDATE material_inventory SET in_transit = MAX(0, COALESCE(in_transit, 0) - ?) WHERE material_id = ?",
        (float(delta_qty), str(material_id)),
    )
    return int(cur.rowcount or 0)


def upsert_material_inventory(
    conn: sqlite3.Connection,
    *,
    material_id: str,
    material_name: str,
    unit: str,
    on_hand: float,
    safety_stock: float,
    in_transit: float,
    eta_date: str,
    lead_time_days: int,
    supplier: str,
    material_type: str = "原料",
    status: str = "充足",
) -> None:
    conn.execute(
        """
        INSERT INTO material_inventory
        (material_id, material_name, material_type, unit, on_hand, safety_stock, in_transit, eta_date, lead_time_days, supplier, status)
        VALUES (?,?,?,?,?,?,?,?,?,?,?)
        ON CONFLICT(material_id) DO UPDATE SET
            material_name = excluded.material_name,
            unit = excluded.unit,
            on_hand = excluded.on_hand,
            safety_stock = excluded.safety_stock,
            in_transit = excluded.in_transit,
            eta_date = excluded.eta_date,
            lead_time_days = excluded.lead_time_days,
            supplier = excluded.supplier
        """,
        (
            str(material_id),
            str(material_name),
            str(material_type),
            str(unit),
            float(on_hand),
            float(safety_stock),
            float(in_transit),
            str(eta_date),
            int(lead_time_days),
            str(supplier),
            str(status),
        ),
    )


# ── 2. warehouse_sku_stock ───────────────────────────────────────────────────


def insert_warehouse_stock(
    conn: sqlite3.Connection,
    *,
    warehouse_code: str,
    sku_id: str,
    on_hand: float,
    in_transit: float = 0.0,
    safety_stock: float = 0.0,
    avg_wk_demand: float = 0.0,
    min_shelf_life_days: int | None = None,
    total_shelf_life_days: int | None = None,
) -> None:
    if min_shelf_life_days is not None and total_shelf_life_days is not None:
        conn.execute(
            """
            INSERT INTO warehouse_sku_stock
            (warehouse_code, sku_id, on_hand, in_transit, safety_stock, avg_wk_demand, min_shelf_life_days, total_shelf_life_days)
            VALUES (?,?,?,?,?,?,?,?)
            """,
            (
                str(warehouse_code),
                str(sku_id),
                float(on_hand),
                float(in_transit),
                float(safety_stock),
                float(avg_wk_demand),
                int(min_shelf_life_days),
                int(total_shelf_life_days),
            ),
        )
    else:
        conn.execute(
            """
            INSERT INTO warehouse_sku_stock
            (warehouse_code, sku_id, on_hand, in_transit, safety_stock, avg_wk_demand)
            VALUES (?,?,?,?,?,?)
            """,
            (
                str(warehouse_code),
                str(sku_id),
                float(on_hand),
                float(in_transit),
                float(safety_stock),
                float(avg_wk_demand),
            ),
        )


def upsert_warehouse_stock(
    conn: sqlite3.Connection,
    *,
    warehouse_code: str,
    sku_id: str,
    on_hand: float,
    in_transit: float,
    safety_stock: float,
    avg_wk_demand: float,
    min_shelf_life_days: int,
    total_shelf_life_days: int,
    preserve_positive_demand: bool = False,
) -> None:
    if preserve_positive_demand:
        conn.execute(
            """
            INSERT INTO warehouse_sku_stock
            (warehouse_code, sku_id, on_hand, in_transit, safety_stock, avg_wk_demand, min_shelf_life_days, total_shelf_life_days)
            VALUES (?,?,?,?,?,?,?,?)
            ON CONFLICT(warehouse_code, sku_id) DO UPDATE SET
                on_hand = excluded.on_hand,
                in_transit = excluded.in_transit,
                safety_stock = excluded.safety_stock,
                avg_wk_demand = CASE WHEN excluded.avg_wk_demand > 0 THEN excluded.avg_wk_demand ELSE warehouse_sku_stock.avg_wk_demand END,
                min_shelf_life_days = CASE WHEN excluded.min_shelf_life_days > 0 THEN excluded.min_shelf_life_days ELSE warehouse_sku_stock.min_shelf_life_days END,
                total_shelf_life_days = CASE WHEN excluded.total_shelf_life_days > 0 THEN excluded.total_shelf_life_days ELSE warehouse_sku_stock.total_shelf_life_days END
            """,
            (
                str(warehouse_code),
                str(sku_id),
                float(on_hand),
                float(in_transit),
                float(safety_stock),
                float(avg_wk_demand),
                int(min_shelf_life_days),
                int(total_shelf_life_days),
            ),
        )
    else:
        conn.execute(
            """
            INSERT INTO warehouse_sku_stock
            (warehouse_code, sku_id, on_hand, in_transit, safety_stock, avg_wk_demand, min_shelf_life_days, total_shelf_life_days)
            VALUES (?,?,?,?,?,?,?,?)
            ON CONFLICT(warehouse_code, sku_id) DO UPDATE SET
                on_hand = excluded.on_hand,
                in_transit = excluded.in_transit,
                safety_stock = excluded.safety_stock,
                avg_wk_demand = excluded.avg_wk_demand,
                min_shelf_life_days = excluded.min_shelf_life_days,
                total_shelf_life_days = excluded.total_shelf_life_days
            """,
            (
                str(warehouse_code),
                str(sku_id),
                float(on_hand),
                float(in_transit),
                float(safety_stock),
                float(avg_wk_demand),
                int(min_shelf_life_days),
                int(total_shelf_life_days),
            ),
        )


def set_warehouse_on_hand(
    conn: sqlite3.Connection,
    warehouse_code: str,
    sku_id: str,
    on_hand: float,
) -> int:
    cur = conn.execute(
        "UPDATE warehouse_sku_stock SET on_hand = ? WHERE warehouse_code = ? AND sku_id = ?",
        (float(on_hand), str(warehouse_code), str(sku_id)),
    )
    return int(cur.rowcount or 0)


def add_warehouse_on_hand(
    conn: sqlite3.Connection,
    warehouse_code: str,
    sku_id: str,
    delta_qty: float,
    *,
    min_total_shelf_life_days: int | None = None,
) -> int:
    if min_total_shelf_life_days is not None:
        cur = conn.execute(
            "UPDATE warehouse_sku_stock SET on_hand = ROUND(on_hand + ?, 2), total_shelf_life_days = MAX(total_shelf_life_days, ?) WHERE warehouse_code = ? AND sku_id = ?",
            (round(float(delta_qty), 2), int(min_total_shelf_life_days), str(warehouse_code), str(sku_id)),
        )
    else:
        cur = conn.execute(
            "UPDATE warehouse_sku_stock SET on_hand = on_hand + ? WHERE sku_id = ? AND warehouse_code = ?",
            (float(delta_qty), str(sku_id), str(warehouse_code)),
        )
    return int(cur.rowcount or 0)


def subtract_warehouse_on_hand(
    conn: sqlite3.Connection,
    warehouse_code: str,
    sku_id: str,
    delta_qty: float,
    *,
    clamp_zero: bool = True,
) -> int:
    if clamp_zero:
        cur = conn.execute(
            "UPDATE warehouse_sku_stock SET on_hand = MAX(0, ROUND(COALESCE(on_hand, 0) - ?, 2)) WHERE warehouse_code = ? AND sku_id = ?",
            (round(float(delta_qty), 2), str(warehouse_code), str(sku_id)),
        )
    else:
        cur = conn.execute(
            "UPDATE warehouse_sku_stock SET on_hand = on_hand - ? WHERE sku_id = ? AND warehouse_code = ?",
            (float(delta_qty), str(sku_id), str(warehouse_code)),
        )
    return int(cur.rowcount or 0)


def add_warehouse_in_transit(
    conn: sqlite3.Connection,
    warehouse_code: str,
    sku_id: str,
    delta_qty: float,
) -> int:
    cur = conn.execute(
        "UPDATE warehouse_sku_stock SET in_transit = COALESCE(in_transit, 0) + ? WHERE warehouse_code = ? AND sku_id = ?",
        (float(delta_qty), str(warehouse_code), str(sku_id)),
    )
    return int(cur.rowcount or 0)


def receive_warehouse_in_transit(
    conn: sqlite3.Connection,
    warehouse_code: str,
    sku_id: str,
    qty: float,
    *,
    has_in_transit_col: bool = True,
) -> int:
    if has_in_transit_col:
        cur = conn.execute(
            "UPDATE warehouse_sku_stock SET in_transit = MAX(0, COALESCE(in_transit, 0) - ?), on_hand = on_hand + ? WHERE sku_id = ? AND warehouse_code = ?",
            (float(qty), float(qty), str(sku_id), str(warehouse_code)),
        )
    else:
        cur = conn.execute(
            "UPDATE warehouse_sku_stock SET on_hand = on_hand + ? WHERE sku_id = ? AND warehouse_code = ?",
            (float(qty), str(sku_id), str(warehouse_code)),
        )
    return int(cur.rowcount or 0)


def set_warehouse_safety_stock(
    conn: sqlite3.Connection,
    warehouse_code: str,
    sku_id: str,
    safety_stock: float,
) -> int:
    cur = conn.execute(
        "UPDATE warehouse_sku_stock SET safety_stock = ? WHERE warehouse_code = ? AND sku_id = ?",
        (float(safety_stock), str(warehouse_code), str(sku_id)),
    )
    return int(cur.rowcount or 0)


# ── 3. finished_goods_inventory ──────────────────────────────────────────────


def insert_fg_cold_start_if_missing(
    conn: sqlite3.Connection,
    *,
    sku_id: str,
    sku_name: str,
    safety_stock: float,
    avg_wk_demand: float,
) -> None:
    conn.execute(
        """
        INSERT INTO finished_goods_inventory
        (sku_id, sku_name, on_hand, in_transit, safety_stock, avg_wk_demand, coverage_weeks, status, notes)
        VALUES (?,?,0,0,?,?,0.0,'新品冷启动','新品首次排产自动建账')
        ON CONFLICT(sku_id) DO NOTHING
        """,
        (str(sku_id), str(sku_name), float(safety_stock), float(avg_wk_demand)),
    )


def upsert_fg_inventory(
    conn: sqlite3.Connection,
    *,
    sku_id: str,
    sku_name: str,
    on_hand: float,
    in_transit: float,
    safety_stock: float,
    avg_wk_demand: float,
    coverage_weeks: float,
    status: str,
) -> None:
    conn.execute(
        """
        INSERT INTO finished_goods_inventory (sku_id, sku_name, on_hand, in_transit, safety_stock, avg_wk_demand, coverage_weeks, status)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(sku_id) DO UPDATE SET
            on_hand = excluded.on_hand,
            in_transit = excluded.in_transit,
            safety_stock = CASE WHEN excluded.safety_stock > 0 THEN excluded.safety_stock ELSE finished_goods_inventory.safety_stock END,
            avg_wk_demand = CASE WHEN excluded.avg_wk_demand > 0 THEN excluded.avg_wk_demand ELSE finished_goods_inventory.avg_wk_demand END,
            coverage_weeks = CASE WHEN excluded.avg_wk_demand > 0 THEN excluded.coverage_weeks ELSE finished_goods_inventory.coverage_weeks END,
            status = excluded.status
        """,
        (
            str(sku_id),
            str(sku_name),
            float(on_hand),
            float(in_transit),
            float(safety_stock),
            float(avg_wk_demand),
            float(coverage_weeks),
            str(status),
        ),
    )


def set_fg_on_hand(conn: sqlite3.Connection, sku_id: str, on_hand: float) -> int:
    cur = conn.execute(
        "UPDATE finished_goods_inventory SET on_hand = ? WHERE sku_id = ?",
        (float(on_hand), str(sku_id)),
    )
    return int(cur.rowcount or 0)


def add_fg_on_hand(conn: sqlite3.Connection, sku_id: str, delta_qty: float) -> int:
    cur = conn.execute(
        "UPDATE finished_goods_inventory SET on_hand = ROUND(COALESCE(on_hand, 0) + ?, 2) WHERE sku_id = ?",
        (round(float(delta_qty), 2), str(sku_id)),
    )
    return int(cur.rowcount or 0)


def subtract_fg_on_hand(conn: sqlite3.Connection, sku_id: str, delta_qty: float) -> int:
    cur = conn.execute(
        "UPDATE finished_goods_inventory SET on_hand = MAX(0, ROUND(on_hand - ?, 2)) WHERE sku_id = ?",
        (round(float(delta_qty), 2), str(sku_id)),
    )
    return int(cur.rowcount or 0)


def set_fg_safety_stock(conn: sqlite3.Connection, sku_id: str, safety_stock: float) -> int:
    cur = conn.execute(
        "UPDATE finished_goods_inventory SET safety_stock = ? WHERE sku_id = ?",
        (float(safety_stock), str(sku_id)),
    )
    return int(cur.rowcount or 0)


# ── 4. inventory_lots (Wave 10) ──────────────────────────────────────────────


def insert_inventory_lot_filtered(conn: sqlite3.Connection, row: Mapping[str, Any]) -> bool:
    """按表实际列交集插入 inventory_lots（兼容渐进迁移列）。"""
    lot_cols = _table_columns(conn, "inventory_lots")
    if not {"lot_id", "qty", "qc_status"}.issubset(lot_cols):
        return False
    ins_cols = [k for k in row.keys() if k in lot_cols]
    if not ins_cols:
        return False
    ph = ", ".join("?" for _ in ins_cols)
    conn.execute(
        f"INSERT INTO inventory_lots ({', '.join(ins_cols)}) VALUES ({ph})",
        tuple(row[k] for k in ins_cols),
    )
    return True


def insert_inventory_lots_ignore(
    conn: sqlite3.Connection,
    rows: list[tuple[Any, ...]],
) -> int:
    if not rows:
        return 0
    conn.executemany(
        """
        INSERT INTO inventory_lots
        (lot_id, sku_id, warehouse_code, lot_no, mfg_date, expire_date, qty, qc_status, release_available_at, source_mo, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT DO NOTHING
        """,
        rows,
    )
    return len(rows)


def mark_inventory_lots_demo_seed(conn: sqlite3.Connection, lot_ids: list[Any]) -> None:
    if not lot_ids:
        return
    ph = ",".join("?" for _ in lot_ids)
    conn.execute(f"UPDATE inventory_lots SET data_source = 'demo_seed' WHERE lot_id IN ({ph})", lot_ids)


def release_inventory_lot(
    conn: sqlite3.Connection,
    lot_id: str,
    *,
    release_available_at: str,
    updated_at: str,
) -> int:
    cur = conn.execute(
        "UPDATE inventory_lots SET qc_status = 'released', release_available_at = ?, updated_at = ? WHERE lot_id = ?",
        (str(release_available_at), str(updated_at), str(lot_id)),
    )
    return int(cur.rowcount or 0)


def adjust_inventory_lot_qty(
    conn: sqlite3.Connection,
    lot_id: str,
    delta_qty: float,
    *,
    updated_at: str,
    clamp_zero: bool = True,
) -> int:
    if clamp_zero:
        cur = conn.execute(
            "UPDATE inventory_lots SET qty = ROUND(MAX(0.0, COALESCE(qty, 0.0) + ?), 1), updated_at = ? WHERE lot_id = ?",
            (round(float(delta_qty), 1), str(updated_at), str(lot_id)),
        )
    else:
        cur = conn.execute(
            "UPDATE inventory_lots SET qty = ROUND(COALESCE(qty, 0.0) + ?, 1), updated_at = ? WHERE lot_id = ?",
            (round(float(delta_qty), 1), str(updated_at), str(lot_id)),
        )
    return int(cur.rowcount or 0)


def sync_fg_totals_from_warehouse(conn: sqlite3.Connection) -> int:
    """#135 SSOT 单向汇总 warehouse_sku_stock -> finished_goods_inventory。"""
    agg_rows = conn.execute(
        """
        SELECT sku_id,
               ROUND(SUM(COALESCE(on_hand, 0.0)), 1) AS oh,
               ROUND(SUM(COALESCE(in_transit, 0.0)), 1) AS it,
               ROUND(SUM(COALESCE(safety_stock, 0.0)), 1) AS ss
        FROM warehouse_sku_stock
        GROUP BY sku_id
        """
    ).fetchall()
    updated = 0
    for ar in agg_rows:
        cur = conn.execute(
            """
            UPDATE finished_goods_inventory
            SET on_hand = ?, in_transit = ?, safety_stock = ?
            WHERE sku_id = ?
            """,
            (float(ar["oh"] or 0.0), float(ar["it"] or 0.0), float(ar["ss"] or 0.0), str(ar["sku_id"])),
        )
        if int(cur.rowcount or 0) > 0:
            updated += 1
    return updated


# ── 5. finished_goods_batches (Wave 10) ──────────────────────────────────────


def insert_fg_batch(
    conn: sqlite3.Connection,
    row: Mapping[str, Any],
    *,
    ignore_conflict: bool = False,
) -> None:
    cols = (
        "batch_no", "sku_id", "sku_name", "mo_id", "line_code", "warehouse_code",
        "production_date", "expiry_date", "total_shelf_life_days", "qty", "remaining_qty",
        "status", "qa_release_at", "qa_checked_at", "created_at", "updated_at",
    )
    ph = ", ".join("?" for _ in cols)
    suffix = " ON CONFLICT DO NOTHING" if ignore_conflict else ""
    conn.execute(
        f"INSERT INTO finished_goods_batches ({', '.join(cols)}) VALUES ({ph}){suffix}",
        tuple(row[c] for c in cols),
    )


def upsert_fg_batch(conn: sqlite3.Connection, row: Mapping[str, Any]) -> None:
    cols = (
        "batch_no", "sku_id", "sku_name", "mo_id", "line_code", "warehouse_code",
        "production_date", "expiry_date", "total_shelf_life_days", "qty", "remaining_qty",
        "status", "qa_release_at", "qa_checked_at", "created_at", "updated_at",
    )
    ph = ", ".join("?" for _ in cols)
    conn.execute(
        f"""
        INSERT INTO finished_goods_batches ({', '.join(cols)})
        VALUES ({ph})
        ON CONFLICT(batch_no) DO UPDATE SET
            remaining_qty=excluded.remaining_qty,
            status=excluded.status,
            qa_release_at=excluded.qa_release_at,
            qa_checked_at=excluded.qa_checked_at,
            updated_at=excluded.updated_at
        """,
        tuple(row[c] for c in cols),
    )


def update_fg_batch_qa(
    conn: sqlite3.Connection,
    batch_no: str,
    *,
    status: str,
    remaining_qty: float,
    qa_checked_at: str,
    updated_at: str,
) -> int:
    cur = conn.execute(
        "UPDATE finished_goods_batches SET status = ?, remaining_qty = ?, qa_checked_at = ?, updated_at = ? WHERE batch_no = ?",
        (str(status), float(remaining_qty), str(qa_checked_at), str(updated_at), str(batch_no)),
    )
    return int(cur.rowcount or 0)


def update_fg_batch_remaining(
    conn: sqlite3.Connection,
    batch_no: str,
    *,
    remaining_qty: float,
    status: str,
    updated_at: str,
) -> int:
    cur = conn.execute(
        "UPDATE finished_goods_batches SET remaining_qty = ?, status = ?, updated_at = ? WHERE batch_no = ?",
        (float(remaining_qty), str(status), str(updated_at), str(batch_no)),
    )
    return int(cur.rowcount or 0)


# ── 6. drp_transit_orders (Wave 10) ──────────────────────────────────────────


def insert_drp_transit_order(conn: sqlite3.Connection, row: Mapping[str, Any]) -> None:
    cols = (
        "transit_id", "proposal_id", "route_id", "sku_id", "sku_name",
        "from_warehouse_code", "to_warehouse_code", "qty", "transit_days",
        "ship_date", "eta_date", "status", "freight_yuan", "actor", "created_at",
    )
    ph = ", ".join("?" for _ in cols)
    conn.execute(
        f"INSERT INTO drp_transit_orders ({', '.join(cols)}) VALUES ({ph})",
        tuple(row[c] for c in cols),
    )


def upsert_drp_transit_order(conn: sqlite3.Connection, row: Mapping[str, Any]) -> None:
    cols = (
        "transit_id", "proposal_id", "route_id", "sku_id", "sku_name",
        "from_warehouse_code", "to_warehouse_code", "qty", "transit_days",
        "ship_date", "eta_date", "status", "freight_yuan", "actor", "created_at",
    )
    ph = ", ".join("?" for _ in cols)
    upd = ", ".join(f"{c}=excluded.{c}" for c in cols if c != "transit_id")
    conn.execute(
        f"INSERT INTO drp_transit_orders ({', '.join(cols)}) VALUES ({ph}) ON CONFLICT(transit_id) DO UPDATE SET {upd}",
        tuple(row[c] for c in cols),
    )


def mark_drp_transit_received(
    conn: sqlite3.Connection,
    transit_id: str,
    *,
    received_at: str,
    received_by: str,
) -> int:
    cur = conn.execute(
        "UPDATE drp_transit_orders SET status = 'received', received_at = ?, received_by = ? WHERE transit_id = ?",
        (str(received_at), str(received_by), str(transit_id)),
    )
    return int(cur.rowcount or 0)


# ── 7. safety_stock_schedules (Wave 10) ──────────────────────────────────────


def delete_expired_manual_ss_schedules(conn: sqlite3.Connection, as_of_str: str) -> int:
    cur = conn.execute(
        "DELETE FROM safety_stock_schedules WHERE source = 'manual' AND expires_at != '' AND expires_at < ?",
        (str(as_of_str),),
    )
    return int(cur.rowcount or 0)


def replace_model_ss_schedules(
    conn: sqlite3.Connection,
    *,
    factory: str,
    rows: list[tuple[Any, ...]],
) -> int:
    fac = str(factory or "all")
    if fac == "all":
        conn.execute("DELETE FROM safety_stock_schedules WHERE source = 'model'")
    else:
        conn.execute(
            "DELETE FROM safety_stock_schedules WHERE source = 'model' AND sku_id IN (SELECT sku_id FROM skus WHERE factory_code = ?)",
            (fac,),
        )
    if rows:
        conn.executemany(
            """
            INSERT INTO safety_stock_schedules
            (sku_id, warehouse_code, safety_stock_qty, red_min_qty, yellow_reorder_qty, green_max_qty,
             effective_from, effective_to, source, calc_json, expires_at, reason, actor, created_at)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            rows,
        )
    return len(rows)


def replace_manual_ss_schedule(
    conn: sqlite3.Connection,
    *,
    sku_id: str,
    warehouse_code: str,
    safety_stock_qty: float,
    red_min_qty: float,
    yellow_reorder_qty: float,
    green_max_qty: float,
    effective_from: str,
    effective_to: str,
    calc_json: str,
    expires_at: str,
    reason: str,
    actor: str,
    created_at: str,
) -> None:
    conn.execute(
        "DELETE FROM safety_stock_schedules WHERE sku_id = ? AND warehouse_code = ? AND source = 'manual'",
        (str(sku_id), str(warehouse_code)),
    )
    conn.execute(
        """
        INSERT INTO safety_stock_schedules
        (sku_id, warehouse_code, safety_stock_qty, red_min_qty, yellow_reorder_qty, green_max_qty,
         effective_from, effective_to, source, calc_json, expires_at, reason, actor, created_at)
        VALUES (?,?,?,?,?,?,?,?, 'manual', ?, ?, ?, ?, ?)
        """,
        (
            str(sku_id), str(warehouse_code), float(safety_stock_qty), float(red_min_qty),
            float(yellow_reorder_qty), float(green_max_qty), str(effective_from), str(effective_to),
            str(calc_json), str(expires_at), str(reason), str(actor), str(created_at),
        ),
    )


def insert_ss_schedule_simple(
    conn: sqlite3.Connection,
    *,
    sku_id: str,
    warehouse_code: str,
    safety_stock_qty: float,
    effective_from: str,
    effective_to: str,
    reason: str,
    actor: str,
    created_at: str,
) -> None:
    conn.execute(
        "INSERT INTO safety_stock_schedules (sku_id, warehouse_code, safety_stock_qty, effective_from, effective_to, reason, actor, created_at) VALUES (?,?,?,?,?,?,?,?)",
        (
            str(sku_id), str(warehouse_code), float(safety_stock_qty),
            str(effective_from), str(effective_to), str(reason), str(actor), str(created_at),
        ),
    )


# ── 8. warehouses (Wave 10) ──────────────────────────────────────────────────


def upsert_warehouse(
    conn: sqlite3.Connection,
    *,
    warehouse_code: str,
    warehouse_name: str,
    role: str,
    region: str,
    capacity_cases: float,
    freight_per_truck: float,
    cases_per_truck: float,
    is_active: int = 1,
) -> None:
    conn.execute(
        """
        INSERT INTO warehouses (warehouse_code, warehouse_name, role, region, capacity_cases, freight_per_truck, cases_per_truck, is_active)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(warehouse_code) DO UPDATE SET
            warehouse_name = excluded.warehouse_name,
            role = excluded.role,
            region = excluded.region,
            capacity_cases = excluded.capacity_cases,
            freight_per_truck = excluded.freight_per_truck,
            cases_per_truck = excluded.cases_per_truck,
            is_active = excluded.is_active
        """,
        (
            str(warehouse_code), str(warehouse_name), str(role), str(region),
            float(capacity_cases), float(freight_per_truck), float(cases_per_truck), int(is_active),
        ),
    )


def insert_warehouse(
    conn: sqlite3.Connection,
    *,
    warehouse_code: str,
    warehouse_name: str,
    role: str,
    region: str,
    capacity_cases: float,
    freight_per_truck: float,
    cases_per_truck: float,
    is_active: int = 1,
) -> None:
    conn.execute(
        """
        INSERT INTO warehouses
        (warehouse_code, warehouse_name, role, region, capacity_cases, freight_per_truck, cases_per_truck, is_active)
        VALUES (?,?,?,?,?,?,?,?)
        """,
        (
            str(warehouse_code), str(warehouse_name), str(role), str(region),
            float(capacity_cases), float(freight_per_truck), float(cases_per_truck), int(is_active),
        ),
    )


def update_warehouse_capacity(conn: sqlite3.Connection, warehouse_code: str, capacity_cases: float) -> int:
    cur = conn.execute(
        "UPDATE warehouses SET capacity_cases = ? WHERE warehouse_code = ?",
        (float(capacity_cases), str(warehouse_code)),
    )
    return int(cur.rowcount or 0)


def delete_warehouse(conn: sqlite3.Connection, warehouse_code: str) -> int:
    cur = conn.execute("DELETE FROM warehouses WHERE warehouse_code = ?", (str(warehouse_code),))
    return int(cur.rowcount or 0)


# ── 9. customer_shelf_life_rules (Wave 10) ───────────────────────────────────


def insert_customer_shelf_life_rule_ignore(
    conn: sqlite3.Connection,
    *,
    rule_id: str,
    customer_name: str,
    channel: str,
    min_accept_pct: float,
    qa_hold_hours: float,
    priority: int,
    notes: str,
    updated_at: str,
) -> None:
    conn.execute(
        "INSERT INTO customer_shelf_life_rules (rule_id, customer_name, channel, min_accept_pct, qa_hold_hours, priority, notes, updated_at) "
        "VALUES (?,?,?,?,?,?,?,?) ON CONFLICT DO NOTHING",
        (str(rule_id), str(customer_name), str(channel), float(min_accept_pct), float(qa_hold_hours), int(priority), str(notes), str(updated_at)),
    )


def upsert_customer_shelf_life_rule(
    conn: sqlite3.Connection,
    *,
    rule_id: str,
    customer_name: str,
    channel: str,
    min_accept_pct: float,
    qa_hold_hours: float,
    priority: int,
    notes: str,
    updated_at: str,
) -> None:
    conn.execute(
        """
        INSERT INTO customer_shelf_life_rules
        (rule_id, customer_name, channel, min_accept_pct, qa_hold_hours, priority, notes, updated_at)
        VALUES (?,?,?,?,?,?,?,?)
        ON CONFLICT(rule_id) DO UPDATE SET
            customer_name=excluded.customer_name, channel=excluded.channel,
            min_accept_pct=excluded.min_accept_pct, qa_hold_hours=excluded.qa_hold_hours,
            priority=excluded.priority, notes=excluded.notes, updated_at=excluded.updated_at
        """,
        (str(rule_id), str(customer_name), str(channel), float(min_accept_pct), float(qa_hold_hours), int(priority), str(notes), str(updated_at)),
    )


def delete_customer_shelf_life_rule(conn: sqlite3.Connection, rule_id: str) -> int:
    cur = conn.execute("DELETE FROM customer_shelf_life_rules WHERE rule_id = ?", (str(rule_id),))
    return int(cur.rowcount or 0)


def release_order_soft_pegs(
    conn: sqlite3.Connection,
    *,
    order_id: str = "",
    sku_id: str = "",
    warehouse_code: str = "",
    shipped_qty: float = 0.0,
) -> dict[str, Any]:
    """销售出货后按 order_id 或 FIFO 释放对应的 ATP 软锁定（atp_soft_pegs）。"""
    from backend.app.db.adapter import table_exists

    if not table_exists(conn, "atp_soft_pegs"):
        return {"released_count": 0, "released_qty": 0.0, "peg_ids": []}
    oid = str(order_id or "").strip()
    sid = str(sku_id or "").strip().upper()
    wh = str(warehouse_code or "").strip().upper()
    released_ids: list[str] = []
    released_qty = 0.0
    if oid:
        rows = conn.execute(
            "SELECT peg_id, qty FROM atp_soft_pegs WHERE status IN ('reserved','confirmed') AND (note LIKE ? OR customer = ?) ORDER BY created_at ASC",
            (f"%{oid}%", oid),
        ).fetchall()
        for r in rows:
            conn.execute("UPDATE atp_soft_pegs SET status = 'released' WHERE peg_id = ?", (str(r["peg_id"]),))
            released_ids.append(str(r["peg_id"]))
            released_qty += float(r["qty"] or 0.0)
    if not released_ids and sid and shipped_qty > 0:
        remain = float(shipped_qty)
        sql = "SELECT peg_id, qty FROM atp_soft_pegs WHERE status IN ('reserved','confirmed') AND sku_id = ?"
        params: list[Any] = [sid]
        if wh:
            sql += " AND (warehouse_code = '' OR warehouse_code = ?)"
            params.append(wh)
        sql += " ORDER BY created_at ASC"
        for r in conn.execute(sql, tuple(params)).fetchall():
            if remain <= 1e-6:
                break
            pq = float(r["qty"] or 0.0)
            if pq <= remain + 1e-6:
                conn.execute("UPDATE atp_soft_pegs SET status = 'released' WHERE peg_id = ?", (str(r["peg_id"]),))
                released_ids.append(str(r["peg_id"]))
                released_qty += pq
                remain -= pq
            else:
                conn.execute("UPDATE atp_soft_pegs SET qty = ? WHERE peg_id = ?", (round(pq - remain, 2), str(r["peg_id"])))
                released_ids.append(str(r["peg_id"]))
                released_qty += remain
                remain = 0.0
    return {"released_count": len(released_ids), "released_qty": round(released_qty, 2), "peg_ids": released_ids}


def rebind_lot_source_mo(conn: sqlite3.Connection, old_mo_id: str, new_mo_id: str) -> int:
    cur = conn.execute(
        "UPDATE inventory_lots SET source_mo = ? WHERE source_mo = ?",
        (str(new_mo_id), str(old_mo_id)),
    )
    return int(cur.rowcount or 0)


# ─────────────────────────────────────────────────────────────────────────────
# SCM v2 CQRS 只读查询（P1-2）：库存/批次/在途读 Doris；PG 仅保留软锁定事务
# ─────────────────────────────────────────────────────────────────────────────

def list_inventory_available_warehouse(
    tenant_id: str,
    *,
    warehouse_code: str | None = None,
    item_code: str | None = None,
    item_type: str | None = None,
    snapshot_date: str | None = None,
    limit: int | None = None,
) -> list[dict[str, Any]]:
    from backend.app.db.warehouse_client import get_warehouse_client

    filters: dict[str, Any] = {}
    if warehouse_code:
        filters["warehouse_code"] = warehouse_code
    if item_code:
        filters["item_code"] = item_code
    if item_type:
        filters["item_type"] = item_type
    if snapshot_date:
        filters["snapshot_date"] = snapshot_date
    return get_warehouse_client().table(
        "dws_scm_inventory_available",
        tenant_id,
        filters=filters or None,
        order_by="item_code",
        limit=limit,
    )


def list_inventory_batches_warehouse(
    tenant_id: str,
    *,
    item_code: str | None = None,
    warehouse_code: str | None = None,
    qc_status: str | None = None,
    snapshot_date: str | None = None,
    limit: int | None = None,
) -> list[dict[str, Any]]:
    from backend.app.db.warehouse_client import get_warehouse_client

    filters: dict[str, Any] = {}
    if item_code:
        filters["item_code"] = item_code
    if warehouse_code:
        filters["warehouse_code"] = warehouse_code
    if qc_status:
        filters["qc_status"] = qc_status
    if snapshot_date:
        filters["snapshot_date"] = snapshot_date
    return get_warehouse_client().table(
        "dwd_scm_inventory_batch",
        tenant_id,
        filters=filters or None,
        order_by="item_code",
        limit=limit,
    )


def list_supply_in_transit_warehouse(
    tenant_id: str,
    *,
    item_code: str | None = None,
    target_warehouse_code: str | None = None,
    supply_type: str | None = None,
    eta_from: str | None = None,
    eta_to: str | None = None,
    limit: int | None = None,
) -> list[dict[str, Any]]:
    from backend.app.db.warehouse_client import get_warehouse_client

    filters: dict[str, Any] = {}
    if item_code:
        filters["item_code"] = item_code
    if target_warehouse_code:
        filters["target_warehouse_code"] = target_warehouse_code
    if supply_type:
        filters["supply_type"] = supply_type
    where_parts: list[str] = []
    params: list[Any] = []
    if eta_from:
        where_parts.append("eta_date >= ?")
        params.append(eta_from)
    if eta_to:
        where_parts.append("eta_date <= ?")
        params.append(eta_to)
    return get_warehouse_client().table(
        "dwd_scm_supply_in_transit",
        tenant_id,
        filters=filters or None,
        where=" AND ".join(where_parts) if where_parts else None,
        params=tuple(params) if params else None,
        order_by="eta_date",
        limit=limit,
    )


def get_usable_inventory_qty(
    tenant_id: str, item_code: str, *, snapshot_date: str | None = None
) -> float:
    rows = list_inventory_available_warehouse(
        tenant_id, item_code=item_code, snapshot_date=snapshot_date, limit=10
    )
    return float(sum(float(r.get("usable_available_qty") or 0) for r in rows))
