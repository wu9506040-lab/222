"""全链路操作快照与一键回滚服务（支持清洗、预测版本发布、APS 生效排程、MES 节拍校准）。"""

from __future__ import annotations

import json
import re
import sqlite3
from typing import Any

from backend.app.db.connection import append_audit, now_iso


def _next_snapshot_id(conn: sqlite3.Connection) -> str:
    rows = conn.execute("SELECT snapshot_id FROM operation_snapshots").fetchall()
    nums = [int(m.group(1)) for r in rows if (m := re.search(r"SNAP-(\d+)", str(r["snapshot_id"])))]
    return f"SNAP-{max(nums, default=0) + 1:04d}"


def _dump_optional(conn: sqlite3.Connection, table: str) -> list[dict[str, Any]]:
    """全量采集可选业务表（表不存在时返回空列表），保留全部列以支持删除后逐行 100% 还原。"""
    from backend.app.db.adapter import safe_execute_optional

    cur = safe_execute_optional(conn, f"SELECT * FROM {table}")
    return [dict(r) for r in cur.fetchall()] if cur is not None else []


def _restore_table_rows(conn: sqlite3.Connection, table: str, rows: list[dict[str, Any]] | None) -> None:
    """删除当前表全部行后逐行插回快照数据；表不存在时静默跳过。保证回滚后基线/共识/库存 100% 还原。"""
    from backend.app.db.adapter import safe_execute_optional

    if rows is None:
        return
    if safe_execute_optional(conn, f"DELETE FROM {table}") is None:
        return
    for r in rows:
        cols = list(r.keys())
        conn.execute(
            f"INSERT INTO {table} ({','.join(cols)}) VALUES ({','.join('?' for _ in cols)})",
            [r[c] for c in cols],
        )


