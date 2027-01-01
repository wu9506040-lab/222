"""产能与产线日历三表（production_lines / line_weekly_calendar / downtime_events）唯一写入仓储。

Wave 5 限界上下文收口：
消除全部业务服务对产线主数据、产线周产能日历、设备停机/检修事件表的散落直写，
提供带列名白名单校验、物理产能不变量维护与语义化班次/检修调整的统一仓储入口。
"""

from __future__ import annotations

import sqlite3
from typing import Any, Mapping


def _table_columns(conn: sqlite3.Connection, table: str) -> set[str]:
    from backend.app.db.adapter import table_columns

    return set(table_columns(conn, table))


# ── 1. production_lines ──────────────────────────────────────────────────────


def insert_line(
    conn: sqlite3.Connection,
    *,
    line_code: str,
    line_name: str,
    factory_code: str,
    category: str,
    shift_text: str,
    workdays_per_wk: int,
    hours_per_day: float,
    weekly_hours: float,
    std_rate: float,
    eff_ratio: float,
    net_rate: float,
    changeover_min: float,
    status: str = "启用",
    notes: str = "",
) -> None:
    conn.execute(
        """
        INSERT INTO production_lines
        (line_code, line_name, factory_code, category, shift_text, workdays_per_wk, hours_per_day,
         weekly_hours, std_rate, eff_ratio, net_rate, changeover_min, status, notes)
        VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)
        """,
        (
            str(line_code),
            str(line_name),
            str(factory_code),
            str(category),
            str(shift_text),
            int(workdays_per_wk),
            float(hours_per_day),
            float(weekly_hours),
            float(std_rate),
            float(eff_ratio),
            float(net_rate),
            float(changeover_min),
            str(status),
            str(notes),
        ),
    )


def upsert_line(
    conn: sqlite3.Connection,
    *,
    line_code: str,
    line_name: str,
    factory_code: str,
    category: str,
    shift_text: str,
    workdays_per_wk: int,
    hours_per_day: float,
    weekly_hours: float,
    std_rate: float,
    eff_ratio: float,
    net_rate: float,
    changeover_min: float,
    status: str = "启用",
    notes: str = "",
) -> None:
    conn.execute(
        """
        INSERT INTO production_lines
        (line_code, line_name, factory_code, category, shift_text, workdays_per_wk, hours_per_day, weekly_hours,
         std_rate, eff_ratio, net_rate, changeover_min, status, notes)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(line_code) DO UPDATE SET
            line_name = excluded.line_name,
            factory_code = excluded.factory_code,
            category = excluded.category,
            shift_text = excluded.shift_text,
            workdays_per_wk = excluded.workdays_per_wk,
            hours_per_day = excluded.hours_per_day,
            weekly_hours = excluded.weekly_hours,
            std_rate = excluded.std_rate,
            eff_ratio = excluded.eff_ratio,
            net_rate = excluded.net_rate,
            changeover_min = excluded.changeover_min,
            status = excluded.status,
            notes = excluded.notes
        """,
        (
            str(line_code),
            str(line_name),
            str(factory_code),
            str(category),
            str(shift_text),
            int(workdays_per_wk),
            float(hours_per_day),
            float(weekly_hours),
            float(std_rate),
            float(eff_ratio),
            float(net_rate),
            float(changeover_min),
            str(status),
            str(notes),
        ),
    )


def update_line_fields(
    conn: sqlite3.Connection,
    line_code: str,
    fields: Mapping[str, Any],
) -> int:
    allowed = _table_columns(conn, "production_lines")
    cols = [str(c) for c in fields.keys()]
    invalid = [c for c in cols if c not in allowed]
    if invalid:
        raise ValueError(f"production_lines 非法列名：{invalid}")
    if not cols:
        return 0
    set_sql = ", ".join(f"{c} = ?" for c in cols)
    cur = conn.execute(
        f"UPDATE production_lines SET {set_sql} WHERE line_code = ?",
        tuple(fields[c] for c in cols) + (str(line_code),),
    )
    return int(cur.rowcount or 0)


def add_line_hours(
    conn: sqlite3.Connection,
    line_code: str,
    extra_hours_per_day: float,
    extra_weekly_hours: float,
) -> int:
    cur = conn.execute(
        "UPDATE production_lines SET hours_per_day = hours_per_day + ?, weekly_hours = weekly_hours + ? WHERE line_code = ?",
        (float(extra_hours_per_day), float(extra_weekly_hours), str(line_code)),
    )
    return int(cur.rowcount or 0)


