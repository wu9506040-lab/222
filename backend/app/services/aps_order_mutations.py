"""APS 排程持久化与工单变更引擎（从 aps.py 抽离，零循环导入）。

包含：
- 排程结果持久化（persist_active_aps_schedule）与滚动计划转固化（firm_rolling_planned_orders）；
- 方案切换、工单移线/批量移线、急单模拟与提交；
- 产线新建与工单/新 SKU 快速建单。
"""

from __future__ import annotations

import json
import logging
import math
import re
import sqlite3
from datetime import date, timedelta
from typing import Any

from backend.app.db.connection import append_audit, now_iso
from backend.app.db.repositories import (
    capacity_repo,
    inventory_repo,
    knowledge_rule_repo,
    mfg_engineering_repo,
    sku_repo,
    work_order_repo,
)
from backend.app.services.aps_calendar import _resolve_plan_week_start
from backend.app.services.aps_solver import (
    _check_urgent_kitting,
    _load_changeover_min,
    _load_frozen_locks,
    _resolve_setup_minutes,
    is_mo_frozen,
    load_planning_cost_params,
)
from backend.app.services.aps_timeline_and_eta import sync_all_work_order_material_etas

_LOG = logging.getLogger(__name__)


def persist_active_aps_schedule(
    conn: sqlite3.Connection,
    *,
    plan_data: dict[str, Any],
    source_draft_id: str,
    actor: str = "排程主管",
) -> dict[str, Any]:
    """将已批准或自动生效的排产结果落库为全厂唯一生效排程（Single Source of Truth）。"""
    ts = now_iso()
    horizon_days = int(plan_data.get("horizon_days") or 7)
    summary_payload = {
        k: v
        for k, v in plan_data.items()
        if k != "items"
    }
    conn.execute("DELETE FROM active_aps_meta")
    conn.execute(
        """
        INSERT INTO active_aps_meta
        (id, source_draft_id, plan_id, strategy, horizon_days, otd_pct, setup_hours, cip_hours,
         overtime_cost, load_pct, approved_by, approved_at, summary_json)
        VALUES (1,?,?,?,?,?,?,?,?,?,?,?,?)
        """,
        (
            source_draft_id,
            str(plan_data.get("plan_id") or source_draft_id),
            str(plan_data.get("strategy") or "AI编排生效"),
            horizon_days,
            float(plan_data.get("otd_pct") or 0.0),
            float(plan_data.get("setup_hours") or 0.0),
            float(plan_data.get("cip_hours") or 0.0),
            float(plan_data.get("overtime_cost") or 0.0),
            float(plan_data.get("load_pct") or 0.0),
            actor,
            ts,
            json.dumps(summary_payload, ensure_ascii=False),
        ),
    )
    conn.execute("DELETE FROM active_aps_schedule")
    items = plan_data.get("items") or []
    for item in items:
        conn.execute(
            """
            INSERT INTO active_aps_schedule
            (mo_id, sku_id, sku_name, category, line_code, line_name, factory_code,
             plan_qty, plan_hours, setup_hours, setup_type, start_date, end_date, due_date,
             status, on_time, is_frozen, rerouted_from, atp_unlocked, material_eta_date, item_json)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(mo_id) DO UPDATE SET
                sku_id=excluded.sku_id, sku_name=excluded.sku_name, category=excluded.category,
                line_code=excluded.line_code, line_name=excluded.line_name, factory_code=excluded.factory_code,
                plan_qty=excluded.plan_qty, plan_hours=excluded.plan_hours, setup_hours=excluded.setup_hours,
                setup_type=excluded.setup_type, start_date=excluded.start_date, end_date=excluded.end_date,
                due_date=excluded.due_date, status=excluded.status, on_time=excluded.on_time,
                is_frozen=excluded.is_frozen, rerouted_from=excluded.rerouted_from,
                atp_unlocked=excluded.atp_unlocked, material_eta_date=excluded.material_eta_date,
                item_json=excluded.item_json
            """,
            (
                str(item.get("mo_id") or ""),
                str(item.get("sku_id") or ""),
                str(item.get("sku_name") or ""),
                str(item.get("category") or ""),
                str(item.get("line_code") or ""),
                str(item.get("line_name") or ""),
                str(item.get("factory_code") or ""),
                float(item.get("plan_qty") or 0.0),
                float(item.get("plan_hours") or 0.0),
                float(item.get("setup_hours") or 0.0),
                str(item.get("setup_type") or ""),
                str(item.get("start_date") or ""),
                str(item.get("end_date") or ""),
                str(item.get("due_date") or ""),
                str(item.get("status") or "已排产"),
                1 if item.get("on_time") else 0,
                1 if item.get("is_frozen") else 0,
                str(item.get("rerouted_from") or ""),
                1 if item.get("atp_unlocked") else 0,
                str(item.get("material_eta_date") or ""),
                json.dumps(item, ensure_ascii=False),
            ),
        )
    from backend.app.db.repositories import enterprise_config_repo
    enterprise_config_repo.set_active_aps_plan(conn, str(plan_data.get("plan_id") or source_draft_id), updated_at=ts)
    return {
        "source_draft_id": source_draft_id,
        "horizon_days": horizon_days,
        "item_count": len(items),
        "approved_at": ts,
    }


