"""独立可装卸演示账套服务（WP-D2）：demo_pack 安装 / 卸载 / 状态探测 / 企业快照导出（自举回灌）。

设计红线：
- blank 模式下启动链绝不调用 install_demo_pack；
- uninstall_demo_pack 清空全部业务表及分散的种子标记（system_kv/meta/system_seed_flags/seed_state），
  但严格保留不可篡改 audit_logs 与认证账号 local_users；
- install_demo_pack 严格幂等：先 uninstall 再执行完整导入链路，连续调用结果 100% 一致。
"""

from __future__ import annotations

import json
import sqlite3
from typing import Any

from backend.app.db.adapter import list_tables
from backend.app.db.cache import bump_write_version
from backend.app.db.connection import append_audit, now_iso
from backend.app.db.seed_state import clear_seed_state, get_seed_state, set_seed_state

DEMO_PACK_KEY = "demo_pack"
DEMO_PACK_VERSION = "v15.3"

_DEMO_COUNT_TABLES = (
    "skus",
    "factories",
    "warehouses",
    "production_lines",
    "work_orders",
    "sales_history",
    "warehouse_sku_stock",
    "event_calendar",
)


def _safe_count(conn: sqlite3.Connection, table: str, existing: set[str]) -> int:
    if table not in existing:
        return 0
    try:
        row = conn.execute(f"SELECT COUNT(*) AS c FROM {table}").fetchone()
        return int(row["c"] or 0) if row else 0
    except Exception:
        return 0


def get_demo_pack_status(conn: sqlite3.Connection) -> dict[str, Any]:
    existing = set(list_tables(conn))
    counts = {t: _safe_count(conn, t, existing) for t in _DEMO_COUNT_TABLES}
    state = get_seed_state(conn, DEMO_PACK_KEY)
    ent_name = ""
    as_of = ""
    if "enterprise_config" in existing:
        row = conn.execute("SELECT enterprise_name, as_of_date FROM enterprise_config WHERE id = 1").fetchone()
        if row:
            ent_name = str(row["enterprise_name"] or "")
            as_of = str(row["as_of_date"] or "")
    has_data = counts["skus"] > 0 or counts["factories"] > 0 or counts["sales_history"] > 0
    is_demo = bool(state is not None and has_data)
    mode = "demo" if is_demo else ("enterprise" if has_data else "blank")
    return {
        "mode": mode,
        "is_blank": not has_data,
        "is_demo_installed": is_demo,
        "demo_version": str(state["version"]) if state else "",
        "enterprise_name": ent_name,
        "as_of_date": as_of,
        "counts": counts,
    }


def uninstall_demo_pack(conn: sqlite3.Connection, *, actor: str = "系统") -> dict[str, Any]:
    """彻底卸载业务与演示数据，收口 system_kv / meta / system_seed_flags / seed_state，保留审计与账号。"""
    from backend.app.services import importer

    importer._clear_domain_tables(conn)
    existing = set(list_tables(conn))
    for extra in (
        "event_calendar",
        "plan_branches",
        "decision_outcomes",
        "autonomy_green_digest",
        "material_lots",
        "auto_plan_runs",
        "ai_clarifications",
        "trace_spans",
        "trace_runs",
        "kb_chunks",
        "secondary_resources",
        "sku_secondary_requirements",
        "qms_quality_holds",
        "equipment_mttr_history",
        "equipment_spare_parts",
        "storage_buffers",
        "bom_stage_precedence",
        "sku_line_rates",
        "sku_unit_conversions",
        "channels",
    ):
        if extra in existing:
            conn.execute(f"DELETE FROM {extra}")

    # 彻底清理分散的旧种子标记，杜绝 reset 后重启变四不像（E-02）
    if "system_kv" in existing:
        conn.execute(
            """
            DELETE FROM system_kv
            WHERE k LIKE 'v7_%' OR k LIKE 'v11_%' OR k LIKE 'v14_%'
               OR k LIKE 'target:%' OR k LIKE 'demo_%'
            """
        )
    if "meta" in existing:
        conn.execute("DELETE FROM meta WHERE key LIKE '%seed%' OR key LIKE 'v3_golden%' OR key LIKE 'v14_%'")
    if "enterprise_config" in existing:
        conn.execute("UPDATE enterprise_config SET enterprise_name = '', active_batch_id = '', updated_at = ? WHERE id = 1", (now_iso(),))
    clear_seed_state(conn)
    bump_write_version(conn)
    append_audit(
        conn,
        actor=actor,
        action_type="卸载演示账套",
        target_obj=DEMO_PACK_KEY,
        before_val="业务与种子标记",
        after_val="已清空至空白账套（保留审计与账号）",
        approval_status="已生效",
        notes="WP-D2 幂等重置清理",
    )
    return {"uninstalled": True, "status": get_demo_pack_status(conn)}


