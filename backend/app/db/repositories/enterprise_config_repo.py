"""企业全局配置（enterprise_config）、系统键值（system_kv）与初始化标记（system_seed_flags）唯一写入仓储。

Wave 3 限界上下文收口：
- 消除 6 个业务服务对 enterprise_config 的直接 SQL 写入；
- 消除 5 个业务服务对 system_kv 的直接 SQL 写入；
- 消除 5 个业务服务对 system_seed_flags 的直接 SQL 写入。
"""

from __future__ import annotations

import sqlite3
from typing import Sequence

from backend.app.db.connection import get_as_of_date


def _stamp(conn: sqlite3.Connection, updated_at: str | None = None) -> str:
    if updated_at:
        return str(updated_at)
    return get_as_of_date(conn)[:10]


def set_active_aps_plan(
    conn: sqlite3.Connection,
    plan_id: str,
    *,
    updated_at: str | None = None,
) -> None:
    conn.execute(
        "UPDATE enterprise_config SET active_aps_plan = ?, updated_at = ? WHERE id = 1",
        (str(plan_id), _stamp(conn, updated_at)),
    )


def set_active_sop_and_aps(
    conn: sqlite3.Connection,
    sop_scene: str,
    aps_plan: str,
    *,
    updated_at: str | None = None,
) -> None:
    conn.execute(
        "UPDATE enterprise_config SET active_sop_scene = ?, active_aps_plan = ?, updated_at = ? WHERE id = 1",
        (str(sop_scene), str(aps_plan), _stamp(conn, updated_at)),
    )


def set_active_forecast_batch(
    conn: sqlite3.Connection,
    batch_id: str,
    version: str,
    *,
    updated_at: str | None = None,
) -> None:
    conn.execute(
        "UPDATE enterprise_config SET active_batch_id = ?, active_version = ?, updated_at = ? WHERE id = 1",
        (str(batch_id), str(version), _stamp(conn, updated_at)),
    )


def upsert_enterprise_identity(
    conn: sqlite3.Connection,
    *,
    enterprise_name: str,
    industry_tpl: str,
    as_of_date: str,
    updated_at: str | None = None,
) -> None:
    conn.execute(
        """
        INSERT INTO enterprise_config (id, enterprise_name, industry_tpl, as_of_date, updated_at)
        VALUES (1, ?, ?, ?, ?)
        ON CONFLICT(id) DO UPDATE SET
            enterprise_name = CASE WHEN excluded.enterprise_name != '' THEN excluded.enterprise_name ELSE enterprise_config.enterprise_name END,
            industry_tpl = CASE WHEN excluded.industry_tpl != '' THEN excluded.industry_tpl ELSE enterprise_config.industry_tpl END,
            as_of_date = CASE WHEN excluded.as_of_date != '' THEN excluded.as_of_date ELSE enterprise_config.as_of_date END,
            updated_at = excluded.updated_at
        """,
        (str(enterprise_name), str(industry_tpl), str(as_of_date), _stamp(conn, updated_at)),
    )


def update_as_of_date(
    conn: sqlite3.Connection,
    new_as_of_date: str,
    *,
    updated_at: str | None = None,
) -> None:
    conn.execute(
        "UPDATE enterprise_config SET as_of_date = ?, updated_at = ? WHERE id = 1",
        (str(new_as_of_date)[:10], _stamp(conn, updated_at)),
    )


def set_kv(
    conn: sqlite3.Connection,
    key: str,
    val: str,
    *,
    updated_at: str | None = None,
    on_conflict: str = "update",
) -> None:
    ts = _stamp(conn, updated_at)
    if on_conflict == "ignore":
        conn.execute(
            "INSERT INTO system_kv (k, val, updated_at) VALUES (?, ?, ?) ON CONFLICT(k) DO NOTHING",
            (str(key), str(val), ts),
        )
    else:
        conn.execute(
            """
            INSERT INTO system_kv (k, val, updated_at) VALUES (?, ?, ?)
            ON CONFLICT(k) DO UPDATE SET val = excluded.val, updated_at = excluded.updated_at
            """,
            (str(key), str(val), ts),
        )


def delete_kv_keys(conn: sqlite3.Connection, keys: Sequence[str]) -> None:
    clean = [str(k) for k in keys if str(k)]
    if not clean:
        return
    ph = ",".join("?" for _ in clean)
    conn.execute(f"DELETE FROM system_kv WHERE k IN ({ph})", tuple(clean))


def mark_seed_flag(
    conn: sqlite3.Connection,
    flag_key: str,
    *,
    applied_at: str | None = None,
    done_at: str | None = None,
    on_conflict: str = "ignore",
) -> None:
    cols: list[str] = ["flag_key"]
    vals: list[str] = [str(flag_key)]
    if applied_at is not None:
        cols.append("applied_at")
        vals.append(str(applied_at))
    if done_at is not None:
        cols.append("done_at")
        vals.append(str(done_at))
    if len(cols) == 1:
        cols.append("applied_at")
        vals.append(_stamp(conn))
    col_sql = ", ".join(cols)
    ph_sql = ", ".join("?" for _ in cols)
    if on_conflict == "update":
        upd_cols = [c for c in cols if c != "flag_key"]
        set_sql = ", ".join(f"{c} = excluded.{c}" for c in upd_cols)
        conn.execute(
            f"INSERT INTO system_seed_flags ({col_sql}) VALUES ({ph_sql}) ON CONFLICT(flag_key) DO UPDATE SET {set_sql}",
            tuple(vals),
        )
    else:
        conn.execute(
            f"INSERT INTO system_seed_flags ({col_sql}) VALUES ({ph_sql}) ON CONFLICT(flag_key) DO NOTHING",
            tuple(vals),
        )
