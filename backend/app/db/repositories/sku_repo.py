"""SKU 主数据表（skus）唯一写入仓储。

Wave 6 限界上下文收口：
消除全部业务服务对 skus 主数据表的散落直写，
提供带列名白名单校验、新品建档、导入幂等合并与单价/成本/毛利率更新的统一仓储入口。
"""

from __future__ import annotations

import sqlite3
from typing import Any, Mapping


def _table_columns(conn: sqlite3.Connection, table: str) -> set[str]:
    from backend.app.db.adapter import table_columns

    return set(table_columns(conn, table))


def insert_new_product_sku(
    conn: sqlite3.Connection,
    *,
    sku_id: str,
    sku_name: str,
    brand: str,
    category: str,
    main_channel: str,
    main_line: str,
    factory_code: str,
    unit: str,
    shelf_life_days: int | None,
    launch_date: str,
    owner: str,
    notes: str,
    second_channel: str = "",
    main_channel_share: float = 1.0,
    demand_class: str = "新品",
    status: str = "在售",
    seasonality_amp: float = 0.15,
    confidence_band: float = 0.25,
) -> None:
    conn.execute(
        """
        INSERT INTO skus
        (sku_id, sku_name, brand, category, main_channel, second_channel, main_channel_share,
         main_line, factory_code, unit, shelf_life_days, launch_date, demand_class, owner,
         status, seasonality_amp, confidence_band, notes)
        VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
        """,
        (
            str(sku_id),
            str(sku_name),
            str(brand),
            str(category),
            str(main_channel),
            str(second_channel),
            float(main_channel_share),
            str(main_line),
            str(factory_code),
            str(unit),
            None if shelf_life_days is None else int(shelf_life_days),
            str(launch_date),
            str(demand_class),
            str(owner),
            str(status),
            float(seasonality_amp),
            float(confidence_band),
            str(notes),
        ),
    )


def upsert_sku_master(
    conn: sqlite3.Connection,
    *,
    sku_id: str,
    sku_name: str,
    brand: str,
    category: str,
    main_channel: str,
    main_line: str,
    factory_code: str,
    unit: str,
    shelf_life_days: int | None,
    demand_class: str,
    status: str,
    unit_price: float,
    unit_cost: float,
    gross_margin: float,
    owner: str,
    primary_process_code: str = "",
    fulfillment_mode: str = "MTS",
    is_decoupling_point: int = 0,
    item_type: str | None = None,
) -> None:
    cols = _table_columns(conn, "skus")
    conn.execute(
        """
        INSERT INTO skus
        (sku_id, sku_name, brand, category, main_channel, main_line, factory_code, unit, shelf_life_days,
         demand_class, status, unit_price, unit_cost, gross_margin, owner)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(sku_id) DO UPDATE SET
            sku_name = excluded.sku_name,
            brand = excluded.brand,
            category = excluded.category,
            main_channel = excluded.main_channel,
            main_line = excluded.main_line,
            factory_code = excluded.factory_code,
            unit = excluded.unit,
            shelf_life_days = excluded.shelf_life_days,
            demand_class = excluded.demand_class,
            status = excluded.status,
            unit_price = excluded.unit_price,
            unit_cost = excluded.unit_cost,
            gross_margin = excluded.gross_margin,
            owner = excluded.owner
        """,
        (
            str(sku_id),
            str(sku_name),
            str(brand),
            str(category),
            str(main_channel),
            str(main_line),
            str(factory_code),
            str(unit),
            None if shelf_life_days is None else int(shelf_life_days),
            str(demand_class),
            str(status),
            float(unit_price),
            float(unit_cost),
            float(gross_margin),
            str(owner),
        ),
    )
    if "primary_process_code" in cols:
        conn.execute(
            "UPDATE skus SET primary_process_code = ? WHERE sku_id = ?",
            (str(primary_process_code or "").strip(), str(sku_id)),
        )
    if "fulfillment_mode" in cols:
        conn.execute(
            "UPDATE skus SET fulfillment_mode = ? WHERE sku_id = ?",
            (str(fulfillment_mode or "MTS").strip().upper(), str(sku_id)),
        )
    if "is_decoupling_point" in cols:
        conn.execute(
            "UPDATE skus SET is_decoupling_point = ? WHERE sku_id = ?",
            (1 if int(is_decoupling_point or 0) else 0, str(sku_id)),
        )
    if item_type is not None and "item_type" in cols:
        norm_it = "semi_finished" if str(item_type).strip().lower() in ("semi_finished", "sfg", "半成品") else "finished"
        conn.execute(
            "UPDATE skus SET item_type = ? WHERE sku_id = ?",
            (norm_it, str(sku_id)),
        )


