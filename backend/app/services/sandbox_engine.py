"""V4.0 统一事件驱动快照沙箱引擎（彻底终结双轨推演打架与写死假 KPI）。

核心架构能力：
1. **全系统唯一沙箱**：所有常规试算、突发事件（急单插单、设备宕机、原料延迟、大促加量、周期重排）均落入同一套数据库持久化 `sandbox_sessions` 会话表，多 Worker / SQLite / PostgreSQL 通用，内置 TTL 自动回收。
2. **真求解器生成 3 套可执行候选工单方案**：在隔离克隆快照（SQLite `conn.backup(:memory:)` / PG `SAVEPOINT`）上运行确定性 APS + BOM + 库存引擎，输出：
   - 方案 A · 保交期冲刺方案（加班/抢修/替代料优先保 OTD）
   - 方案 B · 跨线分流平衡方案（按可配置选线权重自动路由低负荷兼容产线，控成本降瓶颈）
   - 方案 C · 拆批/低成本稳健方案（拆分急单或顺延非紧急检修，零加班稳负荷）
   每套方案附带完整新增/改线/顺延/拆合工单清单（`wo_diff`）、真实 KPI 与冲突告警。
3. **全维度自由微调 + 真实局部重排**：选中任意方案后，排产员可自由拖拽（支持班次小时级吸附）、跨线、改量、锁单/解锁、拆单、合单、增删工单、改 SKU×产线速率、调单日/批量班次加班、增删检修、启用替代料；每次微调都在克隆快照上重跑确定性引擎，将工单拖入超载瓶颈线会如实告警并反映真实负荷/交期恶化，彻底消灭写死常量的假账！
4. **多步撤销 + 逐单 Diff + 一键转正下发车间 + 完整回滚快照**：确认转正前自动拍全量 `plan_bundle` 回滚快照并签发统一变更单（`CR-...`），支持一键回滚。
"""

from __future__ import annotations

import json
import logging
import sqlite3
import uuid
from datetime import date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from backend.app.db import migrations
from backend.app.db.adapter import get_dialect
from backend.app.db.cache import bump_write_version

_LOG = logging.getLogger(__name__)
from backend.app.db.connection import append_audit
from backend.app.services import aps, aps_closed_loop, consensus, event_basket, forecasting, governance_center, industry_intel, snapshots, sop, weather

CST = ZoneInfo("Asia/Shanghai")
SANDBOX_TTL_MINUTES = 120


def _now_dt() -> datetime:
    return datetime.now(CST)


def _fmt_dt(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%d %H:%M:%S")


def _now_str() -> str:
    return _fmt_dt(_now_dt())


def _expires_str(minutes: int = SANDBOX_TTL_MINUTES) -> str:
    return _fmt_dt(_now_dt() + timedelta(minutes=max(5, int(minutes))))


def _ensure_table(conn: Any) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS sandbox_sessions (
            session_id TEXT PRIMARY KEY,
            factory TEXT NOT NULL DEFAULT 'all',
            actor TEXT NOT NULL DEFAULT '计划员',
            ops_json TEXT NOT NULL DEFAULT '[]',
            status TEXT NOT NULL DEFAULT 'active',
            created_at TEXT NOT NULL DEFAULT '',
            updated_at TEXT NOT NULL DEFAULT '',
            expires_at TEXT NOT NULL DEFAULT '',
            event_meta_json TEXT NOT NULL DEFAULT '{}',
            candidates_json TEXT NOT NULL DEFAULT '[]',
            active_candidate_id TEXT NOT NULL DEFAULT ''
        )
        """
    )
    migrations.ensure_v4_schema_columns(conn)


    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS sandbox_saved_scenarios (
            scenario_id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            tier TEXT NOT NULL DEFAULT 'saved',
            factory TEXT NOT NULL DEFAULT 'all',
            actor TEXT NOT NULL DEFAULT '计划员',
            source_session_id TEXT DEFAULT '',
            created_at TEXT NOT NULL,
            basket_json TEXT NOT NULL DEFAULT '[]',
            kpis_json TEXT NOT NULL DEFAULT '{}',
            delta_json TEXT NOT NULL DEFAULT '{}',
            note TEXT DEFAULT ''
        )
        """
    )


def purge_expired_sessions(conn: Any) -> int:
    """自动回收超时或已终结的历史沙箱会话，防止表膨胀。"""
    _ensure_table(conn)
    now_s = _now_str()
    cur = conn.execute(
        "DELETE FROM sandbox_sessions WHERE status != 'active' OR (expires_at != '' AND expires_at < ?)",
        (now_s,),
    )
    return int(cur.rowcount or 0)


def _safe_json_loads(raw: Any, fallback: Any) -> Any:
    try:
        val = json.loads(str(raw or ""))
        return val if type(val) is type(fallback) else fallback
    except Exception:
        return fallback


def _load_session(conn: Any, session_id: str) -> dict[str, Any]:
    _ensure_table(conn)
    purge_expired_sessions(conn)
    row = conn.execute(
        "SELECT * FROM sandbox_sessions WHERE session_id = ? AND status = 'active'",
        (session_id,),
    ).fetchone()
    if row is None:
        raise ValueError(f"沙箱会话不存在或已过期关闭：{session_id}")
    rdict = dict(row)
    return {
        "session_id": str(rdict["session_id"]),
        "factory": str(rdict.get("factory") or "all"),
        "actor": str(rdict.get("actor") or "计划员"),
        "created_at": str(rdict.get("created_at") or ""),
        "updated_at": str(rdict.get("updated_at") or ""),
        "expires_at": str(rdict.get("expires_at") or ""),
        "ops": _safe_json_loads(rdict.get("ops_json"), []),
        "event_meta": _safe_json_loads(rdict.get("event_meta_json"), {}),
        "candidates": _safe_json_loads(rdict.get("candidates_json"), []),
        "active_candidate_id": str(rdict.get("active_candidate_id") or ""),
    }


def _save_session_ops(
    conn: Any,
    session_id: str,
    ops: list[dict[str, Any]],
    *,
    actor: str | None = None,
    active_candidate_id: str | None = None,
) -> None:
    ts = _now_str()
    exp = _expires_str()
    sets = ["ops_json = ?", "updated_at = ?", "expires_at = ?"]
    params: list[Any] = [json.dumps(ops, ensure_ascii=False), ts, exp]
    if actor:
        sets.append("actor = ?")
        params.append(actor)
    if active_candidate_id is not None:
        sets.append("active_candidate_id = ?")
        params.append(active_candidate_id)
    params.append(session_id)
    conn.execute(f"UPDATE sandbox_sessions SET {', '.join(sets)} WHERE session_id = ?", params)


def _clone_to_memory(live_conn: Any) -> sqlite3.Connection:
    """将当前正式 SQLite 数据库毫秒级完整克隆到独立内存库（先提交挂起事务，彻底杜绝 SQLite backup 自锁）。"""
    raw_src = getattr(live_conn, "_raw", live_conn)
    if getattr(raw_src, "in_transaction", False):
        raw_src.commit()
    mem = sqlite3.connect(":memory:", check_same_thread=False)
    mem.row_factory = sqlite3.Row
    raw_src.backup(mem)
    return mem


def _describe_op(op_type: str, payload: dict[str, Any]) -> str:
    if op_type == "aps_optimize_sequence":
        return "一键少换线/少洗线智能排顺（同味/同敏聚团降 CIP 损耗）"
    if op_type == "aps_regenerate":
        m_map = {
            "keep_locked": "保留锁单局部重排",
            "clear_manual": "清空手拖恢复系统最优初稿",
            "sync_demand_full": "同步最新供需全量重排",
        }
        return f"按最新实况重新生成排产：{m_map.get(str(payload.get('mode') or 'keep_locked'), '局部重排')}"
    if op_type == "aps_drag_move":
        sh = payload.get("target_start_hour")
        sh_txt = f" +{sh}h" if sh is not None else ""
        return f"拖拽调产：{payload.get('mo_id')} → {payload.get('target_line_code')} ({payload.get('target_start_date')}{sh_txt})"
    if op_type == "aps_wo_qty_lock":
        parts = []
        if payload.get("new_qty") is not None:
            parts.append(f"改量 {payload.get('new_qty')}箱")
        if payload.get("is_locked") is not None:
            parts.append("人工锁单" if payload.get("is_locked") else "解除锁单")
        return f"微调工单 {payload.get('mo_id')}：{' / '.join(parts) or '调整'}"
    if op_type == "aps_sku_rate":
        return f"调SKU节拍：{payload.get('sku_id')}@{payload.get('line_code')} → {payload.get('net_rate') or payload.get('eff_factor')}箱/h"
    if op_type == "aps_daily_calendar":
        return f"调班次加班：{payload.get('line_code')} {payload.get('plan_date')} ({payload.get('shift_mode')})"
    if op_type == "aps_daily_calendar_batch":
        dates = payload.get("plan_dates") or []
        return f"批量调班：{payload.get('line_code')} {len(dates)}天 ({payload.get('shift_mode')})"
    if op_type == "aps_line_calendar_policy":
        return f"单线班制：{payload.get('line_code')} → {'7天连轴不停机' if payload.get('continuous_ops') else '错峰轮休'}"
    if op_type == "aps_parallel_add":
        return f"同线并排SKU：{payload.get('sku_id')} {payload.get('qty')}箱 → {payload.get('line_code')} (工位{payload.get('station_slot', 2)})"
    if op_type == "aps_wo_overlap":
        return f"调多工序重叠：{payload.get('mo_id')} (重叠{int(float(payload.get('overlap_ratio') or 0.35)*100)}%)"
    if op_type == "aps_ss_borrow_balance":
        return f"安全库存蓄水池借用平衡（{len(payload.get('adjustments') or [])} 笔）"
    if op_type == "aps_partial_delivery":
        return f"分批交付保发：{payload.get('mo_id')} 首批 {payload.get('first_batch_qty')}箱"
    if op_type == "aps_create_line":
        return f"新增备用产线：{payload.get('line_name')}"
    if op_type == "aps_downtime_create":
        return f"新增{payload.get('down_type', '停机')}({payload.get('event_category') or 'PM'})：{payload.get('line_code')} {payload.get('start_date')} ({payload.get('impact_h')}h)"
    if op_type == "aps_downtime_lifecycle":
        return f"设备处置({payload.get('action')})：#{payload.get('downtime_id')}"
    if op_type == "aps_downtime_update":
        return f"调整检修：#{payload.get('downtime_id')} → {payload.get('start_date')} ({payload.get('impact_h')}h)"
    if op_type == "aps_downtime_delete":
        return f"取消检修：#{payload.get('downtime_id')}"
    if op_type == "aps_wo_create":
        tag = "急单插队" if payload.get("is_urgent_insert") else "新增工单"
        return f"{tag}：{payload.get('sku_id')} {payload.get('qty')}箱 (交期 {payload.get('due_date')})"
    if op_type == "aps_wo_cancel":
        return f"取消工单：{payload.get('mo_id')}"
    if op_type == "aps_wo_split":
        return f"拆单：{payload.get('mo_id')} (首批 {payload.get('split_qty')}箱)"
    if op_type == "aps_wo_merge":
        return f"合单：{','.join(payload.get('mo_ids') or [])}"
    if op_type == "aps_wo_intervene":
        return f"工单干预({payload.get('action')})：{payload.get('mo_id')}"
    if op_type == "aps_line_capacity":
        return f"调整产线日产能：{payload.get('line_code')} → {payload.get('daily_capacity_cases')}箱/天"
    if op_type == "aps_shortage_allocation":
        return f"调整缺货分货比例：{payload.get('sku_id')}"
    if op_type == "sop_toggle_alternate":
        return f"{'启用' if payload.get('enabled', True) else '关闭'}替代料：{payload.get('material_id')}"
    if op_type == "sop_material_delay":
        return f"模拟原料延迟：{payload.get('material_id')} 推迟 {payload.get('delay_days', 3)} 天"
    if op_type == "demand_upsert":
        return f"需求编辑：{payload.get('sku_id') or '全盘'} {payload.get('week_start')} → {payload.get('consensus_qty')}箱"
    if op_type == "demand_bulk_adjust":
        return f"需求批量调参：{float(payload.get('pct') or 0):+.1f}%"
    if op_type == "demand_promo_apply":
        return f"多SKU促销：{payload.get('promo_name', '临时大促')} (+{payload.get('lift_pct', 20)}%)"
    if op_type == "demand_generate_wo":
        return f"净需求转工单（安全库存 {payload.get('safety_stock_days')}天 / 物流 {payload.get('transit_lead_days')}天）"
    if op_type == "cost_shock_apply":
        cats = payload.get("categories") or ["all"]
        cat_txt = "全品类" if "all" in cats else "/".join(str(c) for c in cats)
        return f"成本冲击：{cat_txt} 原料成本 {float(payload.get('cost_shock_pct') or 0):+.1f}%"
    if op_type == "aps_sync_scenario_demand":
        return f"情景需求同步至排产工单（{len(payload.get('sku_deltas') or {})} 个 SKU 需求变化）"
    return f"沙箱操作：{op_type}"


