"""制造工程与配方主数据五表（materials / bom_items / sku_line_rates / routing_operations / changeover_matrix）唯一写入仓储。

Wave 7 限界上下文收口：
消除全部业务服务对物料主数据、多级 BOM、SKU×产线工艺节拍、工艺路线工序、换线/CIP 矩阵的散落直写，
提供带列名白名单校验、主产线排他维护与原子替换的统一仓储入口。
"""

from __future__ import annotations

import sqlite3
from typing import Any, Mapping, Sequence


def _table_columns(conn: sqlite3.Connection, table: str) -> set[str]:
    from backend.app.db.adapter import table_columns

    return set(table_columns(conn, table))


# ── 1. materials ─────────────────────────────────────────────────────────────


def ensure_material_placeholder(
    conn: sqlite3.Connection,
    *,
    material_id: str,
    material_name: str,
    unit: str,
    supplier: str = "待补全",
    lead_time_days: int = 7,
) -> None:
    conn.execute(
        "INSERT INTO materials (material_id, material_name, unit, supplier, lead_time_days) VALUES (?,?,?,?,?) ON CONFLICT DO NOTHING",
        (str(material_id), str(material_name), str(unit), str(supplier), int(lead_time_days)),
    )


def upsert_material_from_ingestion(
    conn: sqlite3.Connection,
    *,
    material_id: str,
    material_name: str,
    unit: str,
    supplier: str,
    lead_time_days: int,
    safety_stock: float,
) -> None:
    conn.execute(
        """
        INSERT INTO materials (material_id, material_name, unit, supplier, lead_time_days, safety_stock)
        VALUES (?,?,?,?,?,?)
        ON CONFLICT(material_id) DO UPDATE SET
            material_name = excluded.material_name,
            unit = excluded.unit,
            supplier = COALESCE(NULLIF(excluded.supplier, ''), materials.supplier),
            lead_time_days = excluded.lead_time_days,
            safety_stock = excluded.safety_stock
        """,
        (str(material_id), str(material_name), str(unit), str(supplier), int(lead_time_days), float(safety_stock)),
    )


def upsert_material_master(
    conn: sqlite3.Connection,
    *,
    material_id: str,
    material_name: str,
    unit: str,
    supplier: str,
    lead_time_days: int,
    safety_stock: float,
    moq: float,
    notes: str,
) -> None:
    conn.execute(
        """
        INSERT INTO materials (material_id, material_name, unit, supplier, lead_time_days, safety_stock, moq, notes)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(material_id) DO UPDATE SET
            material_name = excluded.material_name,
            unit = excluded.unit,
            supplier = excluded.supplier,
            lead_time_days = excluded.lead_time_days,
            safety_stock = excluded.safety_stock,
            moq = excluded.moq,
            notes = excluded.notes
        """,
        (
            str(material_id),
            str(material_name),
            str(unit),
            str(supplier),
            int(lead_time_days),
            float(safety_stock),
            float(moq),
            str(notes),
        ),
    )


def delete_material(conn: sqlite3.Connection, material_id: str) -> None:
    conn.execute("DELETE FROM materials WHERE material_id = ?", (str(material_id),))


# ── 2. bom_items ─────────────────────────────────────────────────────────────


def clone_bom_for_new_sku(
    conn: sqlite3.Connection,
    *,
    source_sku_id: str,
    target_sku_id: str,
    target_sku_name: str,
) -> int:
    valid_cols = _table_columns(conn, "bom_items") - {"id"}
    boms = conn.execute("SELECT * FROM bom_items WHERE sku_id = ?", (str(source_sku_id),)).fetchall()
    copied = 0
    for b in boms:
        cols = [k for k in b.keys() if k in valid_cols]
        vals = [
            str(target_sku_id) if c == "sku_id" else (str(target_sku_name) if c == "sku_name" else b[c])
            for c in cols
        ]
        conn.execute(
            f"INSERT INTO bom_items ({','.join(cols)}) VALUES ({','.join('?' for _ in cols)})",
            vals,
        )
        copied += 1
    return copied


