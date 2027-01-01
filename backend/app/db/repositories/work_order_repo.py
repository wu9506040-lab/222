"""生产工单（work_orders）、工单人工干预（aps_wo_interventions）与报工单（work_order_reports）统一写入仓储。

Wave 3 + Wave 9 限界上下文收口：
- Wave 3 将非 APS 核（sop / consensus / sandbox_engine / simulator / executive_sandbox /
  plan_versions / plan_branch / ingestion / core_loop / execution / alt_bom / aps_smart_batching）
  对 work_orders 表的直接写入收口至单一仓储；
- Wave 9 将 APS 核（aps / aps_closed_loop / aps_enterprise_constraints）剩余的 work_orders、
  aps_wo_interventions 以及 core_loop / execution 的 work_order_reports 写入全部收口，
  彻底清零全库最后一张 3-writer 表。
"""

from __future__ import annotations

import sqlite3
from typing import Any, Mapping, Sequence


def _table_columns(conn: sqlite3.Connection, table_name: str = "work_orders") -> set[str]:
    from backend.app.db.adapter import table_columns

    return set(table_columns(conn, table_name))


def _validate_cols(
    conn: sqlite3.Connection,
    cols: Sequence[str],
    *,
    table_name: str = "work_orders",
) -> list[str]:
    allowed = _table_columns(conn, table_name)
    clean = [str(c) for c in cols]
    invalid = [c for c in clean if c not in allowed]
    if invalid:
        raise ValueError(f"{table_name} 非法列名：{invalid}")
    return clean


# ---------------------------------------------------------------------------
# work_orders
# ---------------------------------------------------------------------------


def reset_legacy_default_overlap(conn: sqlite3.Connection) -> int:
    """将历史上未人工改动的默认 overlap_ratio=0.35 归零为 0.0（Wave 6）。"""
    cols = _table_columns(conn, "work_orders")
    if "overlap_ratio" not in cols:
        return 0
    note_guard = "AND COALESCE(manual_override_note, '') = ''" if "manual_override_note" in cols else ""
    slot_guard = "AND COALESCE(station_slot, 1) = 1" if "station_slot" in cols else ""
    cur = conn.execute(
        f"UPDATE work_orders SET overlap_ratio = 0.0 WHERE ABS(COALESCE(overlap_ratio, 0.0) - 0.35) < 0.001 {note_guard} {slot_guard}"
    )
    return int(cur.rowcount or 0)


def insert_work_order(conn: sqlite3.Connection, row: Mapping[str, Any]) -> None:
    cols = _validate_cols(conn, list(row.keys()))
    if not cols:
        raise ValueError("insert_work_order 不能为空行")
    ph = ", ".join("?" for _ in cols)
    conn.execute(
        f"INSERT INTO work_orders ({', '.join(cols)}) VALUES ({ph})",
        tuple(row[c] for c in cols),
    )


def upsert_work_order(
    conn: sqlite3.Connection,
    row: Mapping[str, Any],
    *,
    conflict_update_cols: Sequence[str] | None = None,
) -> int:
    cols = _validate_cols(conn, list(row.keys()))
    if "mo_id" not in cols:
        raise ValueError("upsert_work_order 必须包含 mo_id")
    upd_cols = (
        _validate_cols(conn, list(conflict_update_cols))
        if conflict_update_cols is not None
        else [c for c in cols if c != "mo_id"]
    )
    ph = ", ".join("?" for _ in cols)
    if upd_cols:
        set_sql = ", ".join(f"{c} = excluded.{c}" for c in upd_cols)
        sql = f"INSERT INTO work_orders ({', '.join(cols)}) VALUES ({ph}) ON CONFLICT(mo_id) DO UPDATE SET {set_sql}"
    else:
        sql = f"INSERT INTO work_orders ({', '.join(cols)}) VALUES ({ph}) ON CONFLICT(mo_id) DO NOTHING"
    cur = conn.execute(sql, tuple(row[c] for c in cols))
    return int(cur.rowcount or 0)


