"""APS 闭环缺货分货、班制并发、安全库存蓄水池与分批交付看板引擎（从 aps_closed_loop.py 零环拆解）：
1. 缺货渠道分货配额看板与调整（get_shortage_allocations / update_shortage_allocations）；
2. 单线不停机班制与并行工位维护（update_line_calendar_policy / resolve_sku_line_rate / parallel_add_sku_to_line / update_wo_overlap_and_station）；
3. 安全库存蓄水池借用回补看板与批量调剂（get_safety_stock_balance_board / apply_safety_stock_balance）；
4. 缺料工单分批交付与欠单拆分（apply_partial_delivery）。
"""

from __future__ import annotations

import re
import sqlite3
from collections import defaultdict
from datetime import date, timedelta
from typing import Any, Callable

from backend.app.db.cache import bump_write_version
from backend.app.db.connection import append_audit, now_iso
from backend.app.db.repositories import aps_schedule_repo, capacity_repo, work_order_repo

DEFAULT_ALLOCATION_CHANNELS: tuple[tuple[str, int, float], ...] = (
    ("华南商超直供", 1, 35.0),
    ("华东电商大促", 2, 30.0),
    ("华北KA连锁", 3, 20.0),
    ("特通/大宗渠道", 4, 15.0),
)


def _dep(deps: dict[str, Callable[..., Any]] | None, name: str) -> Callable[..., Any]:
    if not deps or name not in deps:
        raise RuntimeError(f"Missing required aps_closed_loop dependency: {name}")
    return deps[name]


def get_shortage_allocations(conn: sqlite3.Connection, *, factory: str = "all", deps: dict[str, Callable[..., Any]] | None = None) -> dict[str, Any]:
    """计算产能不足导致缺货时的区域/渠道优先分货方案（明确保谁、欠谁）。"""
    from backend.app.db.cache import cached_read

    return cached_read(
        conn,
        "aps:shortage_allocations",
        (str(factory or "all"),),
        lambda: _get_shortage_allocations_uncached(conn, factory=factory, deps=deps),
        ttl_sec=120.0,
    )


def _get_shortage_allocations_uncached(conn: sqlite3.Connection, *, factory: str = "all", deps: dict[str, Callable[..., Any]] | None = None) -> dict[str, Any]:
    from backend.app.core import hooks

    _dep(deps, "ensure_intervention_table")(conn)
    board = hooks.call_hook("consensus.get_consensus_board", conn, version=None, factory=factory, horizon_weeks=4)
    weeks_2 = (board.get("weeks") or [])[:2]
    aps_by_sku = board.get("aps_feedback_by_sku") or {}

    from backend.app.services import forecasting

    weekly = forecasting.get_three_layer_weekly_rows(conn, version=board["version"], factory=factory)
    dem_by_sku: dict[str, float] = defaultdict(float)
    sku_info: dict[str, dict[str, Any]] = {}
    for r in weekly:
        ws = str(r["week_start"])
        if ws in weeks_2:
            sid = str(r["sku_id"])
            dem_by_sku[sid] += float(r.get("current_qty") or 0.0)
            sku_info[sid] = {"sku_id": sid, "sku_name": str(r["sku_name"]), "category": str(r["category"]), "main_line": str(r["main_line"])}

    stored: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in conn.execute("SELECT * FROM shortage_allocations ORDER BY sku_id, priority_rank").fetchall():
        stored[str(r["sku_id"])].append(dict(r))

    items: list[dict[str, Any]] = []
    for sid, dem_q in sorted(dem_by_sku.items(), key=lambda kv: -kv[1]):
        if dem_q <= 0:
            continue
        sched_q = sum(float((aps_by_sku.get(sid) or {}).get(wk, 0.0)) for wk in weeks_2)
        gap_q = round(max(0.0, dem_q - sched_q), 0)
        channels_cfg = stored.get(sid) or [
            {"channel_name": ch, "priority_rank": rk, "share_pct": sh}
            for ch, rk, sh in DEFAULT_ALLOCATION_CHANNELS
        ]
        channels_cfg = sorted(channels_cfg, key=lambda x: int(x["priority_rank"]))
        tot_sh = sum(float(c["share_pct"]) for c in channels_cfg) or 100.0
        rem_supply = round(sched_q, 0)
        ch_rows: list[dict[str, Any]] = []
        for ch in channels_cfg:
            sh = float(ch["share_pct"])
            ch_dem = round(dem_q * (sh / tot_sh), 0)
            alloc = min(ch_dem, rem_supply)
            rem_supply = max(0.0, rem_supply - alloc)
            short = round(max(0.0, ch_dem - alloc), 0)
            ch_rows.append(
                {
                    "channel_name": str(ch["channel_name"]),
                    "priority_rank": int(ch["priority_rank"]),
                    "share_pct": round(sh, 1),
                    "demand_qty": ch_dem,
                    "allocated_qty": round(alloc, 0),
                    "shortage_qty": short,
                    "fill_rate_pct": round((alloc / ch_dem) * 100.0, 1) if ch_dem > 0 else 100.0,
                    "status": "足额保障" if short <= 0 else ("部分欠货" if alloc > 0 else "全额欠货"),
                }
            )
        items.append(
            {
                **sku_info[sid],
                "demand_qty": round(dem_q, 0),
                "supply_qty": round(sched_q, 0),
                "shortage_qty": gap_q,
                "fill_rate_pct": round(min(100.0, (sched_q / dem_q) * 100.0), 1) if dem_q > 0 else 100.0,
                "channels": ch_rows,
            }
        )

    shortage_items = [x for x in items if x["shortage_qty"] > 0]
    shortage_items.sort(key=lambda x: -x["shortage_qty"])
    return {
        "factory": factory,
        "weeks": weeks_2,
        "shortage_sku_count": len(shortage_items),
        "total_shortage_qty": round(sum(x["shortage_qty"] for x in shortage_items), 0),
        "items": shortage_items or items[:5],
    }