def replace_sku_bom(
    conn: sqlite3.Connection,
    *,
    sku_id: str,
    sku_name: str,
    items: Sequence[Mapping[str, Any]],
) -> None:
    sid = str(sku_id)
    conn.execute("DELETE FROM bom_items WHERE sku_id = ?", (sid,))
    for it in items:
        conn.execute(
            """
            INSERT INTO bom_items
            (sku_id, sku_name, material_id, material_name, unit, usage_per_unit, notes, parent_code, child_type, stage_name)
            VALUES (?,?,?,?,?,?,?,?,?,?)
            """,
            (
                sid,
                str(sku_name),
                str(it["material_id"]),
                str(it["material_name"]),
                str(it["unit"]),
                float(it["usage_per_unit"]),
                f"V8 BOM 配置（{it['child_type']}）",
                str(it.get("parent_code") or ""),
                str(it.get("child_type") or ""),
                str(it.get("stage_name") or ""),
            ),
        )


def upsert_bom_item_from_ingestion(
    conn: sqlite3.Connection,
    *,
    sku_id: str,
    sku_name: str,
    material_id: str,
    material_name: str,
    unit: str,
    usage_per_unit: float,
) -> None:
    conn.execute(
        """
        INSERT INTO bom_items (sku_id, sku_name, material_id, material_name, unit, usage_per_unit)
        VALUES (?,?,?,?,?,?)
        ON CONFLICT(sku_id, material_id) DO UPDATE SET
            sku_name=excluded.sku_name,
            material_name=excluded.material_name,
            unit=excluded.unit,
            usage_per_unit=excluded.usage_per_unit
        """,
        (str(sku_id), str(sku_name), str(material_id), str(material_name), str(unit), float(usage_per_unit)),
    )


def upsert_bom_item_master(
    conn: sqlite3.Connection,
    *,
    sku_id: str,
    sku_name: str,
    material_id: str,
    material_name: str,
    unit: str,
    usage_per_unit: float,
    scrap_rate: float,
    notes: str,
) -> None:
    conn.execute(
        """
        INSERT INTO bom_items (sku_id, sku_name, material_id, material_name, unit, usage_per_unit, scrap_rate, notes)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(sku_id, material_id) DO UPDATE SET
            sku_name = excluded.sku_name,
            material_name = excluded.material_name,
            unit = excluded.unit,
            usage_per_unit = excluded.usage_per_unit,
            scrap_rate = excluded.scrap_rate,
            notes = excluded.notes
        """,
        (
            str(sku_id),
            str(sku_name),
            str(material_id),
            str(material_name),
            str(unit),
            float(usage_per_unit),
            float(scrap_rate),
            str(notes),
        ),
    )


def delete_bom_item(conn: sqlite3.Connection, sku_id: str, material_id: str) -> None:
    conn.execute(
        "DELETE FROM bom_items WHERE sku_id = ? AND material_id = ?",
        (str(sku_id), str(material_id)),
    )


# ── 3. sku_line_rates ────────────────────────────────────────────────────────


def clear_primary_line_for_sku(
    conn: sqlite3.Connection,
    sku_id: str,
    *,
    exclude_line_code: str | None = None,
) -> None:
    if exclude_line_code is not None:
        conn.execute(
            "UPDATE sku_line_rates SET is_primary = 0 WHERE sku_id = ? AND line_code != ?",
            (str(sku_id), str(exclude_line_code)),
        )
    else:
        conn.execute("UPDATE sku_line_rates SET is_primary = 0 WHERE sku_id = ?", (str(sku_id),))


def upsert_sku_line_rate_basic(
    conn: sqlite3.Connection,
    *,
    sku_id: str,
    line_code: str,
    net_rate: float,
    eff_factor: float,
    is_primary: int,
    updated_at: str,
    is_enabled: int | None = None,
) -> None:
    if is_enabled is not None:
        conn.execute(
            """
            INSERT INTO sku_line_rates (sku_id, line_code, net_rate, eff_factor, is_primary, is_enabled, updated_at)
            VALUES (?,?,?,?,?,?,?)
            ON CONFLICT(sku_id, line_code) DO UPDATE SET
                net_rate=excluded.net_rate,
                eff_factor=excluded.eff_factor,
                is_enabled=excluded.is_enabled,
                updated_at=excluded.updated_at
            """,
            (
                str(sku_id),
                str(line_code),
                float(net_rate),
                float(eff_factor),
                int(is_primary),
                int(is_enabled),
                str(updated_at),
            ),
        )
    else:
        conn.execute(
            """
            INSERT INTO sku_line_rates (sku_id, line_code, net_rate, eff_factor, is_primary, updated_at)
            VALUES (?,?,?,?,?,?)
            ON CONFLICT(sku_id, line_code) DO UPDATE SET
                net_rate=excluded.net_rate,
                eff_factor=excluded.eff_factor,
                is_primary=excluded.is_primary,
                updated_at=excluded.updated_at
            """,
            (
                str(sku_id),
                str(line_code),
                float(net_rate),
                float(eff_factor),
                int(is_primary),
                str(updated_at),
            ),
        )