def _execute_op(conn: Any, op_type: str, payload: dict[str, Any], factory: str, actor: str) -> dict[str, Any]:
    """在指定连接（隔离克隆库 / SAVEPOINT / 正式库）上执行真实确定性操作。"""
    p = dict(payload or {})
    if op_type == "aps_optimize_sequence":
        return aps.optimize_changeover_sequence(
            conn,
            factory=factory,
            horizon_days=int(p.get("horizon_days") or 14),
            actor=actor,
            take_snapshot=False,
        )
    if op_type == "aps_regenerate":
        return aps.recompute_aps_v3(
            conn,
            factory=factory,
            horizon_days=int(p.get("horizon_days") or 14),
            actor=actor,
            mode=str(p.get("mode") or "keep_locked"),
            take_snapshot=False,
        )
    if op_type == "aps_drag_move":
        return aps_closed_loop.drag_move_work_order(
            conn,
            mo_id=str(p["mo_id"]),
            target_line_code=str(p["target_line_code"]),
            target_start_date=str(p["target_start_date"]),
            target_due_date=p.get("target_due_date"),
            target_start_hour=p.get("target_start_hour"),
            factory=factory,
            actor=actor,
        )
    if op_type == "aps_wo_qty_lock":
        return aps_closed_loop.update_work_order_qty_or_lock(
            conn,
            mo_id=str(p["mo_id"]),
            new_qty=p.get("new_qty"),
            is_locked=p.get("is_locked"),
            factory=factory,
            actor=actor,
        )
    if op_type == "aps_sku_rate":
        return aps_closed_loop.update_sku_line_rate(
            conn,
            sku_id=str(p["sku_id"]),
            line_code=str(p["line_code"]),
            net_rate=p.get("net_rate"),
            eff_factor=p.get("eff_factor"),
            factory=factory,
            actor=actor,
        )
    if op_type == "aps_daily_calendar":
        return aps_closed_loop.update_line_daily_calendar(
            conn,
            line_code=str(p["line_code"]),
            plan_date=str(p["plan_date"]),
            shift_mode=str(p.get("shift_mode") or "standard"),
            base_hours=p.get("base_hours"),
            overtime_hours=p.get("overtime_hours"),
            is_off=bool(p.get("is_off", False)),
            notes=str(p.get("notes") or ""),
            factory=factory,
            actor=actor,
        )
    if op_type == "aps_daily_calendar_batch":
        return aps_closed_loop.update_line_daily_calendar_batch(
            conn,
            line_code=str(p["line_code"]),
            plan_dates=list(p.get("plan_dates") or []),
            shift_mode=str(p.get("shift_mode") or "standard"),
            base_hours=p.get("base_hours"),
            overtime_hours=p.get("overtime_hours"),
            is_off=bool(p.get("is_off", False)),
            notes=str(p.get("notes") or ""),
            factory=factory,
            actor=actor,
        )
    if op_type == "aps_line_calendar_policy":
        return aps_closed_loop.update_line_calendar_policy(
            conn,
            line_code=str(p["line_code"]),
            continuous_ops=bool(p.get("continuous_ops", False)),
            rest_weekday=int(p.get("rest_weekday", 6)),
            parallel_stations=p.get("parallel_stations"),
            factory=factory,
            actor=actor,
        )
    if op_type == "aps_parallel_add":
        return aps_closed_loop.parallel_add_sku_to_line(
            conn,
            line_code=str(p["line_code"]),
            sku_id=str(p["sku_id"]),
            plan_date=str(p["plan_date"]),
            qty=float(p.get("qty") or 500.0),
            station_slot=int(p.get("station_slot") or 2),
            overlap_ratio=float(p.get("overlap_ratio") if p.get("overlap_ratio") is not None else 0.35),
            ss_borrow_qty=float(p.get("ss_borrow_qty") or 0.0),
            replenish_date=str(p.get("replenish_date") or ""),
            due_date=str(p.get("due_date") or ""),
            note=str(p.get("note") or ""),
            factory=factory,
            actor=actor,
        )
    if op_type == "aps_wo_overlap":
        return aps_closed_loop.update_wo_overlap_and_station(
            conn,
            mo_id=str(p["mo_id"]),
            overlap_ratio=p.get("overlap_ratio"),
            station_slot=p.get("station_slot"),
            manual_override_note=p.get("manual_override_note"),
            factory=factory,
            actor=actor,
        )
    if op_type == "aps_ss_borrow_balance":
        return aps_closed_loop.apply_safety_stock_balance(
            conn,
            adjustments=list(p.get("adjustments") or []),
            factory=factory,
            actor=actor,
        )
    if op_type == "aps_partial_delivery":
        return aps_closed_loop.apply_partial_delivery(
            conn,
            mo_id=str(p["mo_id"]),
            first_batch_qty=float(p["first_batch_qty"]),
            backorder_due_date=str(p["backorder_due_date"]),
            reason=str(p.get("reason") or ""),
            factory=factory,
            actor=actor,
        )
    if op_type == "aps_create_line":
        return aps.create_production_line(
            conn,
            line_name=str(p["line_name"]),
            factory_code=str(p.get("factory_code") or "DG"),
            category=str(p.get("category") or "通用"),
            hours_per_day=float(p.get("hours_per_day") or 8.0),
            workdays_per_wk=int(p.get("workdays_per_wk") or 6),
            net_rate=float(p.get("net_rate") or 95.0),
            changeover_min=float(p.get("changeover_min") or 15.0),
            actor=actor,
        )
    if op_type == "aps_downtime_create":
        return aps_closed_loop.create_downtime_event(
            conn,
            line_code=str(p["line_code"]),
            down_type=str(p.get("down_type") or "计划检修"),
            start_date=str(p["start_date"]),
            impact_h=float(p.get("impact_h") or 4.0),
            reason=str(p.get("reason") or ""),
            event_category=str(p.get("event_category") or ""),
            source=str(p.get("source") or ""),
            degraded_speed_pct=int(p.get("degraded_speed_pct") or 100),
            factory=factory,
            actor=actor,
        )
    if op_type == "aps_downtime_lifecycle":
        return aps_closed_loop.update_downtime_lifecycle(
            conn,
            downtime_id=int(p["downtime_id"]),
            action=str(p["action"]),
            delta_hours=float(p.get("delta_hours") or 2.0),
            actual_hours=p.get("actual_hours"),
            degraded_speed_pct=int(p.get("degraded_speed_pct") or 70),
            target_date=p.get("target_date"),
            impact_h=p.get("impact_h"),
            reason=str(p.get("reason") or ""),
            factory=factory,
            actor=actor,
        )
    if op_type == "aps_downtime_update":
        return aps_closed_loop.update_downtime_window(
            conn,
            downtime_id=int(p["downtime_id"]),
            start_date=p.get("start_date"),
            impact_h=p.get("impact_h"),
            factory=factory,
            actor=actor,
        )
    if op_type == "aps_downtime_delete":
        return aps_closed_loop.delete_downtime_event(
            conn,
            downtime_id=int(p["downtime_id"]),
            factory=factory,
            actor=actor,
        )
    if op_type == "aps_wo_create":
        return aps_closed_loop.create_work_order_managed(
            conn,
            sku_id=str(p["sku_id"]),
            line_code=str(p.get("line_code") or ""),
            qty=float(p.get("qty") or 500.0),
            due_date=str(p["due_date"]),
            priority=str(p.get("priority") or "高"),
            is_urgent_insert=bool(p.get("is_urgent_insert", False)),
            pinned_start_date=str(p.get("pinned_start_date") or ""),
            factory=factory,
            actor=actor,
        )
    if op_type == "aps_wo_cancel":
        return aps_closed_loop.cancel_work_order(
            conn,
            mo_id=str(p["mo_id"]),
            reason=str(p.get("reason") or ""),
            factory=factory,
            actor=actor,
        )
    if op_type == "aps_wo_split":
        return aps_closed_loop.split_work_order(
            conn,
            mo_id=str(p["mo_id"]),
            split_qty=float(p["split_qty"]),
            target_line_code=str(p.get("target_line_code") or ""),
            target_due_date=str(p.get("target_due_date") or ""),
            factory=factory,
            actor=actor,
        )
    if op_type == "aps_wo_merge":
        return aps_closed_loop.merge_work_orders(
            conn,
            mo_ids=list(p.get("mo_ids") or []),
            target_due_date=str(p.get("target_due_date") or ""),
            factory=factory,
            actor=actor,
        )
    if op_type == "aps_wo_intervene":
        return aps_closed_loop.apply_wo_intervention(
            conn,
            mo_id=str(p["mo_id"]),
            action=str(p["action"]),
            new_eta_date=str(p.get("new_eta_date") or ""),
            donor_mo_id=str(p.get("donor_mo_id") or ""),
            material_id=str(p.get("material_id") or ""),
            split_qty=float(p.get("split_qty") or 0.0),
            overtime_hours=int(p.get("overtime_hours") or 0),
            reason=str(p.get("reason") or ""),
            factory=factory,
            actor=actor,
        )
    if op_type == "aps_line_capacity":
        return aps_closed_loop.update_line_capacity(
            conn,
            line_code=str(p["line_code"]),
            daily_capacity_cases=p.get("daily_capacity_cases"),
            net_rate=p.get("net_rate"),
            hours_per_day=p.get("hours_per_day"),
            factory=factory,
            actor=actor,
        )
    if op_type == "aps_shortage_allocation":
        return aps_closed_loop.update_shortage_allocations(
            conn,
            sku_id=str(p["sku_id"]),
            allocations=list(p.get("allocations") or []),
            factory=factory,
            actor=actor,
        )
    if op_type == "sop_toggle_alternate":
        return sop.toggle_material_alternate(
            conn,
            str(p["material_id"]),
            enabled=bool(p.get("enabled", True)),
            actor=actor,
        )
    if op_type == "sop_material_delay":
        mid = str(p.get("material_id") or "M-003").strip().upper()
        delay_d = max(1, min(30, int(p.get("delay_days") or 3)))
        mrow = conn.execute("SELECT eta_date FROM material_inventory WHERE material_id = ?", (mid,)).fetchone()
        base_eta = str(mrow["eta_date"] or "2026-12-10")[:10] if mrow else "2026-12-10"
        try:
            new_eta = (date.fromisoformat(base_eta) + timedelta(days=delay_d)).isoformat()
        except ValueError:
            new_eta = "2026-12-14"
        conn.execute("UPDATE material_inventory SET eta_date = ? WHERE material_id = ?", (new_eta, mid))
        # 将依赖该物料的弹性工单标记为缺料待排，交由真实 APS 求解器反映真实齐套冲击
        sku_ids = [str(r["sku_id"]) for r in conn.execute("SELECT DISTINCT sku_id FROM bom_items WHERE material_id = ?", (mid,)).fetchall()]
        for sid in sku_ids:
            conn.execute(
                "UPDATE work_orders SET kitting_status = '缺料', shortage_detail = ? WHERE sku_id = ? AND is_frozen = 0",
                (f"{mid} 延迟 {delay_d} 天（新ETA {new_eta}）", sid),
            )
        conn.execute("DELETE FROM active_aps_meta")
        conn.execute("DELETE FROM active_aps_schedule")
        bump_write_version(conn)
        return {"material_id": mid, "new_eta": new_eta, "affected_skus": sku_ids}
    if op_type == "demand_upsert":
        return consensus.upsert_consensus(
            conn,
            version=str(p.get("version") or ""),
            week_start=str(p["week_start"]),
            consensus_qty=float(p["consensus_qty"]),
            actor=actor,
            sku_id=str(p.get("sku_id") or "ALL"),
            note=str(p.get("note") or ""),
        )
    if op_type == "demand_bulk_adjust":
        return consensus.bulk_adjust_demand(
            conn,
            version=p.get("version"),
            factory=factory,
            scope_type=str(p.get("scope_type") or "all"),
            scope_value=str(p.get("scope_value") or ""),
            sku_ids=p.get("sku_ids"),
            weeks=p.get("weeks"),
            pct=float(p.get("pct") or 0.0),
            actor=actor,
            note=str(p.get("note") or ""),
        )
    if op_type == "demand_promo_apply":
        return consensus.apply_promo_batch(
            conn,
            version=p.get("version"),
            factory=factory,
            sku_ids=list(p.get("sku_ids") or []),
            weeks=p.get("weeks"),
            lift_pct=float(p.get("lift_pct") or 20.0),
            extra_qty_per_sku=float(p.get("extra_qty_per_sku") or 0.0),
            discount_rate=float(p.get("discount_rate") or 0.92),
            promo_cost_yuan=float(p.get("promo_cost_yuan") or 15000.0),
            promo_name=str(p.get("promo_name") or "沙箱促销测算"),
            actor=actor,
        )
    if op_type == "demand_generate_wo":
        return consensus.generate_work_orders_from_demand(
            conn,
            version=p.get("version"),
            factory=factory,
            safety_stock_days=p.get("safety_stock_days"),
            transit_lead_days=p.get("transit_lead_days"),
            sku_safety_overrides=p.get("sku_safety_overrides"),
            actor=actor,
        )
    if op_type == "cost_shock_apply":
        return _apply_cost_shock(conn, p)
    if op_type == "aps_sync_scenario_demand":
        return _sync_scenario_demand_to_work_orders(conn, p, factory=factory, actor=actor)
    raise ValueError(f"不支持的沙箱操作类型：{op_type}")


def _apply_cost_shock(conn: Any, payload: dict[str, Any]) -> dict[str, Any]:
    """成本冲击情景：按原料成本占 COGS 约 60% 折算 SKU 单位成本与毛利率（克隆库/转正均可用，随快照回滚）。"""
    shock = float(payload.get("cost_shock_pct") or 0.0)
    cats_raw = payload.get("categories") or ["all"]
    cats = [str(c) for c in cats_raw] if isinstance(cats_raw, list) else [str(cats_raw)]
    rows = conn.execute("SELECT sku_id, category, unit_price, unit_cost, gross_margin FROM skus WHERE COALESCE(status,'') != '停产'").fetchall()
    updated = 0
    before_gm: list[float] = []
    after_gm: list[float] = []
    for r in rows:
        rd = dict(r)
        if "all" not in cats and str(rd.get("category") or "") not in cats:
            continue
        price = float(rd.get("unit_price") or 0.0)
        gm0 = float(rd.get("gross_margin") or 0.0)
        cost0 = float(rd.get("unit_cost") or 0.0) or price * (1.0 - gm0)
        if price <= 0:
            continue
        new_cost = max(0.0, cost0 * (1.0 + 0.6 * shock / 100.0))
        # 严禁把亏损保底成正毛利：成本高于售价时如实保留负毛利率（亏损预警）
        new_gm = max(-5.0, min(0.95, 1.0 - new_cost / price))
        before_gm.append(gm0)
        after_gm.append(new_gm)
        conn.execute("UPDATE skus SET unit_cost = ?, gross_margin = ? WHERE sku_id = ?", (round(new_cost, 2), round(new_gm, 4), rd["sku_id"]))
        updated += 1
    avg_delta_pt = round((sum(after_gm) - sum(before_gm)) / max(1, len(before_gm)) * 100.0, 2) if before_gm else 0.0
    return {"updated_skus": updated, "cost_shock_pct": shock, "avg_margin_delta_pt": avg_delta_pt}


def _sync_scenario_demand_to_work_orders(conn: Any, payload: dict[str, Any], *, factory: str, actor: str) -> dict[str, Any]:
    """把需求情景差值同步到排产工单池：近期增量新建弹性工单，近期减量收缩非冻结工单，随后由 APS 真实重排。"""
    sku_deltas = payload.get("sku_deltas") or {}
    near_weeks = set(str(w) for w in (payload.get("near_weeks") or []))
    created: list[dict[str, Any]] = []
    reduced: list[dict[str, Any]] = []
    for sku_id, wk_map in sku_deltas.items():
        if not isinstance(wk_map, dict):
            continue
        near_delta = sum(float(v or 0.0) for w, v in wk_map.items() if w in near_weeks or not near_weeks)
        total_delta = sum(float(v or 0.0) for v in wk_map.values())
        if abs(near_delta) < 15.0:
            continue
        sku_row = conn.execute("SELECT * FROM skus WHERE sku_id = ?", (str(sku_id),)).fetchone()
        if sku_row is None:
            continue
        sku = dict(sku_row)
        line_code = str(sku.get("main_line") or "L4").upper()
        rate_row = conn.execute(
            "SELECT net_rate FROM sku_line_rates WHERE sku_id = ? AND line_code = ?",
            (str(sku_id), line_code),
        ).fetchone()
        if rate_row is None:
            rate_row = conn.execute("SELECT net_rate FROM production_lines WHERE line_code = ?", (line_code,)).fetchone()
        net_rate = max(10.0, float((dict(rate_row).get("net_rate") if rate_row is not None else 60.0) or 60.0))
        if near_delta > 0:
            # 到期日取近期窗口最后一周周末（避免落到过去）
            wk_list = sorted(near_weeks) if near_weeks else []
            if wk_list:
                last_wk = datetime.strptime(wk_list[-1][:10], "%Y-%m-%d").date()
                due_d = last_wk + timedelta(days=6)
            else:
                due_d = date.today() + timedelta(days=5)
            due_s = due_d.isoformat()
            qty = round(float(near_delta), 0)
            for _ in range(5):
                mo_id = f"MO-SB-{uuid.uuid4().hex[:6].upper()}"
                if conn.execute("SELECT 1 FROM work_orders WHERE mo_id = ?", (mo_id,)).fetchone() is None:
                    break
            line_row = conn.execute("SELECT line_name FROM production_lines WHERE line_code = ?", (line_code,)).fetchone()
            line_name = str(dict(line_row).get("line_name") if line_row is not None else line_code)
            kit_status, kit_detail, kit_dem, kit_gap, kit_ratio = "缺料", "", 0.0, 0.0, 0.0
            try:
                from backend.app.services import aps_closed_loop as _acl

                kres = _acl.evaluate_wo_kitting(conn, str(sku_id), qty, due_date=due_s)
                kit_status = str(kres.get("kitting_status") or "缺料")
                kit_detail = str(kres.get("shortage_detail") or "")
                kit_dem = float(kres.get("mat_demand_total") or 0.0)
                kit_gap = float(kres.get("mat_gap_total") or 0.0)
                kit_ratio = float(kres.get("max_gap_ratio") or 0.0)
            except Exception:
                kit_status = "缺料"
            conn.execute(
                """
                INSERT INTO work_orders
                (mo_id, sku_id, sku_name, line_code, line_name, factory_code, plan_qty, plan_hours, setup_hours,
                 net_rate, due_date, priority, is_frozen, kitting_status, shortage_detail,
                 mat_demand_total, mat_gap_total, max_gap_ratio, notes,
                 order_level, station_slot, overlap_ratio, exec_status)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,0,?,?,?,?,?,?, 'FG', 1, 0.35, '未开工')
                """,
                (
                    mo_id, str(sku_id), str(sku.get("sku_name") or ""), line_code, line_name,
                    str(sku.get("factory_code") or (factory if factory != "all" else "DG")),
                    qty, round(qty / net_rate, 2), 0.5, round(net_rate, 1), due_s, "高",
                    kit_status, kit_detail, kit_dem, kit_gap, kit_ratio,
                    f"多因子情景需求同步（近期 {near_delta:+.0f} 箱 / 全景 {total_delta:+.0f} 箱）",
                ),
            )
            created.append({"mo_id": mo_id, "sku_id": sku_id, "qty": qty, "line_code": line_code, "due_date": due_s, "near_delta": round(near_delta, 0)})
        else:
            remaining = abs(float(near_delta))
            flex_rows = conn.execute(
                """
                SELECT mo_id, plan_qty, net_rate FROM work_orders
                WHERE sku_id = ? AND COALESCE(is_frozen,0) = 0 AND COALESCE(exec_status,'') != '已完工' AND COALESCE(plan_qty,0) > 0
                ORDER BY due_date DESC, mo_id DESC
                """,
                (str(sku_id),),
            ).fetchall()
            for fr in flex_rows:
                if remaining < 5.0:
                    break
                fd = dict(fr)
                cur_qty = float(fd.get("plan_qty") or 0.0)
                cut = min(cur_qty, remaining)
                new_qty = round(cur_qty - cut, 0)
                w_rate = max(10.0, float(fd.get("net_rate") or net_rate))
                if new_qty < 40.0:
                    new_qty = 0.0
                conn.execute(
                    "UPDATE work_orders SET plan_qty = ?, plan_hours = ?, notes = ? WHERE mo_id = ?",
                    (new_qty, round(new_qty / w_rate, 2), f"多因子情景需求收缩（近期 {near_delta:+.0f} 箱）", fd["mo_id"]),
                )
                remaining -= cut
                reduced.append({"mo_id": str(fd["mo_id"]), "sku_id": sku_id, "new_qty": new_qty, "cut": round(cut, 0)})
    return {
        "created_work_orders": len(created),
        "reduced_work_orders": len(reduced),
        "created": created[:12],
        "reduced": reduced[:12],
    }


