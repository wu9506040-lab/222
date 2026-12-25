"""单表种子状态注册中心（WP-D1）：收敛分散在 system_kv / system_seed_flags / meta 的种子标记。

原则：
- 只记录“装没装过 / 何时安装 / 版本号”，绝不用于“版本变了就 DELETE 清空客户表”。
"""

from __future__ import annotations

import sqlite3
from typing import Any

from backend.app.db.connection import now_iso


def ensure_seed_state_table(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS seed_state (
            key        TEXT PRIMARY KEY,
            version    TEXT NOT NULL DEFAULT '',
            applied_at TEXT NOT NULL DEFAULT '',
            notes      TEXT NOT NULL DEFAULT ''
        )
        """
    )


def get_seed_state(conn: sqlite3.Connection, key: str) -> dict[str, Any] | None:
    ensure_seed_state_table(conn)
    row = conn.execute("SELECT key, version, applied_at, notes FROM seed_state WHERE key = ?", (str(key),)).fetchone()
    return dict(row) if row else None


def set_seed_state(conn: sqlite3.Connection, key: str, version: str, notes: str = "") -> None:
    ensure_seed_state_table(conn)
    conn.execute(
        """
        INSERT INTO seed_state (key, version, applied_at, notes)
        VALUES (?, ?, ?, ?)
        ON CONFLICT(key) DO UPDATE SET
            version = excluded.version,
            applied_at = excluded.applied_at,
            notes = excluded.notes
        """,
        (str(key), str(version), now_iso(), str(notes)[:300]),
    )


def clear_seed_state(conn: sqlite3.Connection, key: str | None = None) -> None:
    ensure_seed_state_table(conn)
    if key:
        conn.execute("DELETE FROM seed_state WHERE key = ?", (str(key),))
    else:
        conn.execute("DELETE FROM seed_state")