def update_shortage_allocations(
    conn: sqlite3.Connection,
    *,
    sku_id: str,
    allocations: list[dict[str, Any]],
    factory: str = "all",
    actor: str = "排程员",
    deps: dict[str, Callable[..., Any]] | None = None,
) -> dict[str, Any]:
    """保存指定 SKU 的区域/渠道优先分货顺序与比例（支持一键 Undo）。"""
    _dep(deps, "ensure_intervention_table")(conn)
    sid = sku_id.strip()
    if not allocations:
        raise ValueError("请提供有效的渠道分货配置")
    total_pct = sum(float(a.get("share_pct") or 0.0) for a in allocations)
    if total_pct <= 0:
        raise ValueError("分货比例总和必须大于 0")

    snap_id = _dep(deps, "_snapshot_before_aps_mutation")(conn, f"调整缺货优先分货：{sid}", sid, actor)
    ts = now_iso()
    alloc_rows: list[tuple[str, int, float]] = []
    for idx, a in enumerate(allocations, start=1):
        cname = str(a.get("channel_name") or "").strip()
        if not cname:
            continue
        rk = int(a.get("priority_rank") or idx)
        sh = round(max(0.0, float(a.get("share_pct") or 0.0)) / total_pct * 100.0, 1)
        alloc_rows.append((cname, rk, sh))
    aps_schedule_repo.replace_shortage_allocations_for_sku(conn, sid, alloc_rows, updated_at=ts)
    bump_write_version(conn)
    append_audit(
        conn,
        actor=actor,
        action_type="调整缺货渠道优先分货",
        target_obj=sid,
        before_val="默认均衡分货",
        after_val=" > ".join(f"{a['channel_name']}({a['share_pct']}%)" for a in sorted(allocations, key=lambda x: int(x.get("priority_rank") or 9))),
        approval_status="已生效",
        notes=f"快照 {snap_id}",
    )
    return {"sku_id": sid, "snapshot_id": snap_id, "allocation_board": get_shortage_allocations(conn, factory=factory, deps=deps)}


def update_line_calendar_policy(
    conn: sqlite3.Connection,
    *,
    line_code: str,
    continuous_ops: bool = False,
    rest_weekday: int = 6,
    parallel_stations: int | None = None,
    factory: str = "all",
    actor: str = "排程员",
    deps: dict[str, Callable[..., Any]] | None = None,
) -> dict[str, Any]:
    """设置单条产线的独立轮休/不停机班制（人休机不停 7 天连轴，或指定周几单线错峰轮休），绝不联动其他产线。"""
    from backend.app.services import aps

    _dep(deps, "ensure_intervention_table")(conn)
    lc = line_code.strip().upper()
    lrow = conn.execute("SELECT * FROM production_lines WHERE line_code = ?", (lc,)).fetchone()
    if lrow is None:
        raise ValueError(f"未找到产线 {lc}")

    eff_cont = 1 if (continuous_ops or int(rest_weekday) < 0) else 0
    eff_rest = -1 if eff_cont else max(0, min(6, int(rest_weekday)))
    new_wk_days = 7 if eff_cont else 6
    old_wk_days = int(lrow["workdays_per_wk"] or 6)
    hpd = float(lrow["hours_per_day"] or 8.0)
    rate = float(lrow["net_rate"] or 60.0)
    new_stations = max(1, min(6, int(parallel_stations))) if parallel_stations is not None else max(1, int(lrow["parallel_stations"] or 1))

    wd_names = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"]
    mode_cn = "人休机不停（7天连轴倒班）" if eff_cont else f"单线错峰轮休（{wd_names[eff_rest]}休）"
    snap_id = _dep(deps, "_snapshot_before_aps_mutation")(conn, f"单线班制策略：{lc} → {mode_cn}", lc, actor)

    capacity_repo.update_line_fields(
        conn,
        lc,
        {
            "continuous_ops": eff_cont,
            "rest_weekday": eff_rest,
            "workdays_per_wk": new_wk_days,
            "weekly_hours": round(new_wk_days * hpd, 1),
            "parallel_stations": new_stations,
        },
    )

    if new_wk_days != old_wk_days:
        cur_wk = aps._resolve_plan_week_start(conn).isoformat()
        delta_wk_h = round((new_wk_days - old_wk_days) * hpd, 1)
        capacity_repo.adjust_future_line_hours(conn, lc, cur_wk, delta_wk_h, round(delta_wk_h * rate, 1))

    ov = _dep(deps, "_refresh_aps_after_mutation")(conn, factory=factory, horizon_days=14)
    append_audit(
        conn,
        actor=actor,
        action_type="设置单线独立班制与并发工位",
        target_obj=lc,
        before_val=f"周排班 {old_wk_days} 天",
        after_val=f"{mode_cn} · 并发工位 {new_stations} · OTD {ov['active_plan']['otd_pct']}%",
        approval_status="已生效",
        notes=f"仅作用于 {lc}（快照 {snap_id}）",
    )
    return {
        "line_code": lc,
        "continuous_ops": bool(eff_cont),
        "rest_weekday": eff_rest,
        "workdays_per_wk": new_wk_days,
        "parallel_stations": new_stations,
        "mode_label": mode_cn,
        "snapshot_id": snap_id,
        "overview": ov,
    }