def create_snapshot(
    conn: sqlite3.Connection,
    *,
    domain: str,
    action_label: str,
    target_ref: str = "",
    actor: str = "系统",
) -> str:
    """在写库动作前自动采集轻量业务快照，支持随时一键回滚。"""
    actor = (str(actor).strip() if actor is not None else "") or "系统"
    if actor.lower() in ("undefined", "null", "none"):
        actor = "系统"
    payload: dict[str, Any] = {}
    if domain == "cleaning":
        # 完整采集 sales_history 所有列，确保清洗若发生物理删行也可 100% 完整补回
        rows = [dict(r) for r in conn.execute("SELECT * FROM sales_history").fetchall()]
        payload = {"sales_rows": rows}
    elif domain == "demand":
        ent = conn.execute("SELECT active_version, active_batch_id FROM enterprise_config WHERE id = 1").fetchone()
        payload = {
            "active_version": str(ent["active_version"]) if ent else "v1.0",
            "active_batch_id": str(ent["active_batch_id"]) if ent else "",
            # 需求域全量备份：统计基线、模型择优、因子贡献、单 SKU 共识覆盖与集团共识，保证回滚后逐箱还原
            "forecast_baseline": _dump_optional(conn, "forecast_baseline"),
            "sku_model_selection": _dump_optional(conn, "sku_model_selection"),
            "factor_contributions": _dump_optional(conn, "factor_contributions"),
            "sku_consensus_overrides": _dump_optional(conn, "sku_consensus_overrides"),
            "sop_consensus": _dump_optional(conn, "sop_consensus"),
        }
    elif domain == "sop_inventory":
        # 库存/安全库存域全量备份：分仓 SKU 库存与分时段安全库存计划，回滚后精确还原
        payload = {
            "warehouse_sku_stock": _dump_optional(conn, "warehouse_sku_stock"),
            "safety_stock_schedules": _dump_optional(conn, "safety_stock_schedules"),
        }
    elif domain == "aps":
        meta = conn.execute("SELECT * FROM active_aps_meta WHERE id = 1").fetchone()
        sched = [dict(r) for r in conn.execute("SELECT * FROM active_aps_schedule").fetchall()]
        ops = [dict(r) for r in conn.execute("SELECT op_id, is_enabled, params_json FROM aps_orchestration_operators").fetchall()]
        payload = {"meta": dict(meta) if meta else None, "schedule": sched, "operators": ops}
    elif domain == "mes_rate":
        from backend.app.db.connection import resolve_plan_week_start

        cur_wk = resolve_plan_week_start(conn).isoformat()
        lines = [dict(r) for r in conn.execute("SELECT line_code, net_rate, eff_ratio FROM production_lines").fetchall()]
        future_cal = [
            dict(r)
            for r in conn.execute(
                "SELECT id, line_code, week_start, net_rate, eff_ratio, effective_cap FROM line_weekly_calendar WHERE week_start >= ?",
                (cur_wk,),
            ).fetchall()
        ]
        payload = {"lines": lines, "effective_from_week": cur_wk, "future_calendar": future_cal}
    elif domain == "config":
        # 配置与规则全量快照：用于统一变更单批准前留痕与一键回滚恢复规则、主数据与计划状态
        from backend.app.db.adapter import safe_execute_optional

        def _dump_cfg(tbl: str) -> list[dict[str, Any]]:
            cur = safe_execute_optional(conn, f"SELECT * FROM {tbl}")
            return [dict(r) for r in cur.fetchall()] if cur is not None else []

        cfg_tables = [
            "planning_policies", "production_lines", "line_weekly_calendar", "shifts_calendar",
            "downtime_events", "changeover_matrix", "sku_changeover_matrix", "sku_unit_conversions",
            "routing_operations", "sku_line_rates", "bom_items", "sku_analog_map",
            "customer_shelf_life_rules", "aps_constraints", "gov_policies", "gov_flags",
            "active_aps_meta", "active_aps_schedule", "work_orders",
        ]
        payload = {f"cfg_{t}": _dump_cfg(t) for t in cfg_tables}
    elif domain == "plan_bundle":
        # 全量主线计划快照：用于推演分支应用回主线、APS 全维度人工干预与需求调参，支持 100% 完整撤销
        from backend.app.db.adapter import safe_execute_optional

        def _dump_opt(tbl: str) -> list[dict[str, Any]]:
            cur = safe_execute_optional(conn, f"SELECT * FROM {tbl}")
            return [dict(r) for r in cur.fetchall()] if cur is not None else []

        meta = conn.execute("SELECT * FROM active_aps_meta WHERE id = 1").fetchone()
        sched = [dict(r) for r in conn.execute("SELECT * FROM active_aps_schedule").fetchall()]
        ops = [dict(r) for r in conn.execute("SELECT op_id, is_enabled, params_json FROM aps_orchestration_operators").fetchall()]
        fb_rows = [dict(r) for r in conn.execute("SELECT id, baseline_qty FROM forecast_baseline").fetchall()]
        wo_rows = [dict(r) for r in conn.execute("SELECT * FROM work_orders").fetchall()]
        line_rows = [dict(r) for r in conn.execute("SELECT * FROM production_lines").fetchall()]
        cal_rows = [dict(r) for r in conn.execute("SELECT * FROM line_weekly_calendar").fetchall()]
        payload = {
            "meta": dict(meta) if meta else None,
            "schedule": sched,
            "operators": ops,
            "forecast_baseline": fb_rows,
            "work_orders": wo_rows,
            "production_lines": line_rows,
            "line_weekly_calendar": cal_rows,
            "downtime_events": _dump_opt("downtime_events"),
            "line_daily_calendar": _dump_opt("line_daily_calendar"),
            "sku_line_rates": _dump_opt("sku_line_rates"),
            "aps_wo_interventions": _dump_opt("aps_wo_interventions"),
            "shortage_allocations": _dump_opt("shortage_allocations"),
            "sku_consensus_overrides": _dump_opt("sku_consensus_overrides"),
            "sop_consensus": _dump_opt("sop_consensus"),
            "safety_stock_borrows": _dump_opt("safety_stock_borrows"),
            "skus_econ": [
                {"sku_id": str(r["sku_id"]), "unit_cost": r["unit_cost"], "gross_margin": r["gross_margin"]}
                for r in conn.execute("SELECT sku_id, unit_cost, gross_margin FROM skus").fetchall()
            ],
        }

    snap_id = _next_snapshot_id(conn)
    conn.execute(
        """
        INSERT INTO operation_snapshots
        (snapshot_id, domain, action_label, target_ref, payload_json, status, actor, created_at, rolled_back_at)
        VALUES (?,?,?,?,?,'可回滚',?,?,'')
        """,
        (snap_id, domain, action_label, target_ref, json.dumps(payload, ensure_ascii=False), actor, now_iso()),
    )
    return snap_id