def upsert_sku_line_rate_full(
    conn: sqlite3.Connection,
    *,
    sku_id: str,
    line_code: str,
    net_rate: float,
    eff_factor: float,
    is_primary: int,
    is_enabled: int,
    process_code: str,
    sku_maturity_factor: float,
    manual_rate_override: int,
    updated_at: str,
) -> None:
    if int(is_primary) == 1:
        clear_primary_line_for_sku(conn, sku_id, exclude_line_code=line_code)
    conn.execute(
        """
        INSERT INTO sku_line_rates
        (sku_id, line_code, net_rate, eff_factor, is_primary, is_enabled, process_code, sku_maturity_factor, manual_rate_override, updated_at)
        VALUES (?,?,?,?,?,?,?,?,?,?)
        ON CONFLICT(sku_id, line_code) DO UPDATE SET
            net_rate=excluded.net_rate,
            eff_factor=excluded.eff_factor,
            is_primary=excluded.is_primary,
            is_enabled=excluded.is_enabled,
            process_code=excluded.process_code,
            sku_maturity_factor=excluded.sku_maturity_factor,
            manual_rate_override=excluded.manual_rate_override,
            updated_at=excluded.updated_at
        """,
        (
            str(sku_id),
            str(line_code),
            float(net_rate),
            float(eff_factor),
            int(is_primary),
            int(is_enabled),
            str(process_code),
            float(sku_maturity_factor),
            int(manual_rate_override),
            str(updated_at),
        ),
    )


def update_sku_line_rate_net(
    conn: sqlite3.Connection,
    sku_id: str,
    line_code: str,
    *,
    net_rate: float,
    eff_factor: float | None = None,
    updated_at: str | None = None,
) -> None:
    if eff_factor is not None:
        conn.execute(
            "UPDATE sku_line_rates SET net_rate = ?, eff_factor = ? WHERE sku_id = ? AND line_code = ?",
            (float(net_rate), float(eff_factor), str(sku_id), str(line_code)),
        )
    elif updated_at is not None:
        conn.execute(
            "UPDATE sku_line_rates SET net_rate = ?, updated_at = ? WHERE sku_id = ? AND line_code = ?",
            (float(net_rate), str(updated_at), str(sku_id), str(line_code)),
        )
    else:
        conn.execute(
            "UPDATE sku_line_rates SET net_rate = ? WHERE sku_id = ? AND line_code = ?",
            (float(net_rate), str(sku_id), str(line_code)),
        )


# ── 4. routing_operations ────────────────────────────────────────────────────


def insert_routing_op_if_absent(
    conn: sqlite3.Connection,
    *,
    sku_id: str,
    op_seq: int,
    op_name: str,
    line_code: str,
    std_rate: float,
    wait_after_hours: float,
    notes: str,
) -> None:
    conn.execute(
        """
        INSERT INTO routing_operations
        (sku_id, op_seq, op_name, line_code, std_rate, wait_after_hours, notes)
        VALUES (?,?,?,?,?,?,?) ON CONFLICT DO NOTHING
        """,
        (str(sku_id), int(op_seq), str(op_name), str(line_code), float(std_rate), float(wait_after_hours), str(notes)),
    )


def insert_default_routing_op(
    conn: sqlite3.Connection,
    *,
    sku_id: str,
    op_name: str,
    line_code: str,
    std_rate: float,
) -> None:
    conn.execute(
        """
        INSERT INTO routing_operations
        (sku_id, op_seq, op_name, line_code, std_rate, wait_after_hours, notes, station_count, aux_resource,
         max_wait_hours, crew_count, mold_count, is_primary)
        VALUES (?,?,?,?,?,0,'默认工艺路线（可在核心配置中心调整多工序/主备线/节拍）',1,'',0,0,0,1)
        """,
        (str(sku_id), 1, str(op_name), str(line_code), float(std_rate)),
    )