def _extract_kpis(conn: Any, factory: str) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    aps_ov = aps.get_aps_overview(conn, factory=factory, plan_id="方案C", horizon_days=14)
    demand_bd = consensus.get_consensus_board(conn, version=None, factory=factory, horizon_weeks=8)
    mat_v3 = sop.get_materials_v3(conn, factory=factory)
    ap = aps_ov["active_plan"]
    rec = demand_bd.get("reconciliation_summary") or {}
    lines = ap.get("line_summary") or []
    max_load = max((float(x.get("load_pct") or 0.0) for x in lines), default=0.0)
    bn_line = max(lines, key=lambda x: float(x.get("load_pct") or 0.0)) if lines else None
    gap_cases = round(
        float(rec.get("total_supply_gap") if rec.get("total_supply_gap") is not None else (float(rec.get("total_aps_scheduled_qty") or 0.0) - float(rec.get("total_consensus_qty") or 0.0))),
        0,
    )
    setup_cip = round(float(ap.get("setup_hours") or 0.0) + float(ap.get("cip_hours") or 0.0), 1)
    # 真实利润核算（全站统一 SSOT 口径）：绝不捏造 ¥45/36%，真实亏损按负数计入，延期扣营收 8% 违约金
    from backend.app.services.finance_math import resolve_sku_economics

    sku_econ = {
        str(r["sku_id"]): resolve_sku_economics(r["unit_price"], r["unit_cost"], r["gross_margin"])
        for r in conn.execute("SELECT sku_id, unit_price, unit_cost, gross_margin FROM skus").fetchall()
    }
    gross_margin_yuan = 0.0
    revenue_yuan_total = 0.0
    variable_cost_yuan_total = 0.0
    pure_gross_margin_total = 0.0
    late_penalty_yuan_total = 0.0
    order_breakdown: list[dict[str, Any]] = []
    loss_sku_ids: set[str] = set()
    unpriced_sku_ids: set[str] = set()
    for it in ap.get("items") or []:
        if str(it.get("status") or "") == "已排产":
            sid = str(it.get("sku_id") or "")
            ec = sku_econ.get(sid)
            if ec is None or ec["is_unpriced"]:
                unpriced_sku_ids.add(sid)
                continue
            if ec["is_loss_making"]:
                loss_sku_ids.add(sid)
            q = float(it.get("plan_qty") or 0.0)
            up = float(ec["unit_price"])
            uc = float(ec["unit_cost"])
            rev = q * up
            vcost = q * uc
            base_profit = q * float(ec["unit_profit"])
            # 延期违约扣减营收 8%（始终扩大亏损或减少盈利，不会反过来“减少亏损”）
            late_penalty = 0.0 if it.get("on_time", True) else (rev * 0.08)
            revenue_yuan_total += rev
            variable_cost_yuan_total += vcost
            pure_gross_margin_total += base_profit
            late_penalty_yuan_total += late_penalty
            gross_margin_yuan += (base_profit - late_penalty)
            order_breakdown.append({
                "mo_id": str(it.get("mo_id") or ""),
                "sku_id": sid,
                "sku_name": str(it.get("sku_name") or sid),
                "line_code": str(it.get("line_code") or ""),
                "plan_qty": round(q, 1),
                "unit_price": round(up, 2),
                "unit_cost": round(uc, 2),
                "revenue_yuan": round(rev, 1),
                "variable_cost_yuan": round(vcost, 1),
                "gross_margin_yuan": round(base_profit, 1),
                "late_penalty_yuan": round(late_penalty, 1),
                "on_time": bool(it.get("on_time", True)),
            })
    from backend.app.services import planning_policy as _pp_sb

    _sb_pol = _pp_sb.get_shared_policy(conn)["policy"]
    setup_cip_rate = float(_sb_pol.get("changeover_downtime_cost_per_hour", 380.0) or 380.0)
    breakdown_rate = float(_sb_pol.get("breakdown_downtime_cost_per_hour", 900.0) or 900.0)
    ot_rate = float(_sb_pol.get("overtime_cost_per_hour", 1240.0) or 1240.0)

    ot_cost = float(ap.get("overtime_cost") or 0.0)
    setup_cip_loss_yuan = round(setup_cip * setup_cip_rate, 1)
    # v13.2 真实核算突发停机直接损失（空转人工 + 设备折旧 + 启停损耗，按策略中心费率核算，不含计划内年度大修 PM）
    dt_blocks = ap.get("downtime_blocks") or []
    breakdown_hours = 0.0
    for _db in dt_blocks:
        _cat = str(_db.get("event_category") or "").upper()
        _dtype = str(_db.get("down_type") or "")
        if _cat == "BD" or any(k in _dtype for k in ("突发", "故障", "停电", "限电", "急停")):
            breakdown_hours += float(_db.get("impact_h") or 0.0)
    breakdown_hours = round(breakdown_hours, 1)
    downtime_loss_yuan = round(breakdown_hours * breakdown_rate, 0)
    sales_revenue_yuan = round(revenue_yuan_total, 1)
    sales_revenue_wan = round(sales_revenue_yuan / 10000.0, 2)
    net_profit_yuan = round(pure_gross_margin_total - late_penalty_yuan_total - ot_cost - setup_cip_loss_yuan - downtime_loss_yuan, 1)
    net_profit_wan = round(net_profit_yuan / 10000.0, 2)
    order_breakdown.sort(key=lambda x: (-x["late_penalty_yuan"], -x["gross_margin_yuan"]))
    financial_whitebox = {
        "horizon_label": "14 天排程净利",
        "formula_text": "排产营收 − 物料与制造变动成本 = 预计贡献毛利；预计贡献毛利 − 换线/CIP 损耗 − 班次加班费 − 突发停机损失 − 延期违约扣款 = 14 天排程净贡献",
        "sales_revenue_yuan": sales_revenue_yuan,
        "sales_revenue_wan": sales_revenue_wan,
        "revenue_yuan": sales_revenue_yuan,
        "variable_cost_yuan": round(variable_cost_yuan_total, 1),
        "gross_margin_yuan": round(pure_gross_margin_total, 1),
        "setup_cip_hours": setup_cip,
        "setup_cip_rate_per_hour": setup_cip_rate,
        "setup_cip_loss_yuan": setup_cip_loss_yuan,
        "overtime_rate_per_hour": ot_rate,
        "overtime_cost_yuan": round(ot_cost, 1),
        "breakdown_hours": breakdown_hours,
        "breakdown_rate_per_hour": breakdown_rate,
        "downtime_loss_yuan": round(downtime_loss_yuan, 1),
        "late_penalty_yuan": round(late_penalty_yuan_total, 1),
        "net_profit_yuan": net_profit_yuan,
        "net_profit_wan": net_profit_wan,
        "scheduled_order_count": len(order_breakdown),
        "order_breakdown": order_breakdown[:15],
    }

    kpis = {
        "otd_pct": float(ap.get("otd_pct") or 0.0),
        "late_jobs": int(ap.get("late_jobs") or 0),
        "overflow_jobs": int(ap.get("overflow_jobs") or 0),
        "shortage_jobs": int(ap.get("shortage_jobs") or 0),
        "total_jobs": int(ap.get("total_jobs") or 0),
        "avg_load_pct": float(ap.get("load_pct") or 0.0),
        "max_line_load_pct": round(max_load, 1),
        "max_load_line_code": str(bn_line.get("line_code") or "") if bn_line else "",
        "bottleneck_line": str(bn_line.get("line_name") or "") if bn_line else "",
        "risk_bottleneck_line": str((aps_ov.get("bottleneck_line") or {}).get("line_name") or (bn_line.get("line_name") if bn_line else "")),
        "risk_bottleneck_load_pct": round(float((aps_ov.get("bottleneck_line") or {}).get("load_pct") or max_load), 1),
        "overloaded_days_count": int(ap.get("overloaded_days_count") or 0),
        "setup_and_cip_hours": setup_cip,
        "overtime_cost_yuan": ot_cost,
        "kitting_rate_pct": float(mat_v3.get("kpis", {}).get("kitting_rate_pct") or 0.0),
        "blocked_wo_count": int(mat_v3.get("kpis", {}).get("blocked_wo_count") or 0),
        "demand_total_qty": float(rec.get("total_consensus_qty") or 0.0),
        "scheduled_total_qty": float(rec.get("total_aps_scheduled_qty") or 0.0),
        "gap_cases": gap_cases,
        "fulfillment_rate_pct": float(rec.get("fulfillment_rate_pct") or 0.0),
        "sales_revenue_yuan": sales_revenue_yuan,
        "sales_revenue_wan": sales_revenue_wan,
        "net_profit_wan": net_profit_wan,
        "available_hours": round(float(ap.get("available_hours") or 0.0), 1),
        "breakdown_hours": breakdown_hours,
        "downtime_loss_yuan": downtime_loss_yuan,
        "loss_sku_count": len(loss_sku_ids),
        "unpriced_sku_count": len(unpriced_sku_ids),
        "financial_whitebox": financial_whitebox,
    }
    # P0-1 单一快照同源写入：确保 APS 概览与沙箱汇总表共享同一份最高负荷与核心 KPI
    aps_ov["sandbox_unified_kpis"] = dict(kpis)
    return kpis, aps_ov, demand_bd


def compute_wo_diff(formal_ov: dict[str, Any], sandbox_ov: dict[str, Any]) -> dict[str, Any]:
    """逐单 Diff 对比（正式基线 vs 沙箱方案）：清晰列出新增、取消、改线/移日/改量/状态变化工单与真实瓶颈冲突告警。"""
    f_items = {str(it["mo_id"]): it for it in (formal_ov.get("active_plan", {}).get("items") or [])}
    s_items = {str(it["mo_id"]): it for it in (sandbox_ov.get("active_plan", {}).get("items") or [])}

    added: list[dict[str, Any]] = []
    removed: list[dict[str, Any]] = []
    modified: list[dict[str, Any]] = []

    for mid, sit in s_items.items():
        if mid not in f_items:
            added.append({
                "mo_id": mid,
                "sku_id": str(sit.get("sku_id") or ""),
                "sku_name": str(sit.get("sku_name") or ""),
                "line_code": str(sit.get("line_code") or ""),
                "plan_qty": float(sit.get("plan_qty") or 0.0),
                "plan_hours": float(sit.get("plan_hours") or 0.0),
                "start_date": str(sit.get("start_date") or ""),
                "end_date": str(sit.get("end_date") or ""),
                "due_date": str(sit.get("due_date") or ""),
                "on_time": bool(sit.get("on_time", True)),
                "status": str(sit.get("status") or ""),
                "change_summary": f"新增工单 → {sit.get('line_code')} ({sit.get('start_date') or '待排'} · {float(sit.get('plan_qty') or 0):,.0f}箱)",
            })
        else:
            fit = f_items[mid]
            diffs: list[str] = []
            if str(fit.get("line_code")) != str(sit.get("line_code")):
                diffs.append(f"换线 {fit.get('line_code')}→{sit.get('line_code')}")
            if str(fit.get("start_date")) != str(sit.get("start_date")) or str(fit.get("end_date")) != str(sit.get("end_date")):
                diffs.append(f"排期 {fit.get('start_date') or '待排'}→{sit.get('start_date') or '待排'}")
            if abs(float(fit.get("plan_qty") or 0) - float(sit.get("plan_qty") or 0)) > 0.5:
                diffs.append(f"数量 {float(fit.get('plan_qty') or 0):,.0f}→{float(sit.get('plan_qty') or 0):,.0f}箱")
            if abs(float(fit.get("plan_hours") or 0) - float(sit.get("plan_hours") or 0)) > 0.2:
                diffs.append(f"工时 {fit.get('plan_hours')}h→{sit.get('plan_hours')}h")
            if str(fit.get("status")) != str(sit.get("status")):
                diffs.append(f"状态 {fit.get('status')}→{sit.get('status')}")
            elif bool(fit.get("on_time", True)) != bool(sit.get("on_time", True)):
                diffs.append("转为准时" if sit.get("on_time") else "转为延期")
            if diffs:
                modified.append({
                    "mo_id": mid,
                    "sku_id": str(sit.get("sku_id") or ""),
                    "sku_name": str(sit.get("sku_name") or ""),
                    "before_line": str(fit.get("line_code") or ""),
                    "after_line": str(sit.get("line_code") or ""),
                    "before_start": str(fit.get("start_date") or ""),
                    "after_start": str(sit.get("start_date") or ""),
                    "before_qty": float(fit.get("plan_qty") or 0.0),
                    "after_qty": float(sit.get("plan_qty") or 0.0),
                    "before_on_time": bool(fit.get("on_time", True)),
                    "after_on_time": bool(sit.get("on_time", True)),
                    "status": str(sit.get("status") or ""),
                    "change_summary": "；".join(diffs),
                })

    for mid, fit in f_items.items():
        if mid not in s_items:
            removed.append({
                "mo_id": mid,
                "sku_id": str(fit.get("sku_id") or ""),
                "sku_name": str(fit.get("sku_name") or ""),
                "line_code": str(fit.get("line_code") or ""),
                "plan_qty": float(fit.get("plan_qty") or 0.0),
                "change_summary": f"取消/合并移除 ({fit.get('line_code')} · {float(fit.get('plan_qty') or 0):,.0f}箱)",
            })

    # 基于真实求解结果汇总冲突告警（杜绝虚增利润掩盖超载）
    conflict_alerts: list[dict[str, str]] = []
    for ls in sandbox_ov.get("active_plan", {}).get("line_summary") or []:
        lp = float(ls.get("load_pct") or 0.0)
        if lp >= 95.0:
            conflict_alerts.append({
                "level": "risk" if lp >= 100.0 else "warn",
                "target": str(ls.get("line_code") or ""),
                "message": f"瓶颈产线超载告警：{ls.get('line_name')} 负荷达 {lp}%（已排 {ls.get('scheduled_hours')}h / 可用 {ls.get('available_hours')}h）",
            })
    for sit in s_items.values():
        if str(sit.get("status") or "") == "排不下":
            conflict_alerts.append({
                "level": "risk",
                "target": str(sit["mo_id"]),
                "message": f"溢出排不下：{sit['mo_id']} ({sit.get('sku_name')}) 在 {sit.get('line_code')} 产能不足",
            })
        elif str(sit.get("status") or "") == "缺料待排":
            conflict_alerts.append({
                "level": "warn",
                "target": str(sit["mo_id"]),
                "message": f"缺料拦截：{sit['mo_id']} ({sit.get('sku_name')}) — {sit.get('shortage_detail') or '原料未齐套'}",
            })
    for m in modified:
        if m["before_on_time"] and not m["after_on_time"]:
            conflict_alerts.append({
                "level": "risk",
                "target": m["mo_id"],
                "message": f"新增延期风险：{m['mo_id']} ({m['sku_name']}) 由准时变为延期（{m['change_summary']}）",
            })

    try:
        from app.services.aps_enterprise_constraints import compute_schedule_stability
    except ImportError:
        from backend.app.services.aps_enterprise_constraints import compute_schedule_stability
    base_diff = {
        "added_count": len(added),
        "removed_count": len(removed),
        "modified_count": len(modified),
        "added": added,
        "removed": removed,
        "modified": modified,
        "conflict_alerts": conflict_alerts[:12],
    }
    base_diff["schedule_stability"] = compute_schedule_stability(
        list(f_items.values()), list(s_items.values()), base_diff
    )
    return base_diff