def resolve_sku_line_rate(conn: sqlite3.Connection, sku_id: str, line_code: str, *, deps: dict[str, Callable[..., Any]] | None = None) -> float:
    """解析指定 SKU 在指定产线上的有效净节拍（箱/小时），优先取 SKU×产线独立节拍矩阵，其次回退产线标准节拍。"""
    rates = _dep(deps, "get_sku_line_rates")(conn)
    rec = rates.get(f"{sku_id}@{line_code}")
    if rec and float(rec.get("net_rate") or 0.0) > 0:
        return float(rec["net_rate"])
    lrow = conn.execute("SELECT net_rate FROM production_lines WHERE line_code = ?", (line_code,)).fetchone()
    if lrow and float(lrow["net_rate"] or 0.0) > 0:
        return float(lrow["net_rate"])
    return 60.0


def parallel_add_sku_to_line(
    conn: sqlite3.Connection,
    *,
    line_code: str,
    sku_id: str,
    plan_date: str,
    qty: float,
    station_slot: int = 2,
    overlap_ratio: float = 0.35,
    ss_borrow_qty: float = 0.0,
    replenish_date: str = "",
    due_date: str = "",
    note: str = "",
    factory: str = "all",
    actor: str = "排程员",
    deps: dict[str, Callable[..., Any]] | None = None,
) -> dict[str, Any]:
    """在同一产线同一天直接添加并发 SKU 工单（支持多工位并排 + 流水重叠 + 可选动用安全库存平衡并自动建回补单）。"""
    from backend.app.services import aps

    _dep(deps, "ensure_intervention_table")(conn)
    lc = line_code.strip().upper()
    sid = sku_id.strip().upper()
    lrow = conn.execute("SELECT * FROM production_lines WHERE line_code = ?", (lc,)).fetchone()
    if lrow is None:
        raise ValueError(f"未找到产线 {lc}")
    srow = conn.execute("SELECT * FROM skus WHERE sku_id = ?", (sid,)).fetchone()
    if srow is None:
        raise ValueError(f"未找到商品 {sid}")

    req_qty = max(10.0, float(qty))
    borrow = max(0.0, min(req_qty - 10.0, float(ss_borrow_qty or 0.0)))
    prod_qty = round(req_qty - borrow, 0)
    p_date = str(plan_date or "")[:10]
    try:
        d_obj = date.fromisoformat(p_date)
    except ValueError as exc:
        raise ValueError(f"无效排产日期：{plan_date}") from exc

    from backend.app.services import planning_policy

    week_start = aps._resolve_plan_week_start(conn)
    _pp_pol = planning_policy.get_shared_policy(conn)["policy"]
    freeze_days = max(0, int(_pp_pol["freeze_days"]) if _pp_pol.get("freeze_days") is not None else 3)
    if freeze_days > 0 and (d_obj - week_start).days < freeze_days:
        raise ValueError(f"目标日期 {p_date} 位于前 {freeze_days} 天硬冻结区，禁止直接加单")

    eff_due = str(due_date or "")[:10] or (d_obj + timedelta(days=1)).isoformat()
    eff_slot = max(1, min(6, int(station_slot or 2)))
    eff_ov = max(0.0, min(0.8, float(overlap_ratio if overlap_ratio is not None else 0.0)))

    snap_id = _dep(deps, "_snapshot_before_aps_mutation")(conn, f"同线并排添加SKU：{sid} {prod_qty:.0f}箱 → {lc} ({p_date} 工位{eff_slot})", f"{lc}@{sid}", actor)

    rate = resolve_sku_line_rate(conn, sid, lc, deps=deps)
    plan_h = round(max(1.0, prod_qty / max(rate, 1.0)), 2)
    # 物理产能校验：读取当前生效排程目标日的真实已排工时（含自动排程工单，不只看 pinned 手工单），禁止并排加单造成单日超载红格
    cur_stations = max(1, int(lrow["parallel_stations"] or 1))
    next_stations = max(cur_stations, eff_slot)
    hpd_line = float(lrow["hours_per_day"] or 8.0)
    target_day = None
    try:
        ov_before = aps.get_aps_overview(conn, factory="all", plan_id="方案C", horizon_days=14)
        line_days = ((ov_before.get("active_plan") or {}).get("daily_calendar_matrix") or {}).get(lc) or []
        target_day = next((d for d in line_days if str(d.get("plan_date") or "")[:10] == p_date), None)
    except Exception:
        target_day = None
    if target_day is not None:
        if bool(target_day.get("is_off")) and float(target_day.get("cap_hours") or 0.0) <= 0.0:
            raise ValueError(f"{lc} 在 {p_date} 为轮休/停线日，不可并排加单；请改选工作日或先调整当日班次")
        existing_day_h = float(target_day.get("used_hours") or 0.0)
        cap_day_total = float(target_day.get("cap_hours") or 0.0)
        per_station_cap = max(1.0, cap_day_total / cur_stations) if cap_day_total > 0 else hpd_line
    else:
        existing_day_h = sum(
            float(x["plan_hours"] or 0.0) + float(x["setup_hours"] or 0.0)
            for x in conn.execute(
                "SELECT plan_hours, setup_hours FROM work_orders WHERE line_code = ? AND pinned_start_date = ?",
                (lc, p_date),
            ).fetchall()
        )
        per_station_cap = hpd_line
    day_cap_h = per_station_cap * next_stations
    first_day_h = min(plan_h, per_station_cap)
    if existing_day_h + first_day_h > day_cap_h + 0.5:
        raise ValueError(
            f"{lc} 在 {p_date} 已排 {existing_day_h:.1f}h，新增首日占用 {first_day_h:.1f}h 后合计 {existing_day_h + first_day_h:.1f}h，超出 {next_stations} 个工位当日产能 {day_cap_h:.0f}h；请改选其他日期或减少批量"
        )
    # 工位数确需增加时同步开放对应工位，容量台账按工位数同比例扩展
    if next_stations > cur_stations:
        capacity_repo.update_line_fields(conn, lc, {"parallel_stations": next_stations})
    existing_ids = [str(r["mo_id"]) for r in conn.execute("SELECT mo_id FROM work_orders").fetchall()]
    nums = [int(m.group(1)) for mid in existing_ids if (m := re.search(r"MO-2612-(\d+)", mid))]
    next_n = max(nums, default=200) + 1
    new_mo_id = f"MO-2612-{next_n:03d}"

    eff_repl_date = str(replenish_date or "")[:10] or (d_obj + timedelta(days=4)).isoformat()
    # KB-010 单一权威齐套评估：人工显式并排入排仍如实落库 kitting_status / 缺料明细，绝不硬编码齐套
    kit_res = _dep(deps, "evaluate_wo_kitting")(conn, sid, prod_qty, exclude_mo_id=new_mo_id, due_date=eff_due)
    kit_st = str(kit_res["kitting_status"])
    kit_det = str(kit_res["shortage_detail"])
    base_note = note or f"同线工位{eff_slot}并排添加（重叠{int(eff_ov*100)}%）"
    eff_note = f"{base_note}（物料提醒：{kit_det}）" if kit_st != "齐套" and kit_det else base_note

    work_order_repo.insert_work_order(
        conn,
        {
            "mo_id": new_mo_id,
            "sku_id": sid,
            "sku_name": str(srow["sku_name"]),
            "line_code": lc,
            "line_name": str(lrow["line_name"]),
            "factory_code": str(lrow["factory_code"]),
            "plan_qty": prod_qty,
            "plan_hours": plan_h,
            "setup_hours": 0.25,
            "net_rate": rate,
            "due_date": eff_due,
            "priority": "高",
            "is_frozen": 0,
            "kitting_status": kit_st,
            "shortage_detail": kit_det,
            "mat_demand_total": round(float(kit_res["mat_demand_total"]), 2),
            "mat_gap_total": round(float(kit_res["mat_gap_total"]), 2),
            "max_gap_ratio": round(float(kit_res["max_gap_ratio"]), 3),
            "freeze_note": "",
            "notes": eff_note,
            "pinned_start_date": p_date,
            "station_slot": eff_slot,
            "overlap_ratio": eff_ov,
            "ss_borrow_qty": borrow,
            "ss_replenish_date": eff_repl_date if borrow > 0 else "",
            "manual_override_note": eff_note,
        },
    )

    replenish_mo_id = ""
    if borrow > 0:
        replenish_mo_id = f"MO-REPL-{next_n:03d}"
        repl_h = round(max(0.8, borrow / max(rate, 1.0)), 2)
        repl_kit = _dep(deps, "evaluate_wo_kitting")(conn, sid, borrow, exclude_mo_id=replenish_mo_id, due_date=eff_repl_date)
        work_order_repo.insert_work_order(
            conn,
            {
                "mo_id": replenish_mo_id,
                "sku_id": sid,
                "sku_name": str(srow["sku_name"]),
                "line_code": lc,
                "line_name": str(lrow["line_name"]),
                "factory_code": str(lrow["factory_code"]),
                "plan_qty": borrow,
                "plan_hours": repl_h,
                "setup_hours": 0.25,
                "net_rate": rate,
                "due_date": eff_repl_date,
                "priority": "中",
                "is_frozen": 0,
                "kitting_status": str(repl_kit["kitting_status"]),
                "shortage_detail": str(repl_kit["shortage_detail"]),
                "mat_demand_total": round(float(repl_kit["mat_demand_total"]), 2),
                "mat_gap_total": round(float(repl_kit["mat_gap_total"]), 2),
                "max_gap_ratio": round(float(repl_kit["max_gap_ratio"]), 3),
                "freeze_note": "",
                "notes": f"自动回补 {new_mo_id} 借用的安全库存 {borrow:.0f} 箱",
                "pinned_start_date": eff_repl_date,
                "station_slot": 1,
                "overlap_ratio": eff_ov,
                "manual_override_note": f"自动回补 {new_mo_id} 借用的安全库存 {borrow:.0f} 箱",
            },
        )
        bid = f"SSB-{next_n:03d}"
        conn.execute(
            """
            INSERT INTO safety_stock_borrows
            (borrow_id, mo_id, sku_id, sku_name, line_code, plan_date, demand_qty, scheduled_prod_qty,
             borrowed_ss_qty, remaining_ss_qty, remaining_dos_days, replenish_date, replenish_mo_id, actor, reason, status, created_at)
            VALUES (?,?,?,?,?,?,?,?, ?,0,0, ?,?,?,?,'已生效',?)
            ON CONFLICT(borrow_id) DO UPDATE SET
                mo_id=excluded.mo_id, sku_id=excluded.sku_id, sku_name=excluded.sku_name, line_code=excluded.line_code,
                plan_date=excluded.plan_date, demand_qty=excluded.demand_qty, scheduled_prod_qty=excluded.scheduled_prod_qty,
                borrowed_ss_qty=excluded.borrowed_ss_qty, remaining_ss_qty=excluded.remaining_ss_qty,
                remaining_dos_days=excluded.remaining_dos_days, replenish_date=excluded.replenish_date,
                replenish_mo_id=excluded.replenish_mo_id, actor=excluded.actor, reason=excluded.reason,
                status=excluded.status, created_at=excluded.created_at
            """,
            (
                bid, new_mo_id, sid, str(srow["sku_name"]), lc, p_date, req_qty, prod_qty,
                borrow, eff_repl_date, replenish_mo_id, actor, note or "同线并排借用安全库存平衡", now_iso(),
            ),
        )

    ov = _dep(deps, "_refresh_aps_after_mutation")(conn, factory=factory, horizon_days=14)
    append_audit(
        conn,
        actor=actor,
        action_type="同线并排添加多SKU工单",
        target_obj=f"{new_mo_id} ({sid} → {lc})",
        before_val=f"日期 {p_date}",
        after_val=f"工位{eff_slot} 排产 {prod_qty:.0f}箱（借安全库存 {borrow:.0f}箱 · 回补单 {replenish_mo_id or '无'}）",
        approval_status="已生效",
        notes=note or f"多工序重叠 {int(eff_ov*100)}%（快照 {snap_id}）",
    )
    return {
        "mo_id": new_mo_id,
        "sku_id": sid,
        "sku_name": str(srow["sku_name"]),
        "line_code": lc,
        "station_slot": eff_slot,
        "overlap_ratio": eff_ov,
        "scheduled_prod_qty": prod_qty,
        "ss_borrow_qty": borrow,
        "replenish_mo_id": replenish_mo_id,
        "replenish_date": eff_repl_date if borrow > 0 else "",
        "snapshot_id": snap_id,
        "overview": ov,
    }