def ensure_min_parallel_stations(
    conn: sqlite3.Connection,
    line_code: str,
    min_stations: int,
) -> int:
    cur = conn.execute(
        "UPDATE production_lines SET parallel_stations = MAX(COALESCE(parallel_stations, 1), ?) WHERE line_code = ?",
        (int(min_stations), str(line_code)),
    )
    return int(cur.rowcount or 0)


def delete_line(conn: sqlite3.Connection, line_code: str) -> int:
    cur = conn.execute("DELETE FROM production_lines WHERE line_code = ?", (str(line_code),))
    return int(cur.rowcount or 0)


# ── 2. line_weekly_calendar ──────────────────────────────────────────────────


def insert_calendar_week_if_missing(
    conn: sqlite3.Connection,
    *,
    factory_code: str,
    line_code: str,
    line_name: str,
    week_start: str,
    week_end: str,
    shift_text: str,
    hours_per_day: float,
    base_workdays: int,
    actual_workdays: int,
    available_hours: float,
    std_rate: float,
    eff_ratio: float,
    net_rate: float,
    theoretical_cap: float,
    effective_cap: float,
    month_key: str,
    notes: str = "",
) -> None:
    conn.execute(
        """
        INSERT INTO line_weekly_calendar
        (factory_code, line_code, line_name, week_start, week_end, shift_text,
         hours_per_day, base_workdays, holiday_off_days, actual_workdays,
         planned_downtime_h, unplanned_down_h, available_hours,
         std_rate, eff_ratio, net_rate, theoretical_cap, effective_cap, month_key, notes)
        VALUES (?,?,?,?,?,?,?,?,0,?,0,0,?,?,?,?,?,?,?,?)
        ON CONFLICT DO NOTHING
        """,
        (
            str(factory_code),
            str(line_code),
            str(line_name),
            str(week_start),
            str(week_end),
            str(shift_text),
            float(hours_per_day),
            int(base_workdays),
            int(actual_workdays),
            float(available_hours),
            float(std_rate),
            float(eff_ratio),
            float(net_rate),
            float(theoretical_cap),
            float(effective_cap),
            str(month_key),
            str(notes),
        ),
    )


def update_calendar_row_fields(
    conn: sqlite3.Connection,
    row_id: int,
    fields: Mapping[str, Any],
) -> int:
    allowed = _table_columns(conn, "line_weekly_calendar")
    cols = [str(c) for c in fields.keys()]
    invalid = [c for c in cols if c not in allowed]
    if invalid:
        raise ValueError(f"line_weekly_calendar 非法列名：{invalid}")
    if not cols:
        return 0
    set_sql = ", ".join(f"{c} = ?" for c in cols)
    cur = conn.execute(
        f"UPDATE line_weekly_calendar SET {set_sql} WHERE id = ?",
        tuple(fields[c] for c in cols) + (int(row_id),),
    )
    return int(cur.rowcount or 0)


def scale_line_calendar_caps(
    conn: sqlite3.Connection, line_code: str, ratio: float, *, from_week: str | None = None
) -> int:
    r = float(ratio)
    if from_week:
        cur = conn.execute(
            "UPDATE line_weekly_calendar SET effective_cap = ROUND(effective_cap * ?, 1), theoretical_cap = ROUND(theoretical_cap * ?, 1) WHERE line_code = ? AND week_start >= ?",
            (r, r, str(line_code), str(from_week)),
        )
    else:
        cur = conn.execute(
            "UPDATE line_weekly_calendar SET effective_cap = ROUND(effective_cap * ?, 1), theoretical_cap = ROUND(theoretical_cap * ?, 1) WHERE line_code = ?",
            (r, r, str(line_code)),
        )
    return int(cur.rowcount or 0)


def update_line_calendar_rate(
    conn: sqlite3.Connection,
    line_code: str,
    *,
    net_rate: float,
    eff_ratio: float | None = None,
    from_week: str | None = None,
    enforce_theoretical_floor: bool = False,
) -> int:
    nr = float(net_rate)
    set_parts = ["net_rate = ?"]
    params: list[Any] = [nr]
    if eff_ratio is not None:
        set_parts.append("eff_ratio = ?")
        params.append(float(eff_ratio))
    set_parts.append("effective_cap = ROUND(available_hours * ?, 1)")
    params.append(nr)
    if enforce_theoretical_floor:
        set_parts.append("theoretical_cap = MAX(COALESCE(theoretical_cap, 0), ROUND(available_hours * ? * 1.15, 1))")
        params.append(nr)

    where_sql = "WHERE line_code = ?"
    params.append(str(line_code))
    if from_week is not None:
        where_sql += " AND week_start >= ?"
        params.append(str(from_week))

    cur = conn.execute(f"UPDATE line_weekly_calendar SET {', '.join(set_parts)} {where_sql}", tuple(params))
    return int(cur.rowcount or 0)