def firm_rolling_planned_orders(
    conn: sqlite3.Connection,
    *,
    mo_ids: list[str] | None = None,
    factory: str = "all",
    horizon_days: int = 30,
    actor: str = "排程主管",
    rolling_builder: Any,
) -> dict[str, Any]:
    """一键确认将月度滚动预排计划单（PL-*）下发转为正式工单（MO-*），天然幂等。"""
    fac = (factory or "all").strip() or "all"
    week_start = _resolve_plan_week_start(conn)
    lines = {
        str(r["line_code"]): dict(r)
        for r in conn.execute(
            "SELECT * FROM production_lines WHERE COALESCE(status, '启用') != '停用' AND (? = 'all' OR factory_code = ?)",
            (fac, fac),
        ).fetchall()
    }
    existing_wos = [
        dict(r)
        for r in conn.execute(
            "SELECT mo_id, sku_id, line_code, plan_qty, plan_hours, due_date FROM work_orders WHERE (? = 'all' OR factory_code = ?)",
            (fac, fac),
        ).fetchall()
    ]
    candidates = rolling_builder(
        conn,
        factory=fac,
        week_start=week_start,
        eff_horizon=max(21, int(horizon_days or 30)),
        existing_wos=existing_wos,
        lines=lines,
    )
    if mo_ids:
        wanted = {str(x).strip().upper() for x in mo_ids if str(x).strip()}
        candidates = [c for c in candidates if str(c["mo_id"]).upper() in wanted]

    firmed_ids: list[str] = []
    skipped_existing = 0
    total_qty = 0.0
    if mo_ids:
        cand_ids = {str(c["mo_id"]).upper() for c in candidates}
        for raw_id in mo_ids:
            uid = str(raw_id or "").strip().upper()
            if not uid or uid in cand_ids:
                continue
            firm_check = f"MO-{uid[3:]}" if uid.startswith("PL-") else f"MO-{uid}"
            if conn.execute("SELECT 1 FROM work_orders WHERE mo_id = ?", (firm_check,)).fetchone() is not None:
                skipped_existing += 1
    for c in candidates:
        pl_id = str(c["mo_id"])
        firm_id = f"MO-{pl_id[3:]}" if pl_id.startswith("PL-") else f"MO-{pl_id}"
        exists_row = conn.execute("SELECT 1 FROM work_orders WHERE mo_id = ?", (firm_id,)).fetchone()
        if exists_row is not None:
            skipped_existing += 1
            continue
        affected = work_order_repo.upsert_work_order(
            conn,
            {
                "mo_id": firm_id,
                "sku_id": str(c["sku_id"]),
                "sku_name": str(c["sku_name"]),
                "line_code": str(c["line_code"]),
                "line_name": str(c["line_name"]),
                "factory_code": str(c["factory_code"]),
                "plan_qty": float(c["plan_qty"]),
                "plan_hours": float(c["plan_hours"]),
                "setup_hours": float(c["setup_hours"]),
                "net_rate": float(c["net_rate"]),
                "due_date": str(c["due_date"]),
                "priority": str(c.get("priority") or "中"),
                "is_frozen": 0,
                "kitting_status": str(c.get("kitting_status") or "待校验"),
                "shortage_detail": str(c.get("shortage_detail") or ""),
                "exec_status": "未开工",
                "pinned_start_date": str(c.get("pinned_start_date") or ""),
                "notes": f"由滚动预排 {pl_id} 确认下发转正式工单",
            },
            conflict_update_cols=(),
        )
        if affected > 0:
            firmed_ids.append(firm_id)
            total_qty += float(c["plan_qty"])
        else:
            skipped_existing += 1

    if firmed_ids:
        from backend.app.db.cache import bump_write_version

        conn.execute("DELETE FROM active_aps_meta")
        conn.execute("DELETE FROM active_aps_schedule")
        append_audit(
            conn,
            actor=actor,
            action_type="预排单转正式工单",
            target_obj=f"{len(firmed_ids)} 笔 ({','.join(firmed_ids[:3])})",
            before_val="滚动预排计划单 PL-*",
            after_val=f"已下发 {len(firmed_ids)} 笔正式工单（合计 {total_qty:,.0f} 箱）",
            approval_status="已下发",
        )
        bump_write_version(conn)

    return {
        "firmed_count": len(firmed_ids),
        "skipped_existing": skipped_existing,
        "firmed_mo_ids": firmed_ids,
        "total_firmed_qty": round(total_qty, 0),
    }