def install_demo_pack(conn: sqlite3.Connection, *, actor: str = "系统") -> dict[str, Any]:
    """幂等安装完整食品快消演示账套（先卸载清理再重建，保证连续两次结果完全一致）。"""
    from backend.app.services import (
        aps,
        consensus,
        data_foundation,
        events as _events_unit,
        food_factory_seed,
        importer,
        medium_factory_scale,
        profiles,
        safety_stock_engine,
        sop,
        tracing,
        v14_1_audit_fix,
    )

    uninstall_demo_pack(conn, actor=actor)
    importer.import_seed_workbooks(conn, reset=False)
    profiles.generate_profiles_for_batch(conn, "B20261207-03", generated_by="demo-pack")
    consensus.ensure_commercial_seed(conn, force_demo_seed=True)
    _events_unit.normalize_event_units(conn)
    sop.ensure_inventory_health_seeded(conn, force_demo_seed=True)
    data_foundation.ensure_v7_foundation(conn)
    data_foundation.ensure_v74_integrity(conn, allow_demo_backfill=True)
    food_factory_seed.ensure_v11_food_factory_foundation(conn)
    medium_factory_scale.ensure_v14_medium_factory_scale(conn)
    from backend.app.services import aps_enterprise_constraints

    aps_enterprise_constraints._V13_ENSURED_DBS.clear()
    aps_enterprise_constraints.ensure_v13_tables(conn, seed_demo=True)
    v14_1_audit_fix.ensure_v14_1_audit_recalibration(conn)
    from datetime import date as _date

    from backend.app.services import aps_cpsat, aps_solver

    aps_cpsat.ensure_routing_and_matrix_seeded(conn, force_demo_seed=True)
    aps_solver._normalize_legacy_downtime_seeds(conn, _date(2026, 12, 7))
    aps.ensure_aps_v3_seeded(conn, force_demo_seed=True)
    aps.sync_all_work_order_material_etas(conn)
    safety_stock_engine.ensure_event_calendar_seeded(conn, force_demo_seed=True)
    from backend.app.services import inventory_truth

    inventory_truth._LOTS_SEEDED_DBS.clear()
    inventory_truth.ensure_material_lots_seeded(conn)
    tracing.ensure_demo_traces(conn)
    set_seed_state(conn, DEMO_PACK_KEY, DEMO_PACK_VERSION, notes="官方食品快消演示账套")
    bump_write_version(conn)
    append_audit(
        conn,
        actor=actor,
        action_type="安装演示账套",
        target_obj=f"{DEMO_PACK_KEY}@{DEMO_PACK_VERSION}",
        before_val="空白账套",
        after_val="完整演示数据已安装",
        approval_status="已生效",
        notes="WP-D2 幂等安装演示包",
    )
    return {"installed": True, "status": get_demo_pack_status(conn)}


def export_enterprise_snapshot(conn: sqlite3.Connection) -> dict[str, Any]:
    """将当前账套业务主数据与交易数据导出为标准外部数据包 JSON（用于自举回灌测试）。"""
    existing = set(list_tables(conn))

    def dump(table: str, limit: int = 20000) -> list[dict[str, Any]]:
        if table not in existing:
            return []
        return [dict(r) for r in conn.execute(f"SELECT * FROM {table} LIMIT ?", (limit,)).fetchall()]

    ent_row = conn.execute("SELECT * FROM enterprise_config WHERE id = 1").fetchone() if "enterprise_config" in existing else None
    ent = dict(ent_row) if ent_row else {}
    return {
        "schema_version": "canonical-v1",
        "exported_at": now_iso(),
        "enterprise": {
            "enterprise_name": str(ent.get("enterprise_name") or ""),
            "industry_pack_id": str(ent.get("industry_tpl") or "fmcg_food"),
            "as_of_date": str(ent.get("as_of_date") or ""),
        },
        "factories": dump("factories"),
        "warehouses": dump("warehouses"),
        "channels": dump("channels"),
        "production_lines": dump("production_lines"),
        "skus": dump("skus"),
        "materials": dump("materials"),
        "bom_items": dump("bom_items"),
        "warehouse_sku_stock": dump("warehouse_sku_stock"),
        "finished_goods_inventory": dump("finished_goods_inventory"),
        "material_inventory": dump("material_inventory"),
        "sales_history": dump("sales_history"),
        "work_orders": dump("work_orders"),
        "event_calendar": dump("event_calendar"),
        "sku_unit_conversions": dump("sku_unit_conversions"),
    }


def snapshot_bytes(conn: sqlite3.Connection) -> bytes:
    return json.dumps(export_enterprise_snapshot(conn), ensure_ascii=False, indent=2).encode("utf-8")