def enforce_global_theoretical_cap_floor(conn: sqlite3.Connection, floor_multiplier: float = 1.15) -> int:
    m = float(floor_multiplier)
    cur = conn.execute(
        """
        UPDATE line_weekly_calendar
        SET theoretical_cap = CASE
            WHEN COALESCE(theoretical_cap, 0) >= ROUND(COALESCE(effective_cap, 0) * ?, 1)
            THEN COALESCE(theoretical_cap, 0)
            ELSE ROUND(COALESCE(effective_cap, 0) * ?, 1)
        END
        """,
        (m, m),
    )
    return int(cur.rowcount or 0)


def adjust_line_week_hours(
    conn: sqlite3.Connection,
    line_code: str,
    week_start: str,
    delta_hours: float,
    delta_cap: float,
) -> int:
    dh = float(delta_hours)
    dc = float(delta_cap)
    cur = conn.execute(
        """
        UPDATE line_weekly_calendar
        SET available_hours = MAX(0.0, ROUND(available_hours + ?, 1)),
            effective_cap = MAX(0.0, ROUND(effective_cap + ?, 1)),
            theoretical_cap = MAX(COALESCE(theoretical_cap, 0), ROUND(MAX(0.0, effective_cap + ?) * 1.15, 1))
        WHERE line_code = ? AND week_start = ?
        """,
        (dh, dc, dc, str(line_code), str(week_start)),
    )
    return int(cur.rowcount or 0)


def adjust_future_line_hours(
    conn: sqlite3.Connection,
    line_code: str,
    from_week: str,
    delta_hours: float,
    delta_cap: float,
    *,
    min_hours: float = 8.0,
    min_cap: float = 100.0,
) -> int:
    cur = conn.execute(
        """
        UPDATE line_weekly_calendar
        SET available_hours = MAX(?, ROUND(available_hours + ?, 1)),
            effective_cap = MAX(?, ROUND(effective_cap + ?, 1))
        WHERE line_code = ? AND week_start >= ?
        """,
        (float(min_hours), float(delta_hours), float(min_cap), float(delta_cap), str(line_code), str(from_week)),
    )
    return int(cur.rowcount or 0)


def add_line_calendar_shift_hours(
    conn: sqlite3.Connection,
    line_code: str,
    extra_hours_per_day: float,
    extra_weekly_hours: float,
) -> int:
    ew = float(extra_weekly_hours)
    cur = conn.execute(
        "UPDATE line_weekly_calendar SET hours_per_day = hours_per_day + ?, available_hours = available_hours + ?, effective_cap = ROUND((available_hours + ?) * net_rate, 1) WHERE line_code = ?",
        (float(extra_hours_per_day), ew, ew, str(line_code)),
    )
    return int(cur.rowcount or 0)


# ── 3. downtime_events ───────────────────────────────────────────────────────


def insert_downtime_event(
    conn: sqlite3.Connection,
    fields: Mapping[str, Any],
    *,
    ignore_conflict: bool = False,
) -> int:
    allowed = _table_columns(conn, "downtime_events")
    cols = [str(c) for c in fields.keys()]
    invalid = [c for c in cols if c not in allowed]
    if invalid:
        raise ValueError(f"downtime_events 非法列名：{invalid}")
    if not cols:
        raise ValueError("downtime_events 插入字段不能为空")
    col_sql = ", ".join(cols)
    ph_sql = ", ".join("?" for _ in cols)
    conflict_sql = " ON CONFLICT DO NOTHING" if ignore_conflict else ""
    cur = conn.execute(
        f"INSERT INTO downtime_events ({col_sql}) VALUES ({ph_sql}){conflict_sql}",
        tuple(fields[c] for c in cols),
    )
    return int(cur.lastrowid or 0)