def update_work_order_fields(
    conn: sqlite3.Connection,
    mo_id: str,
    fields: Mapping[str, Any],
    *,
    only_unfrozen: bool = False,
) -> int:
    cols = _validate_cols(conn, list(fields.keys()))
    if not cols:
        return 0
    set_sql = ", ".join(f"{c} = ?" for c in cols)
    where = "mo_id = ? AND is_frozen = 0" if only_unfrozen else "mo_id = ?"
    cur = conn.execute(
        f"UPDATE work_orders SET {set_sql} WHERE {where}",
        tuple(fields[c] for c in cols) + (str(mo_id),),
    )
    return int(cur.rowcount or 0)


def reset_unfrozen_pins(conn: sqlite3.Connection, *, factory: str = "all") -> int:
    """清除指定工厂范围内非冻结工单的手工钉单/锁单/多工位标记。"""
    fac = str(factory or "all")
    cur = conn.execute(
        """
        UPDATE work_orders
        SET pinned_start_date = '',
            pinned_start_hour = NULL,
            is_locked = 0,
            station_slot = 1,
            manual_override_note = ''
        WHERE is_frozen = 0
          AND (? = 'all' OR factory_code = ?)
          AND (COALESCE(pinned_start_date, '') != '' OR pinned_start_hour IS NOT NULL OR COALESCE(is_locked, 0) = 1 OR COALESCE(station_slot, 1) > 1)
        """,
        (fac, fac),
    )
    return int(cur.rowcount or 0)


def apply_ss_borrow_on_work_order(
    conn: sqlite3.Connection,
    mo_id: str,
    *,
    plan_qty: float,
    plan_hours: float,
    borrow_qty: float,
    replenish_date: str,
    manual_override_note: str,
) -> int:
    """累加安全库存借用数量并同步减扣工单计划量与工时。"""
    cur = conn.execute(
        """
        UPDATE work_orders
        SET plan_qty = ?, plan_hours = ?, ss_borrow_qty = COALESCE(ss_borrow_qty, 0) + ?,
            ss_replenish_date = ?, manual_override_note = ?
        WHERE mo_id = ?
        """,
        (
            float(plan_qty),
            float(plan_hours),
            float(borrow_qty),
            str(replenish_date),
            str(manual_override_note),
            str(mo_id),
        ),
    )
    return int(cur.rowcount or 0)


def update_work_order_split_qty(
    conn: sqlite3.Connection,
    mo_id: str,
    *,
    plan_qty: float,
    plan_hours: float,
    original_plan_qty: float,
) -> int:
    cur = conn.execute(
        """
        UPDATE work_orders
        SET plan_qty = ?, plan_hours = ?,
            original_plan_qty = COALESCE(NULLIF(original_plan_qty, 0), ?)
        WHERE mo_id = ?
        """,
        (float(plan_qty), float(plan_hours), float(original_plan_qty), str(mo_id)),
    )
    return int(cur.rowcount or 0)


def update_work_order_stage_and_note(
    conn: sqlite3.Connection,
    mo_id: str,
    *,
    notes: str,
    order_level: int = 2,
    default_stage_label: str = "成品后道装配",
) -> int:
    cur = conn.execute(
        """
        UPDATE work_orders
        SET notes = ?, order_level = ?,
            stage_label = CASE WHEN COALESCE(stage_label,'') = '' THEN ? ELSE stage_label END
        WHERE mo_id = ?
        """,
        (str(notes), int(order_level), str(default_stage_label), str(mo_id)),
    )
    return int(cur.rowcount or 0)