def upsert_sku_from_ingestion(
    conn: sqlite3.Connection,
    *,
    sku_id: str,
    sku_name: str,
    category: str,
    main_line: str,
    factory_code: str,
    main_channel: str,
    unit: str,
    shelf_life_days: int | None,
    status: str,
    demand_class: str,
    unit_price: float,
    unit_cost: float,
    gross_margin: float,
) -> None:
    conn.execute(
        """
        INSERT INTO skus (sku_id, sku_name, category, main_line, factory_code, main_channel, unit, shelf_life_days, status, demand_class, unit_price, unit_cost, gross_margin)
        VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)
        ON CONFLICT(sku_id) DO UPDATE SET
            sku_name = excluded.sku_name,
            category = COALESCE(NULLIF(excluded.category, ''), skus.category),
            main_line = COALESCE(NULLIF(excluded.main_line, ''), skus.main_line),
            factory_code = excluded.factory_code,
            main_channel = COALESCE(NULLIF(excluded.main_channel, ''), skus.main_channel),
            unit = excluded.unit,
            shelf_life_days = excluded.shelf_life_days,
            status = COALESCE(NULLIF(excluded.status, ''), skus.status),
            unit_price = CASE WHEN excluded.unit_price > 0 THEN excluded.unit_price ELSE skus.unit_price END,
            unit_cost = CASE WHEN excluded.unit_cost > 0 THEN excluded.unit_cost ELSE skus.unit_cost END,
            gross_margin = CASE
                WHEN excluded.unit_price > 0 AND excluded.unit_cost > 0 THEN excluded.gross_margin
                WHEN excluded.gross_margin != 0 THEN excluded.gross_margin
                ELSE skus.gross_margin
            END
        """,
        (
            str(sku_id),
            str(sku_name),
            str(category),
            str(main_line),
            str(factory_code),
            str(main_channel),
            str(unit),
            None if shelf_life_days is None else int(shelf_life_days),
            str(status),
            str(demand_class),
            float(unit_price),
            float(unit_cost),
            float(gross_margin),
        ),
    )


def update_sku_unit(conn: sqlite3.Connection, sku_id: str, unit: str) -> None:
    conn.execute("UPDATE skus SET unit = ? WHERE sku_id = ?", (str(unit), str(sku_id)))


def update_sku_price_cost(
    conn: sqlite3.Connection,
    sku_id: str,
    unit_price: float,
    unit_cost: float,
) -> None:
    conn.execute(
        "UPDATE skus SET unit_price = ?, unit_cost = ? WHERE sku_id = ?",
        (float(unit_price), float(unit_cost), str(sku_id)),
    )


def update_sku_cost_margin(
    conn: sqlite3.Connection,
    sku_id: str,
    unit_cost: float | None,
    gross_margin: float | None,
) -> None:
    conn.execute(
        "UPDATE skus SET unit_cost = ?, gross_margin = ? WHERE sku_id = ?",
        (unit_cost, gross_margin, str(sku_id)),
    )


def update_sku_fields(
    conn: sqlite3.Connection,
    sku_id: str,
    fields: Mapping[str, Any],
) -> None:
    if not fields:
        return
    valid_cols = _table_columns(conn, "skus") - {"sku_id"}
    bad = [k for k in fields if k not in valid_cols]
    if bad:
        raise ValueError(f"skus 非法更新列: {bad}")
    set_sql = ", ".join(f"{col} = ?" for col in fields)
    vals = [fields[col] for col in fields]
    vals.append(str(sku_id))
    conn.execute(f"UPDATE skus SET {set_sql} WHERE sku_id = ?", tuple(vals))