def update_downtime_fields(
    conn: sqlite3.Connection,
    downtime_id: int,
    fields: Mapping[str, Any],
) -> int:
    allowed = _table_columns(conn, "downtime_events")
    cols = [str(c) for c in fields.keys()]
    invalid = [c for c in cols if c not in allowed]
    if invalid:
        raise ValueError(f"downtime_events 非法列名：{invalid}")
    if not cols:
        return 0
    set_sql = ", ".join(f"{c} = ?" for c in cols)
    cur = conn.execute(
        f"UPDATE downtime_events SET {set_sql} WHERE id = ?",
        tuple(fields[c] for c in cols) + (int(downtime_id),),
    )
    return int(cur.rowcount or 0)


def delete_downtime_event(conn: sqlite3.Connection, downtime_id: int) -> int:
    cur = conn.execute("DELETE FROM downtime_events WHERE id = ?", (int(downtime_id),))
    return int(cur.rowcount or 0)


def delete_test_downtime_events(conn: sqlite3.Connection) -> int:
    cur = conn.execute("DELETE FROM downtime_events WHERE TRIM(COALESCE(reason, '')) = '测试'")
    return int(cur.rowcount or 0)


# ── 4. shifts_calendar (Wave 10) ─────────────────────────────────────────────


def insert_shift_item(
    conn: sqlite3.Connection,
    *,
    item_type: str,
    name: str,
    time_span: str,
    scope: str,
    overtime_ok: str,
    status: str,
    notes: str,
) -> int:
    cur = conn.execute(
        "INSERT INTO shifts_calendar (item_type, name, time_span, scope, overtime_ok, status, notes) VALUES (?,?,?,?,?,?,?)",
        (str(item_type), str(name), str(time_span), str(scope), str(overtime_ok), str(status), str(notes)),
    )
    return int(cur.lastrowid or 0)


def update_shift_item(
    conn: sqlite3.Connection,
    item_id: int,
    *,
    item_type: str,
    name: str,
    time_span: str,
    scope: str,
    overtime_ok: str,
    status: str,
    notes: str,
) -> int:
    cur = conn.execute(
        "UPDATE shifts_calendar SET item_type=?, name=?, time_span=?, scope=?, overtime_ok=?, status=?, notes=? WHERE id=?",
        (str(item_type), str(name), str(time_span), str(scope), str(overtime_ok), str(status), str(notes), int(item_id)),
    )
    return int(cur.rowcount or 0)


def delete_shift_item(conn: sqlite3.Connection, item_id: int) -> int:
    cur = conn.execute("DELETE FROM shifts_calendar WHERE id = ?", (int(item_id),))
    return int(cur.rowcount or 0)


# ─────────────────────────────────────────────────────────────────────────────
# SCM v2 CQRS 只读查询（P1-2）：产能日历/停机异常读 Doris DWS/DWD；控制面写保留 PG
# ─────────────────────────────────────────────────────────────────────────────

def list_capacity_daily_warehouse(
    tenant_id: str,
    *,
    factory_code: str | None = None,
    line_code: str | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    limit: int | None = None,
) -> list[dict[str, Any]]:
    from backend.app.db.warehouse_client import get_warehouse_client

    filters: dict[str, Any] = {}
    if factory_code:
        filters["factory_code"] = factory_code
    if line_code:
        filters["line_code"] = line_code
    where_parts: list[str] = []
    params: list[Any] = []
    if date_from:
        where_parts.append("calendar_date >= ?")
        params.append(date_from)
    if date_to:
        where_parts.append("calendar_date <= ?")
        params.append(date_to)
    return get_warehouse_client().table(
        "dws_scm_line_capacity_daily",
        tenant_id,
        filters=filters or None,
        where=" AND ".join(where_parts) if where_parts else None,
        params=tuple(params) if params else None,
        order_by="calendar_date",
        limit=limit,
    )


def list_downtime_exceptions_warehouse(
    tenant_id: str,
    *,
    factory_code: str | None = None,
    line_code: str | None = None,
    event_type: str | None = "LINE_OUTAGE",
    since: str | None = None,
    limit: int | None = None,
) -> list[dict[str, Any]]:
    from backend.app.db.warehouse_client import get_warehouse_client

    filters: dict[str, Any] = {}
    if factory_code:
        filters["factory_code"] = factory_code
    if line_code:
        filters["line_code"] = line_code
    if event_type:
        filters["event_type"] = event_type
    where = None
    params: tuple[Any, ...] | None = None
    if since:
        where = "event_time >= ?"
        params = (since,)
    return get_warehouse_client().table(
        "dwd_scm_exception_event",
        tenant_id,
        filters=filters or None,
        where=where,
        params=params,
        order_by="event_time",
        limit=limit,
    )