def update_wo_overlap_and_station(
    conn: sqlite3.Connection,
    *,
    mo_id: str,
    overlap_ratio: float | None = None,
    station_slot: int | None = None,
    manual_override_note: str | None = None,
    factory: str = "all",
    actor: str = "排程员",
    deps: dict[str, Callable[..., Any]] | None = None,
) -> dict[str, Any]:
    """人工微调工单的前后道流水重叠比例（0%~80%）、并发工位及经验备注，实时刷新多工序分段与并发占用。"""
    from backend.app.services import aps

    _dep(deps, "ensure_intervention_table")(conn)
    row = conn.execute("SELECT * FROM work_orders WHERE mo_id = ?", (mo_id,)).fetchone()
    if row is None:
        raise ValueError(f"未找到工单 {mo_id}")

    cur_ov = float(row["overlap_ratio"] if row["overlap_ratio"] is not None else 0.0)
    cur_slot = max(1, int(row["station_slot"] or 1))
    cur_note = str(row["manual_override_note"] or "")

    new_ov = round(max(0.0, min(0.8, float(overlap_ratio))), 2) if overlap_ratio is not None else cur_ov
    new_slot = max(1, min(6, int(station_slot))) if station_slot is not None else cur_slot
    new_note = str(manual_override_note) if manual_override_note is not None else cur_note

    _pick = lambda o: next((x for x in ((o.get("active_plan") or {}).get("items") or []) if str(x.get("mo_id")) == mo_id), None)
    b_it = _pick(aps.get_aps_overview(conn, factory=factory, horizon_days=14, include_alternatives=False))
    before_hours = round(float((b_it or {}).get("plan_hours") or row["plan_hours"] or 0.0), 2)
    before_end = f"{b_it.get('end_date', '')} {b_it.get('clock_end', '')}".strip() if b_it else ""
    snap_id = _dep(deps, "_snapshot_before_aps_mutation")(conn, f"微调多工序重叠/工位：{mo_id} (重叠{int(new_ov*100)}% · 工位{new_slot})", mo_id, actor)
    work_order_repo.update_work_order_fields(conn, mo_id, {"overlap_ratio": new_ov, "station_slot": new_slot, "manual_override_note": new_note})
    if new_slot >= 2:
        capacity_repo.ensure_min_parallel_stations(conn, str(row["line_code"]), new_slot)
    ov = _dep(deps, "_refresh_aps_after_mutation")(conn, factory=factory, horizon_days=14)
    a_it = _pick(ov)
    after_hours = round(float((a_it or {}).get("plan_hours") or before_hours), 2)
    after_end = f"{a_it.get('end_date', '')} {a_it.get('clock_end', '')}".strip() if a_it else before_end
    saved_hours = round(float((a_it or {}).get("transfer_batch_saved_h") or 0.0), 2)
    append_audit(
        conn, actor=actor, action_type="微调多工序重叠与工位", target_obj=mo_id,
        before_val=f"重叠 {int(cur_ov*100)}% · 工位{cur_slot} · 工时 {before_hours}h",
        after_val=f"重叠 {int(new_ov*100)}% · 工位{new_slot} · 工时 {after_hours}h（压缩 {saved_hours}h）",
        approval_status="已生效", notes=new_note or f"快照 {snap_id}",
    )
    return {
        "mo_id": mo_id, "overlap_ratio": new_ov, "station_slot": new_slot, "manual_override_note": new_note,
        "before_hours": before_hours, "after_hours": after_hours, "saved_hours": saved_hours,
        "before_end": before_end, "after_end": after_end, "snapshot_id": snap_id, "overview": ov,
    }