def select_aps_plan(conn: sqlite3.Connection, plan_id: str, *, actor: str = "排程员") -> dict[str, Any]:
    if plan_id not in ("方案A", "方案B", "方案C"):
        raise ValueError(f"未知排产方案：{plan_id}")
    old = conn.execute("SELECT active_aps_plan FROM enterprise_config WHERE id = 1").fetchone()
    conn.execute("DELETE FROM active_aps_meta")
    conn.execute("DELETE FROM active_aps_schedule")
    from backend.app.db.repositories import enterprise_config_repo
    enterprise_config_repo.set_active_aps_plan(conn, plan_id, updated_at=now_iso())
    append_audit(
        conn, actor=actor, action_type="选定排产方案", target_obj=plan_id,
        before_val=str(old["active_aps_plan"]) if old else "", after_val=plan_id,
        approval_status="已生效", notes="作为本周排程主方案",
    )
    return {"selected_plan_id": plan_id}


def move_work_order(
    conn: sqlite3.Connection,
    *,
    mo_id: str,
    new_line_code: str | None = None,
    new_due_date: str | None = None,
    new_priority: str | None = None,
    factory: str = "all",
    horizon_days: int = 14,
    actor: str = "排程员",
    overview_loader: Any,
) -> dict[str, Any]:
    """人工微调工单：冻结期硬拦截（KB-014），否则先拍快照再写入并触发重排与审计，支持一键撤销与顺手沉淀规律。"""
    from backend.app.services import snapshots as snapshot_service

    wo = conn.execute("SELECT * FROM work_orders WHERE mo_id = ?", (mo_id,)).fetchone()
    if wo is None:
        raise ValueError(f"未找到工单：{mo_id}")

    freeze_cfg = conn.execute("SELECT is_enabled FROM aps_constraints WHERE item_name = '冻结期'").fetchone()
    freeze_enabled = bool(freeze_cfg["is_enabled"]) if freeze_cfg else True
    if freeze_enabled:
        from backend.app.services import planning_policy as _pp_mv

        spol = _pp_mv.get_shared_policy(conn)["policy"]
        freeze_mode = str(spol.get("freeze_mode") or "hybrid")
        pol = conn.execute("SELECT value_num FROM gov_policies WHERE policy_key = 'aps_freeze_days'").fetchone()
        default_fd = int(spol["freeze_days"]) if spol.get("freeze_days") is not None else 3
        freeze_days = max(0, min(7, int(float(pol["value_num"])))) if (pol and pol["value_num"] is not None) else max(0, default_fd)
        wo_keys = set(wo.keys())
        sup_unfrozen = int(wo["supervisor_unfrozen"] or 0) if "supervisor_unfrozen" in wo_keys else 0
        cur_start_day: int | None = None
        if int(wo["is_frozen"] or 0) != 1:
            ov_chk = overview_loader(conn, factory=str(wo["factory_code"] or "all"), horizon_days=14)
            cur_it = next((x for x in (ov_chk.get("active_plan", {}).get("items") or []) if str(x.get("mo_id")) == mo_id), None)
            if cur_it is not None:
                cur_start_day = cur_it.get("start_day")
        if is_mo_frozen(cur_start_day, freeze_days, wo["is_frozen"], supervisor_unfrozen=sup_unfrozen, freeze_mode=freeze_mode):
            knowledge_rule_repo.increment_hit_count(conn, "KB-014")
            raise ValueError(f"工单 {wo['sku_name']} 已进入车间冻结期，锁定原位不可移动")

    from_line = str(wo["line_code"])
    from_line_name = str(wo["line_name"] or from_line)
    from_due = str(wo["due_date"])
    from_prio = str(wo["priority"])

    target_line = new_line_code or from_line
    target_due = new_due_date or from_due
    target_prio = new_priority or from_prio

    line_row = conn.execute("SELECT line_name, factory_code, net_rate FROM production_lines WHERE line_code = ?", (target_line,)).fetchone()
    if line_row is None:
        raise ValueError(f"目标产线不存在：{target_line}")
    to_line_name = str(line_row["line_name"])

    # F9: 明确校验目标交期是否落入硬冻结区，避免静默失败或排程不联动
    if freeze_enabled and new_due_date and target_due != from_due:
        from datetime import date as _date
        from backend.app.services import planning_policy as _pp_due
        _spol_due = _pp_due.get_shared_policy(conn)["policy"]
        _fm_due = str(_spol_due.get("freeze_mode") or "hybrid")
        _pol_due = conn.execute("SELECT value_num FROM gov_policies WHERE policy_key = 'aps_freeze_days'").fetchone()
        _fd_due = max(0, min(7, int(float(_pol_due["value_num"])))) if (_pol_due and _pol_due["value_num"] is not None) else max(0, int(_spol_due.get("freeze_days") or 3))
        if _fd_due > 0 and _fm_due == "fixed_days":
            _ov_ref = overview_loader(conn, factory=factory or "all", horizon_days=horizon_days)
            _d_labels = _ov_ref.get("day_labels") or []
            _frz_dates = {str(d.get("date") or "")[:10] for d in _d_labels[:_fd_due]}
            if target_due[:10] in _frz_dates:
                raise ValueError(f"目标交期 {target_due} 位于前 {_fd_due} 天硬冻结区，已拦截；请选择 D{_fd_due + 1} 及以后弹性日期，或在「配置中心 → 计划与排程规则」调整冻结模式")

    snap_id = snapshot_service.create_snapshot(
        conn,
        domain="plan_bundle",
        action_label=f"手工调单：{wo['sku_name']}",
        target_ref=mo_id,
        actor=actor,
    )

    work_order_repo.update_work_order_fields(
        conn,
        mo_id,
        {
            "line_code": target_line,
            "line_name": to_line_name,
            "factory_code": str(line_row["factory_code"]),
            "due_date": target_due,
            "priority": target_prio,
        },
    )
    # 若存在已落库生效排程，失效并推进写版本，确保重排后抽屉与 KPI 100% 同步最新结果
    conn.execute("DELETE FROM active_aps_meta")
    conn.execute("DELETE FROM active_aps_schedule")
    from backend.app.db.cache import bump_write_version
    bump_write_version(conn)
    fresh_ov = overview_loader(conn, factory=factory or "all", horizon_days=horizon_days)
    ap_items = (fresh_ov.get("active_plan") or {}).get("items") or []
    updated_job = next((it for it in ap_items if str(it.get("mo_id")) == mo_id), None)
    ap_kpis = (fresh_ov.get("active_plan") or {}).get("kpis") or {}
    append_audit(
        conn, actor=actor, action_type="工单微调", target_obj=mo_id,
        before_val=f"{from_line_name} / 交期 {from_due} / 优先级 {from_prio}",
        after_val=f"{to_line_name} / 交期 {target_due} / 优先级 {target_prio}（快照 {snap_id}）",
        approval_status="已生效", notes="人工微调触发 APS 重排",
    )
    return {
        "mo_id": mo_id,
        "sku_id": str(wo["sku_id"]),
        "sku_name": str(wo["sku_name"]),
        "line_code": target_line,
        "due_date": target_due,
        "priority": target_prio,
        "from_line_code": from_line,
        "from_line_name": from_line_name,
        "to_line_code": target_line,
        "to_line_name": to_line_name,
        "from_due_date": from_due,
        "to_due_date": target_due,
        "from_priority": from_prio,
        "to_priority": target_prio,
        "line_changed": target_line != from_line,
        "due_changed": target_due != from_due,
        "priority_changed": target_prio != from_prio,
        "snapshot_id": snap_id,
        "updated_job": updated_job,
        "kpi_summary": {
            "on_time_rate": ap_kpis.get("on_time_rate"),
            "late_jobs": ap_kpis.get("late_jobs"),
            "total_jobs": ap_kpis.get("total_jobs"),
        },
        "overview": fresh_ov,
    }