def replace_sku_routing_ops(
    conn: sqlite3.Connection,
    sku_id: str,
    ops: Sequence[Mapping[str, Any]],
) -> None:
    sid = str(sku_id)
    conn.execute("DELETE FROM routing_operations WHERE sku_id = ?", (sid,))
    for idx, op in enumerate(ops, start=1):
        conn.execute(
            """
            INSERT INTO routing_operations
            (sku_id, op_seq, op_name, line_code, std_rate, wait_after_hours, notes, station_count, aux_resource,
             max_wait_hours, crew_count, mold_count, is_primary)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                sid,
                int(op.get("op_seq") or idx),
                str(op.get("op_name") or f"工序{idx}"),
                str(op.get("line_code")).strip(),
                round(float(op["std_rate"]), 2),
                round(float(op.get("wait_after_hours") or 0.0), 2),
                str(op.get("notes") or ""),
                int(op.get("station_count") or 1),
                str(op.get("aux_resource") or ""),
                round(float(op.get("max_wait_hours") or 0.0), 2),
                int(op.get("crew_count") or 0),
                int(op.get("mold_count") or 0),
                1 if op.get("is_primary", True) else 0,
            ),
        )


def update_routing_std_rate(
    conn: sqlite3.Connection,
    sku_id: str,
    line_code: str,
    std_rate: float,
) -> None:
    conn.execute(
        "UPDATE routing_operations SET std_rate = ? WHERE sku_id = ? AND line_code = ?",
        (float(std_rate), str(sku_id), str(line_code)),
    )


# ── 5. changeover_matrix ─────────────────────────────────────────────────────


def ensure_changeover_scenario(
    conn: sqlite3.Connection,
    *,
    scenario: str,
    duration_min: float,
    description: str,
    applicable: str,
) -> bool:
    if conn.execute("SELECT 1 FROM changeover_matrix WHERE scenario = ?", (str(scenario),)).fetchone() is not None:
        return False
    conn.execute(
        "INSERT INTO changeover_matrix (scenario, duration_min, description, applicable) VALUES (?,?,?,?)",
        (str(scenario), float(duration_min), str(description), str(applicable)),
    )
    return True


def upsert_changeover_scenario(
    conn: sqlite3.Connection,
    *,
    scenario: str,
    duration_min: float,
    description: str,
    applicable: str,
    exists: bool,
) -> None:
    if not exists:
        conn.execute(
            "INSERT INTO changeover_matrix (scenario, duration_min, description, applicable) VALUES (?,?,?,?)",
            (str(scenario), float(duration_min), str(description), str(applicable)),
        )
    else:
        conn.execute(
            "UPDATE changeover_matrix SET duration_min=?, description=?, applicable=? WHERE scenario=?",
            (float(duration_min), str(description), str(applicable), str(scenario)),
        )


def update_changeover_duration(
    conn: sqlite3.Connection,
    scenario: str,
    duration_min: float,
) -> None:
    conn.execute(
        "UPDATE changeover_matrix SET duration_min = ? WHERE scenario = ?",
        (float(duration_min), str(scenario)),
    )


def delete_changeover_scenario(conn: sqlite3.Connection, scenario: str) -> None:
    conn.execute("DELETE FROM changeover_matrix WHERE scenario = ?", (str(scenario),))


# ── 6. sku_changeover_matrix ─────────────────────────────────────────────────


def insert_sku_changeover_if_absent(
    conn: sqlite3.Connection,
    *,
    line_code: str,
    from_tag: str,
    to_tag: str,
    duration_min: float,
    needs_cip: int,
    notes: str,
) -> None:
    conn.execute(
        """
        INSERT INTO sku_changeover_matrix
        (line_code, from_tag, to_tag, duration_min, needs_cip, notes)
        VALUES (?,?,?,?,?,?) ON CONFLICT DO NOTHING
        """,
        (str(line_code), str(from_tag), str(to_tag), float(duration_min), int(needs_cip), str(notes)),
    )


def upsert_sku_changeover(
    conn: sqlite3.Connection,
    *,
    line_code: str,
    from_tag: str,
    to_tag: str,
    duration_min: float,
    needs_cip: int,
    notes: str,
    existing_id: int | None = None,
) -> None:
    if existing_id is not None:
        conn.execute(
            "UPDATE sku_changeover_matrix SET duration_min = ?, needs_cip = ?, notes = ? WHERE id = ?",
            (float(duration_min), int(needs_cip), str(notes), int(existing_id)),
        )
    else:
        conn.execute(
            "INSERT INTO sku_changeover_matrix (line_code, from_tag, to_tag, duration_min, needs_cip, notes) VALUES (?,?,?,?,?,?)",
            (str(line_code), str(from_tag), str(to_tag), float(duration_min), int(needs_cip), str(notes)),
        )


def delete_sku_changeover_by_id(conn: sqlite3.Connection, row_id: int) -> None:
    conn.execute("DELETE FROM sku_changeover_matrix WHERE id = ?", (int(row_id),))


# ── 7. material_alternates (Wave 10) ─────────────────────────────────────────


def insert_material_alternate_ignore(
    conn: sqlite3.Connection,
    *,
    material_id: str,
    alt_material_id: str,
    alt_material_name: str,
    supplier: str,
    available_qty: float,
    unit: str,
    conversion_ratio: float,
    cost_delta_pct: float,
    approved_by: str,
    updated_at: str,
    is_enabled: int = 0,
) -> None:
    conn.execute(
        """
        INSERT INTO material_alternates
        (material_id, alt_material_id, alt_material_name, supplier, available_qty, unit, conversion_ratio, cost_delta_pct, is_enabled, approved_by, updated_at)
        VALUES (?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT DO NOTHING
        """,
        (
            str(material_id), str(alt_material_id), str(alt_material_name), str(supplier),
            float(available_qty), str(unit), float(conversion_ratio), float(cost_delta_pct),
            int(is_enabled), str(approved_by), str(updated_at),
        ),
    )


def set_material_alternate_enabled(
    conn: sqlite3.Connection,
    material_id: str,
    *,
    enabled: bool,
    updated_at: str,
) -> int:
    cur = conn.execute(
        "UPDATE material_alternates SET is_enabled = ?, updated_at = ? WHERE material_id = ?",
        (1 if enabled else 0, str(updated_at), str(material_id)),
    )
    return int(cur.rowcount or 0)


def deduct_material_alternate_qty(
    conn: sqlite3.Connection,
    material_id: str,
    deduct_qty: float,
    *,
    updated_at: str,
) -> int:
    d = float(deduct_qty)
    cur = conn.execute(
        """
        UPDATE material_alternates
        SET available_qty = CASE WHEN available_qty - ? > 0 THEN ROUND(available_qty - ?, 2) ELSE 0 END,
            updated_at = ?
        WHERE material_id = ?
        """,
        (d, d, str(updated_at), str(material_id)),
    )
    return int(cur.rowcount or 0)


def upsert_process_master(
    conn: sqlite3.Connection,
    *,
    process_code: str,
    process_name: str,
    category: str,
    default_rate: float,
    notes: str,
    process_eff_factor: float,
    updated_at: str,
) -> None:
    conn.execute(
        """
        INSERT INTO processes (process_code, process_name, category, default_rate, notes, process_eff_factor, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(process_code) DO UPDATE SET
            process_name = excluded.process_name,
            category = excluded.category,
            default_rate = excluded.default_rate,
            notes = excluded.notes,
            process_eff_factor = excluded.process_eff_factor,
            updated_at = excluded.updated_at
        """,
        (str(process_code), str(process_name), str(category), float(default_rate), str(notes), float(process_eff_factor), str(updated_at)),
    )


def delete_process_master(conn: sqlite3.Connection, process_code: str) -> None:
    conn.execute("DELETE FROM processes WHERE process_code = ?", (str(process_code),))


def upsert_bom_output_row(
    conn: sqlite3.Connection,
    *,
    parent_sku_id: str,
    output_sku_id: str,
    output_type: str,
    yield_ratio: float,
    cost_alloc_ratio: float,
    notes: str,
    updated_at: str,
) -> None:
    conn.execute(
        """
        INSERT INTO bom_outputs
        (parent_sku_id, output_sku_id, output_type, yield_ratio, cost_alloc_ratio, notes, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(parent_sku_id, output_sku_id) DO UPDATE SET
            output_type = excluded.output_type,
            yield_ratio = excluded.yield_ratio,
            cost_alloc_ratio = excluded.cost_alloc_ratio,
            notes = excluded.notes,
            updated_at = excluded.updated_at
        """,
        (str(parent_sku_id), str(output_sku_id), str(output_type), float(yield_ratio), float(cost_alloc_ratio), str(notes), str(updated_at)),
    )


def delete_bom_output_row(conn: sqlite3.Connection, output_id: int) -> None:
    conn.execute("DELETE FROM bom_outputs WHERE id = ?", (int(output_id),))


# ── 6. bom_stage_precedence (Wave 6 V-type SFG links) ────────────────────────


def ensure_bom_stage_precedence_table(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS bom_stage_precedence (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            fg_sku_id TEXT NOT NULL,
            semi_sku_id TEXT NOT NULL,
            min_lag_hours REAL NOT NULL DEFAULT 0.0,
            max_lag_hours REAL NOT NULL DEFAULT 0.0,
            stage_note TEXT NOT NULL DEFAULT '',
            transfer_batch_ratio REAL NOT NULL DEFAULT 0.0,
            UNIQUE(fg_sku_id, semi_sku_id)
        )
        """
    )


def ensure_bom_stage_link(
    conn: sqlite3.Connection,
    *,
    fg_sku_id: str,
    semi_sku_id: str,
    min_lag_hours: float = 1.5,
    max_lag_hours: float = 24.0,
    transfer_batch_ratio: float = 0.25,
    stage_note: str = "",
) -> bool:
    ensure_bom_stage_precedence_table(conn)
    exists = conn.execute(
        "SELECT 1 FROM bom_stage_precedence WHERE fg_sku_id = ? AND semi_sku_id = ?",
        (str(fg_sku_id), str(semi_sku_id)),
    ).fetchone()
    if exists is not None:
        return False
    conn.execute(
        """
        INSERT INTO bom_stage_precedence
        (fg_sku_id, semi_sku_id, min_lag_hours, max_lag_hours, stage_note, transfer_batch_ratio)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        (
            str(fg_sku_id),
            str(semi_sku_id),
            max(0.0, float(min_lag_hours)),
            max(0.0, float(max_lag_hours)),
            str(stage_note or "").strip(),
            max(0.0, min(0.95, float(transfer_batch_ratio))),
        ),
    )
    return True


def replace_bom_stage_links_for_fg(
    conn: sqlite3.Connection,
    fg_sku_id: str,
    links: Sequence[Mapping[str, Any]],
) -> None:
    ensure_bom_stage_precedence_table(conn)
    fg = str(fg_sku_id)
    conn.execute("DELETE FROM bom_stage_precedence WHERE fg_sku_id = ?", (fg,))
    for link in links:
        semi_id = str(link.get("semi_sku_id") or "").strip()
        if not semi_id or semi_id == fg:
            continue
        conn.execute(
            """
            INSERT INTO bom_stage_precedence
            (fg_sku_id, semi_sku_id, min_lag_hours, max_lag_hours, stage_note, transfer_batch_ratio)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                fg,
                semi_id,
                max(0.0, float(link.get("min_lag_hours") or 0.0)),
                max(0.0, float(link.get("max_lag_hours") or 0.0)),
                str(link.get("stage_note") or "").strip(),
                max(0.0, min(0.95, float(link.get("transfer_batch_ratio") or 0.0))),
            ),
        )


def cleanup_non_assembly_atype_links(conn: sqlite3.Connection, valid_fg_ids: set[str]) -> int:
    """清理自动种子误挂到非总装单品上的 A 型合流关系（Wave 6.1）。"""
    ensure_bom_stage_precedence_table(conn)
    if not valid_fg_ids:
        cur = conn.execute("DELETE FROM bom_stage_precedence WHERE stage_note LIKE 'A型合流子件：%'")
        return int(cur.rowcount or 0)
    ph = ",".join("?" for _ in valid_fg_ids)
    cur = conn.execute(
        f"DELETE FROM bom_stage_precedence WHERE stage_note LIKE 'A型合流子件：%' AND fg_sku_id NOT IN ({ph})",
        tuple(sorted(valid_fg_ids)),
    )
    return int(cur.rowcount or 0)


# ─────────────────────────────────────────────────────────────────────────────
# SCM v2 CQRS 只读查询（P1-2）：BOM/工艺/换型基准读 Doris + PG 控制面覆写
# ─────────────────────────────────────────────────────────────────────────────

def list_bom_routing_warehouse(
    tenant_id: str,
    *,
    factory_code: str | None = None,
    parent_item_code: str | None = None,
    child_item_code: str | None = None,
    line_code: str | None = None,
    is_primary: int | None = None,
    effective_on: str | None = None,
    bom_version: str | None = None,
) -> list[dict[str, Any]]:
    from backend.app.db.warehouse_client import get_warehouse_client

    filters: dict[str, Any] = {}
    if factory_code:
        filters["factory_code"] = factory_code
    if parent_item_code:
        filters["parent_item_code"] = parent_item_code
    if child_item_code:
        filters["child_item_code"] = child_item_code
    if line_code:
        filters["line_code"] = line_code
    if is_primary is not None:
        filters["is_primary"] = int(is_primary)
    if bom_version:
        filters["bom_version"] = bom_version
    where = None
    params: tuple[Any, ...] | None = None
    if effective_on:
        where = "effective_from <= ? AND (effective_to IS NULL OR effective_to >= ? OR effective_to = '')"
        params = (effective_on, effective_on)
    return get_warehouse_client().table(
        "dwd_scm_bom_routing",
        tenant_id,
        filters=filters or None,
        where=where,
        params=params,
        order_by="parent_item_code",
    )


def list_effective_bom_routing(
    conn: Any,
    tenant_id: str,
    *,
    factory_code: str | None = None,
    parent_item_code: str | None = None,
    line_code: str | None = None,
    effective_on: str | None = None,
) -> list[dict[str, Any]]:
    """Doris BOM/工艺基准 + PG 控制面 CONSTRAINTS_5M1E 生效覆写（如 routing_overrides）。"""
    import json as _json

    from backend.app.db.adapter import table_exists

    rows = list_bom_routing_warehouse(
        tenant_id,
        factory_code=factory_code,
        parent_item_code=parent_item_code,
        line_code=line_code,
        effective_on=effective_on,
    )
    overrides: dict[str, Any] = {}
    version_no = None
    if conn is not None and table_exists(conn, "cfg_control_plane_versions"):
        if effective_on:
            crow = conn.execute(
                "SELECT version_no, payload_json FROM cfg_control_plane_versions "
                "WHERE tenant_id = ? AND config_domain = 'CONSTRAINTS_5M1E' AND status = 'ACTIVE' AND effective_from <= ? "
                "ORDER BY effective_from DESC, version_no DESC LIMIT 1",
                (str(tenant_id), str(effective_on)),
            ).fetchone()
        else:
            crow = conn.execute(
                "SELECT version_no, payload_json FROM cfg_control_plane_versions "
                "WHERE tenant_id = ? AND config_domain = 'CONSTRAINTS_5M1E' AND status = 'ACTIVE' "
                "ORDER BY effective_from DESC, version_no DESC LIMIT 1",
                (str(tenant_id),),
            ).fetchone()
        if crow:
            version_no = crow["version_no"]
            payload = crow["payload_json"]
            if isinstance(payload, str):
                payload = _json.loads(payload or "{}")
            overrides = dict((payload or {}).get("routing_overrides") or {})
    out: list[dict[str, Any]] = []
    for r in rows:
        item = dict(r)
        item["control_plane_version"] = version_no
        key_parent = str(item.get("parent_item_code") or "")
        key_line = str(item.get("line_code") or "")
        ov = overrides.get(key_parent) or overrides.get(key_line)
        if isinstance(ov, dict):
            for k in ("std_rate_per_hour", "std_changeover_minutes", "qty_per_parent", "scrap_rate"):
                if k in ov:
                    item[k] = ov[k]
            item["control_plane_overridden"] = True
        else:
            item["control_plane_overridden"] = False
        out.append(item)
    return out