def apply_work_order_execution_report(
    conn: sqlite3.Connection,
    mo_id: str,
    *,
    original_plan_qty: float,
    completed_qty: float,
    scrap_qty: float,
    plan_qty: float,
    remaining_qty: float,
    plan_hours: float,
    exec_status: str,
    pinned_start_date: str,
    notes: str,
) -> int:
    cur = conn.execute(
        """
        UPDATE work_orders
        SET original_plan_qty = ?, completed_qty = ?, scrap_qty = ?, plan_qty = ?, remaining_qty = ?,
            plan_hours = ?, exec_status = ?,
            pinned_start_date = CASE WHEN ? != '' THEN ? ELSE pinned_start_date END,
            notes = ?
        WHERE mo_id = ?
        """,
        (
            float(original_plan_qty),
            float(completed_qty),
            float(scrap_qty),
            float(plan_qty),
            float(remaining_qty),
            float(plan_hours),
            str(exec_status),
            str(pinned_start_date),
            str(pinned_start_date),
            str(notes),
            str(mo_id),
        ),
    )
    return int(cur.rowcount or 0)


def increment_received_qty(conn: sqlite3.Connection, mo_id: str, delta_qty: float) -> int:
    cur = conn.execute(
        "UPDATE work_orders SET received_qty = ROUND(received_qty + ?, 2) WHERE mo_id = ?",
        (round(float(delta_qty), 2), str(mo_id)),
    )
    return int(cur.rowcount or 0)


def scale_unfrozen_work_orders(
    conn: sqlite3.Connection,
    mult: float,
    *,
    category: str | None = None,
) -> int:
    m = float(mult)
    if category:
        cur = conn.execute(
            """
            UPDATE work_orders
            SET plan_qty = ROUND(plan_qty * ?, 1), plan_hours = ROUND(plan_hours * ?, 2)
            WHERE is_frozen = 0 AND sku_id IN (SELECT sku_id FROM skus WHERE category = ?)
            """,
            (m, m, str(category)),
        )
    else:
        cur = conn.execute(
            "UPDATE work_orders SET plan_qty = ROUND(plan_qty * ?, 1), plan_hours = ROUND(plan_hours * ?, 2) WHERE is_frozen = 0",
            (m, m),
        )
    return int(cur.rowcount or 0)


def scale_work_order_qty_hours(conn: sqlite3.Connection, mo_id: str, ratio: float) -> int:
    r = float(ratio)
    cur = conn.execute(
        "UPDATE work_orders SET plan_qty = ROUND(plan_qty * ?, 1), plan_hours = ROUND(plan_hours * ?, 2) WHERE mo_id = ?",
        (r, r, str(mo_id)),
    )
    return int(cur.rowcount or 0)


def mark_unfrozen_shortage_by_sku(
    conn: sqlite3.Connection,
    sku_id: str,
    shortage_detail: str,
) -> int:
    cur = conn.execute(
        "UPDATE work_orders SET kitting_status = '缺料', shortage_detail = ? WHERE sku_id = ? AND is_frozen = 0",
        (str(shortage_detail), str(sku_id)),
    )
    return int(cur.rowcount or 0)


def delete_work_order(conn: sqlite3.Connection, mo_id: str) -> int:
    cur = conn.execute("DELETE FROM work_orders WHERE mo_id = ?", (str(mo_id),))
    return int(cur.rowcount or 0)


def delete_work_order_tree(conn: sqlite3.Connection, mo_id: str) -> int:
    """删除指定工单及其全部派生子单（mo_id-%）。"""
    mid = str(mo_id)
    cur = conn.execute("DELETE FROM work_orders WHERE mo_id = ? OR mo_id LIKE ?", (mid, f"{mid}-%"))
    return int(cur.rowcount or 0)


def delete_unfrozen_by_sku(conn: sqlite3.Connection, sku_id: str) -> int:
    cur = conn.execute("DELETE FROM work_orders WHERE sku_id = ? AND is_frozen = 0", (str(sku_id),))
    return int(cur.rowcount or 0)