from backend.app.services.aps_urgent_ctp_service import (
    commit_urgent_order,
    simulate_urgent_order,
)


def create_production_line(
    conn: sqlite3.Connection,
    *,
    line_name: str,
    factory_code: str = "",
    category: str = "通用",
    hours_per_day: float = 8.0,
    workdays_per_wk: int = 6,
    net_rate: float = 95.0,
    changeover_min: float = 15.0,
    actor: str = "排程主管",
) -> dict[str, Any]:
    """动态新增生产线：自动生成唯一编号与未来 16 周产线日历，保存后立即出现在甘特图与排产求解中。"""
    from backend.app.services import snapshots as snapshot_service

    clean_name = line_name.strip()
    if not clean_name:
        raise ValueError("请填写产线名称")

    snap_id = snapshot_service.create_snapshot(
        conn,
        domain="plan_bundle",
        action_label=f"新增备用产线：{clean_name}",
        target_ref=clean_name,
        actor=actor,
    )

    fac = factory_code.strip()
    if not fac:
        from backend.app.db.repositories import master_repo as _mr
        fac = _mr.get_default_factory_code(conn)

    rows = conn.execute("SELECT line_code FROM production_lines").fetchall()
    nums = [int(m.group(1)) for r in rows if (m := re.search(r"L(\d+)", str(r["line_code"]), re.I))]
    new_code = f"L{max(nums, default=6) + 1}"

    raw_h_day = float(hours_per_day)
    raw_wd_wk = int(workdays_per_wk)
    raw_n_rate = float(net_rate)
    raw_chg = float(changeover_min)
    if not (1.0 <= raw_h_day <= 24.0):
        raise ValueError("每日工时须在 1~24 小时之间")
    if not (1 <= raw_wd_wk <= 7):
        raise ValueError("每周工作日须在 1~7 天之间")
    if not (1.0 <= raw_n_rate <= 100000.0):
        raise ValueError("标准节拍须在 1~100000 箱/h 之间")
    if not (0.0 <= raw_chg <= 600.0):
        raise ValueError("换线分钟须在 0~600 之间")
    h_day = raw_h_day
    wd_wk = raw_wd_wk
    wk_hours = round(h_day * wd_wk, 1)
    n_rate = raw_n_rate
    eff_ratio = 0.95
    std_rate = round(n_rate / eff_ratio, 1)
    chg_min = raw_chg
    cat = category.strip() or "通用"

    capacity_repo.insert_line(
        conn,
        line_code=new_code,
        line_name=clean_name,
        factory_code=fac,
        category=cat,
        shift_text=f"常规班 {h_day:g}h×{wd_wk}天",
        workdays_per_wk=wd_wk,
        hours_per_day=h_day,
        weekly_hours=wk_hours,
        std_rate=std_rate,
        eff_ratio=eff_ratio,
        net_rate=n_rate,
        changeover_min=chg_min,
        status="启用",
        notes=f"由 {actor} 新增",
    )

    # 自动补齐未来 16 周产线日历，确保 S&OP 与长周期 APS 均可直接算产能
    week_start = _resolve_plan_week_start(conn)
    for w in range(16):
        ws = week_start + timedelta(days=w * 7)
        we = ws + timedelta(days=6)
        theo_cap = round(wk_hours * std_rate, 1)
        eff_cap = round(wk_hours * n_rate, 1)
        capacity_repo.insert_calendar_week_if_missing(
            conn,
            factory_code=fac,
            line_code=new_code,
            line_name=clean_name,
            week_start=ws.isoformat(),
            week_end=we.isoformat(),
            shift_text=f"常规班 {h_day:g}h×{wd_wk}天",
            hours_per_day=h_day,
            base_workdays=wd_wk,
            actual_workdays=wd_wk,
            available_hours=wk_hours,
            std_rate=std_rate,
            eff_ratio=eff_ratio,
            net_rate=n_rate,
            theoretical_cap=theo_cap,
            effective_cap=eff_cap,
            month_key=ws.strftime("%Y-%m"),
            notes="新增产线自动生成周历",
        )

    from backend.app.db.cache import bump_write_version

    conn.execute("DELETE FROM active_aps_meta")
    conn.execute("DELETE FROM active_aps_schedule")
    bump_write_version(conn)
    append_audit(
        conn,
        actor=actor,
        action_type="新增生产线",
        target_obj=f"{new_code} ({clean_name})",
        before_val="",
        after_val=f"工厂 {fac} / 品类 {cat} / {h_day:g}h×{wd_wk}天 / 节拍 {n_rate:g}箱/h",
        approval_status="已生效",
        notes="新增产线并自动补齐未来 16 周产能日历",
    )
    return {
        "line_code": new_code,
        "line_name": clean_name,
        "factory_code": fac,
        "category": cat,
        "hours_per_day": h_day,
        "workdays_per_wk": wd_wk,
        "weekly_hours": wk_hours,
        "net_rate": n_rate,
        "snapshot_id": snap_id,
    }