def get_safety_stock_balance_board(conn: sqlite3.Connection, *, factory: str = "all", deps: dict[str, Callable[..., Any]] | None = None) -> dict[str, Any]:
    """安全库存蓄水池平衡测算板：自动识别高负荷/超载工单并给出借用安全库存+淡日回补初稿，支持人工逐 SKU 改写。"""
    from backend.app.services import aps, planning_policy

    _dep(deps, "ensure_intervention_table")(conn)
    pol = planning_policy.get_shared_policy(conn)["policy"]
    ss_days_default = float(pol.get("default_safety_stock_days") or pol.get("safety_stock_days") or 7.0)
    ov = aps.get_aps_overview(conn, factory=factory, plan_id="方案C", horizon_days=14, include_alternatives=False)
    ap = ov["active_plan"]
    day_labels = ov.get("day_labels") or []
    daily_mat = ov.get("daily_calendar_matrix") or {}
    items = ap.get("items") or []

    # 从全站 SSOT finished_goods_inventory 读取在库现货、安全库存与周均需求
    inv_rows = conn.execute(
        "SELECT sku_id, on_hand, safety_stock, avg_wk_demand FROM finished_goods_inventory"
    ).fetchall()
    inv_map = {str(r["sku_id"]): dict(r) for r in inv_rows}
    oh_map = {sid: float(r.get("on_hand") or 0.0) for sid, r in inv_map.items()}
    ss_map = {sid: float(r.get("safety_stock") or 0.0) for sid, r in inv_map.items()}
    daily_dem_map = {sid: max(15.0, float(r.get("avg_wk_demand") or 420.0) / 7.0) for sid, r in inv_map.items()}

    # 为每条产线找一个未来低负荷回补日期
    slack_date_by_line: dict[str, str] = {}
    fallback_repl = day_labels[-2]["date"] if len(day_labels) >= 2 else "2026-12-18"
    for lc, cells in daily_mat.items():
        slack = [c for c in cells[3:] if not c.get("is_off") and float(c.get("load_pct") or 0.0) < 75.0]
        slack_date_by_line[lc] = slack[0]["plan_date"] if slack else fallback_repl

    line_load_map = {str(l["line_code"]): float(l.get("load_pct") or 0.0) for l in (ap.get("line_summary") or [])}

    candidates: list[dict[str, Any]] = []
    for it in items:
        if it.get("is_frozen") or it.get("status") == "缺料待排":
            continue
        sid = str(it["sku_id"])
        lc = str(it["line_code"])
        plan_q = float(it.get("plan_qty") or 0.0)
        if plan_q <= 100.0:
            continue
        on_hand = round(oh_map.get(sid, 1200.0), 0)
        daily_dem = daily_dem_map.get(sid, 60.0)
        ss_qty = round(ss_map.get(sid) or (daily_dem * ss_days_default), 0)
        redline_qty = round(ss_qty * 0.35, 0)
        max_borrow = round(max(0.0, min(plan_q * 0.5, on_hand - redline_qty, ss_qty * 0.65)), 0)
        line_load = line_load_map.get(lc, 70.0)
        is_tight = (not it.get("on_time", True)) or line_load >= 80.0 or it.get("status") == "排不下"
        # 系统初稿建议：高负荷/延期工单建议借用 15%~25%（不超过可借上限），正常单默认 0（人可随时手动调）
        sugg = round(min(max_borrow, max(50.0, round(plan_q * 0.2 / 50.0) * 50.0)), 0) if (is_tight and max_borrow >= 50.0) else 0.0
        rate = resolve_sku_line_rate(conn, sid, lc, deps=deps)
        candidates.append({
            "mo_id": str(it["mo_id"]),
            "sku_id": sid,
            "sku_name": str(it["sku_name"]),
            "line_code": lc,
            "line_name": str(it["line_name"]),
            "line_load_pct": line_load,
            "start_date": str(it.get("start_date") or ""),
            "due_date": str(it.get("due_date") or ""),
            "on_time": bool(it.get("on_time", True)),
            "plan_qty": plan_q,
            "net_rate": rate,
            "on_hand_qty": on_hand,
            "daily_demand": round(daily_dem, 1),
            "safety_stock_qty": ss_qty,
            "redline_qty": redline_qty,
            "max_borrowable_qty": max_borrow,
            "suggested_borrow_qty": sugg,
            "current_ss_borrow_qty": float(it.get("ss_borrow_qty") or 0.0),
            "suggested_replenish_date": slack_date_by_line.get(lc, fallback_repl),
            "is_tight": is_tight,
        })

    candidates.sort(key=lambda x: (0 if x["is_tight"] else 1, -x["line_load_pct"], x["due_date"]))
    active_borrows = [
        dict(r)
        for r in conn.execute("SELECT * FROM safety_stock_borrows ORDER BY created_at DESC LIMIT 30").fetchall()
    ]
    return {
        "safety_stock_days": ss_days_default,
        "available_replenish_dates": [d["date"] for d in day_labels[3:]],
        "candidates": candidates[:20],
        "active_borrows": active_borrows,
    }