def restore_work_orders_snapshot(
    conn: sqlite3.Connection,
    rows: Sequence[Mapping[str, Any]],
) -> int:
    """以快照行全列为准原子还原 work_orders（保留现有列交集）。"""
    existing_ids = {str(r[0]) for r in conn.execute("SELECT mo_id FROM work_orders").fetchall()}
    target_ids = {str(w["mo_id"]) for w in rows if w.get("mo_id")}
    for del_id in existing_ids - target_ids:
        delete_work_order(conn, del_id)

    present_cols = _table_columns(conn)
    restored = 0
    for w in rows:
        mid = str(w["mo_id"])
        filtered = {c: w[c] for c in w.keys() if c in present_cols}
        if mid in existing_ids:
            upd = {c: v for c, v in filtered.items() if c != "mo_id"}
            if upd:
                update_work_order_fields(conn, mid, upd)
        else:
            insert_work_order(conn, filtered)
        restored += 1
    return restored


# ---------------------------------------------------------------------------
# aps_wo_interventions
# ---------------------------------------------------------------------------


def upsert_wo_intervention(
    conn: sqlite3.Connection,
    row: Mapping[str, Any],
    *,
    conflict_update_cols: Sequence[str] | None = None,
) -> int:
    cols = _validate_cols(conn, list(row.keys()), table_name="aps_wo_interventions")
    if "mo_id" not in cols:
        raise ValueError("upsert_wo_intervention 必须包含 mo_id")
    upd_cols = (
        _validate_cols(conn, list(conflict_update_cols), table_name="aps_wo_interventions")
        if conflict_update_cols is not None
        else [c for c in cols if c != "mo_id"]
    )
    ph = ", ".join("?" for _ in cols)
    if upd_cols:
        set_sql = ", ".join(f"{c} = excluded.{c}" for c in upd_cols)
        sql = (
            f"INSERT INTO aps_wo_interventions ({', '.join(cols)}) VALUES ({ph}) "
            f"ON CONFLICT(mo_id) DO UPDATE SET {set_sql}"
        )
    else:
        sql = (
            f"INSERT INTO aps_wo_interventions ({', '.join(cols)}) VALUES ({ph}) "
            "ON CONFLICT(mo_id) DO NOTHING"
        )
    cur = conn.execute(sql, tuple(row[c] for c in cols))
    return int(cur.rowcount or 0)


def delete_wo_intervention(conn: sqlite3.Connection, mo_id: str) -> int:
    cur = conn.execute("DELETE FROM aps_wo_interventions WHERE mo_id = ?", (str(mo_id),))
    return int(cur.rowcount or 0)


def delete_wo_intervention_tree(conn: sqlite3.Connection, mo_id: str) -> int:
    mid = str(mo_id)
    cur = conn.execute(
        "DELETE FROM aps_wo_interventions WHERE mo_id = ? OR mo_id LIKE ?",
        (mid, f"{mid}-%"),
    )
    return int(cur.rowcount or 0)


# ---------------------------------------------------------------------------
# work_order_reports
# ---------------------------------------------------------------------------


def upsert_work_order_report(
    conn: sqlite3.Connection,
    row: Mapping[str, Any],
    *,
    conflict_update_cols: Sequence[str] | None = None,
) -> int:
    cols = _validate_cols(conn, list(row.keys()), table_name="work_order_reports")
    if "mo_id" not in cols:
        raise ValueError("upsert_work_order_report 必须包含 mo_id")
    upd_cols = (
        _validate_cols(conn, list(conflict_update_cols), table_name="work_order_reports")
        if conflict_update_cols is not None
        else [c for c in cols if c != "mo_id"]
    )
    ph = ", ".join("?" for _ in cols)
    if upd_cols:
        set_sql = ", ".join(f"{c} = excluded.{c}" for c in upd_cols)
        sql = (
            f"INSERT INTO work_order_reports ({', '.join(cols)}) VALUES ({ph}) "
            f"ON CONFLICT(mo_id) DO UPDATE SET {set_sql}"
        )
    else:
        sql = (
            f"INSERT INTO work_order_reports ({', '.join(cols)}) VALUES ({ph}) "
            "ON CONFLICT(mo_id) DO NOTHING"
        )
    cur = conn.execute(sql, tuple(row[c] for c in cols))
    return int(cur.rowcount or 0)