def create_work_order_or_new_sku(
    conn: sqlite3.Connection,
    *,
    is_new_sku: bool = False,
    sku_id: str = "",
    new_sku_name: str = "",
    category: str = "",
    line_code: str = "",
    copy_from_sku_id: str = "",
    qty: float = 500.0,
    due_date: str = "",
    priority: str = "高",
    actor: str = "排程主管",
) -> dict[str, Any]:
    """统一新增排产工单入口：既支持已有商品加单/插队，也支持全新商品一键复制相似老品工艺建档并直接入排。"""
    from backend.app.services import snapshots as snapshot_service

    if qty <= 0:
        raise ValueError("计划数量必须大于 0")
    if not due_date or not re.match(r"^\d{4}-\d{2}-\d{2}$", due_date.strip()):
        raise ValueError("请选择有效的目标交期（YYYY-MM-DD）")
    due_iso = due_date.strip()
    prio = priority if priority in ("急", "高", "中", "低") else "高"

    snap_id = snapshot_service.create_snapshot(
        conn,
        domain="plan_bundle",
        action_label=f"新增排产工单：{new_sku_name or sku_id}",
        target_ref=sku_id or new_sku_name,
        actor=actor,
    )

    created_new_sku = False
    resolved_sku_id = sku_id.strip()
    resolved_sku_name = ""
    resolved_line_code = line_code.strip()

    if is_new_sku:
        sname = new_sku_name.strip()
        if not sname:
            raise ValueError("请填写新商品名称")
        template = None
        if copy_from_sku_id.strip():
            template = conn.execute("SELECT * FROM skus WHERE sku_id = ?", (copy_from_sku_id.strip(),)).fetchone()
        if not resolved_line_code:
            resolved_line_code = str(template["main_line"]) if template else ""
        if not resolved_line_code:
            from backend.app.db.repositories import master_repo as _mr
            lfirst = conn.execute("SELECT line_code FROM production_lines ORDER BY CAST(SUBSTR(line_code, 2) AS INTEGER), line_code LIMIT 1").fetchone()
            resolved_line_code = str(lfirst["line_code"]) if lfirst else _mr.get_default_line_code(conn)
        lrow = conn.execute("SELECT * FROM production_lines WHERE line_code = ?", (resolved_line_code,)).fetchone()
        if lrow is None:
            raise ValueError(f"指定产线不存在：{resolved_line_code}")
        resolved_cat = category.strip() or (str(template["category"]) if template else str(lrow["category"]))
        fac = str(lrow["factory_code"])
        unit = str(template["unit"]) if template else "箱"
        main_ch = str(template["main_channel"]) if template else "商超"
        shelf_life = int(template["shelf_life_days"]) if template else 180

        sku_rows = conn.execute("SELECT sku_id FROM skus").fetchall()
        snums = [int(m.group(1)) for r in sku_rows if (m := re.search(r"(\d+)$", str(r["sku_id"])))]
        resolved_sku_id = f"SKU-{max(snums, default=1020) + 1}"
        resolved_sku_name = sname
        ts = now_iso()

        sku_repo.insert_new_product_sku(
            conn,
            sku_id=resolved_sku_id,
            sku_name=resolved_sku_name,
            brand=str(template["brand"]) if template else "",
            category=resolved_cat,
            main_channel=main_ch,
            main_line=resolved_line_code,
            factory_code=fac,
            unit=unit,
            shelf_life_days=shelf_life,
            launch_date=ts[:10],
            owner=actor,
            notes=f"由 {actor} 在排产台快速建档" + (f"（继承自 {template['sku_name']}）" if template else ""),
        )
        inventory_repo.insert_fg_cold_start_if_missing(
            conn,
            sku_id=resolved_sku_id,
            sku_name=resolved_sku_name,
            safety_stock=round(qty * 0.25),
            avg_wk_demand=round(qty),
        )
        # 若指定了相似老品，一键复制其 BOM 配方结构，让新品立刻具备齐套检查能力
        if template:
            mfg_engineering_repo.clone_bom_for_new_sku(
                conn,
                source_sku_id=str(template["sku_id"]),
                target_sku_id=resolved_sku_id,
                target_sku_name=resolved_sku_name,
            )
        created_new_sku = True
    else:
        srow = conn.execute("SELECT * FROM skus WHERE sku_id = ?", (resolved_sku_id,)).fetchone()
        if srow is None:
            raise ValueError(f"未找到商品：{resolved_sku_id}")
        resolved_sku_name = str(srow["sku_name"])
        resolved_line_code = resolved_line_code or str(srow["main_line"])

    line = conn.execute("SELECT * FROM production_lines WHERE line_code = ?", (resolved_line_code,)).fetchone()
    if line is None:
        raise ValueError(f"产线不存在：{resolved_line_code}")
    net_rate = float(line["net_rate"] or 65.0)
    try:
        slr_row = conn.execute(
            "SELECT net_rate, COALESCE(is_enabled, 1) AS is_enabled FROM sku_line_rates WHERE sku_id = ? AND line_code = ?",
            (resolved_sku_id, resolved_line_code),
        ).fetchone()
        if slr_row is not None and int(slr_row["is_enabled"] or 0) == 1 and float(slr_row["net_rate"] or 0.0) > 0:
            net_rate = float(slr_row["net_rate"])
    except Exception as exc:
        _LOG.warning("create_work_order_or_new_sku sku_line_rates lookup failed: %s", exc)
    setup_matrix = _load_changeover_min(conn)
    setup_h = round(_resolve_setup_minutes(dict(line), setup_matrix, None, str(line["category"])) / 60.0, 2)
    plan_hours = round(max(0.25, qty / max(net_rate, 1.0)), 2)

    kit_status, kit_detail, max_ratio = _check_urgent_kitting(conn, resolved_sku_id, qty)
    # 新品若无 BOM 配方记录，标记为齐套允许试产排入
    if created_new_sku and not kit_detail:
        kit_status = "齐套"

    week_start = _resolve_plan_week_start(conn)
    ym_tag = week_start.strftime("%y%m")
    mo_rows = conn.execute("SELECT mo_id FROM work_orders").fetchall()
    max_mo = max([int(m.group(1)) for r in mo_rows if (m := re.search(r"(\d+)$", str(r["mo_id"])))], default=20)
    new_mo_id = f"MO-{ym_tag}-{max_mo + 1:03d}"

    work_order_repo.insert_work_order(
        conn,
        {
            "mo_id": new_mo_id,
            "sku_id": resolved_sku_id,
            "sku_name": resolved_sku_name,
            "line_code": resolved_line_code,
            "line_name": str(line["line_name"]),
            "factory_code": str(line["factory_code"]),
            "plan_qty": float(qty),
            "plan_hours": plan_hours,
            "setup_hours": setup_h,
            "net_rate": net_rate,
            "due_date": due_iso,
            "priority": prio,
            "is_frozen": 0,
            "kitting_status": kit_status,
            "shortage_detail": kit_detail,
            "mat_demand_total": 0.0,
            "mat_gap_total": 0.0,
            "max_gap_ratio": max_ratio,
            "freeze_note": "",
            "notes": f"{'新品首次排产' if created_new_sku else '人工加单/插队'}（快照 {snap_id}）",
        },
    )
    try:
        created_row = conn.execute("SELECT * FROM work_orders WHERE mo_id = ?", (new_mo_id,)).fetchone()
        if created_row is not None:
            sync_all_work_order_material_etas(conn, [dict(created_row)])
    except Exception as exc:
        _LOG.warning("create_work_order_or_new_sku material ETA sync failed: %s", exc)
    conn.execute("DELETE FROM active_aps_meta")
    conn.execute("DELETE FROM active_aps_schedule")
    append_audit(
        conn,
        actor=actor,
        action_type="新品建档并排产" if created_new_sku else "新增排产工单",
        target_obj=f"{new_mo_id} ({resolved_sku_name})",
        before_val="",
        after_val=f"产线 {line['line_name']} / {qty:.0f}箱 / {plan_hours}h / 交期 {due_iso} / 优先 {prio}",
        approval_status="已生效",
        notes=f"快照 {snap_id}",
    )
    return {
        "mo_id": new_mo_id,
        "sku_id": resolved_sku_id,
        "sku_name": resolved_sku_name,
        "created_new_sku": created_new_sku,
        "line_code": resolved_line_code,
        "line_name": str(line["line_name"]),
        "plan_qty": float(qty),
        "plan_hours": plan_hours,
        "due_date": due_iso,
        "priority": prio,
        "kitting_status": kit_status,
        "shortage_detail": kit_detail,
        "snapshot_id": snap_id,
    }