def delete_sku(conn: sqlite3.Connection, sku_id: str) -> None:
    conn.execute("DELETE FROM skus WHERE sku_id = ?", (str(sku_id),))


# ── 2. sku_unit_conversions (Wave 10) ────────────────────────────────────────


def insert_unit_conversion_ignore(
    conn: sqlite3.Connection,
    *,
    sku_id: str,
    unit_name: str,
    factor_to_base: float,
    is_base: int,
    notes: str,
    updated_at: str,
) -> None:
    conn.execute(
        "INSERT INTO sku_unit_conversions (sku_id, unit_name, factor_to_base, is_base, notes, updated_at) "
        "VALUES (?,?,?,?,?,?) ON CONFLICT(sku_id, unit_name) DO NOTHING",
        (str(sku_id), str(unit_name), float(factor_to_base), int(is_base), str(notes), str(updated_at)),
    )


def upsert_unit_conversion(
    conn: sqlite3.Connection,
    *,
    sku_id: str,
    unit_name: str,
    factor_to_base: float,
    is_base: int,
    notes: str,
    updated_at: str,
) -> None:
    conn.execute(
        """
        INSERT INTO sku_unit_conversions (sku_id, unit_name, factor_to_base, is_base, notes, updated_at)
        VALUES (?, ?, ?, ?, ?, ?)
        ON CONFLICT(sku_id, unit_name) DO UPDATE SET
            factor_to_base = excluded.factor_to_base,
            is_base = excluded.is_base,
            notes = excluded.notes,
            updated_at = excluded.updated_at
        """,
        (str(sku_id), str(unit_name), float(factor_to_base), int(is_base), str(notes), str(updated_at)),
    )


def replace_unit_conversions_for_sku(
    conn: sqlite3.Connection,
    sku_id: str,
    rows: list[Mapping[str, Any]],
    *,
    updated_at: str,
) -> int:
    sid = str(sku_id)
    conn.execute("DELETE FROM sku_unit_conversions WHERE sku_id = ?", (sid,))
    count = 0
    for row in rows:
        conn.execute(
            "INSERT INTO sku_unit_conversions (sku_id, unit_name, factor_to_base, is_base, notes, updated_at) VALUES (?,?,?,?,?,?)",
            (sid, str(row["unit_name"]), float(row["factor_to_base"]), int(row["is_base"]), str(row["notes"]), str(updated_at)),
        )
        count += 1
    return count


def delete_unit_conversion(conn: sqlite3.Connection, sku_id: str, unit_name: str) -> int:
    cur = conn.execute(
        "DELETE FROM sku_unit_conversions WHERE sku_id = ? AND unit_name = ?",
        (str(sku_id), str(unit_name)),
    )
    return int(cur.rowcount or 0)


# ─────────────────────────────────────────────────────────────────────────────
# SCM v2 CQRS 只读查询（P1-2）：事实/主数据统一经 warehouse_client（doris | local）
# ─────────────────────────────────────────────────────────────────────────────

def list_warehouse_items(
    tenant_id: str,
    *,
    item_type: str | None = None,
    factory_code: str | None = None,
    status: str | None = "ACTIVE",
    category_code: str | None = None,
    limit: int | None = None,
) -> list[dict[str, Any]]:
    """查询物料主档（Doris dwd_scm_item_master / local 黄金夹具），强制 tenant_id。"""
    from backend.app.db.warehouse_client import get_warehouse_client

    filters: dict[str, Any] = {}
    if item_type:
        filters["item_type"] = item_type
    if factory_code:
        filters["default_factory_code"] = factory_code
    if status:
        filters["status"] = status
    if category_code:
        filters["category_code"] = category_code
    return get_warehouse_client().table(
        "dwd_scm_item_master", tenant_id, filters=filters or None, order_by="item_code", limit=limit
    )


def get_warehouse_item(tenant_id: str, item_code: str) -> dict[str, Any] | None:
    rows = list_warehouse_items(tenant_id, status=None, limit=1000)
    for row in rows:
        if str(row.get("item_code")) == str(item_code):
            return row
    return None


def warehouse_item_exists(tenant_id: str, item_code: str) -> bool:
    return get_warehouse_item(tenant_id, item_code) is not None