def list_snapshots(conn: sqlite3.Connection, *, domain: str = "all", limit: int = 15) -> list[dict[str, Any]]:
    if domain and domain != "all":
        rows = conn.execute(
            """
            SELECT snapshot_id, domain, action_label, target_ref, status, actor, created_at, rolled_back_at
            FROM operation_snapshots
            WHERE domain = ?
            ORDER BY created_at DESC, snapshot_id DESC
            LIMIT ?
            """,
            (domain, limit),
        ).fetchall()
    else:
        rows = conn.execute(
            """
            SELECT snapshot_id, domain, action_label, target_ref, status, actor, created_at, rolled_back_at
            FROM operation_snapshots
            ORDER BY created_at DESC, snapshot_id DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
    return [dict(r) for r in rows]


def rollback_snapshot(conn: sqlite3.Connection, *, snapshot_id: str, actor: str = "计划主管") -> dict[str, Any]:
    """一键将对应业务域回滚至快照采集前状态并记录审计。"""
    row = conn.execute("SELECT * FROM operation_snapshots WHERE snapshot_id = ?", (snapshot_id,)).fetchone()
    if row is None:
        raise ValueError(f"未找到回滚快照：{snapshot_id}")
    if str(row["status"]) == "已回滚":
        raise ValueError(f"快照 {snapshot_id} 已执行过回滚")

    domain = str(row["domain"])
    payload = json.loads(row["payload_json"] or "{}")
    ts = now_iso()
    detail = ""

    if domain == "cleaning":
        old_rows = payload.get("sales_rows") or []
        old_ids = {int(r["id"]) for r in old_rows}
        # 1) 删除清洗新增行
        cur_ids = {int(r["id"]) for r in conn.execute("SELECT id FROM sales_history").fetchall()}
        extra_ids = cur_ids - old_ids
        for eid in extra_ids:
            conn.execute("DELETE FROM sales_history WHERE id = ?", (eid,))
        # 2) 重新 INSERT 补回被清洗删除的历史行，并对仍存在的旧行恢复全量字段
        missing_ids = old_ids - cur_ids
        reinserted = 0
        for r in old_rows:
            rid = int(r["id"])
            if rid in missing_ids:
                cols = list(r.keys())
                conn.execute(
                    f"INSERT INTO sales_history ({','.join(cols)}) VALUES ({','.join('?' for _ in cols)})",
                    [r[c] for c in cols],
                )
                reinserted += 1
            else:
                update_cols = [c for c in r.keys() if c != "id"]
                set_sql = ", ".join(f"{c} = ?" for c in update_cols)
                conn.execute(
                    f"UPDATE sales_history SET {set_sql} WHERE id = ?",
                    [r[c] for c in update_cols] + [rid],
                )
        detail = f"已恢复 {len(old_rows)} 行销量记录（撤销新增 {len(extra_ids)} 行，补回被删 {reinserted} 行）"
    elif domain == "demand":
        prev_ver = str(payload.get("active_version") or "v1.0")
        prev_bid = str(payload.get("active_batch_id") or "")
        # 先逐行还原需求域明细（基线、模型择优、因子贡献、单 SKU 覆盖、集团共识），再切回生效版本
        for tbl in (
            "forecast_baseline",
            "sku_model_selection",
            "factor_contributions",
            "sku_consensus_overrides",
            "sop_consensus",
        ):
            _restore_table_rows(conn, tbl, payload.get(tbl))
        conn.execute("UPDATE forecast_versions SET status = '已归档' WHERE status = '已发布'")
        conn.execute("UPDATE forecast_versions SET status = '已发布' WHERE version = ?", (prev_ver,))
        conn.execute(
            "UPDATE enterprise_config SET active_version=?, active_batch_id=?, updated_at=? WHERE id = 1",
            (prev_ver, prev_bid, ts),
        )
        detail = f"已将线上需求预测版本回滚至 {prev_ver}（基线/模型/因子/共识逐行还原）"
    elif domain == "sop_inventory":
        _restore_table_rows(conn, "warehouse_sku_stock", payload.get("warehouse_sku_stock"))
        _restore_table_rows(conn, "safety_stock_schedules", payload.get("safety_stock_schedules"))
        detail = "已回滚分仓 SKU 库存与分时段安全库存计划至快照状态"
    elif domain == "aps":
        conn.execute("DELETE FROM active_aps_schedule")
        conn.execute("DELETE FROM active_aps_meta")
        meta = payload.get("meta")
        if isinstance(meta, dict):
            cols = list(meta.keys())
            conn.execute(
                f"INSERT INTO active_aps_meta ({','.join(cols)}) VALUES ({','.join('?' for _ in cols)})",
                [meta[c] for c in cols],
            )
        for item in payload.get("schedule") or []:
            cols = list(item.keys())
            conn.execute(
                f"INSERT INTO active_aps_schedule ({','.join(cols)}) VALUES ({','.join('?' for _ in cols)})",
                [item[c] for c in cols],
            )
        for op in payload.get("operators") or []:
            conn.execute(
                "UPDATE aps_orchestration_operators SET is_enabled=?, params_json=? WHERE op_id=?",
                (op["is_enabled"], op["params_json"], op["op_id"]),
            )
        detail = f"已恢复 APS 生效排程（{len(payload.get('schedule') or [])} 条工单记录）与算子配置"
    elif domain == "mes_rate":
        for l in payload.get("lines") or []:
            conn.execute(
                "UPDATE production_lines SET net_rate=?, eff_ratio=? WHERE line_code=?",
                (l["net_rate"], l["eff_ratio"], l["line_code"]),
            )
        # 严禁覆写历史周历：优先精确恢复快照保存的当前/未来周历行，否则仅限定 week_start >= effective_from_week
        future_cal = payload.get("future_calendar") or []
        if future_cal:
            for fc in future_cal:
                conn.execute(
                    "UPDATE line_weekly_calendar SET net_rate=?, eff_ratio=?, effective_cap=? WHERE id=?",
                    (fc["net_rate"], fc["eff_ratio"], fc["effective_cap"], fc["id"]),
                )
        else:
            from backend.app.db.connection import resolve_plan_week_start

            eff_wk = str(payload.get("effective_from_week") or resolve_plan_week_start(conn).isoformat())
            for l in payload.get("lines") or []:
                conn.execute(
                    "UPDATE line_weekly_calendar SET net_rate=?, eff_ratio=?, effective_cap=ROUND(available_hours * ?, 1) WHERE line_code=? AND week_start >= ?",
                    (l["net_rate"], l["eff_ratio"], l["net_rate"], l["line_code"], eff_wk),
                )
        detail = f"已恢复 {len(payload.get('lines') or [])} 条产线标准节拍及当前/未来周历（历史周历完整保留）"
    elif domain == "config":
        from backend.app.db.cache import bump_write_version

        restored = 0
        for tbl in [
            "planning_policies", "production_lines", "line_weekly_calendar", "shifts_calendar",
            "downtime_events", "changeover_matrix", "sku_changeover_matrix", "sku_unit_conversions",
            "routing_operations", "sku_line_rates", "bom_items", "sku_analog_map",
            "customer_shelf_life_rules", "aps_constraints", "gov_policies", "gov_flags",
            "active_aps_meta", "active_aps_schedule", "work_orders",
        ]:
            key = f"cfg_{tbl}"
            if key not in payload:
                continue
            rows = payload.get(key) or []
            conn.execute(f"DELETE FROM {tbl}")
            for r in rows:
                cols = list(r.keys())
                conn.execute(
                    f"INSERT INTO {tbl} ({','.join(cols)}) VALUES ({','.join('?' for _ in cols)})",
                    [r[c] for c in cols],
                )
            restored += len(rows)
        bump_write_version(conn)
        detail = f"已恢复配置与计划状态至快照版本（{restored} 条规则/主数据/计划记录）"
    elif domain == "plan_bundle":
        from backend.app.db.adapter import safe_execute_optional
        from backend.app.db.cache import bump_write_version

        def _restore_table(tbl: str, rows: list[dict[str, Any]] | None) -> None:
            if rows is None:
                return
            if safe_execute_optional(conn, f"DELETE FROM {tbl}") is None:
                return
            for r in rows:
                cols = list(r.keys())
                conn.execute(
                    f"INSERT INTO {tbl} ({','.join(cols)}) VALUES ({','.join('?' for _ in cols)})",
                    [r[c] for c in cols],
                )

        for fb in payload.get("forecast_baseline") or []:
            conn.execute("UPDATE forecast_baseline SET baseline_qty=? WHERE id=?", (fb["baseline_qty"], fb["id"]))
        pl_rows = payload.get("production_lines") or []
        if pl_rows and "line_name" in pl_rows[0]:
            _restore_table("production_lines", pl_rows)
        else:
            for ln in pl_rows:
                conn.execute(
                    "UPDATE production_lines SET hours_per_day=?, weekly_hours=?, net_rate=?, eff_ratio=? WHERE line_code=?",
                    (ln["hours_per_day"], ln["weekly_hours"], ln["net_rate"], ln["eff_ratio"], ln["line_code"]),
                )
        cal_rows = payload.get("line_weekly_calendar") or []
        if cal_rows and "line_code" in cal_rows[0]:
            _restore_table("line_weekly_calendar", cal_rows)
        else:
            for cal in cal_rows:
                conn.execute(
                    "UPDATE line_weekly_calendar SET hours_per_day=?, available_hours=?, effective_cap=? WHERE id=?",
                    (cal["hours_per_day"], cal["available_hours"], cal["effective_cap"], cal["id"]),
                )
        _restore_table("work_orders", payload.get("work_orders") or [])
        if "downtime_events" in payload:
            _restore_table("downtime_events", payload.get("downtime_events"))
        if "line_daily_calendar" in payload:
            _restore_table("line_daily_calendar", payload.get("line_daily_calendar"))
        if "sku_line_rates" in payload:
            _restore_table("sku_line_rates", payload.get("sku_line_rates"))
        if "aps_wo_interventions" in payload:
            _restore_table("aps_wo_interventions", payload.get("aps_wo_interventions"))
        if "shortage_allocations" in payload:
            _restore_table("shortage_allocations", payload.get("shortage_allocations"))
        if "sku_consensus_overrides" in payload:
            _restore_table("sku_consensus_overrides", payload.get("sku_consensus_overrides"))
        if "sop_consensus" in payload:
            _restore_table("sop_consensus", payload.get("sop_consensus"))
        if "safety_stock_borrows" in payload:
            _restore_table("safety_stock_borrows", payload.get("safety_stock_borrows"))
        for econ in payload.get("skus_econ") or []:
            conn.execute(
                "UPDATE skus SET unit_cost = ?, gross_margin = ? WHERE sku_id = ?",
                (econ.get("unit_cost"), econ.get("gross_margin"), econ.get("sku_id")),
            )
        conn.execute("DELETE FROM active_aps_schedule")
        conn.execute("DELETE FROM active_aps_meta")
        meta = payload.get("meta")
        if isinstance(meta, dict):
            cols = list(meta.keys())
            conn.execute(
                f"INSERT INTO active_aps_meta ({','.join(cols)}) VALUES ({','.join('?' for _ in cols)})",
                [meta[c] for c in cols],
            )
        for item in payload.get("schedule") or []:
            cols = list(item.keys())
            conn.execute(
                f"INSERT INTO active_aps_schedule ({','.join(cols)}) VALUES ({','.join('?' for _ in cols)})",
                [item[c] for c in cols],
            )
        for op in payload.get("operators") or []:
            conn.execute(
                "UPDATE aps_orchestration_operators SET is_enabled=?, params_json=? WHERE op_id=?",
                (op["is_enabled"], op["params_json"], op["op_id"]),
            )
        bump_write_version(conn)
        detail = f"已完整回滚主线计划（恢复 {len(payload.get('work_orders') or [])} 张工单、产线班制、检修、节拍与排程状态）"
    else:
        raise ValueError(f"暂不支持回滚域：{domain}")

    # 回滚完成后统一刷新跨进程写版本号（conn 必传），杜绝多 Worker 只读缓存脏读
    from backend.app.db.cache import bump_write_version

    bump_write_version(conn)

    conn.execute(
        "UPDATE operation_snapshots SET status='已回滚', rolled_back_at=? WHERE snapshot_id=?",
        (ts, snapshot_id),
    )
    append_audit(
        conn, actor=actor, action_type="一键回滚操作", target_obj=f"{snapshot_id} ({row['action_label']})",
        before_val=str(row["target_ref"]), after_val=detail, approval_status="已回滚", notes="用户触发快照一键回滚",
    )
    return {"snapshot_id": snapshot_id, "domain": domain, "detail": detail, "restored_summary": detail, "rolled_back_at": ts}