def apply_safety_stock_balance(
    conn: sqlite3.Connection,
    *,
    adjustments: list[dict[str, Any]],
    factory: str = "all",
    actor: str = "排程员",
    deps: dict[str, Callable[..., Any]] | None = None,
) -> dict[str, Any]:
    """执行人工确认后的安全库存蓄水池借用平衡：缩减当期产能占用 + 自动生成未来淡日回补工单（支持全量 Undo）。"""
    from backend.app.services import aps

    _dep(deps, "ensure_intervention_table")(conn)
    clean_adj = [a for a in (adjustments or []) if float(a.get("borrow_qty") or 0.0) > 0]
    if not clean_adj:
        raise ValueError("请至少为 1 笔工单设置大于 0 的安全库存借用箱数")

    snap_id = _dep(deps, "_snapshot_before_aps_mutation")(conn, f"安全库存蓄水池平衡（{len(clean_adj)} 笔工单借库+自动回补）", "SS-BALANCE", actor)

    existing_ids = [str(r["mo_id"]) for r in conn.execute("SELECT mo_id FROM work_orders").fetchall()]
    nums = [int(m.group(1)) for mid in existing_ids if (m := re.search(r"(\d+)$", mid))]
    next_n = max(nums, default=300) + 1

    created_repl_mos: list[str] = []
    total_borrowed = 0.0
    total_hours_freed = 0.0
    ts = now_iso()

    for adj in clean_adj:
        mid = str(adj.get("mo_id") or "").strip()
        wrow = conn.execute("SELECT * FROM work_orders WHERE mo_id = ?", (mid,)).fetchone()
        if wrow is None:
            raise ValueError(f"未找到工单 {mid}")
        if int(wrow["is_frozen"] or 0) == 1:
            raise ValueError(f"冻结区工单 {mid} 禁止修改")
        old_qty = float(wrow["plan_qty"] or 0.0)
        borrow_q = round(min(old_qty - 20.0, float(adj.get("borrow_qty") or 0.0)), 0)
        if borrow_q <= 0:
            continue
        new_qty = round(old_qty - borrow_q, 0)
        sid = str(wrow["sku_id"])
        lc = str(wrow["line_code"])
        rate = resolve_sku_line_rate(conn, sid, lc, deps=deps)
        old_h = float(wrow["plan_hours"] or 1.0)
        new_h = round(max(0.25, new_qty / max(rate, 1.0)), 2)
        repl_date = str(adj.get("replenish_date") or "").strip()[:10] or "2026-12-18"
        reason = str(adj.get("reason") or "人工确认动用安全库存削峰填谷，淡日自动回补").strip()

        work_order_repo.apply_ss_borrow_on_work_order(
            conn,
            mid,
            plan_qty=new_qty,
            plan_hours=new_h,
            borrow_qty=borrow_q,
            replenish_date=repl_date,
            manual_override_note=reason,
        )

        # 自动生成淡日安全库存回补工单（按权威齐套评估如实落库，绝不硬编码齐套）
        repl_mo = f"MO-REPL-{next_n:03d}"
        next_n += 1
        repl_h = round(max(0.25, borrow_q / max(rate, 1.0)), 2)
        repl_kit = _dep(deps, "evaluate_wo_kitting")(conn, sid, borrow_q, exclude_mo_id=repl_mo, due_date=repl_date)
        work_order_repo.insert_work_order(
            conn,
            {
                "mo_id": repl_mo,
                "sku_id": sid,
                "sku_name": str(wrow["sku_name"]),
                "line_code": lc,
                "line_name": str(wrow["line_name"]),
                "factory_code": str(wrow["factory_code"]),
                "plan_qty": borrow_q,
                "plan_hours": repl_h,
                "setup_hours": 0.25,
                "net_rate": rate,
                "due_date": repl_date,
                "priority": "中",
                "is_frozen": 0,
                "kitting_status": str(repl_kit["kitting_status"]),
                "shortage_detail": str(repl_kit["shortage_detail"]),
                "mat_demand_total": round(float(repl_kit["mat_demand_total"]), 2),
                "mat_gap_total": round(float(repl_kit["mat_gap_total"]), 2),
                "max_gap_ratio": round(float(repl_kit["max_gap_ratio"]), 3),
                "freeze_note": "",
                "notes": f"自动回补 {mid} 借用的安全库存 {borrow_q:.0f} 箱（{reason}）",
                "pinned_start_date": repl_date,
                "manual_override_note": f"自动回补 {mid} 借用的安全库存 {borrow_q:.0f} 箱（{reason}）",
            },
        )
        created_repl_mos.append(repl_mo)

        oh_row = conn.execute("SELECT on_hand, avg_wk_demand FROM finished_goods_inventory WHERE sku_id = ?", (sid,)).fetchone()
        oh_now = float(oh_row["on_hand"] or 1000.0) if oh_row and oh_row["on_hand"] is not None else 1000.0
        daily_d = max(15.0, (float(oh_row["avg_wk_demand"] or 420.0) / 7.0)) if oh_row else 60.0
        rem_ss = max(0.0, round(oh_now - borrow_q, 0))
        bid = f"SSB-{next_n:03d}"
        conn.execute(
            """
            INSERT INTO safety_stock_borrows
            (borrow_id, mo_id, sku_id, sku_name, line_code, plan_date, demand_qty, scheduled_prod_qty,
             borrowed_ss_qty, remaining_ss_qty, remaining_dos_days, replenish_date, replenish_mo_id, actor, reason, status, created_at)
            VALUES (?,?,?,?,?,?,?,?, ?,?,?, ?,?,?,?,'已生效',?)
            ON CONFLICT(borrow_id) DO UPDATE SET
                mo_id=excluded.mo_id, sku_id=excluded.sku_id, sku_name=excluded.sku_name, line_code=excluded.line_code,
                plan_date=excluded.plan_date, demand_qty=excluded.demand_qty, scheduled_prod_qty=excluded.scheduled_prod_qty,
                borrowed_ss_qty=excluded.borrowed_ss_qty, remaining_ss_qty=excluded.remaining_ss_qty,
                remaining_dos_days=excluded.remaining_dos_days, replenish_date=excluded.replenish_date,
                replenish_mo_id=excluded.replenish_mo_id, actor=excluded.actor, reason=excluded.reason,
                status=excluded.status, created_at=excluded.created_at
            """,
            (
                bid, mid, sid, str(wrow["sku_name"]), lc, str(wrow["due_date"]), old_qty, new_qty,
                borrow_q, rem_ss, round(rem_ss / daily_d, 1), repl_date, repl_mo, actor, reason, ts,
            ),
        )
        total_borrowed += borrow_q
        total_hours_freed += max(0.0, old_h - new_h)

    ov = _dep(deps, "_refresh_aps_after_mutation")(conn, factory=factory, horizon_days=14)
    append_audit(
        conn,
        actor=actor,
        action_type="安全库存蓄水池借用平衡",
        target_obj=f"{len(created_repl_mos)} 笔工单",
        before_val="产能超载/紧张",
        after_val=f"借用安全库存 {total_borrowed:.0f} 箱 · 释放工时 {total_hours_freed:.1f}h · 生成回补单 {','.join(created_repl_mos[:3])} · OTD {ov['active_plan']['otd_pct']}%",
        approval_status="已生效",
        notes=f"快照 {snap_id}",
    )
    return {
        "applied_count": len(created_repl_mos),
        "total_borrowed_qty": round(total_borrowed, 0),
        "total_hours_freed": round(total_hours_freed, 1),
        "created_replenish_mos": created_repl_mos,
        "snapshot_id": snap_id,
        "overview": ov,
    }



