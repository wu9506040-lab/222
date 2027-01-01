"""单表种子状态注册中心 + SCM v2 数据源种子硬门禁。

原则：
- 只记录“装没装过 / 何时安装 / 版本号”，绝不用于“版本变了就 DELETE 清空客户表”。
- P1 起按 `SCM_DATA_SOURCE` 强制隔离本地演示种子：
  - `doris` 模式：任何本地种子/seed_state 读写、7 个老演示种子脚本入口一律硬阻断；
  - `local` 模式：必须显式设置 `SCM_ALLOW_DEMO_SEED=true` 才允许离线开发/单测使用演示种子。
"""

from __future__ import annotations

import sqlite3
from typing import Any

from backend.app.config import get_settings
from backend.app.db.connection import now_iso

# 7 个必须与生产 doris 模式彻底隔离的历史演示种子脚本（含本门禁模块自身）
DEMO_SEED_SCRIPT_MODULES: tuple[str, ...] = (
    "backend/app/services/food_factory_seed.py",
    "backend/app/db/wave4a_seed.py",
    "backend/app/services/sop_inventory_seed.py",
    "backend/app/db/wave4b_seed.py",
    "backend/app/services/consensus_commercial_seed.py",
    "backend/app/db/wave4c_seed.py",
    "backend/app/db/seed_state.py",
)


class DemoSeedBlockedError(RuntimeError):
    """SCM v2 种子门禁异常：doris 模式或未显式放行的 local 模式禁止执行演示种子。"""


def get_scm_data_source() -> str:
    """读取当前数据源模式：doris | local（默认 local，兼容本地开发）。"""
    return get_settings().scm_data_source


def is_doris_mode() -> bool:
    return get_scm_data_source() == "doris"


def demo_seed_allowed() -> bool:
    """仅当 SCM_DATA_SOURCE=local 且显式 SCM_ALLOW_DEMO_SEED=true 时返回 True。"""
    settings = get_settings()
    return settings.scm_data_source == "local" and bool(settings.scm_allow_demo_seed)


def assert_demo_seed_allowed(operation: str = "local demo seed") -> bool:
    """硬门禁：不满足放行条件立即抛 DemoSeedBlockedError，绝不静默降级或回退到本地种子。"""
    settings = get_settings()
    if settings.scm_data_source == "doris":
        raise DemoSeedBlockedError(
            f"[SCM seed gate] SCM_DATA_SOURCE=doris 禁止执行本地演示种子：{operation}；"
            "doris 模式必须只读 Apache Doris 与 PG 控制面，不得导入/回退 7 个老演示种子脚本"
        )
    if not settings.scm_allow_demo_seed:
        raise DemoSeedBlockedError(
            f"[SCM seed gate] SCM_DATA_SOURCE=local 但未显式开启 SCM_ALLOW_DEMO_SEED=true，"
            f"禁止执行本地演示种子：{operation}"
        )
    return True


def seed_gate_status() -> dict[str, Any]:
    """返回当前种子门禁快照（供健康检查/审计/测试断言，不触发任何写入）。"""
    settings = get_settings()
    return {
        "data_source": settings.scm_data_source,
        "allow_demo_seed": bool(settings.scm_allow_demo_seed),
        "demo_seed_allowed": settings.scm_data_source == "local" and bool(settings.scm_allow_demo_seed),
        "blocked_demo_seed_scripts": list(DEMO_SEED_SCRIPT_MODULES),
    }


def ensure_seed_state_table(conn: sqlite3.Connection) -> None:
    assert_demo_seed_allowed("seed_state.ensure_seed_state_table")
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
    """读取本地种子状态；doris 模式/未放行 local 模式直接返回 None（不触碰本地种子表）。"""
    if not demo_seed_allowed():
        return None
    ensure_seed_state_table(conn)
    row = conn.execute("SELECT key, version, applied_at, notes FROM seed_state WHERE key = ?", (str(key),)).fetchone()
    return dict(row) if row else None


def set_seed_state(conn: sqlite3.Connection, key: str, version: str, notes: str = "") -> None:
    assert_demo_seed_allowed("seed_state.set_seed_state")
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
    assert_demo_seed_allowed("seed_state.clear_seed_state")
    ensure_seed_state_table(conn)
    if key:
        conn.execute("DELETE FROM seed_state WHERE key = ?", (str(key),))
    else:
        conn.execute("DELETE FROM seed_state")