def rebind_report_mo(conn: sqlite3.Connection, old_mo_id: str, new_mo_id: str) -> int:
    cur = conn.execute(
        "UPDATE work_order_reports SET mo_id = ? WHERE mo_id = ?",
        (str(new_mo_id), str(old_mo_id)),
    )
    return int(cur.rowcount or 0)

def rebind_sales_order_linked_mo(conn: sqlite3.Connection, keep_mo: str, drop_mo: str) -> int:
    cur = conn.execute("UPDATE sales_orders SET linked_mo = ? WHERE linked_mo = ?", (keep_mo, drop_mo))
    return int(cur.rowcount or 0)

def clear_active_aps_cache(conn: sqlite3.Connection) -> None:
    conn.execute("DELETE FROM active_aps_meta")
    conn.execute("DELETE FROM active_aps_schedule")


# ─────────────────────────────────────────────────────────────────────────────
# SCM v2 CQRS 只读查询（P1-2）：销售订单事实读 Doris；排程工单/工单包写保留 PG
# ─────────────────────────────────────────────────────────────────────────────

def list_sales_orders_warehouse(
    tenant_id: str,
    *,
    factory_code: str | None = None,
    item_code: str | None = None,
    customer_code: str | None = None,
    order_status: str | None = None,
    due_from: str | None = None,
    due_to: str | None = None,
    limit: int | None = None,
) -> list[dict[str, Any]]:
    from backend.app.db.warehouse_client import get_warehouse_client

    filters: dict[str, Any] = {}
    if factory_code:
        filters["factory_code"] = factory_code
    if item_code:
        filters["item_code"] = item_code
    if customer_code:
        filters["customer_code"] = customer_code
    if order_status:
        filters["order_status"] = order_status
    where_parts: list[str] = []
    params: list[Any] = []
    if due_from:
        where_parts.append("due_date >= ?")
        params.append(due_from)
    if due_to:
        where_parts.append("due_date <= ?")
        params.append(due_to)
    return get_warehouse_client().table(
        "dwd_scm_sales_order",
        tenant_id,
        filters=filters or None,
        where=" AND ".join(where_parts) if where_parts else None,
        params=tuple(params) if params else None,
        order_by="due_date",
        limit=limit,
    )


def list_open_sales_orders_warehouse(
    tenant_id: str,
    *,
    factory_code: str | None = None,
    item_code: str | None = None,
    due_to: str | None = None,
    limit: int | None = None,
) -> list[dict[str, Any]]:
    from backend.app.db.warehouse_client import get_warehouse_client

    filters: dict[str, Any] = {}
    if factory_code:
        filters["factory_code"] = factory_code
    if item_code:
        filters["item_code"] = item_code
    where_parts = ["order_status IN ('OPEN', 'PARTIAL')", "open_qty > ?"]
    params: list[Any] = [0]
    if due_to:
        where_parts.append("due_date <= ?")
        params.append(due_to)
    return get_warehouse_client().table(
        "dwd_scm_sales_order",
        tenant_id,
        filters=filters or None,
        where=" AND ".join(where_parts),
        params=tuple(params),
        order_by="due_date",
        limit=limit,
    )


def get_sales_order_warehouse(
    tenant_id: str, order_no: str, *, order_line_no: int | None = None
) -> list[dict[str, Any]]:
    rows = list_sales_orders_warehouse(tenant_id, limit=5000)
    out = [r for r in rows if str(r.get("order_no")) == str(order_no)]
    if order_line_no is not None:
        out = [r for r in out if int(r.get("order_line_no") or 0) == int(order_line_no)]
    return out