def apply_partial_delivery(
    conn: sqlite3.Connection,
    *,
    mo_id: str,
    first_batch_qty: float,
    backorder_due_date: str,
    reason: str = "",
    factory: str = "all",
    actor: str = "排程员",
    deps: dict[str, Callable[..., Any]] | None = None,
) -> dict[str, Any]:
    """人工分批交付：首批先发保不断货，余量自动生成尾批欠单（-BO）滚结至指定补发日期（支持 Undo）。"""
    from backend.app.services import aps

    _dep(deps, "ensure_intervention_table")(conn)
    row = conn.execute("SELECT * FROM work_orders WHERE mo_id = ?", (mo_id,)).fetchone()
    if row is None:
        raise ValueError(f"未找到工单 {mo_id}")
    if int(row["is_frozen"] or 0) == 1:
        raise ValueError(f"冻结区工单 {mo_id} 不可直接分批")

    old_qty = float(row["plan_qty"] or 0.0)
    first_q = round(float(first_batch_qty or 0.0), 0)
    if first_q <= 0 or first_q >= old_qty:
        raise ValueError(f"首批先发箱数必须在 1 ~ {int(old_qty - 1)} 箱之间")
    back_q = round(old_qty - first_q, 0)
    bo_due = str(backorder_due_date or "")[:10]
    if not bo_due:
        raise ValueError("请指定尾批补发交期")

    snap_id = _dep(deps, "_snapshot_before_aps_mutation")(conn, f"分批交付保发：{mo_id} 首批 {first_q:.0f}箱 + 尾批 {back_q:.0f}箱", mo_id, actor)
    sid = str(row["sku_id"])
    lc = str(row["line_code"])
    rate = resolve_sku_line_rate(conn, sid, lc, deps=deps)
    h1 = round(max(0.25, first_q / max(rate, 1.0)), 2)
    h2 = round(max(0.25, back_q / max(rate, 1.0)), 2)

    bo_mo_id = f"{mo_id}-BO"
    idx = 2
    while conn.execute("SELECT 1 FROM work_orders WHERE mo_id = ?", (bo_mo_id,)).fetchone():
        bo_mo_id = f"{mo_id}-BO{idx}"
        idx += 1

    note_txt = reason or f"人工确认首批先发 {first_q:.0f} 箱保不断货，尾批 {back_q:.0f} 箱滚结至 {bo_due}"
    due_orig = str(row["due_date"] or "")[:10]
    first_kit = _dep(deps, "evaluate_wo_kitting")(conn, sid, first_q, exclude_mo_id=mo_id, due_date=due_orig)
    work_order_repo.update_work_order_fields(
        conn,
        mo_id,
        {
            "plan_qty": first_q,
            "plan_hours": h1,
            "partial_deliver_qty": first_q,
            "backorder_qty": back_q,
            "kitting_status": str(first_kit["kitting_status"]),
            "shortage_detail": str(first_kit["shortage_detail"]),
            "mat_demand_total": round(float(first_kit["mat_demand_total"]), 2),
            "mat_gap_total": round(float(first_kit["mat_gap_total"]), 2),
            "max_gap_ratio": round(float(first_kit["max_gap_ratio"]), 3),
            "manual_override_note": note_txt,
        },
    )
    bo_kit = _dep(deps, "evaluate_wo_kitting")(conn, sid, back_q, exclude_mo_id=bo_mo_id, due_date=bo_due)
    work_order_repo.insert_work_order(
        conn,
        {
            "mo_id": bo_mo_id,
            "sku_id": sid,
            "sku_name": str(row["sku_name"]),
            "line_code": lc,
            "line_name": str(row["line_name"]),
            "factory_code": str(row["factory_code"]),
            "plan_qty": back_q,
            "plan_hours": h2,
            "setup_hours": 0.25,
            "net_rate": rate,
            "due_date": bo_due,
            "priority": "高",
            "is_frozen": 0,
            "kitting_status": str(bo_kit["kitting_status"]),
            "shortage_detail": str(bo_kit["shortage_detail"]),
            "mat_demand_total": round(float(bo_kit["mat_demand_total"]), 2),
            "mat_gap_total": round(float(bo_kit["mat_gap_total"]), 2),
            "max_gap_ratio": round(float(bo_kit["max_gap_ratio"]), 3),
            "freeze_note": "",
            "notes": f"来自 {mo_id} 的尾批补发欠单（{back_q:.0f} 箱）",
            "pinned_start_date": bo_due,
            "parent_mo_id": mo_id,
            "manual_override_note": f"来自 {mo_id} 的尾批补发欠单（{back_q:.0f} 箱）",
        },
    )

    ov = _dep(deps, "_refresh_aps_after_mutation")(conn, factory=factory, horizon_days=14)
    append_audit(
        conn,
        actor=actor,
        action_type="人工分批交付与尾批滚结",
        target_obj=f"{mo_id} → {bo_mo_id}",
        before_val=f"整单 {old_qty:.0f} 箱",
        after_val=f"首批保发 {first_q:.0f} 箱 + 尾批 {bo_mo_id} ({back_q:.0f} 箱 · {bo_due})",
        approval_status="已生效",
        notes=note_txt,
    )
    return {
        "mo_id": mo_id,
        "first_batch_qty": first_q,
        "backorder_mo_id": bo_mo_id,
        "backorder_qty": back_q,
        "backorder_due_date": bo_due,
        "snapshot_id": snap_id,
        "overview": ov,
    }