def _evaluate_ops_on_clone(
    live_conn: Any,
    *,
    ops_list: list[dict[str, Any]],
    factory: str,
    actor: str,
    formal_bundle: tuple[dict[str, Any], dict[str, Any], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """在独立克隆快照上重放任意操作序列并通过真实求解器返回完整对比、逐单 Diff 与冲突告警。"""
    formal_kpis, formal_aps_ov, _ = formal_bundle or _extract_kpis(live_conn, factory)
    last_op_result: dict[str, Any] | None = None
    dialect = get_dialect(live_conn)

    if dialect == "sqlite":
        mem_conn = _clone_to_memory(live_conn)
        try:
            for op in ops_list:
                last_op_result = _execute_op(mem_conn, op["op_type"], op["payload"], factory, actor)
            sandbox_kpis, sb_aps_ov, sb_demand_bd = _extract_kpis(mem_conn, factory)
        finally:
            mem_conn.close()
    else:
        sp_name = f"sb_eval_{uuid.uuid4().hex[:8]}"
        live_conn.execute(f"SAVEPOINT {sp_name}")
        try:
            for op in ops_list:
                last_op_result = _execute_op(live_conn, op["op_type"], op["payload"], factory, actor)
            sandbox_kpis, sb_aps_ov, sb_demand_bd = _extract_kpis(live_conn, factory)
        finally:
            live_conn.execute(f"ROLLBACK TO SAVEPOINT {sp_name}")
            live_conn.execute(f"RELEASE SAVEPOINT {sp_name}")

    wo_diff = compute_wo_diff(formal_aps_ov, sb_aps_ov)
    extra_cost = round(sandbox_kpis["overtime_cost_yuan"] - formal_kpis["overtime_cost_yuan"], 0)
    profit_delta = round(sandbox_kpis["net_profit_wan"] - formal_kpis["net_profit_wan"], 2)
    rev_delta_yuan = round(float(sandbox_kpis.get("sales_revenue_yuan") or 0.0) - float(formal_kpis.get("sales_revenue_yuan") or 0.0), 1)
    rev_delta_wan = round(float(sandbox_kpis.get("sales_revenue_wan") or 0.0) - float(formal_kpis.get("sales_revenue_wan") or 0.0), 2)
    demand_delta = round(sandbox_kpis["demand_total_qty"] - formal_kpis["demand_total_qty"], 0)
    comparison = {
        "formal": formal_kpis,
        "sandbox": sandbox_kpis,
        "delta": {
            "otd_pct": round(sandbox_kpis["otd_pct"] - formal_kpis["otd_pct"], 1),
            "gap_cases": round(sandbox_kpis["gap_cases"] - formal_kpis["gap_cases"], 0),
            "max_line_load_pct": round(sandbox_kpis["max_line_load_pct"] - formal_kpis["max_line_load_pct"], 1),
            "avg_load_pct": round(sandbox_kpis["avg_load_pct"] - formal_kpis["avg_load_pct"], 1),
            "extra_cost_yuan": extra_cost,
            "setup_and_cip_delta_h": round(sandbox_kpis["setup_and_cip_hours"] - formal_kpis["setup_and_cip_hours"], 1),
            "kitting_delta_pct": round(sandbox_kpis["kitting_rate_pct"] - formal_kpis["kitting_rate_pct"], 1),
            "fulfillment_rate_pct": round(sandbox_kpis["fulfillment_rate_pct"] - formal_kpis["fulfillment_rate_pct"], 1),
            "late_jobs": sandbox_kpis["late_jobs"] - formal_kpis["late_jobs"],
            "sales_revenue_delta_yuan": rev_delta_yuan,
            "sales_revenue_delta_wan": rev_delta_wan,
            "net_profit_delta_wan": profit_delta,
            "demand_total_qty_delta": demand_delta,
            "demand_total_pct": round(demand_delta / formal_kpis["demand_total_qty"] * 100.0, 2) if float(formal_kpis.get("demand_total_qty") or 0) > 0 else 0.0,
            "scheduled_total_qty_delta": round(sandbox_kpis["scheduled_total_qty"] - formal_kpis["scheduled_total_qty"], 0),
        },
    }
    return {
        "comparison": comparison,
        "wo_diff": wo_diff,
        "conflict_alerts": wo_diff["conflict_alerts"],
        "aps_overview": sb_aps_ov,
        "demand_board": sb_demand_bd,
        "last_op_result": last_op_result,
    }


def _evaluate_session(live_conn: Any, session: dict[str, Any]) -> dict[str, Any]:
    factory = str(session.get("factory") or "all")
    actor = str(session.get("actor") or "计划员")
    ops_list: list[dict[str, Any]] = list(session.get("ops") or [])
    ev = _evaluate_ops_on_clone(live_conn, ops_list=ops_list, factory=factory, actor=actor)
    last_res = ev["last_op_result"] or {}
    return _compose_session_payload(session, ev, ops_list, last_res, dialect=get_dialect(live_conn))


def _compose_session_payload(
    session: dict[str, Any],
    ev: dict[str, Any],
    ops_list: list[dict[str, Any]],
    last_res: dict[str, Any] | None = None,
    *,
    dialect: str = "sqlite",
) -> dict[str, Any]:
    factory = str(session.get("factory") or "all")
    actor = str(session.get("actor") or "计划员")
    meta = session.get("event_meta") or {}
    last_res = last_res or {}
    return {
        "session_id": session["session_id"],
        "factory": factory,
        "actor": actor,
        "created_at": session["created_at"],
        "expires_at": session.get("expires_at") or "",
        "storage_mode": f"db_persistent ({dialect})",
        "event_meta": meta,
        "basket": meta.get("basket") or [],
        "basket_dirty": bool(meta.get("basket_dirty", False)),
        "basket_evaluated": bool(meta.get("basket_evaluated", False)),
        "attribution": meta.get("attribution") or [],
        "main_drivers": meta.get("main_drivers") or [],
        "evaluation_summary": str(meta.get("evaluation_summary") or ""),
        "candidates": session.get("candidates") or [],
        "active_candidate_id": session.get("active_candidate_id") or "",
        "ops_count": len(ops_list),
        "ops": [
            {
                "id": o.get("id"),
                "op_type": o.get("op_type"),
                "label": o.get("label"),
                "at": o.get("at"),
                "origin": o.get("origin") or "manual",
                "source_item": o.get("source_item") or "",
            }
            for o in ops_list
        ],
        "comparison": ev["comparison"],
        "wo_diff": ev["wo_diff"],
        "conflict_alerts": ev["conflict_alerts"],
        "aps_overview": ev["aps_overview"],
        "demand_board": ev["demand_board"],
        "last_op_summary": {
            "squeezed_orders": last_res.get("squeezed_orders") or [],
            "pushed_orders": last_res.get("pushed_orders") or [],
            "conflict_warnings": last_res.get("conflict_warnings") or [],
        },
    }


def _light_session_payload(session: dict[str, Any]) -> dict[str, Any]:
    meta = session.get("event_meta") or {}
    ops_list = list(session.get("ops") or [])
    return {
        "session_id": session["session_id"],
        "factory": str(session.get("factory") or "all"),
        "actor": str(session.get("actor") or "计划员"),
        "created_at": session["created_at"],
        "expires_at": session.get("expires_at") or "",
        "event_meta": meta,
        "basket": meta.get("basket") or [],
        "basket_dirty": bool(meta.get("basket_dirty", False)),
        "basket_evaluated": bool(meta.get("basket_evaluated", False)),
        "attribution": meta.get("attribution") or [],
        "main_drivers": meta.get("main_drivers") or [],
        "evaluation_summary": str(meta.get("evaluation_summary") or ""),
        "ops_count": len(ops_list),
        "ops": [
            {"id": o.get("id"), "op_type": o.get("op_type"), "label": o.get("label"), "at": o.get("at"),
             "origin": o.get("origin") or "manual", "source_item": o.get("source_item") or ""}
            for o in ops_list
        ],
        "lightweight": True,
    }


def _save_session_meta(conn: Any, session_id: str, meta: dict[str, Any]) -> None:
    conn.execute(
        "UPDATE sandbox_sessions SET event_meta_json = ?, updated_at = ?, expires_at = ? WHERE session_id = ?",
        (json.dumps(meta, ensure_ascii=False), _now_str(), _expires_str(), session_id),
    )


def _make_op(
    idx: int,
    op_type: str,
    payload: dict[str, Any],
    *,
    origin: str = "manual",
    source_item: str = "",
    label: str | None = None,
) -> dict[str, Any]:
    return {
        "id": f"OP-{idx:02d}",
        "op_type": op_type,
        "payload": dict(payload),
        "label": label or _describe_op(op_type, payload),
        "at": _now_str(),
        "origin": origin,
        "source_item": source_item,
    }


def _build_event_candidate_blueprints(
    live_conn: Any,
    *,
    event_params: dict[str, Any],
    formal_aps_ov: dict[str, Any],
) -> list[dict[str, Any]]:
    """根据事件类型构造 3 套真正可执行、差异鲜明的工单候选方案蓝图（均交由确定性求解器演算验证）。"""
    et = str(event_params.get("event_type") or "insert")
    sku_id = str(event_params.get("sku_id") or "SKU-1002").upper()
    line_code = str(event_params.get("line_code") or "L4").upper()
    qty = max(100.0, float(event_params.get("qty") or 500.0))
    pct = float(event_params.get("pct") or 20.0)
    hours = max(2.0, float(event_params.get("hours") or 4.0))
    delay_days = max(1, int(event_params.get("delay_days") or 3))
    mat_code = str(event_params.get("material_code") or "M-003").upper()
    day_labels = formal_aps_ov.get("day_labels") or []
    freeze_days = int(formal_aps_ov.get("freeze_days") or 3)
    flex_dates = [d["date"] for d in day_labels[freeze_days:]] or ["2026-12-10", "2026-12-11", "2026-12-12", "2026-12-14"]
    target_date = str(event_params.get("target_date") or "").strip()[:10]
    if not target_date or (day_labels and target_date < flex_dates[0]):
        target_date = flex_dates[min(2, len(flex_dates) - 1)]

    # ---- 结构化业务剧本：滞销临期去化（促销/特通/暂停补产），绝不误判为需求暴涨+扩产 ----
    if et == "clearance" or str(event_params.get("playbook_type") or "") == "slow_inventory_clearance":
        from backend.app.services import consensus as _consensus

        disc = max(5.0, min(40.0, float(event_params.get("discount_pct") or 15.0)))
        target_sid = str(event_params.get("sku_id") or "").strip().upper()
        if not target_sid:
            top_row = live_conn.execute(
                """
                SELECT sku_id FROM warehouse_sku_stock
                WHERE on_hand > 0
                ORDER BY (CAST(COALESCE(min_shelf_life_days, 90) AS REAL) / MAX(CAST(COALESCE(total_shelf_life_days, 180) AS REAL), 1)) ASC, on_hand DESC
                LIMIT 1
                """
            ).fetchone()
            target_sid = str(top_row["sku_id"]) if top_row else "SKU-1002"
        wk_rows = live_conn.execute(
            """
            SELECT DISTINCT week_start FROM forecast_baseline
            WHERE version = (SELECT active_version FROM enterprise_config WHERE id = 1)
            ORDER BY week_start LIMIT 3
            """
        ).fetchall()
        target_weeks = [str(r["week_start"]) for r in wk_rows]
        promo_weeks = target_weeks[:2] if len(target_weeks) >= 2 else target_weeks
        # 识别该 SKU 在弹性区可压减的排产工单（暂停补产）
        flex_items = [
            it for it in (formal_aps_ov.get("active_plan", {}).get("items") or [])
            if str(it.get("sku_id") or "") == target_sid and not it.get("is_frozen") and str(it.get("status") or "") in ("已排产", "排不下")
        ]
        hold_ops = [
            _make_op(2 + idx, "aps_wo_qty_lock", {"mo_id": str(it["mo_id"]), "new_qty": round(float(it.get("plan_qty") or 0.0) * 0.5, 0)})
            for idx, it in enumerate(flex_items[:2])
        ]
        return [
            {
                "candidate_id": "A",
                "title": f"方案 A · 定向促销 {disc:+.0f}% 加速去化 + 暂停补产",
                "strategy_tag": "促销去化",
                "description": f"对临期/滞销 SKU {target_sid} 未来 2 周做 {disc:.0f}% 定向促销拉动实销，同时将弹性区补产工单压减 50%，不新增任何班次或产能。",
                "ops": [
                    _make_op(1, "demand_promo_apply", {
                        "sku_ids": [target_sid], "weeks": promo_weeks, "lift_pct": disc,
                        "discount_rate": round(1.0 - disc / 100.0, 2), "promo_cost_yuan": 12000.0,
                        "promo_name": f"临期定向促销 {disc:.0f}%",
                    }),
                    *hold_ops,
                ],
            },
            {
                "candidate_id": "B",
                "title": f"方案 B · 特通/社区团购深度清仓 {min(25.0, disc + 10):.0f}% + 暂停补产",
                "strategy_tag": "特通清仓",
                "description": f"对接特通/社区团购渠道对 {target_sid} 整批让利清货，快速回笼现金并释放仓容，同步压减弹性补产。",
                "ops": [
                    _make_op(1, "demand_promo_apply", {
                        "sku_ids": [target_sid], "weeks": target_weeks, "lift_pct": min(25.0, disc + 10),
                        "discount_rate": round(1.0 - min(25.0, disc + 10) / 100.0, 2), "promo_cost_yuan": 9000.0,
                        "promo_name": f"特通深度清仓 {min(25.0, disc + 10):.0f}%",
                    }),
                    *hold_ops,
                ],
            },
            {
                "candidate_id": "C",
                "title": "方案 C · 仅温和促销去化（不调整生产）",
                "strategy_tag": "轻量去化",
                "description": f"仅对 {target_sid} 做 {max(5.0, disc - 5):.0f}% 温和促销加速周转，不改动现有排产，用于对比暂停补产的收益差。",
                "ops": [
                    _make_op(1, "demand_promo_apply", {
                        "sku_ids": [target_sid], "weeks": promo_weeks, "lift_pct": max(5.0, disc - 5),
                        "discount_rate": round(1.0 - max(5.0, disc - 5) / 100.0, 2), "promo_cost_yuan": 15000.0,
                        "promo_name": f"温和促销 {max(5.0, disc - 5):.0f}%",
                    }),
                ],
            },
        ]

    # ---- 结构化业务剧本：瓶颈产能缺口（加班/双班/换线优化，精准聚焦瓶颈产线） ----
    if et == "capacity_gap" or str(event_params.get("playbook_type") or "") == "capacity_gap":
        bn_code = str(event_params.get("line_code") or "").strip()
        if not bn_code:
            lines = formal_aps_ov.get("active_plan", {}).get("line_summary") or []
            bn_code = str(max(lines, key=lambda x: float(x.get("load_pct") or 0.0)).get("line_code")) if lines else "L2"
        ot_dates = flex_dates[:2]
        return [
            {
                "candidate_id": "A",
                "title": f"方案 A · 瓶颈产线 {bn_code} 弹性区 +4h 加班追产",
                "strategy_tag": "瓶颈加班",
                "description": f"仅在真实瓶颈产线 {bn_code} 的弹性区加开 +4h 班后加班，保持冻结区与其余产线不动，优先消化延期与排不下工单。",
                "ops": [
                    _make_op(1, "aps_daily_calendar_batch", {"line_code": bn_code, "plan_dates": ot_dates, "shift_mode": "overtime_4h", "base_hours": 8, "overtime_hours": 4, "is_off": False, "notes": "瓶颈线弹性加班追产"}),
                    _make_op(2, "aps_optimize_sequence", {"horizon_days": 14}),
                ],
            },
            {
                "candidate_id": "B",
                "title": f"方案 B · 瓶颈产线 {bn_code} 双班冲刺 + 换线合并",
                "strategy_tag": "双班冲刺",
                "description": f"在瓶颈产线 {bn_code} 弹性区开启双班（16h）并做同品类连排压缩换型，最大化吞吐但加班成本更高。",
                "ops": [
                    _make_op(1, "aps_daily_calendar_batch", {"line_code": bn_code, "plan_dates": ot_dates, "shift_mode": "double_shift", "base_hours": 16, "overtime_hours": 0, "is_off": False, "notes": "瓶颈线双班冲刺"}),
                    _make_op(2, "aps_optimize_sequence", {"horizon_days": 14}),
                ],
            },
            {
                "candidate_id": "C",
                "title": "方案 C · 不加班仅做换线排序优化",
                "strategy_tag": "零加班优化",
                "description": "不增加班次与加班成本，仅对弹性区做同品类/浅深色排序优化压缩换型与 CIP 时间，作为成本对照基线。",
                "ops": [
                    _make_op(1, "aps_optimize_sequence", {"horizon_days": 14}),
                ],
            },
        ]

    # 选出低负荷兼容产线（供方案 B 跨线分流使用）
    route_choice = aps.select_optimal_line_for_sku(live_conn, sku_id=sku_id, qty=qty, due_date=target_date, strategy_override="load_balance")
    alt_line = next((c["line_code"] for c in route_choice["candidates"] if c["line_code"] != line_code), line_code)

    if et == "insert":
        half1 = round(qty * 0.6 / 10.0) * 10
        half2 = max(50.0, round(qty - half1, 0))
        d_next = flex_dates[min(len(flex_dates) - 1, 5)]
        return [
            {
                "candidate_id": "A",
                "title": "方案 A · 主线急单插队 + 定向加班保交期",
                "strategy_tag": "保交期优先",
                "description": f"在主产线 {line_code} 插入 {sku_id} {qty:,.0f}箱急单，并在弹性区加开 +4h 加班消化新增工时，最大化保 OTD。",
                "ops": [
                    _make_op(1, "aps_wo_create", {"sku_id": sku_id, "line_code": line_code, "qty": qty, "due_date": target_date, "priority": "急", "is_urgent_insert": True, "pinned_start_date": flex_dates[0]}),
                    _make_op(2, "aps_daily_calendar", {"line_code": line_code, "plan_date": flex_dates[0], "shift_mode": "overtime_4h", "base_hours": 8, "overtime_hours": 4, "is_off": False, "notes": "方案A急单保交期加班"}),
                ],
            },
            {
                "candidate_id": "B",
                "title": f"方案 B · 跨线分流至 {alt_line}（负载均衡零加班）",
                "strategy_tag": "跨线均衡",
                "description": f"由 L1 选线策略将急单自动路由至低负荷兼容产线 {alt_line} 承接，避开主线瓶颈且零额外加班费。",
                "ops": [
                    _make_op(1, "aps_wo_create", {"sku_id": sku_id, "line_code": alt_line, "qty": qty, "due_date": target_date, "priority": "急", "is_urgent_insert": True, "pinned_start_date": flex_dates[0]}),
                ],
            },
            {
                "candidate_id": "C",
                "title": "方案 C · 拆批分期交付（低冲击稳负荷）",
                "strategy_tag": "拆单控成本",
                "description": f"将 {qty:,.0f}箱拆分为首批 {half1:,.0f}箱（{target_date}交）+ 尾批 {half2:,.0f}箱（{d_next}交），最小化对现有工单挤占。",
                "ops": [
                    _make_op(1, "aps_wo_create", {"sku_id": sku_id, "line_code": line_code, "qty": half1, "due_date": target_date, "priority": "急", "is_urgent_insert": True, "pinned_start_date": flex_dates[0]}),
                    _make_op(2, "aps_wo_create", {"sku_id": sku_id, "line_code": alt_line, "qty": half2, "due_date": d_next, "priority": "高", "is_urgent_insert": False, "pinned_start_date": flex_dates[min(3, len(flex_dates) - 1)]}),
                ],
            },
        ]

    if et == "factory":
        dt_date = target_date if target_date >= flex_dates[0] else flex_dates[0]
        rec_date = flex_dates[min(len(flex_dates) - 1, 2)]
        # 找该线一张非冻结工单供方案 B 跨线分流
        move_job = next(
            (it for it in (formal_aps_ov.get("active_plan", {}).get("items") or []) if it.get("line_code") == line_code and not it.get("is_frozen") and it.get("status") == "已排产"),
            None,
        )
        ops_b = [_make_op(1, "aps_downtime_create", {"line_code": line_code, "down_type": "突发故障", "start_date": dt_date, "impact_h": hours, "reason": f"事件沙箱：{line_code} 停机 {hours}h"})]
        if move_job:
            m_route = aps.select_optimal_line_for_sku(live_conn, sku_id=str(move_job["sku_id"]), qty=float(move_job["plan_qty"]), strategy_override="load_balance")
            tgt_l = next((c["line_code"] for c in m_route["candidates"] if c["line_code"] != line_code), alt_line)
            ops_b.append(_make_op(2, "aps_drag_move", {"mo_id": str(move_job["mo_id"]), "target_line_code": tgt_l, "target_start_date": flex_dates[1]}))
        return [
            {
                "candidate_id": "A",
                "title": f"方案 A · 登记停机 + 复产日双班追产",
                "strategy_tag": "抢工保交期",
                "description": f"登记 {line_code} {hours}h 停机并在复产日开启双班追产，快速消化顺延工单保交付率。",
                "ops": [
                    _make_op(1, "aps_downtime_create", {"line_code": line_code, "down_type": "突发故障", "start_date": dt_date, "impact_h": hours, "reason": f"事件沙箱：{line_code} 停机 {hours}h"}),
                    _make_op(2, "aps_daily_calendar", {"line_code": line_code, "plan_date": rec_date, "shift_mode": "double_shift", "base_hours": 16, "overtime_hours": 0, "is_off": False, "notes": "停机后双班追产"}),
                ],
            },
            {
                "candidate_id": "B",
                "title": "方案 B · 登记停机 + 弹性工单跨线分流",
                "strategy_tag": "跨线微创重排",
                "description": f"仅局部挪动 {line_code} 受波及的非冻结工单至低负荷兼容产线，不碰冻结区且零加班成本。",
                "ops": ops_b,
            },
            {
                "candidate_id": "C",
                "title": "方案 C · 仅顺延复产 + 启用备用高速线",
                "strategy_tag": "备线兜底",
                "description": "启用备用通用高速包装线承接后续波峰工单，确保多日负荷受控不穿模。",
                "ops": [
                    _make_op(1, "aps_downtime_create", {"line_code": line_code, "down_type": "突发故障", "start_date": dt_date, "impact_h": hours, "reason": f"事件沙箱：{line_code} 停机 {hours}h"}),
                    _make_op(2, "aps_create_line", {"line_name": "L7 应急备用线", "factory_code": "DG", "category": "通用", "hours_per_day": 8, "workdays_per_wk": 6, "net_rate": 95, "changeover_min": 15}),
                ],
            },
        ]

    if et == "material":
        alt_mat = mat_code if mat_code in ("M-003", "M-006") else "M-003"
        return [
            {
                "candidate_id": "A",
                "title": f"方案 A · 立即启用已审批替代料（{alt_mat}）解锁",
                "strategy_tag": "替代料秒解",
                "description": f"模拟 {mat_code} 延迟 {delay_days} 天后立即启用已审批替代料，释放缺料拦截工单并稳住 OTD。",
                "ops": [
                    _make_op(1, "sop_material_delay", {"material_id": mat_code, "delay_days": delay_days}),
                    _make_op(2, "sop_toggle_alternate", {"material_id": alt_mat, "enabled": True}),
                ],
            },
            {
                "candidate_id": "B",
                "title": "方案 B · 替代料 + 加班追赶受阻工单",
                "strategy_tag": "保供冲刺",
                "description": "启用替代料同时给瓶颈产线排入弹性加班，追平延迟造成的交期缺口。",
                "ops": [
                    _make_op(1, "sop_material_delay", {"material_id": mat_code, "delay_days": delay_days}),
                    _make_op(2, "sop_toggle_alternate", {"material_id": alt_mat, "enabled": True}),
                    _make_op(3, "aps_daily_calendar", {"line_code": line_code, "plan_date": flex_dates[1], "shift_mode": "overtime_4h", "base_hours": 8, "overtime_hours": 4, "is_off": False, "notes": "来料追产加班"}),
                ],
            },
            {
                "candidate_id": "C",
                "title": "方案 C · 仅评估原料延迟原始冲击（不启用替代料）",
                "strategy_tag": "风险基线",
                "description": "不采取补救措施时的真实缺料拦截与延期暴露基线，供管理层对比替代料收益。",
                "ops": [
                    _make_op(1, "sop_material_delay", {"material_id": mat_code, "delay_days": delay_days}),
                ],
            },
        ]

    # market 大促加量 / replan 周期重排
    return [
        {
            "candidate_id": "A",
            "title": f"方案 A · 需求 {pct:+.0f}% + 批量转工单 + 瓶颈双班扩能",
            "strategy_tag": "大促满产保供",
            "description": "将大促增量同步至共识预测并生成补产工单，同步在瓶颈产线弹性区连开 2 天双班承接峰值。",
            "ops": [
                _make_op(1, "demand_bulk_adjust", {"scope_type": "all", "pct": pct}),
                _make_op(2, "demand_generate_wo", {"safety_stock_days": 7, "transit_lead_days": 2}),
                _make_op(3, "aps_daily_calendar_batch", {"line_code": line_code, "plan_dates": flex_dates[:2], "shift_mode": "double_shift", "base_hours": 16, "overtime_hours": 0, "is_off": False, "notes": "大促双班保供"}),
            ],
        },
        {
            "candidate_id": "B",
            "title": f"方案 B · 需求 {pct:+.0f}% + 启用备用产线 + 替代料",
            "strategy_tag": "扩线均衡",
            "description": "启用备用通用线与已审批替代料共同承接大促增量，避免单一瓶颈产线持续超载。",
            "ops": [
                _make_op(1, "demand_bulk_adjust", {"scope_type": "all", "pct": pct}),
                _make_op(2, "aps_create_line", {"line_name": "L7 大促备用高速线", "factory_code": "DG", "category": "通用", "hours_per_day": 8, "workdays_per_wk": 6, "net_rate": 100, "changeover_min": 15}),
                _make_op(3, "sop_toggle_alternate", {"material_id": "M-003", "enabled": True}),
            ],
        },
        {
            "candidate_id": "C",
            "title": f"方案 C · 仅调整预测需求（{pct:+.0f}%）测算缺口",
            "strategy_tag": "压力测试",
            "description": "不增加任何产线班次或备线，直观暴露大促冲击下的真实产销缺口与瓶颈负荷。",
            "ops": [
                _make_op(1, "demand_bulk_adjust", {"scope_type": "all", "pct": pct}),
            ],
        },
    ]


def start_event_sandbox(
    live_conn: Any,
    *,
    event_text: str = "",
    params: dict[str, Any] | None = None,
    factory: str = "all",
    actor: str = "计划员",
    ttl_minutes: int = SANDBOX_TTL_MINUTES,
) -> dict[str, Any]:
    """统一事件驱动快照沙箱入口：解析事件 → 在隔离快照上用真实求解器演算 3 套可执行候选工单方案 → 持久化会话供自由微调。"""
    from backend.app.services import event_intent_parser

    _ensure_table(live_conn)
    purge_expired_sessions(live_conn)

    parsed_by = "structured"
    raw_t = (event_text or "").strip()
    clearance_kw = ("滞销", "临期", "清仓", "库存消化", "促销消化", "积压去化")
    if params and (params.get("event_type") or params.get("playbook_type")):
        event_params = dict(params)
        if not event_params.get("event_type"):
            event_params["event_type"] = "clearance" if event_params.get("playbook_type") == "slow_inventory_clearance" else "market"
        if event_params.get("playbook_type") == "slow_inventory_clearance":
            event_params["event_type"] = "clearance"
    elif any(k in raw_t for k in clearance_kw):
        pct_guess = 15.0
        for token in raw_t.replace("％", "%").split("%"):
            digits = "".join(ch for ch in token[-4:] if ch.isdigit())
            if digits:
                pct_guess = max(5.0, min(40.0, float(digits)))
        event_params = {
            "event_type": "clearance",
            "playbook_type": "slow_inventory_clearance",
            "discount_pct": pct_guess,
            "clear_qty": 0.0,
        }
        parsed_by = "playbook"
    else:
        if not raw_t:
            return start_sandbox(live_conn, factory=factory, actor=actor, ttl_minutes=ttl_minutes)
        parsed = event_intent_parser._parse_intent_rules(live_conn, raw_t)
        if parsed is None:
            return {
                "needs_clarification": True,
                "event_type": "clarify",
                "clarification_message": (
                    f"暂未从「{raw_t[:40]}」中识别出可量化的产销事件（系统不会乱猜参数）。"
                    "请描述具体事件，例如：客户急单（商品名+箱数+交期）、产线停机（产线+小时）、原料延迟（物料+天数）或大促加量（百分比）。"
                ),
                "examples": event_intent_parser.DEFAULT_EXAMPLES,
            }
        event_params = parsed
        parsed_by = "rule-parser"

    fac = factory or "all"
    formal_bundle = _extract_kpis(live_conn, fac)
    blueprints = _build_event_candidate_blueprints(live_conn, event_params=event_params, formal_aps_ov=formal_bundle[1])

    evaluated_candidates: list[dict[str, Any]] = []
    for bp in blueprints:
        try:
            ev = _evaluate_ops_on_clone(live_conn, ops_list=bp["ops"], factory=fac, actor=actor, formal_bundle=formal_bundle)
            evaluated_candidates.append({
                "candidate_id": bp["candidate_id"],
                "title": bp["title"],
                "subtitle": bp["description"],
                "strategy_tag": bp["strategy_tag"],
                "description": bp["description"],
                "recommended": False,
                "ops_count": len(bp["ops"]),
                "base_ops": bp["ops"],
                "comparison": ev["comparison"],
                "kpis": ev["comparison"]["sandbox"],
                "delta": ev["comparison"]["delta"],
                "wo_diff": {
                    "added_count": ev["wo_diff"]["added_count"],
                    "removed_count": ev["wo_diff"]["removed_count"],
                    "modified_count": ev["wo_diff"]["modified_count"],
                    "added": ev["wo_diff"]["added"][:6],
                    "removed": ev["wo_diff"].get("removed", [])[:6],
                    "modified": ev["wo_diff"]["modified"][:6],
                },
                "conflict_alerts": ev["conflict_alerts"][:4],
            })
        except Exception as exc:
            zero_delta = {"otd_pct": 0.0, "gap_cases": 0.0, "max_line_load_pct": 0.0, "avg_load_pct": 0.0, "extra_cost_yuan": 0.0, "fulfillment_rate_pct": 0.0, "late_jobs": 0, "net_profit_delta_wan": 0.0}
            evaluated_candidates.append({
                "candidate_id": bp["candidate_id"],
                "title": bp["title"],
                "subtitle": f"{bp['description']}（约束提示：{exc}）",
                "strategy_tag": bp["strategy_tag"],
                "description": f"{bp['description']}（约束提示：{exc}）",
                "recommended": False,
                "ops_count": 0,
                "base_ops": [],
                "comparison": {"formal": formal_bundle[0], "sandbox": formal_bundle[0], "delta": zero_delta},
                "kpis": formal_bundle[0],
                "delta": zero_delta,
                "wo_diff": {"added_count": 0, "removed_count": 0, "modified_count": 0, "added": [], "removed": [], "modified": []},
                "conflict_alerts": [{"level": "warn", "code": "constraint_warn", "target": "约束", "message": str(exc)}],
            })

    # 按真实 OTD 最高、冲突最少、成本更优综合选定推荐方案
    if evaluated_candidates:
        best_c = max(
            evaluated_candidates,
            key=lambda c: (
                float(c["kpis"].get("otd_pct") or 0.0) * 2.0
                - len(c["conflict_alerts"]) * 4.0
                - float(c["delta"].get("extra_cost_yuan") or 0.0) / 5000.0
            ),
        )
        best_c["recommended"] = True
        active_cid = best_c["candidate_id"]
        init_ops = list(best_c["base_ops"])
    else:
        active_cid = ""
        init_ops = []

    sid = f"SB-{uuid.uuid4().hex[:8].upper()}"
    ts = _now_str()
    exp = _expires_str(ttl_minutes)
    legacy_item = event_basket.item_from_event_params(live_conn, event_text or "结构化事件推演", event_params)
    event_meta = {
        "event_text": event_text or legacy_item.get("raw_input") or "",
        "parsed_by": parsed_by,
        **event_params,
        "basket": [legacy_item],
        "basket_dirty": False,
        "basket_evaluated": False,
        "basket_mode": "legacy_candidates",
        "evaluation_summary": f"单事件参考预案：{legacy_item.get('raw_input') or event_text}"[:200],
    }
    live_conn.execute(
        """
        INSERT INTO sandbox_sessions
        (session_id, factory, actor, ops_json, status, created_at, updated_at, expires_at,
         event_meta_json, candidates_json, active_candidate_id)
        VALUES (?,?,?, ?, 'active', ?,?,?, ?,?,?)
        """,
        (
            sid,
            fac,
            actor or "计划员",
            json.dumps(init_ops, ensure_ascii=False),
            ts,
            ts,
            exp,
            json.dumps(event_meta, ensure_ascii=False),
            json.dumps(evaluated_candidates, ensure_ascii=False),
            active_cid,
        ),
    )
    sess = _load_session(live_conn, sid)
    return _evaluate_session(live_conn, sess)


def select_sandbox_candidate(
    live_conn: Any,
    *,
    session_id: str,
    candidate_id: str,
    actor: str = "计划员",
) -> dict[str, Any]:
    """在统一沙箱中切换选中的候选方案（A / B / C），立即加载该方案工单供甘特图自由微调。"""
    sess = _load_session(live_conn, session_id)
    cands = list(sess.get("candidates") or [])
    cid = candidate_id.strip().upper()
    chosen = next((c for c in cands if str(c.get("candidate_id")).upper() == cid), None)
    if chosen is None:
        raise ValueError(f"沙箱 {session_id} 中未找到候选方案 {cid}")
    new_ops = list(chosen.get("base_ops") or [])
    _save_session_ops(live_conn, session_id, new_ops, actor=actor or sess["actor"], active_candidate_id=cid)
    sess["ops"] = new_ops
    sess["active_candidate_id"] = cid
    return _evaluate_session(live_conn, sess)


# ============================================================================
# v12 多因子事件篮子（手动输入 / 行业情报 / 天气信号统一入篮 + 组合推演）
# ============================================================================

MAX_BASKET_ITEMS = 12


def _demand_matrix(conn: Any, factory: str, version: str, weeks: list[str]) -> dict[tuple[str, str], float]:
    rows = forecasting.get_three_layer_weekly_rows(conn, version=version, factory=factory)
    wk_set = set(weeks)
    out: dict[tuple[str, str], float] = {}
    for r in rows:
        wk = str(r.get("week_start") or "")[:10]
        if wk in wk_set:
            out[(str(r.get("sku_id") or ""), wk)] = float(r.get("current_qty") or 0.0)
    return out


def _avg_gross_margin(conn: Any, categories: list[str]) -> float:
    rows = conn.execute("SELECT category, gross_margin FROM skus WHERE COALESCE(status,'') != '停产'").fetchall()
    vals = [
        float(r["gross_margin"] or 0.0)
        for r in rows
        if "all" in categories or str(r["category"] or "") in categories
    ]
    return sum(vals) / len(vals) if vals else 0.0


def _next_basket_item_id(items: list[dict[str, Any]]) -> str:
    nums: list[int] = []
    for it in items:
        mid = str(it.get("id") or "")
        if mid.startswith("B-"):
            try:
                nums.append(int(mid.split("-", 1)[1]))
            except ValueError:
                pass
    return f"B-{max(nums, default=0) + 1:02d}"


def parse_basket_preview(live_conn: Any, *, raw_input: str, factory: str = "all") -> dict[str, Any]:
    parsed = event_basket.parse_manual_input(live_conn, raw_input, factory=factory)
    return {"raw_input": str(raw_input or ""), "parsed": parsed, "factory": factory or "all"}


def add_basket_item(
    live_conn: Any,
    *,
    session_id: str,
    raw_input: str = "",
    source_type: str = "manual",
    source_ref: dict[str, Any] | None = None,
    preset: dict[str, Any] | None = None,
    intel_id: str = "",
    location: str = "",
    start_date: str = "",
    end_date: str = "",
    actor: str | None = None,
) -> dict[str, Any]:
    """向事件篮子加入一条手动消息 / 行业情报 / 天气信号，仅更新会话，不跑求解器、不写正式库。"""
    sess = _load_session(live_conn, session_id)
    meta = dict(sess.get("event_meta") or {})
    items = list(meta.get("basket") or [])
    if len(items) >= MAX_BASKET_ITEMS:
        raise ValueError(f"事件篮子最多容纳 {MAX_BASKET_ITEMS} 条信号，请先删除不需要的条目")
    item = event_basket.create_item(
        live_conn,
        item_id=_next_basket_item_id(items),
        raw_input=raw_input,
        source_type=source_type,
        source_ref=source_ref,
        preset=preset,
        intel_id=intel_id,
        weather_spec={"location": location, "start_date": start_date, "end_date": end_date} if str(source_type).lower() == "weather" else None,
        factory=str(sess.get("factory") or "all"),
    )
    items.append(item)
    meta["basket"] = items
    meta["basket_dirty"] = True
    meta["basket_evaluated"] = False
    meta["basket_touched_at"] = _now_str()
    _save_session_meta(live_conn, session_id, meta)
    if actor:
        live_conn.execute("UPDATE sandbox_sessions SET actor = ? WHERE session_id = ?", (actor, session_id))
    sess = _load_session(live_conn, session_id)
    return _light_session_payload(sess)


def import_basket_items(
    live_conn: Any,
    *,
    session_id: str,
    specs: list[dict[str, Any]],
    actor: str | None = None,
) -> dict[str, Any]:
    """批量带入（多条情报/天气/手输消息一次入篮）。"""
    sess = _load_session(live_conn, session_id)
    meta = dict(sess.get("event_meta") or {})
    items = list(meta.get("basket") or [])
    if not specs:
        raise ValueError("没有可带入的事件篮子条目")
    if len(items) + len(specs) > MAX_BASKET_ITEMS:
        raise ValueError(f"事件篮子最多容纳 {MAX_BASKET_ITEMS} 条信号，当前已有 {len(items)} 条")
    created: list[str] = []
    for spec in specs:
        sp = dict(spec or {})
        st = str(sp.get("source_type") or "manual").lower()
        item = event_basket.create_item(
            live_conn,
            item_id=_next_basket_item_id(items),
            raw_input=str(sp.get("raw_input") or ""),
            source_type=st,
            source_ref=sp.get("source_ref"),
            preset=sp.get("preset"),
            intel_id=str(sp.get("intel_id") or ""),
            weather_spec={"location": sp.get("location"), "start_date": sp.get("start_date"), "end_date": sp.get("end_date")} if st == "weather" else None,
            factory=str(sess.get("factory") or "all"),
            enabled=bool(sp.get("enabled", True)),
        )
        items.append(item)
        created.append(item["id"])
    meta["basket"] = items
    meta["basket_dirty"] = True
    meta["basket_evaluated"] = False
    meta["basket_touched_at"] = _now_str()
    _save_session_meta(live_conn, session_id, meta)
    if actor:
        live_conn.execute("UPDATE sandbox_sessions SET actor = ? WHERE session_id = ?", (actor, session_id))
    sess2 = _load_session(live_conn, session_id)
    payload = _light_session_payload(sess2)
    payload["added_ids"] = created
    return payload


def update_basket_item(
    live_conn: Any,
    *,
    session_id: str,
    item_id: str,
    raw_input: str | None = None,
    enabled: bool | None = None,
    params_patch: dict[str, Any] | None = None,
) -> dict[str, Any]:
    sess = _load_session(live_conn, session_id)
    meta = dict(sess.get("event_meta") or {})
    items = list(meta.get("basket") or [])
    idx = next((i for i, it in enumerate(items) if str(it.get("id")) == str(item_id)), -1)
    if idx < 0:
        raise ValueError(f"事件篮子中未找到条目：{item_id}")
    updated = event_basket.update_item(
        live_conn, items[idx], raw_input=raw_input, enabled=enabled, params_patch=params_patch,
        factory=str(sess.get("factory") or "all"),
    )
    items[idx] = updated
    meta["basket"] = items
    meta["basket_dirty"] = True
    meta["basket_evaluated"] = False
    meta["basket_touched_at"] = _now_str()
    _save_session_meta(live_conn, session_id, meta)
    return _light_session_payload(_load_session(live_conn, session_id))


def remove_basket_item(live_conn: Any, *, session_id: str, item_id: str) -> dict[str, Any]:
    sess = _load_session(live_conn, session_id)
    meta = dict(sess.get("event_meta") or {})
    items = list(meta.get("basket") or [])
    nxt = [it for it in items if str(it.get("id")) != str(item_id)]
    if len(nxt) == len(items):
        raise ValueError(f"事件篮子中未找到条目：{item_id}")
    meta["basket"] = nxt
    meta["basket_dirty"] = True
    meta["basket_evaluated"] = False
    meta["basket_touched_at"] = _now_str()
    _save_session_meta(live_conn, session_id, meta)
    return _light_session_payload(_load_session(live_conn, session_id))


def clear_basket(live_conn: Any, *, session_id: str) -> dict[str, Any]:
    sess = _load_session(live_conn, session_id)
    meta = dict(sess.get("event_meta") or {})
    meta["basket"] = []
    meta["basket_dirty"] = False
    meta["basket_evaluated"] = False
    meta["attribution"] = []
    meta["main_drivers"] = []
    meta["evaluation_summary"] = ""
    meta["basket_touched_at"] = _now_str()
    _save_session_meta(live_conn, session_id, meta)
    # 清空篮子时同步移除仅由篮子生成的操作，保留用户手工操作
    manual_ops = [o for o in (sess.get("ops") or []) if (o.get("origin") or "manual") == "manual"]
    _save_session_ops(live_conn, session_id, manual_ops)
    return _light_session_payload(_load_session(live_conn, session_id))


def _evaluate_basket_on_clone(
    live_conn: Any,
    *,
    session: dict[str, Any],
    items: list[dict[str, Any]],
    actor: str,
) -> dict[str, Any]:
    factory = str(session.get("factory") or "all")
    formal_bundle = _extract_kpis(live_conn, factory)
    formal_kpis, formal_aps_ov, _ = formal_bundle
    ver, future_weeks, _as_of = event_basket._week_axis(live_conn)
    target_weeks = future_weeks[:8]
    if not target_weeks:
        raise ValueError("当前没有可用预测周轴，无法推演")
    base_matrix = _demand_matrix(live_conn, factory, ver, target_weeks)
    enabled_items = [it for it in items if it.get("enabled", True)]
    item_plan: list[tuple[dict[str, Any], list[dict[str, Any]]]] = []
    for it in enabled_items:
        ops = event_basket.item_ops(live_conn, it, factory=factory)
        if ops:
            item_plan.append((it, ops))
    if not item_plan:
        raise ValueError("事件篮子中没有已启用且可量化的因子：请勾选条目，或编辑幅度（0% 不产生操作）后再综合推演")
    manual_ops = [
        o for o in (session.get("ops") or [])
        if (o.get("origin") or "manual") == "manual"
        and not (o.get("op_type") == "aps_regenerate" and (o.get("payload") or {}).get("_basket_generated"))
        and o.get("op_type") != "aps_sync_scenario_demand"
    ]

    def evaluate_in_conn(conn: Any, dialect: str) -> dict[str, Any]:
        prev_matrix = dict(base_matrix)
        attribution: list[dict[str, Any]] = []
        run_ops: list[dict[str, Any]] = []
        op_seq = 1
        has_replan_need = False
        for it, descriptors in item_plan:
            parsed = it.get("parsed") or {}
            params = parsed.get("params") or {}
            ft = str(params.get("factor_type") or parsed.get("factor_type") or "demand")
            cats = [str(c) for c in (params.get("categories") or ["all"])]
            gm_before = _avg_gross_margin(conn, cats) if ft == "cost" else None
            for d in descriptors:
                _execute_op(conn, d["op_type"], d["payload"], factory, actor)
                op = _make_op(op_seq, d["op_type"], d["payload"], origin="basket", source_item=str(it.get("id") or ""), label=d.get("label"))
                run_ops.append(op)
                op_seq += 1
            has_replan_need = True
            after_matrix = _demand_matrix(conn, factory, ver, target_weeks)
            direct_delta = round(sum(after_matrix.values()) - sum(prev_matrix.values()), 1)
            if ft == "cost":
                gm_after = _avg_gross_margin(conn, cats)
                gm_delta = round((gm_after - (gm_before or 0.0)) * 100.0, 2)
                shock = float(params.get("cost_shock_pct") or 0.0)
                effect = f"受影响品类平均毛利率 {gm_delta:+.2f} 个百分点（原料成本 {shock:+.1f}% 情景）"
                extra = {"gross_margin_delta_pt": gm_delta}
            elif ft == "capacity":
                line = str(params.get("line_code") or "L4")
                hours = float(params.get("hours") or 4.0)
                effect = f"{line} 停机 {hours:g} 小时，占用可用产能并影响工单准时率"
                extra = {"line_code": line, "hours": hours}
            elif ft == "supply":
                mid = str(params.get("material_id") or "M-003")
                days = int(params.get("delay_days") or 2)
                effect = f"{mid} 到货延迟 {days} 天，影响相关工单齐套与在制排程"
                extra = {"material_id": mid, "delay_days": days}
            else:
                pct = float(params.get("pct") or 0.0)
                effect = f"需求直接变化 {direct_delta:+,.0f} 箱（篮子参数 {pct:+.1f}%，{'/'.join(cats) if 'all' not in cats else '全品类'}）"
                extra = {"pct": pct}
            attribution.append(
                {
                    "item_id": str(it.get("id") or ""),
                    "source_type": str(it.get("source_type") or "manual"),
                    "source_label": str(it.get("source_label") or ""),
                    "raw_input": str(it.get("raw_input") or ""),
                    "factor_type": ft,
                    "factor_label": str(parsed.get("factor_label") or ""),
                    "direct_demand_delta_qty": direct_delta,
                    "effect_summary": effect,
                    **extra,
                }
            )
            prev_matrix = after_matrix

        # 需求差值 → 同步近期弹性工单 → 真实 APS 重排
        sku_deltas: dict[str, dict[str, float]] = {}
        all_keys = set(base_matrix.keys()) | set(prev_matrix.keys())
        for key in all_keys:
            sku_id, wk = key
            delta = round(float(prev_matrix.get(key, 0.0)) - float(base_matrix.get(key, 0.0)), 1)
            if abs(delta) >= 0.5:
                sku_deltas.setdefault(sku_id, {})[wk] = delta
        near_weeks = target_weeks[:2]
        if sku_deltas:
            sync_payload = {"sku_deltas": sku_deltas, "near_weeks": near_weeks, "_basket_generated": True}
            _execute_op(conn, "aps_sync_scenario_demand", sync_payload, factory, actor)
            run_ops.append(
                _make_op(
                    op_seq, "aps_sync_scenario_demand", sync_payload, origin="basket",
                    label=f"情景需求同步至排产工单（{len(sku_deltas)} 个 SKU 需求变化）",
                )
            )
            op_seq += 1
        if has_replan_need:
            regen_payload = {"mode": "keep_locked", "horizon_days": 14, "_basket_generated": True}
            _execute_op(conn, "aps_regenerate", regen_payload, factory, actor)
            run_ops.append(_make_op(op_seq, "aps_regenerate", regen_payload, origin="basket", label="按组合情景真实重排并求值"))
            op_seq += 1
        for mo in manual_ops:
            mo_payload = dict(mo.get("payload") or {})
            _execute_op(conn, str(mo["op_type"]), mo_payload, factory, actor)
            run_ops.append(
                {
                    **mo,
                    "id": f"OP-{op_seq:02d}",
                    "payload": mo_payload,
                    "origin": "manual",
                    "source_item": "",
                }
            )
            op_seq += 1

        sandbox_kpis, sb_aps_ov, sb_demand_bd = _extract_kpis(conn, factory)
        wo_diff = compute_wo_diff(formal_aps_ov, sb_aps_ov)
        extra_cost = round(sandbox_kpis["overtime_cost_yuan"] - formal_kpis["overtime_cost_yuan"], 0)
        profit_delta = round(sandbox_kpis["net_profit_wan"] - formal_kpis["net_profit_wan"], 2)
        rev_delta_yuan = round(float(sandbox_kpis.get("sales_revenue_yuan") or 0.0) - float(formal_kpis.get("sales_revenue_yuan") or 0.0), 1)
        rev_delta_wan = round(float(sandbox_kpis.get("sales_revenue_wan") or 0.0) - float(formal_kpis.get("sales_revenue_wan") or 0.0), 2)
        demand_delta = round(sandbox_kpis["demand_total_qty"] - formal_kpis["demand_total_qty"], 0)
        comparison = {
            "formal": formal_kpis,
            "sandbox": sandbox_kpis,
            "delta": {
                "otd_pct": round(sandbox_kpis["otd_pct"] - formal_kpis["otd_pct"], 1),
                "gap_cases": round(sandbox_kpis["gap_cases"] - formal_kpis["gap_cases"], 0),
                "max_line_load_pct": round(sandbox_kpis["max_line_load_pct"] - formal_kpis["max_line_load_pct"], 1),
                "avg_load_pct": round(sandbox_kpis["avg_load_pct"] - formal_kpis["avg_load_pct"], 1),
                "extra_cost_yuan": extra_cost,
                "setup_and_cip_delta_h": round(sandbox_kpis["setup_and_cip_hours"] - formal_kpis["setup_and_cip_hours"], 1),
                "kitting_delta_pct": round(sandbox_kpis["kitting_rate_pct"] - formal_kpis["kitting_rate_pct"], 1),
                "fulfillment_rate_pct": round(sandbox_kpis["fulfillment_rate_pct"] - formal_kpis["fulfillment_rate_pct"], 1),
                "late_jobs": sandbox_kpis["late_jobs"] - formal_kpis["late_jobs"],
                "sales_revenue_delta_yuan": rev_delta_yuan,
                "sales_revenue_delta_wan": rev_delta_wan,
                "net_profit_delta_wan": profit_delta,
                "demand_total_qty_delta": demand_delta,
                "demand_total_pct": round(demand_delta / float(formal_kpis.get("demand_total_qty") or 1) * 100.0, 2),
                "scheduled_total_qty_delta": round(sandbox_kpis["scheduled_total_qty"] - formal_kpis["scheduled_total_qty"], 0),
                "shortage_jobs": sandbox_kpis.get("shortage_jobs", 0) - formal_kpis.get("shortage_jobs", 0),
                "available_hours_delta": round(float(sandbox_kpis.get("available_hours") or 0.0) - float(formal_kpis.get("available_hours") or 0.0), 1),
                "breakdown_hours_delta": round(float(sandbox_kpis.get("breakdown_hours") or 0.0) - float(formal_kpis.get("breakdown_hours") or 0.0), 1),
                "downtime_loss_yuan_delta": round(float(sandbox_kpis.get("downtime_loss_yuan") or 0.0) - float(formal_kpis.get("downtime_loss_yuan") or 0.0), 0),
                "moved_orders_count": int((wo_diff.get("schedule_stability") or {}).get("moved_orders") or len(wo_diff.get("modified") or [])),
                "schedule_stability_pct": float((wo_diff.get("schedule_stability") or {}).get("schedule_stability_pct") or 100.0),
                "avg_shift_hours": float((wo_diff.get("schedule_stability") or {}).get("avg_shift_hours") or 0.0),
            },
        }
        ev = {
            "comparison": comparison,
            "wo_diff": wo_diff,
            "conflict_alerts": wo_diff["conflict_alerts"],
            "aps_overview": sb_aps_ov,
            "demand_board": sb_demand_bd,
            "last_op_result": {},
            "dialect": dialect,
        }
        return {"ev": ev, "ops": run_ops, "attribution": attribution}

    dialect = get_dialect(live_conn)
    if dialect == "sqlite":
        mem_conn = _clone_to_memory(live_conn)
        try:
            result = evaluate_in_conn(mem_conn, dialect)
        finally:
            mem_conn.close()
    else:
        sp_name = f"sb_basket_{uuid.uuid4().hex[:8]}"
        live_conn.execute(f"SAVEPOINT {sp_name}")
        try:
            result = evaluate_in_conn(live_conn, dialect)
        finally:
            live_conn.execute(f"ROLLBACK TO SAVEPOINT {sp_name}")
            live_conn.execute(f"RELEASE SAVEPOINT {sp_name}")

    # 汇总主要变化归因（业务白话）
    drivers: list[str] = []
    for at in result["attribution"]:
        if abs(float(at.get("direct_demand_delta_qty") or 0.0)) >= 1.0:
            drivers.append(f"{at['factor_label']} → 需求 {float(at['direct_demand_delta_qty']):+,.0f} 箱")
        elif at.get("effect_summary"):
            drivers.append(f"{at['factor_label']} → {at['effect_summary']}")
    labels = [str((it.get("parsed") or {}).get("factor_label") or it.get("raw_input") or "")[:40] for it, _ in item_plan]
    summary = f"多因子组合推演（{len(item_plan)} 项启用）：" + "；".join(labels)
    return {**result, "main_drivers": drivers[:6], "evaluation_summary": summary}


def evaluate_basket_session(
    live_conn: Any,
    *,
    session_id: str,
    actor: str | None = None,
) -> dict[str, Any]:
    """对当前事件篮子中所有启用因子做隔离克隆组合推演，保存结果但不触碰正式计划。"""
    sess = _load_session(live_conn, session_id)
    meta = dict(sess.get("event_meta") or {})
    items = list(meta.get("basket") or [])
    if not items:
        raise ValueError("事件篮子为空：请先输入消息，或从天气/行业情报抽屉勾选带入")
    act = actor or str(sess.get("actor") or "计划员")
    result = _evaluate_basket_on_clone(live_conn, session=sess, items=items, actor=act)
    run_ops = result["ops"]
    meta["basket"] = items
    meta["basket_dirty"] = False
    meta["basket_evaluated"] = True
    meta["attribution"] = result["attribution"]
    meta["main_drivers"] = result["main_drivers"]
    meta["evaluation_summary"] = result["evaluation_summary"]
    meta["evaluated_at"] = _now_str()
    meta["event_text"] = result["evaluation_summary"]
    meta["summary"] = result["evaluation_summary"]
    _save_session_ops(live_conn, session_id, run_ops, actor=act, active_candidate_id="")
    _save_session_meta(live_conn, session_id, meta)
    live_conn.execute("UPDATE sandbox_sessions SET actor = ? WHERE session_id = ?", (act, session_id))
    sess2 = _load_session(live_conn, session_id)
    return _compose_session_payload(sess2, result["ev"], run_ops, None, dialect=get_dialect(live_conn))


def start_sandbox(live_conn: Any, *, factory: str = "all", actor: str = "计划员", ttl_minutes: int = SANDBOX_TTL_MINUTES) -> dict[str, Any]:
    _ensure_table(live_conn)
    purge_expired_sessions(live_conn)
    sid = f"SB-{uuid.uuid4().hex[:8].upper()}"
    ts = _now_str()
    exp = _expires_str(ttl_minutes)
    initial_meta = json.dumps(
        {"basket": [], "basket_dirty": False, "basket_evaluated": False, "evaluation_summary": ""},
        ensure_ascii=False,
    )
    live_conn.execute(
        """
        INSERT INTO sandbox_sessions
        (session_id, factory, actor, ops_json, status, created_at, updated_at, expires_at,
         event_meta_json, candidates_json, active_candidate_id)
        VALUES (?,?,?, '[]', 'active', ?,?,?, ?, '[]', '')
        """,
        (sid, factory or "all", actor or "计划员", ts, ts, exp, initial_meta),
    )
    sess = _load_session(live_conn, sid)
    return _evaluate_session(live_conn, sess)


def get_sandbox_state(live_conn: Any, *, session_id: str) -> dict[str, Any]:
    sess = _load_session(live_conn, session_id)
    return _evaluate_session(live_conn, sess)


def apply_sandbox_op(
    live_conn: Any,
    *,
    session_id: str,
    op_type: str,
    payload: dict[str, Any],
    actor: str = "计划员",
) -> dict[str, Any]:
    sess = _load_session(live_conn, session_id)
    trial_ops = list(sess["ops"])
    op_entry = _make_op(len(trial_ops) + 1, op_type, payload or {})
    trial_ops.append(op_entry)
    trial = {**sess, "ops": trial_ops, "actor": actor or sess["actor"]}

    # 先在隔离克隆快照上真重排求值，非法操作（如移动冻结区/锁单工单）绝不写入会话
    result = _evaluate_session(live_conn, trial)
    _save_session_ops(live_conn, session_id, trial_ops, actor=actor or sess["actor"])
    return result


def undo_sandbox_op(live_conn: Any, *, session_id: str) -> dict[str, Any]:
    sess = _load_session(live_conn, session_id)
    ops_list = list(sess["ops"])
    if not ops_list:
        raise ValueError("沙箱内暂无可撤销的操作")
    ops_list.pop()
    _save_session_ops(live_conn, session_id, ops_list)
    sess["ops"] = ops_list
    return _evaluate_session(live_conn, sess)


def commit_sandbox_to_live(
    live_conn: Any,
    *,
    session_id: str,
    actor: str = "计划员",
    note: str = "",
) -> dict[str, Any]:
    """将沙箱内微调好的全部方案原子转正为正式生产工单（自动拍全量回滚快照 + 签发统一变更单 CR + 刷新车间派工单）。"""
    sess = _load_session(live_conn, session_id)
    ops_list = list(sess["ops"])
    factory = str(sess.get("factory") or "all")
    meta0 = sess.get("event_meta") or {}
    basket0 = list(meta0.get("basket") or [])

    if not ops_list:
        raise ValueError("沙箱内尚未产生任何调整操作，无需覆盖正式版")
    if basket0 and meta0.get("basket_dirty"):
        raise ValueError("事件篮子已修改但尚未重新综合推演，请先点击“开始综合推演”确认最新结果后再转正落地")
    before_kpis = _extract_kpis(live_conn, factory)[0]

    pre_snap = snapshots.create_snapshot(
        live_conn,
        domain="plan_bundle",
        action_label=f"统一事件沙箱转正发布（{len(ops_list)} 项改动）",
        target_ref=session_id,
        actor=actor,
    )

    for op in ops_list:
        _execute_op(live_conn, op["op_type"], op["payload"], factory, actor)

    live_conn.execute(
        "UPDATE sandbox_sessions SET status = 'committed', updated_at = ? WHERE session_id = ?",
        (_now_str(), session_id),
    )
    bump_write_version(live_conn)
    final_kpis, final_aps_ov, final_demand_bd = _extract_kpis(live_conn, factory)
    dispatch_summary = aps_closed_loop.get_dispatch_sheet(live_conn, factory=factory)["summary"]

    alert_resolution = None
    try:
        ev_meta_done = sess.get("event_meta") or {}
        alert_id = str(ev_meta_done.get("alert_id") or "")
        if alert_id:
            from backend.app.services import cockpit as cockpit_svc

            alert_resolution = cockpit_svc.record_alert_resolution(
                live_conn,
                alert_id=alert_id,
                playbook_type=str(ev_meta_done.get("playbook_type") or ev_meta_done.get("event_type") or ""),
                title=str(ev_meta_done.get("alert_title") or ev_meta_done.get("event_text") or f"经营警示 {alert_id}"),
                actor=actor,
                before=before_kpis,
                after=final_kpis,
                note=note or "",
            )
    except Exception:
        alert_resolution = None

    # 签发治理中心统一变更单（CR-...）
    cr_no = ""
    try:
        ev_meta = sess.get("event_meta") or {}
        scenario_txt = str(
            ev_meta.get("evaluation_summary") or ev_meta.get("event_text") or ev_meta.get("note") or note
            or "；".join(o["label"] for o in ops_list[:3])
        )[:140]
        basket_cnt = len(ev_meta.get("basket") or [])
        scope_txt = (
            f"沙箱 {session_id} 多因子组合推演（{basket_cnt} 项因子 / {len(ops_list)} 项操作）"
            if basket_cnt > 1 or (basket_cnt == 1 and ev_meta.get("basket_evaluated"))
            else f"沙箱 {session_id} 方案 {sess.get('active_candidate_id') or '自定义'} ({len(ops_list)} 项改动)"
        )
        cr_res = governance_center.create_change_request(
            live_conn,
            scenario=scenario_txt,
            scope=scope_txt,
            kpi_preview={
                "otd_pct": final_kpis["otd_pct"],
                "max_line_load_pct": final_kpis["max_line_load_pct"],
                "gap_cases": final_kpis["gap_cases"],
                "overtime_cost_yuan": final_kpis["overtime_cost_yuan"],
            },
            actor=actor,
            note=note or f"回滚快照 {pre_snap}",
        )
        cr_no = str(cr_res.get("cr_no") or "")
    except Exception as exc:
        _LOG.warning("sandbox commit create_change_request skipped: %s", exc)

    append_audit(
        live_conn,
        actor=actor,
        action_type="事件沙箱一键转正下发车间",
        target_obj=f"{session_id} / {cr_no or 'CR'} ({len(ops_list)} 项操作)",
        before_val=f"已留存转正前全量回滚快照 {pre_snap}",
        after_val=f"正式版 OTD {final_kpis['otd_pct']}% · 产销缺口 {final_kpis['gap_cases']:,.0f} 箱 · 派工单 {dispatch_summary['total_orders']} 笔",
        approval_status="已生效",
        notes=note or "；".join(o["label"] for o in ops_list[:5]),
    )

    # P1-5 三层版本隔离：转正时自动沉淀一条 published 正式发布留痕快照，支持与后续试算方案并排 PK
    published_scenario_id = ""
    try:
        ev_m = sess.get("event_meta") or {}
        pub_id = f"SCN-PUB-{uuid.uuid4().hex[:6].upper()}"
        pub_name = f"正式发布版 · {cr_no or _now_str()[5:16]}"
        delta_pub = {
            "otd_pct": round(float(final_kpis.get("otd_pct") or 0) - float(before_kpis.get("otd_pct") or 0), 1),
            "max_line_load_pct": round(float(final_kpis.get("max_line_load_pct") or 0) - float(before_kpis.get("max_line_load_pct") or 0), 1),
            "gap_cases": round(float(final_kpis.get("gap_cases") or 0) - float(before_kpis.get("gap_cases") or 0), 0),
            "net_profit_wan": round(float(final_kpis.get("net_profit_wan") or 0) - float(before_kpis.get("net_profit_wan") or 0), 2),
        }
        live_conn.execute(
            """
            INSERT INTO sandbox_saved_scenarios
            (scenario_id, name, tier, factory, actor, source_session_id, created_at, basket_json, kpis_json, delta_json, note)
            VALUES (?, ?, 'published', ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                pub_id,
                pub_name,
                factory,
                actor,
                session_id,
                _now_str(),
                json.dumps(ev_m.get("basket") or [], ensure_ascii=False),
                json.dumps(final_kpis, ensure_ascii=False),
                json.dumps(delta_pub, ensure_ascii=False),
                note or f"变更单 {cr_no} · 回滚快照 {pre_snap}",
            ),
        )
        published_scenario_id = pub_id
    except Exception:
        published_scenario_id = ""

    return {
        "committed": True,
        "published_scenario_id": published_scenario_id,
        "session_id": session_id,
        "cr_no": cr_no,
        "change_request_id": cr_no,
        "applied_ops_count": len(ops_list),
        "applied_ops": [o["label"] for o in ops_list],
        "rollback_snapshot_id": pre_snap,
        "dispatch_summary": dispatch_summary,
        "kpis": final_kpis,
        "aps_overview": final_aps_ov,
        "demand_board": final_demand_bd,
        "alert_resolution": alert_resolution,
    }


def discard_sandbox(live_conn: Any, session_id: str) -> dict[str, Any]:
    _ensure_table(live_conn)
    cur = live_conn.execute("DELETE FROM sandbox_sessions WHERE session_id = ?", (session_id,))
    existed = int(cur.rowcount or 0) > 0
    purge_expired_sessions(live_conn)
    return {"discarded": True, "session_id": session_id, "existed": existed}


# ===== P1-5: 沙箱三层版本管理（草稿试算 / 留痕方案 / 正式发布）与双方案并排 PK =====

def save_named_scenario(
    live_conn: Any,
    *,
    session_id: str,
    name: str,
    note: str = "",
    actor: str = "计划员",
) -> dict[str, Any]:
    """将当前沙箱试算结果保存为「留痕方案（saved）」，不影响正式计划。"""
    _ensure_table(live_conn)
    sess = _load_session(live_conn, session_id)
    ev_meta = sess.get("event_meta") or {}
    basket = list(ev_meta.get("basket") or [])
    eval_res = ev_meta.get("basket_eval_result") or {}
    if not eval_res:
        # 若尚未跑篮子推演，按当前会话 ops 现算一次
        eval_res = _evaluate_session(live_conn, sess)
    cmp_obj = eval_res.get("comparison") if isinstance(eval_res.get("comparison"), dict) else {}
    kpis = dict(
        cmp_obj.get("sandbox")
        or eval_res.get("sandbox_kpis")
        or eval_res.get("sandbox_unified_kpis")
        or eval_res.get("kpis")
        or {}
    )
    delta = dict(cmp_obj.get("delta") or eval_res.get("delta") or {})
    scn_id = f"SCN-{uuid.uuid4().hex[:8].upper()}"
    clean_name = (name or "").strip()[:48] or f"留痕方案 {scn_id[-4:]}"
    created = _now_str()
    live_conn.execute(
        """
        INSERT INTO sandbox_saved_scenarios
        (scenario_id, name, tier, factory, actor, source_session_id, created_at, basket_json, kpis_json, delta_json, note)
        VALUES (?, ?, 'saved', ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            scn_id,
            clean_name,
            str(sess.get("factory") or "all"),
            actor or str(sess.get("actor") or "计划员"),
            session_id,
            created,
            json.dumps(basket, ensure_ascii=False),
            json.dumps(kpis, ensure_ascii=False),
            json.dumps(delta, ensure_ascii=False),
            (note or "").strip()[:200],
        ),
    )
    return {
        "scenario_id": scn_id,
        "name": clean_name,
        "tier": "saved",
        "tier_label": "留痕方案",
        "factory": str(sess.get("factory") or "all"),
        "actor": actor or str(sess.get("actor") or "计划员"),
        "created_at": created,
        "basket_count": len(basket),
        "kpis": kpis,
        "delta": delta,
        "note": (note or "").strip()[:200],
    }


def list_saved_scenarios(live_conn: Any, *, factory: str = "all", limit: int = 30) -> list[dict[str, Any]]:
    _ensure_table(live_conn)
    if factory and factory != "all":
        rows = live_conn.execute(
            "SELECT * FROM sandbox_saved_scenarios WHERE factory IN (?, 'all') ORDER BY created_at DESC LIMIT ?",
            (factory, limit),
        ).fetchall()
    else:
        rows = live_conn.execute(
            "SELECT * FROM sandbox_saved_scenarios ORDER BY created_at DESC LIMIT ?",
            (limit,),
        ).fetchall()
    out: list[dict[str, Any]] = []
    for r in rows:
        basket = _safe_json_loads(r["basket_json"], [])
        kpis = _safe_json_loads(r["kpis_json"], {})
        delta = _safe_json_loads(r["delta_json"], {})
        tier = str(r["tier"] or "saved")
        out.append({
            "scenario_id": str(r["scenario_id"]),
            "name": str(r["name"]),
            "tier": tier,
            "tier_label": "正式发布版" if tier == "published" else "留痕方案",
            "factory": str(r["factory"]),
            "actor": str(r["actor"]),
            "source_session_id": str(r["source_session_id"] or ""),
            "created_at": str(r["created_at"]),
            "basket_count": len(basket),
            "basket_summary": [str(x.get("factor_label") or x.get("raw_input") or "")[:32] for x in basket[:4]],
            "kpis": kpis,
            "delta": delta,
            "note": str(r["note"] or ""),
        })
    return out


def delete_saved_scenario(live_conn: Any, *, scenario_id: str) -> dict[str, Any]:
    _ensure_table(live_conn)
    cur = live_conn.execute(
        "DELETE FROM sandbox_saved_scenarios WHERE scenario_id = ? AND tier != 'published'",
        (scenario_id,),
    )
    return {"deleted": int(cur.rowcount or 0) > 0, "scenario_id": scenario_id}


def compare_saved_scenarios(live_conn: Any, *, scenario_a_id: str, scenario_b_id: str) -> dict[str, Any]:
    """双方案并排 PK 对比：净利、OTD、全厂最高负荷、加班/额外成本、产销缺口，并给出胜出项。"""
    _ensure_table(live_conn)
    rows = {
        str(r["scenario_id"]): dict(r)
        for r in live_conn.execute(
            "SELECT * FROM sandbox_saved_scenarios WHERE scenario_id IN (?, ?)",
            (scenario_a_id, scenario_b_id),
        ).fetchall()
    }
    if scenario_a_id not in rows or scenario_b_id not in rows:
        raise ValueError("待对比的方案不存在，请刷新方案库后重试")
    ra, rb = rows[scenario_a_id], rows[scenario_b_id]
    ka, kb = _safe_json_loads(ra["kpis_json"], {}), _safe_json_loads(rb["kpis_json"], {})
    metrics_spec = [
        ("sales_revenue_wan", "14天排产预计销售金额", "万元", "higher"),
        ("net_profit_wan", "14天排程预计净贡献", "万元", "higher"),
        ("otd_pct", "14天准交率 (OTD)", "%", "higher"),
        ("max_line_load_pct", "全厂最高产线负荷", "%", "lower_safe"),
        ("overtime_cost_yuan", "加班与额外成本", "元", "lower"),
        ("gap_cases", "产销缺口", "箱", "lower_abs"),
        ("kitting_rate_pct", "齐套率", "%", "higher"),
    ]
    rows_cmp = []
    wins_a = wins_b = 0
    for key, label, unit, pref in metrics_spec:
        va = float(ka.get(key) or 0.0)
        vb = float(kb.get(key) or 0.0)
        diff = round(vb - va, 2)
        winner = "tie"
        if abs(diff) > 1e-6:
            if pref == "higher":
                winner = "B" if vb > va else "A"
            elif pref == "lower":
                winner = "B" if vb < va else "A"
            elif pref == "lower_abs":
                winner = "B" if abs(vb) < abs(va) else "A"
            elif pref == "lower_safe":
                # 负荷以 <= 95% 且不过载为优
                winner = "B" if vb < va else "A"
        if winner == "A":
            wins_a += 1
        elif winner == "B":
            wins_b += 1
        rows_cmp.append({
            "key": key,
            "label": label,
            "unit": unit,
            "val_a": va,
            "val_b": vb,
            "diff_b_vs_a": diff,
            "winner": winner,
        })
    overall = "A" if wins_a > wins_b else ("B" if wins_b > wins_a else "tie")
    return {
        "scenario_a": {"scenario_id": scenario_a_id, "name": str(ra["name"]), "tier": str(ra["tier"]), "created_at": str(ra["created_at"])},
        "scenario_b": {"scenario_id": scenario_b_id, "name": str(rb["name"]), "tier": str(rb["tier"]), "created_at": str(rb["created_at"])},
        "metrics": rows_cmp,
        "wins_a": wins_a,
        "wins_b": wins_b,
        "recommended": overall,
        "summary": (
            f"「{ra['name']}」在 {wins_a} 项核心指标占优，「{rb['name']}」在 {wins_b} 项占优；"
            f"净利差 {round(float(kb.get('net_profit_wan') or 0) - float(ka.get('net_profit_wan') or 0), 2):+.2f} 万元，"
            f"OTD 差 {round(float(kb.get('otd_pct') or 0) - float(ka.get('otd_pct') or 0), 1):+.1f} pt"
        ),
    }


def evaluate_mttr_scenarios(
    live_conn: Any,
    *,
    line_code: str,
    start_date: str,
    factory: str = "all",
    actor: str = "计划员",
    tiers: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """v13.0 数据驱动未知修复时长（MTTR）三档情景推演：基于单机历史维修档案与备件库存动态生成 P50 / P80 / 缺件长修三档。"""
    try:
        from app.services.aps_enterprise_constraints import get_mttr_recommendation
    except ImportError:
        from backend.app.services.aps_enterprise_constraints import get_mttr_recommendation
    mttr_profile = get_mttr_recommendation(live_conn, line_code=line_code)
    tier_specs = tiers or mttr_profile.get("tiers") or [
        {"tier": "short", "label": "短修 (4h)", "hours": 4.0},
        {"tier": "shift", "label": "停班 (8h)", "hours": 8.0},
        {"tier": "full_day", "label": "停线 (24h)", "hours": 24.0},
    ]
    formal_bundle = _extract_kpis(live_conn, factory)
    formal_aps_ov = formal_bundle[1]

    # 查找可用替补产线（非当前故障线中负荷较低者）
    alt_lines: list[dict[str, Any]] = []
    formal_plan = formal_aps_ov.get("active_plan") or {}
    line_source = formal_plan.get("line_summary") or formal_plan.get("lines") or formal_aps_ov.get("line_capacities") or []
    for ln in line_source:
        lc = str(ln.get("line_code") or "")
        if lc and lc != line_code:
            load_pct = float(ln.get("load_pct") or ln.get("utilization_pct") or 0.0)
            alt_lines.append({
                "line_code": lc,
                "line_name": str(ln.get("line_name") or lc),
                "load_pct": round(load_pct, 1),
                "spare_pct": round(max(0.0, 100.0 - load_pct), 1),
            })
    alt_lines.sort(key=lambda x: x["load_pct"])
    top_alt = alt_lines[:3]

    results: list[dict[str, Any]] = []
    for spec in tier_specs:
        hrs = max(1.0, min(72.0, float(spec.get("hours") or 8.0)))
        ops_list = [{
            "op_type": "aps_downtime_create",
            "payload": {
                "line_code": line_code,
                "down_type": "突发故障",
                "start_date": start_date,
                "impact_h": hrs,
                "reason": f"MTTR三档情景推演（{spec.get('label') or f'{hrs}h'}）",
                "event_category": "emergency_breakdown",
                "source": "mttr_scenario",
                "degraded_speed_pct": 100,
            },
        }]
        ev = _evaluate_ops_on_clone(
            live_conn,
            ops_list=ops_list,
            factory=factory,
            actor=actor,
            formal_bundle=formal_bundle,
        )
        sb_ov = ev["aps_overview"]
        wo_diff = ev["wo_diff"]
        delta = ev["comparison"]["delta"]
        sb_plan = sb_ov.get("active_plan") or {}
        freeze_broken = [
            it for it in (sb_plan.get("items") or [])
            if it.get("freeze_broken_by_downtime")
        ]
        moved_count = int(wo_diff.get("modified_count") or len(wo_diff.get("modified") or []))
        late_delta = int(delta.get("late_jobs") or 0)
        if hrs <= 4.0 and late_delta <= 0:
            action = "产线原地右移即可消化，无需切线"
        elif top_alt and (hrs >= 8.0 or late_delta > 0):
            best = top_alt[0]
            action = f"建议将受影响急单切换至 {best['line_code']}（{best['line_name']}，当前负荷 {best['load_pct']}%）或周末加开班次"
        else:
            action = "建议启动周末加班/外协并提前通知高优先级客户"
        results.append({
            "tier": str(spec.get("tier") or f"{int(hrs)}h"),
            "label": str(spec.get("label") or f"{int(hrs)}h"),
            "hours": hrs,
            "moved_mo_count": moved_count,
            "freeze_broken_count": len(freeze_broken),
            "late_jobs_delta": late_delta,
            "otd_delta_pct": float(delta.get("otd_pct") or 0.0),
            "gap_cases_delta": float(delta.get("gap_cases") or 0.0),
            "max_line_load_delta_pct": float(delta.get("max_line_load_pct") or 0.0),
            "net_profit_delta_wan": float(delta.get("net_profit_delta_wan") or 0.0),
            "schedule_stability_pct": float((wo_diff.get("schedule_stability") or {}).get("schedule_stability_pct") or 100.0),
            "nervousness_level": str((wo_diff.get("schedule_stability") or {}).get("nervousness_level") or "STABLE"),
            "recommended_action": action,
        })

    return {
        "line_code": line_code,
        "start_date": start_date,
        "factory": factory,
        "tiers": results,
        "alternative_lines": top_alt,
        "mttr_profile": mttr_profile,
    }


from backend.app.core import hooks as _hooks

_hooks.register_hook("sandbox.execute_op", _execute_op)