def batch_move_work_orders(
    conn: sqlite3.Connection,
    *,
    mo_ids: list[str],
    new_line_code: str | None = None,
    new_due_date: str | None = None,
    new_priority: str | None = None,
    actor: str = "排程主管",
) -> dict[str, Any]:
    """批量调整多张工单（换产线/改交期/改优先级）：只拍 1 份回滚快照，自动跳过冻结工单并触发重排。"""
    from backend.app.services import snapshots as snapshot_service

    clean_ids = [str(x).strip() for x in mo_ids if str(x).strip()]
    if not clean_ids:
        raise ValueError("请先勾选至少一张需要调整的工单")
    if not new_line_code and not new_due_date and not new_priority:
        raise ValueError("请至少选择一项要批量修改的目标（产线、交期或优先级）")

    line_row = None
    if new_line_code:
        line_row = conn.execute(
            "SELECT line_code, line_name, factory_code FROM production_lines WHERE line_code = ?",
            (new_line_code.strip(),),
        ).fetchone()
        if line_row is None:
            raise ValueError(f"目标产线不存在：{new_line_code}")

    freeze_cfg = conn.execute("SELECT is_enabled FROM aps_constraints WHERE item_name = '冻结期'").fetchone()
    freeze_enabled = bool(freeze_cfg["is_enabled"]) if freeze_cfg else True

    snap_id = snapshot_service.create_snapshot(
        conn,
        domain="plan_bundle",
        action_label=f"批量调单（{len(clean_ids)} 单）",
        target_ref=",".join(clean_ids[:5]),
        actor=actor,
    )

    moved: list[str] = []
    skipped_frozen: list[str] = []
    from_lines: list[str] = []
    for mid in clean_ids:
        wo = conn.execute("SELECT * FROM work_orders WHERE mo_id = ?", (mid,)).fetchone()
        if wo is None:
            continue
        if int(wo["is_frozen"]) == 1 and freeze_enabled:
            skipped_frozen.append(str(wo["sku_name"]))
            continue
        from_lines.append(str(wo["line_code"]))
        t_line = str(line_row["line_code"]) if line_row else str(wo["line_code"])
        t_lname = str(line_row["line_name"]) if line_row else str(wo["line_name"])
        t_fac = str(line_row["factory_code"]) if line_row else str(wo["factory_code"])
        t_due = new_due_date.strip() if (new_due_date and new_due_date.strip()) else str(wo["due_date"])
        t_prio = new_priority.strip() if (new_priority and new_priority.strip()) else str(wo["priority"])
        work_order_repo.update_work_order_fields(
            conn,
            mid,
            {
                "line_code": t_line,
                "line_name": t_lname,
                "factory_code": t_fac,
                "due_date": t_due,
                "priority": t_prio,
            },
        )
        moved.append(mid)

    if moved:
        conn.execute("DELETE FROM active_aps_meta")
        conn.execute("DELETE FROM active_aps_schedule")

    append_audit(
        conn,
        actor=actor,
        action_type="批量微调工单",
        target_obj=f"{len(moved)} 张工单",
        before_val=f"勾选 {len(clean_ids)} 单",
        after_val=f"成功 {len(moved)} 单 / 跳过冻结 {len(skipped_frozen)} 单（快照 {snap_id}）",
        approval_status="已生效",
        notes="批量调单触发重排",
    )
    dominant_from = max(set(from_lines), key=from_lines.count) if from_lines else ""
    return {
        "moved_count": len(moved),
        "skipped_frozen": skipped_frozen,
        "snapshot_id": snap_id,
        "from_line_code": dominant_from,
        "to_line_code": str(line_row["line_code"]) if line_row else "",
        "to_line_name": str(line_row["line_name"]) if line_row else "",
    }


def clear_active_aps_cache(conn: sqlite3.Connection) -> None:
    """单写者缓存清理：清空 active_aps_meta 与 active_aps_schedule 触发重排。"""
    conn.execute("DELETE FROM active_aps_meta")
    conn.execute("DELETE FROM active_aps_schedule")
