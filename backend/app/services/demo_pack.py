"""独立可装卸演示账套服务（WP-D2）：demo_pack 安装 / 卸载 / 状态探测 / 企业快照导出（自举回灌）。

设计红线：
- blank 模式下启动链绝不调用 install_demo_pack；
- uninstall_demo_pack 清空全部业务表及分散的种子标记（system_kv/meta/system_seed_flags/seed_state），
  但严格保留不可篡改 audit_logs 与认证账号 local_users；
- install_demo_pack 严格幂等：先 uninstall 再执行完整导入链路，连续调用结果 100% 一致。
"""

from __future__ import annotations

import json
import logging
import sqlite3
from typing import Any

from backend.app.db.adapter import list_tables
from backend.app.db.cache import bump_write_version
from backend.app.db.connection import append_audit, now_iso
from backend.app.db.seed_state import assert_demo_seed_allowed, clear_seed_state, get_seed_state, set_seed_state

_LOG = logging.getLogger(__name__)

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
    assert_demo_seed_allowed("demo_pack.uninstall_demo_pack")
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


def ensure_demo_post_migration_backfills(conn: sqlite3.Connection) -> None:
    """承接原 db/migrations.py 中的 3 项演示账套数据回填（幂等，仅非 blank 模式执行）。"""
    assert_demo_seed_allowed("demo_pack.ensure_demo_post_migration_backfills")
    # 1) 成品/原料默认 90 天保质期差异化回填
    try:
        from backend.app.services.shelf_life import material_min_shelf_life, sku_min_shelf_life

        fg_rows = conn.execute(
            """
            SELECT f.sku_id, COALESCE(s.category, '') AS category, f.min_shelf_life_days
            FROM finished_goods_inventory f
            LEFT JOIN skus s ON s.sku_id = f.sku_id
            """
        ).fetchall()
        for r in fg_rows:
            cur = int(r["min_shelf_life_days"] or 0)
            if cur not in (0, 90):
                continue
            val = sku_min_shelf_life(str(r["sku_id"]), str(r["category"] or ""))
            if val != cur:
                conn.execute(
                    "UPDATE finished_goods_inventory SET min_shelf_life_days = ? WHERE sku_id = ?",
                    (val, str(r["sku_id"])),
                )

        mat_rows = conn.execute(
            "SELECT material_id, material_type, min_shelf_life_days FROM material_inventory"
        ).fetchall()
        for r in mat_rows:
            cur = int(r["min_shelf_life_days"] or 0)
            if cur not in (0, 90):
                continue
            val = material_min_shelf_life(str(r["material_id"]), str(r["material_type"] or ""))
            if val != cur:
                conn.execute(
                    "UPDATE material_inventory SET min_shelf_life_days = ? WHERE material_id = ?",
                    (val, str(r["material_id"])),
                )
    except Exception as exc:
        _LOG.warning("ensure_demo_post_migration_backfills shelf_life skipped: %s", exc)

    # 2) 多工序路线 multi_stage_note 回填与第二张 Day 1 冻结工单 MO-2612-007
    try:
        from backend.app.services.aps_cpsat import DEFAULT_ROUTING_OPS, ensure_routing_and_matrix_seeded

        ensure_routing_and_matrix_seeded(conn, force_demo_seed=True)
        for sku_id in ("SKU-1001", "SKU-1007"):
            ops = sorted(
                [op for op in DEFAULT_ROUTING_OPS if op[0] == sku_id],
                key=lambda op: op[1],
            )
            if len(ops) < 2:
                continue
            pre, post = ops[0], ops[-1]
            note = f"前道 {pre[3]}({pre[2]}) + 静置 {pre[5]}h → 后道 {post[3]}({post[2]})"
            rows = conn.execute(
                "SELECT mo_id, item_json FROM active_aps_schedule WHERE sku_id = ?",
                (sku_id,),
            ).fetchall()
            for row in rows:
                try:
                    item = json.loads(str(row["item_json"] or "{}"))
                except (TypeError, ValueError):
                    item = {}
                if not isinstance(item, dict) or item.get("multi_stage_note"):
                    continue
                item["multi_stage_note"] = note
                conn.execute(
                    "UPDATE active_aps_schedule SET item_json = ? WHERE mo_id = ?",
                    (json.dumps(item, ensure_ascii=False), str(row["mo_id"])),
                )

        marker = "demo_seed:second_day1_frozen"
        if not conn.execute("SELECT 1 FROM system_kv WHERE k = ?", (marker,)).fetchone():
            wo = conn.execute(
                "SELECT is_frozen, freeze_note FROM work_orders WHERE mo_id = 'MO-2612-007'"
            ).fetchone()
            if wo:
                if int(wo["is_frozen"] or 0) == 0:
                    freeze_note = "已开工，冻结期内不重排（Day 1 L2 首单）"
                    conn.execute(
                        "UPDATE work_orders SET is_frozen = 1, freeze_note = ? WHERE mo_id = 'MO-2612-007'",
                        (freeze_note,),
                    )
                    active = conn.execute(
                        "SELECT item_json FROM active_aps_schedule WHERE mo_id = 'MO-2612-007'"
                    ).fetchone()
                    if active:
                        try:
                            item = json.loads(str(active["item_json"] or "{}"))
                        except (TypeError, ValueError):
                            item = {}
                        if isinstance(item, dict):
                            item["is_frozen"] = 1
                            item["freeze_note"] = freeze_note
                            conn.execute(
                                "UPDATE active_aps_schedule SET is_frozen = 1, item_json = ? WHERE mo_id = 'MO-2612-007'",
                                (json.dumps(item, ensure_ascii=False),),
                            )
                conn.execute(
                    "INSERT INTO system_kv (k, val, updated_at) VALUES (?, '1', ?)",
                    (marker, "2026-12-14"),
                )
    except Exception as exc:
        _LOG.warning("ensure_demo_post_migration_backfills aps_samples skipped: %s", exc)

    # 3) V3.2 单位统一为箱、SKU-1001..1014 节拍差异与 2 篇食品 SOP 知识库切片
    try:
        unit_done = conn.execute(
            "SELECT 1 FROM system_seed_flags WHERE flag_key = 'v32_unit_normalized_v1'"
        ).fetchone()
        if not unit_done:
            conn.execute("UPDATE skus SET unit = '箱' WHERE unit IS NULL OR TRIM(unit) IN ('', '件')")
            conn.execute("UPDATE aps_constraints SET unit = '元/箱' WHERE unit = '元/件'")
            conn.execute("UPDATE review_todos SET title = REPLACE(title, ' 件', ' 箱'), ai_advice = REPLACE(ai_advice, ' 件', ' 箱')")
            ts = now_iso()
            conn.execute(
                "INSERT INTO system_seed_flags (flag_key, applied_at, done_at) VALUES ('v32_unit_normalized_v1', ?, ?) ON CONFLICT(flag_key) DO NOTHING",
                (ts, ts),
            )
    except Exception as exc:
        _LOG.warning("ensure_demo_post_migration_backfills unit normalize skipped: %s", exc)

    try:
        seeded_rates = conn.execute("SELECT 1 FROM system_seed_flags WHERE flag_key = 'v32_sku_rates_seeded'").fetchone()
        if not seeded_rates:
            lines = {
                str(r["line_code"]): float(r["net_rate"] or 60.0)
                for r in conn.execute("SELECT line_code, net_rate FROM production_lines").fetchall()
            }
            sku_eff_factors: dict[str, float] = {
                "SKU-1001": 0.96,
                "SKU-1002": 1.05,
                "SKU-1003": 0.92,
                "SKU-1004": 1.12,
                "SKU-1005": 0.94,
                "SKU-1006": 1.06,
                "SKU-1007": 0.88,
                "SKU-1008": 1.08,
                "SKU-1009": 0.86,
                "SKU-1010": 1.04,
                "SKU-1011": 1.10,
                "SKU-1012": 0.89,
                "SKU-1013": 0.91,
                "SKU-1014": 0.96,
            }
            for s in conn.execute("SELECT sku_id, main_line FROM skus WHERE status != '停产'").fetchall():
                sid = str(s["sku_id"])
                ml = str(s["main_line"] or "")
                if not ml or ml not in lines:
                    continue
                eff = sku_eff_factors.get(sid, 1.0)
                rate = round(lines[ml] * eff, 2)
                conn.execute(
                    """
                    INSERT INTO sku_line_rates (sku_id, line_code, net_rate, eff_factor, is_primary, updated_at)
                    VALUES (?,?,?,?,1,'')
                    ON CONFLICT(sku_id, line_code) DO NOTHING
                    """,
                    (sid, ml, rate, eff),
                )
            ts = now_iso()
            conn.execute(
                "INSERT INTO system_seed_flags (flag_key, applied_at, done_at) VALUES ('v32_sku_rates_seeded', ?, ?) ON CONFLICT(flag_key) DO NOTHING",
                (ts, ts),
            )
    except Exception as exc:
        _LOG.warning("ensure_demo_post_migration_backfills sku_line_rates skipped: %s", exc)

    try:
        kb_cnt = int(conn.execute("SELECT COUNT(*) AS c FROM kb_chunks").fetchone()["c"])
        if kb_cnt == 0:
            from backend.app.services import kb_engine

            seed_docs = [
                (
                    "DOC-FMCG-SOP-01",
                    "东莞智造食品_产销计划三段时界与实单冲销规范_v3.md",
                    (
                        "# 第一章 产销计划三段时界与实单冲销\n"
                        "1. 需求时界（前 7 天）：车间已领料备货，由已确认客户实单主导，严禁随意篡改预测基线。\n"
                        "2. 计划时界（第 8–21 天）：采用实单冲减预测规则（总需求 = 实单与共识预测较大值），防止重复下单。\n"
                        "3. 滚动展望期（第 22 天及以后）：由统计基线叠加季节因子与已审批商业活动驱动中长期备料。\n\n"
                        "# 第二章 食品商超允收期与效期感知净算\n"
                        "1. 商超与 KA 渠道严格执行 1/3 剩余保质期允收红线：剩余保质期不足总保质期 1/3 的成品自动标记为临期呆滞，不得计入净需求可用库存。\n"
                        "2. 净需求核算先扣减全网三仓（东莞总仓、嘉兴中转仓、天津分仓）可用现货、在途调拨与在制工单（WIP），优先通过跨仓调拨平衡区域缺口后再安排工厂补产。\n"
                    ),
                ),
                (
                    "DOC-FMCG-SOP-02",
                    "东莞智造食品_批量成型与有限产能排产作业手册_v3.md",
                    (
                        "# 第一章 批量化成型与计划订单分层\n"
                        "1. 净需求转生产订单前须经过批量规则放大：默认按整锅/整罐 50 箱倍数向上取整、不低于最小起产量 200 箱，并计入 2% 工艺损耗率。\n"
                        "2. 交期在 7 天投放窗口内的需求下达为车间正式生产工单（MO），超出投放窗口的保持为弹性计划订单，待临近投放窗再转正。\n\n"
                        "# 第二章 有限产能排产、D1-D3 硬冻结与过敏原 CIP 深洗\n"
                        "1. 前 3 天（D1–D3）为硬冻结区，已领料开工工单严禁直接删除或拖拽改排；如遇客户紧急插单，须在模拟推演沙箱试算确认影响并走变更单审批。\n"
                        "2. 含坚果、花生、乳制品及巧克力等过敏原品项切回普通品项前，强制执行 45 分钟以上 CIP 深度清洗与检测试纸复核，严防交叉污染。\n"
                        "3. 每日凌晨 02:00 执行 ERP 与 WMS 账实核对，差异超过 0.5% 自动触发熔断锁死下游派工，待数据管理员处置隔离脏数据后解锁。\n"
                    ),
                ),
            ]
            for doc_id, fname, content in seed_docs:
                kb_engine.chunk_and_index_document(conn, doc_id=doc_id, filename=fname, raw_text=content)
    except Exception as exc:
        _LOG.warning("ensure_demo_post_migration_backfills kb_chunks skipped: %s", exc)


def install_demo_pack(conn: sqlite3.Connection, *, actor: str = "系统") -> dict[str, Any]:
    """幂等安装完整食品快消演示账套（先卸载清理再重建，保证连续两次结果完全一致）。"""
    assert_demo_seed_allowed("demo_pack.install_demo_pack")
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
    from backend.app.services import lot_lifecycle as _ll_rec
    _ll_rec.reconcile_fg_three_ledgers(conn)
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
    ensure_demo_post_migration_backfills(conn)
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
