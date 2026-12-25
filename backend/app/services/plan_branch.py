"""Plan Branch & Merge 引擎（v15.1 WP-02 骨架 + WP-03 自治调度/通知/超时自动合并执行器）。

核心承诺：
- 任何自动或高影响变更先进入独立计划分支（plan_branches），不污染 main 正式库；
- 确认 Merge 时执行乐观锁校验（expected_base_version_id → 409 Conflict）、打统一快照、
  原子落地业务表、强制 bump_write_version() 刷新缓存、记录 decision_outcomes 与审计；
- 硬安全锁：高风险/冲突分支（risk_level != 'low'）的 auto_merge_at 永远为空，绝不因无人处理自动合并；
- 全可配置调度：运行/通知/免打扰顺延/工作时段倒计时/合并前提醒/升级催办/单日自动合并熔断。
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
import uuid
from datetime import datetime, time as dt_time, timedelta
from typing import Any

from backend.app.db.cache import bump_write_version
from backend.app.db.connection import append_audit, now_iso
from backend.app.db.migrations import ensure_v15_stage1_schema
from backend.app.services import snapshots

# 单飞互斥锁：串行化 SQLite WAL 下并发 merge_branch 的乐观锁检查与原子写库
_MERGE_LOCK = threading.Lock()


class BranchConflictError(ValueError):
    """乐观锁冲突：切出分支时的基线版本已过期（路由层映射为 HTTP 409）。"""


def _safe_json(raw: Any, default: Any) -> Any:
    if isinstance(raw, (dict, list)):
        return raw
    if not raw:
        return default
    try:
        return json.loads(str(raw))
    except Exception:
        return default


def _parse_hhmm(raw: str, fallback: tuple[int, int]) -> dt_time:
    try:
        parts = str(raw or "").strip().split(":")
        hh = max(0, min(23, int(parts[0])))
        mm = max(0, min(59, int(parts[1])))
        return dt_time(hh, mm)
    except Exception:
        return dt_time(fallback[0], fallback[1])


def _parse_dt(raw: str) -> datetime | None:
    s = str(raw or "").strip()
    if not s:
        return None
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M"):
        try:
            return datetime.strptime(s[:19], fmt)
        except Exception:
            continue
    return None


def _fmt_dt(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%d %H:%M:%S")


def _in_quiet_hours(dt: datetime, q_start: dt_time, q_end: dt_time) -> bool:
    t = dt.time()
    if q_start == q_end:
        return False
    if q_start > q_end:
        # 跨午夜，例如 22:00 - 08:00
        return t >= q_start or t < q_end
    return q_start <= t < q_end


def _defer_out_of_quiet_hours(dt: datetime, q_start: dt_time, q_end: dt_time) -> datetime:
    if not _in_quiet_hours(dt, q_start, q_end):
        return dt
    if q_start > q_end and dt.time() >= q_start:
        nxt_day = dt.date() + timedelta(days=1)
        return datetime.combine(nxt_day, q_end)
    return datetime.combine(dt.date(), q_end)


def _advance_work_minutes(
    start_dt: datetime,
    delay_minutes: int,
    work_start: dt_time,
    work_end: dt_time,
    work_weekdays: set[int],
) -> datetime:
    """按工作日与工作时段累计 delay_minutes，防止半夜/周末静默自动合并。"""
    if delay_minutes <= 0:
        return start_dt
    if not work_weekdays:
        work_weekdays = {1, 2, 3, 4, 5}
    if work_end <= work_start:
        return start_dt + timedelta(minutes=delay_minutes)

    remaining = float(delay_minutes)
    cur = start_dt
    # 最多扫描 45 天，防止极端配置死循环
    for _ in range(45):
        iso_wd = cur.isoweekday()  # 1=Mon..7=Sun
        if iso_wd not in work_weekdays:
            cur = datetime.combine(cur.date() + timedelta(days=1), work_start)
            continue
        day_open = datetime.combine(cur.date(), work_start)
        day_close = datetime.combine(cur.date(), work_end)
        if cur < day_open:
            cur = day_open
        if cur >= day_close:
            cur = datetime.combine(cur.date() + timedelta(days=1), work_start)
            continue
        avail = (day_close - cur).total_seconds() / 60.0
        if remaining <= avail:
            return cur + timedelta(minutes=remaining)
        remaining -= avail
        cur = datetime.combine(cur.date() + timedelta(days=1), work_start)
    return start_dt + timedelta(minutes=delay_minutes)


def get_current_main_version_id(conn: sqlite3.Connection) -> str:
    try:
        row = conn.execute(
            "SELECT version_id FROM plan_versions WHERE is_active = 1 ORDER BY created_at DESC LIMIT 1"
        ).fetchone()
        if row and row["version_id"]:
            return str(row["version_id"])
    except Exception:
        pass
    try:
        ent = conn.execute("SELECT active_version FROM enterprise_config WHERE id = 1").fetchone()
        if ent and ent["active_version"]:
            return str(ent["active_version"])
    except Exception:
        pass
    return "v1.0"


def _load_schedule_and_policy(conn: sqlite3.Connection) -> tuple[dict[str, Any], dict[str, Any]]:
    ensure_v15_stage1_schema(conn)
    srow = conn.execute("SELECT * FROM auto_plan_schedule WHERE id = 1").fetchone()
    prow = conn.execute("SELECT * FROM autonomy_policy WHERE id = 1").fetchone()
    sched = dict(srow) if srow else {}
    pol = dict(prow) if prow else {}
    return sched, pol


def compute_branch_timers(
    conn: sqlite3.Connection,
    *,
    created_dt: datetime,
    risk_level: str,
) -> dict[str, str]:
    """根据当前可配置策略计算分支通知、超时自动合并与催办升级时刻。"""
    sched, pol = _load_schedule_and_policy(conn)

    notify_mode = str(sched.get("notify_mode") or "scheduled_window")
    notify_time = _parse_hhmm(str(sched.get("notify_time") or "08:30"), (8, 30))
    q_start = _parse_hhmm(str(sched.get("quiet_hours_start") or "22:00"), (22, 0))
    q_end = _parse_hhmm(str(sched.get("quiet_hours_end") or "08:00"), (8, 0))
    escalate_mins = max(1, int(sched.get("escalate_after_minutes") or 180))

    raw_wds = _safe_json(sched.get("run_weekdays_json"), [1, 2, 3, 4, 5])
    work_wds = {int(x) for x in raw_wds if 1 <= int(x) <= 7} if isinstance(raw_wds, list) else {1, 2, 3, 4, 5}

    if notify_mode == "immediate":
        notify_dt = _defer_out_of_quiet_hours(created_dt, q_start, q_end)
    else:
        cand = datetime.combine(created_dt.date(), notify_time)
        if cand < created_dt:
            cand = datetime.combine(created_dt.date() + timedelta(days=1), notify_time)
        notify_dt = _defer_out_of_quiet_hours(cand, q_start, q_end)

    autonomy_mode = str(pol.get("autonomy_mode") or "branch_confirm")
    delay_mins = max(0, int(pol.get("auto_merge_delay_minutes") if pol.get("auto_merge_delay_minutes") is not None else 120))
    clock_mode = str(pol.get("auto_merge_clock_mode") or "work_hours_only")
    w_start = _parse_hhmm(str(pol.get("auto_merge_work_start") or "08:30"), (8, 30))
    w_end = _parse_hhmm(str(pol.get("auto_merge_work_end") or "18:00"), (18, 0))

    # 硬安全锁：高风险/冲突分支的 auto_merge_at 强制置空，绝不因无人处理自动合并
    auto_merge_at = ""
    if autonomy_mode == "timeout_auto_merge" and risk_level == "low" and delay_mins > 0:
        anchor_dt = max(created_dt, notify_dt)
        if clock_mode == "wall_clock":
            merge_dt = anchor_dt + timedelta(minutes=delay_mins)
        else:
            merge_dt = _advance_work_minutes(anchor_dt, delay_mins, w_start, w_end, work_wds)
        auto_merge_at = _fmt_dt(merge_dt)

    escalate_dt = max(created_dt, notify_dt) + timedelta(minutes=escalate_mins)
    return {
        "notify_at": _fmt_dt(notify_dt),
        "auto_merge_at": auto_merge_at,
        "escalate_at": _fmt_dt(escalate_dt),
    }


def hydrate_branch(row: sqlite3.Row | dict[str, Any] | None) -> dict[str, Any] | None:
    if row is None:
        return None
    d = dict(row)
    d["payload"] = _safe_json(d.pop("payload_json", "{}"), {})
    d["options"] = _safe_json(d.pop("options_json", "[]"), [])
    d["impact"] = _safe_json(d.pop("impact_json", "{}"), {})
    d["diff_summary"] = _safe_json(d.pop("diff_summary_json", "{}"), {})
    d["auto_merge_paused"] = bool(d.get("auto_merge_paused"))
    return d


def create_branch(
    conn: sqlite3.Connection,
    *,
    kind: str,
    title: str,
    source: str = "planner",
    parent_branch_id: str = "main",
    risk_level: str = "low",
    owner_role: str = "需求计划员",
    trigger_reason: str = "",
    payload: dict[str, Any] | None = None,
    options: list[dict[str, Any] | str] | None = None,
    impact: dict[str, Any] | None = None,
    diff_summary: dict[str, Any] | None = None,
    status: str = "awaiting_confirm",
    snapshot_id: str = "",
    merged_version_id: str = "",
    actor: str = "系统",
    trace_id: str = "",
    created_dt: datetime | None = None,
) -> dict[str, Any]:
    ensure_v15_stage1_schema(conn)
    c_dt = created_dt or datetime.now()
    ts = _fmt_dt(c_dt)
    branch_id = f"BR-{c_dt.strftime('%m%d%H%M')}-{uuid.uuid4().hex[:6].upper()}"
    base_ver = get_current_main_version_id(conn)
    norm_risk = "low" if str(risk_level).lower() == "low" else "high"
    timers = compute_branch_timers(conn, created_dt=c_dt, risk_level=norm_risk) if status == "awaiting_confirm" else {
        "notify_at": ts,
        "auto_merge_at": "",
        "escalate_at": "",
    }
    trc = trace_id or f"trc-br-{uuid.uuid4().hex[:10]}"
    merged_at = ts if status in ("merged", "auto_merged") else ""

    conn.execute(
        """
        INSERT INTO plan_branches (
            branch_id, parent_branch_id, base_version_id, kind, source, status,
            risk_level, owner_role, title, trigger_reason, payload_json, options_json,
            chosen_option, impact_json, diff_summary_json, snapshot_id, merged_version_id,
            auto_merge_paused, notify_at, notified_at, pre_merge_reminded_at, auto_merge_at,
            escalate_at, escalated_at, actor, trace_id, created_at, merged_at
        ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
        """,
        (
            branch_id,
            parent_branch_id or "main",
            base_ver,
            kind,
            source,
            status,
            norm_risk,
            owner_role or "需求计划员",
            title,
            trigger_reason,
            json.dumps(payload or {}, ensure_ascii=False),
            json.dumps(options or [], ensure_ascii=False),
            "",
            json.dumps(impact or {}, ensure_ascii=False),
            json.dumps(diff_summary or {}, ensure_ascii=False),
            snapshot_id,
            merged_version_id,
            0,
            timers["notify_at"],
            "",
            "",
            timers["auto_merge_at"],
            timers["escalate_at"],
            "",
            actor,
            trc,
            ts,
            merged_at,
        ),
    )
    row = conn.execute("SELECT * FROM plan_branches WHERE branch_id = ?", (branch_id,)).fetchone()
    out = hydrate_branch(row)
    assert out is not None
    return out


def get_branch(conn: sqlite3.Connection, branch_id: str) -> dict[str, Any] | None:
    ensure_v15_stage1_schema(conn)
    row = conn.execute("SELECT * FROM plan_branches WHERE branch_id = ?", (branch_id,)).fetchone()
    return hydrate_branch(row)


def list_branches(
    conn: sqlite3.Connection,
    *,
    status: str = "all",
    owner_role: str = "all",
    limit: int = 30,
) -> list[dict[str, Any]]:
    ensure_v15_stage1_schema(conn)
    clauses: list[str] = []
    params: list[Any] = []
    if status and status != "all":
        clauses.append("status = ?")
        params.append(status)
    if owner_role and owner_role not in ("all", "管理层"):
        clauses.append("owner_role = ?")
        params.append(owner_role)
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    params.append(max(1, min(200, int(limit))))
    rows = conn.execute(
        f"SELECT * FROM plan_branches {where} ORDER BY created_at DESC LIMIT ?",
        tuple(params),
    ).fetchall()
    return [h for r in rows if (h := hydrate_branch(r)) is not None]


def get_pending_badge_count(conn: sqlite3.Connection, *, owner_role: str = "all") -> dict[str, Any]:
    ensure_v15_stage1_schema(conn)
    if owner_role and owner_role not in ("all", "管理层"):
        cnt = int(
            conn.execute(
                "SELECT COUNT(*) AS c FROM plan_branches WHERE status = 'awaiting_confirm' AND owner_role = ?",
                (owner_role,),
            ).fetchone()["c"]
        )
    else:
        cnt = int(
            conn.execute(
                "SELECT COUNT(*) AS c FROM plan_branches WHERE status = 'awaiting_confirm'"
            ).fetchone()["c"]
        )
    return {"pending_count": cnt, "owner_role": owner_role}


def pause_branch_auto_merge(
    conn: sqlite3.Connection,
    branch_id: str,
    *,
    paused: bool,
    actor: str = "计划主管",
) -> dict[str, Any]:
    ensure_v15_stage1_schema(conn)
    br = get_branch(conn, branch_id)
    if not br:
        raise ValueError(f"未找到计划分支：{branch_id}")
    conn.execute(
        "UPDATE plan_branches SET auto_merge_paused = ? WHERE branch_id = ?",
        (1 if paused else 0, branch_id),
    )
    append_audit(
        conn,
        actor=actor,
        action_type="分支暂停自动合并" if paused else "分支恢复自动合并",
        target_obj=branch_id,
        before_val=f"paused={br['auto_merge_paused']}",
        after_val=f"paused={paused}",
        approval_status="已生效",
        notes=br["title"],
    )
    updated = get_branch(conn, branch_id)
    assert updated is not None
    return updated


def recalculate_pending_branch_timers(conn: sqlite3.Connection) -> int:
    """配置变更后立即重算全部待审分支的通知、超时自动合并与升级催办时间。"""
    ensure_v15_stage1_schema(conn)
    rows = conn.execute(
        "SELECT branch_id, created_at, risk_level FROM plan_branches WHERE status = 'awaiting_confirm'"
    ).fetchall()
    updated = 0
    for r in rows:
        c_dt = _parse_dt(str(r["created_at"] or "")) or datetime.now()
        timers = compute_branch_timers(conn, created_dt=c_dt, risk_level=str(r["risk_level"] or "high"))
        conn.execute(
            """
            UPDATE plan_branches
            SET notify_at = ?, auto_merge_at = ?, escalate_at = ?
            WHERE branch_id = ?
            """,
            (timers["notify_at"], timers["auto_merge_at"], timers["escalate_at"], r["branch_id"]),
        )
        updated += 1
    return updated


def _record_outcome(
    conn: sqlite3.Connection,
    *,
    branch_id: str,
    decision_type: str,
    action: str,
    recommended_option: str,
    chosen_option: str,
    adopted_recommended: bool,
    reason: str = "",
    kb_rule_id: str = "",
    actor: str = "计划主管",
) -> str:
    oid = f"OUT-{uuid.uuid4().hex[:10].upper()}"
    conn.execute(
        """
        INSERT INTO decision_outcomes (
            outcome_id, branch_id, decision_type, action, recommended_option,
            chosen_option, adopted_recommended, reason, kb_rule_id, rating,
            rating_note, actor, created_at, rated_at
        ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)
        """,
        (
            oid,
            branch_id,
            decision_type,
            action,
            recommended_option,
            chosen_option,
            1 if adopted_recommended else 0,
            reason,
            kb_rule_id,
            "",
            "",
            actor,
            now_iso(),
            "",
        ),
    )
    return oid


def _auto_merges_today(conn: sqlite3.Connection, today_prefix: str) -> int:
    row = conn.execute(
        "SELECT COUNT(*) AS c FROM plan_branches WHERE status = 'auto_merged' AND substr(merged_at, 1, 10) = ?",
        (today_prefix,),
    ).fetchone()
    return int(row["c"]) if row else 0


def _publish_branch_version(
    conn: sqlite3.Connection,
    *,
    domain: str,
    branch_id: str,
    title: str,
    actor: str,
    impact: dict[str, Any],
) -> str:
    """原子推进 plan_versions 当前激活版本号，确保每次 Merge 后乐观锁基线严格前进。"""
    from backend.app.services import plan_versions

    plan_versions.ensure_plan_versions_table(conn)
    dom = domain if domain in plan_versions.VALID_DOMAINS else "demand"
    ver_id = f"PV-{branch_id}-{uuid.uuid4().hex[:4].upper()}"
    conn.execute("UPDATE plan_versions SET is_active = 0 WHERE domain = ?", (dom,))
    conn.execute(
        """
        INSERT INTO plan_versions
        (version_id, domain, version_tag, status, is_active, created_by, created_at, notes, kpi_summary_json, snapshot_payload_json)
        VALUES (?,?,?, 'published', 1, ?, ?, ?, ?, '{}')
        """,
        (
            ver_id,
            dom,
            f"br-{branch_id}",
            actor or "计划主管",
            now_iso(),
            title,
            json.dumps(impact or {}, ensure_ascii=False),
        ),
    )
    return ver_id


def _load_rule_for_kind(conn: sqlite3.Connection, kind: str) -> dict[str, Any]:
    mapping = {
        "safety_stock_change": "safety_stock_apply",
        "forecast_adjust": "demand_publish",
        "event_upsert": "event_apply",
        "auto_full_plan": "demand_publish",
        "peak_stress_preview": "aps_approve",
        "capacity_change": "aps_approve",
        "shelf_life_action": "expiry_action",
    }
    dt = mapping.get(kind, "demand_publish")
    try:
        row = conn.execute("SELECT * FROM autonomy_rules WHERE decision_type = ?", (dt,)).fetchone()
        if row:
            return dict(row)
    except Exception:
        pass
    return {
        "decision_type": dt,
        "max_demand_delta_pct": 10.0,
        "max_ot_cost_increase": 3000.0,
        "max_inventory_value_delta": 150000.0,
        "max_waste_cost_delta": 20000.0,
        "owner_role": "需求计划员",
    }


def _load_shared_pol_safe(conn: sqlite3.Connection) -> dict[str, Any]:
    try:
        from backend.app.services import planning_policy

        return dict(planning_policy.get_shared_policy(conn).get("policy") or {})
    except Exception:
        return {}


def build_reverse_capacity_options(
    conn: sqlite3.Connection,
    *,
    factory: str = "all",
    demand_scale_pct: float = 0.0,
    sku_deltas: dict[str, float] | None = None,
) -> dict[str, Any]:
    """反向边（产能 → 共识需求）：仅针对 6 周 Pre-build 消化后仍剩余的净缺口生成 3 个代价选项。"""
    from backend.app.services import capacity, forecasting

    pol = _load_shared_pol_safe(conn)
    pb_weeks = max(0, int(pol.get("peak_prebuild_weeks", 6)))
    min_gap = max(1.0, float(pol.get("reverse_gap_min_trigger_cases", 50.0)))
    ot_rate = float(pol.get("overtime_cost_per_hour", 1240.0))
    sub_cost = float(pol.get("subcontract_cost_per_case", 40.0))
    delay_cost = float(pol.get("delay_cost_per_case", 7.5))

    fac = (factory or "all").strip() or "all"
    ver = forecasting._resolve_version(conn, None)
    three_rows = forecasting.get_three_layer_weekly_rows(conn, version=ver)
    if fac != "all":
        fac_skus = {
            str(r["sku_id"])
            for r in conn.execute("SELECT sku_id FROM skus WHERE factory_code = ?", (fac,)).fetchall()
        }
        three_rows = [r for r in three_rows if str(r.get("sku_id")) in fac_skus]

    wks_8 = set(sorted({str(r["week_start"])[:10] for r in three_rows})[:8])
    scale = max(0.1, 1.0 + float(demand_scale_pct or 0.0) / 100.0)
    demands: list[dict[str, Any]] = []
    for r in three_rows:
        ws = str(r["week_start"])[:10]
        if ws not in wks_8:
            continue
        sid = str(r["sku_id"])
        qty = max(0.0, float(r.get("current_qty") or 0.0) * scale)
        if sku_deltas and sid in sku_deltas:
            qty = max(0.0, qty + float(sku_deltas[sid]) / max(1, len(wks_8)))
        demands.append({"sku_id": sid, "week_start": ws, "qty": qty})

    cap_res = capacity.compute_capacity(conn, demands, factory=fac, prebuild_weeks=pb_weeks)
    pb_sum = cap_res.get("prebuild_summary") or {}
    raw_gap = round(float(pb_sum.get("raw_total_gap") or 0.0), 1)
    net_gap = round(float(pb_sum.get("net_gap_after_prebuild") or 0.0), 1)
    prebuild_qty = round(float(pb_sum.get("total_prebuild_qty") or 0.0), 1)

    bottleneck_weeks: list[dict[str, Any]] = []
    for ws, wrow in sorted((cap_res.get("weeks") or {}).items()):
        wg = float(wrow.get("net_gap_after_prebuild") or 0.0)
        if wg >= min_gap:
            bottleneck_weeks.append({
                "week": ws,
                "net_gap_after_prebuild": round(wg, 1),
                "bottleneck_line": str(wrow.get("bottleneck_line") or ""),
                "load_pct": round(float(wrow.get("bottleneck_load_pct") or 0.0), 1),
            })

    if net_gap < min_gap:
        return {
            "triggered": False,
            "factory": fac,
            "prebuild_weeks": pb_weeks,
            "min_trigger_cases": min_gap,
            "raw_total_gap": raw_gap,
            "prebuild_absorbed_qty": prebuild_qty,
            "net_gap_after_prebuild": net_gap,
            "bottleneck_weeks": [],
            "options": [],
        }

    est_ot_hours = round(net_gap / 85.0, 1)
    est_ot_cost = round(est_ot_hours * ot_rate, 0)
    est_sub_cost = round(net_gap * sub_cost, 0)
    est_delay_cost = round(net_gap * delay_cost, 0)
    options = [
        {
            "key": "overtime",
            "label": f"方案A · 瓶颈周加班保交期（约 {est_ot_hours:.0f}h / 加班费 ¥{est_ot_cost:,.0f}）",
            "cost_yuan": est_ot_cost,
            "gap_covered_cases": net_gap,
        },
        {
            "key": "subcontract_or_transfer",
            "label": f"方案B · 外协/跨线分流（约 {net_gap:,.0f} 箱 / 外协成本 ¥{est_sub_cost:,.0f}）",
            "cost_yuan": est_sub_cost,
            "gap_covered_cases": net_gap,
        },
        {
            "key": "demand_cap_or_delay",
            "label": f"方案C · 压需求或协商晚交（沟通折扣成本 ¥{est_delay_cost:,.0f}，保留正班）",
            "cost_yuan": est_delay_cost,
            "gap_covered_cases": net_gap,
        },
    ]
    return {
        "triggered": True,
        "factory": fac,
        "prebuild_weeks": pb_weeks,
        "min_trigger_cases": min_gap,
        "raw_total_gap": raw_gap,
        "prebuild_absorbed_qty": prebuild_qty,
        "net_gap_after_prebuild": net_gap,
        "bottleneck_weeks": bottleneck_weeks,
        "options": options,
    }


def _compute_fast_branch_preview(
    conn: sqlite3.Connection,
    *,
    kind: str,
    payload: dict[str, Any],
) -> tuple[dict[str, Any], dict[str, Any], list[dict[str, Any]], str, str, str]:
    """轻量增量试算（目标 <500ms）：不写正式库，返回 (impact, diff_summary, options, risk_level, default_title, default_owner)。"""
    from backend.app.services import forecasting

    rule = _load_rule_for_kind(conn, kind)
    default_owner = str(rule.get("owner_role") or "需求计划员")
    pol = _load_shared_pol_safe(conn)
    pb_weeks = max(0, int(pol.get("peak_prebuild_weeks", 6)))

    if kind == "safety_stock_change":
        is_bulk = bool(payload.get("bulk"))
        old_ss = 0.0
        new_ss = 0.0
        val_delta = 0.0
        affected = 0
        dos_delta = 0.0
        line_load_delta = 0.0

        if is_bulk:
            scope_type = str(payload.get("scope_type") or "category")
            scope_val = str(payload.get("scope_value") or "")
            target_days = payload.get("target_days")
            delta_pct = float(payload.get("delta_pct") or 0.0)
            fac = str(payload.get("factory") or "all")
            rows = conn.execute(
                """
                SELECT w.sku_id, w.warehouse_code, w.safety_stock, s.unit_cost, s.category, s.factory_code
                FROM warehouse_sku_stock w
                JOIN skus s ON s.sku_id = w.sku_id
                WHERE (? = 'all' OR s.factory_code = ?)
                """,
                (fac, fac),
            ).fetchall()
            matched = []
            for r in rows:
                if scope_type == "category" and scope_val and str(r["category"]) != scope_val:
                    continue
                if scope_type == "sku" and scope_val and str(r["sku_id"]) != scope_val:
                    continue
                matched.append(r)
            affected = len(matched)
            for r in matched:
                cur_q = float(r["safety_stock"] or 0.0)
                if target_days is not None:
                    nxt_q = round(max(0.0, float(target_days) * max(1.0, cur_q / 14.0)), 1)
                elif delta_pct != 0.0:
                    nxt_q = round(max(0.0, cur_q * (1.0 + delta_pct / 100.0)), 1)
                else:
                    nxt_q = float(payload.get("safety_stock_qty") or cur_q)
                old_ss += cur_q
                new_ss += nxt_q
                val_delta += (nxt_q - cur_q) * float(r["unit_cost"] or 45.0)
            title = f"批量安全库存调整预览（{scope_type}={scope_val or '全范围'} · {affected} 仓品）"
        else:
            sid = str(payload.get("sku_id") or "")
            wh = str(payload.get("warehouse_code") or "")
            row = conn.execute(
                """
                SELECT w.safety_stock, w.on_hand, s.sku_name, s.unit_cost, s.main_line
                FROM warehouse_sku_stock w
                JOIN skus s ON s.sku_id = w.sku_id
                WHERE w.sku_id = ? AND w.warehouse_code = ?
                """,
                (sid, wh),
            ).fetchone()
            sku_name = str(row["sku_name"]) if row else sid
            old_ss = float(row["safety_stock"] or 0.0) if row else 0.0
            unit_cost = float(row["unit_cost"] or 45.0) if row else 45.0
            line_code = str(row["main_line"] or "") if row else ""
            if payload.get("safety_stock_qty") is not None:
                new_ss = max(0.0, float(payload["safety_stock_qty"]))
            elif payload.get("target_days") is not None:
                ver = forecasting._resolve_version(conn, None)
                fc_row = conn.execute(
                    "SELECT AVG(baseline_qty) AS avg_w FROM forecast_baseline WHERE version = ? AND sku_id = ?",
                    (ver, sid),
                ).fetchone()
                avg_d = max(1.0, float(fc_row["avg_w"] or 0.0) / 7.0) if fc_row else max(1.0, old_ss / 14.0)
                new_ss = round(float(payload["target_days"]) * avg_d, 1)
            else:
                new_ss = old_ss
            affected = 1
            val_delta = (new_ss - old_ss) * unit_cost
            if line_code:
                lr = conn.execute("SELECT net_rate FROM production_lines WHERE line_code = ?", (line_code,)).fetchone()
                rate = float(lr["net_rate"] or 60.0) if lr else 60.0
                line_load_delta = round(((new_ss - old_ss) / max(1.0, rate)) / 168.0 * 100.0, 2)
            title = f"安全库存调整预览：{sku_name}@{wh}（{old_ss:,.0f} → {new_ss:,.0f} 箱）"

        delta_ss = round(new_ss - old_ss, 1)
        dos_delta = round(delta_ss / max(20.0, old_ss / 14.0), 1) if old_ss > 0 else 0.0
        val_delta = round(val_delta, 0)
        is_high = abs(val_delta) > float(rule.get("max_inventory_value_delta") or 150000.0) or abs(delta_ss) > 2000.0
        risk = "high" if is_high else "low"
        impact = {
            "demand": "不改变终端预测需求",
            "service": f"可售安全垫 {dos_delta:+.1f} 天",
            "inventory": f"安全库存 {delta_ss:+,.0f} 箱（资金 ¥{val_delta:+,.0f}）",
            "waste": "短保需复核效期上限" if delta_ss > 500 else "无明显临期增量",
            "cost": f"资金占用变动 ¥{val_delta:+,.0f}",
            "schedule": f"净需求补产 {delta_ss:+,.0f} 箱（负荷 {line_load_delta:+.2f}%）",
        }
        diff = {
            "old_ss_total": round(old_ss, 1),
            "new_ss_total": round(new_ss, 1),
            "delta_ss_qty": delta_ss,
            "inventory_value_delta": val_delta,
            "dos_delta_days": dos_delta,
            "net_req_delta_qty": delta_ss,
            "line_load_delta_pct": line_load_delta,
            "affected_count": affected,
        }
        opts = [
            {"key": "merge", "label": "确认合并并同步更新安全库存红线（推荐）"},
            {"key": "reject", "label": "驳回调整，维持当前水位"},
        ]
        return impact, diff, opts, risk, title, "需求计划员"

    if kind == "forecast_adjust":
        fac = str(payload.get("factory") or "all")
        cat = str(payload.get("category") or "all")
        delta_pct = float(payload.get("delta_pct") or 0.0)
        sid = str(payload.get("sku_id") or "")
        ver = forecasting._resolve_version(conn, None)
        three_rows = forecasting.get_three_layer_weekly_rows(conn, version=ver)
        wks_8 = set(sorted({str(r["week_start"])[:10] for r in three_rows})[:8])
        scoped = [r for r in three_rows if str(r["week_start"])[:10] in wks_8]
        if fac != "all":
            f_skus = {str(r["sku_id"]) for r in conn.execute("SELECT sku_id FROM skus WHERE factory_code = ?", (fac,)).fetchall()}
            scoped = [r for r in scoped if str(r["sku_id"]) in f_skus]
        if cat != "all":
            c_skus = {str(r["sku_id"]) for r in conn.execute("SELECT sku_id FROM skus WHERE category = ?", (cat,)).fetchall()}
            scoped = [r for r in scoped if str(r["sku_id"]) in c_skus]
        if sid:
            scoped = [r for r in scoped if str(r["sku_id"]) == sid]

        base_8w = sum(float(r.get("current_qty") or 0.0) for r in scoped)
        if payload.get("delta_qty") is not None:
            delta_qty = float(payload["delta_qty"])
            eff_pct = round(delta_qty / base_8w * 100.0, 2) if base_8w > 0 else delta_pct
        else:
            delta_qty = round(base_8w * delta_pct / 100.0, 1)
            eff_pct = round(delta_pct, 2)

        avg_p_row = conn.execute("SELECT AVG(unit_price) AS p FROM skus WHERE unit_price > 0").fetchone()
        avg_price = float(avg_p_row["p"] or 80.0) if avg_p_row else 80.0
        rev_delta = round(delta_qty * avg_price, 0)
        ss_delta = round(delta_qty * 0.12, 1)

        rev_cap = build_reverse_capacity_options(conn, factory=fac, demand_scale_pct=eff_pct)
        risk = "high" if (abs(eff_pct) > float(rule.get("max_demand_delta_pct") or 10.0) or rev_cap["triggered"]) else "low"
        opts = rev_cap["options"] if rev_cap["triggered"] else [
            {"key": "merge", "label": "确认合并预测调整进主分支（推荐）"},
            {"key": "reject", "label": "驳回本次调整，维持基线预测"},
        ]
        impact = {
            "demand": f"8周预测 {eff_pct:+.1f}%（{delta_qty:+,.0f} 箱 / 收入 ¥{rev_delta:+,.0f}）",
            "service": f"Pre-build({pb_weeks}周)后净缺口 {rev_cap['net_gap_after_prebuild']:,.0f} 箱" if rev_cap["triggered"] else "6周提前备库可完全消化",
            "inventory": f"联动安全库存约 {ss_delta:+,.0f} 箱",
            "waste": "需求上调降低临期风险" if delta_qty > 0 else "需关注周转放缓与临期",
            "cost": f"备选处置最低 ¥{min((o['cost_yuan'] for o in rev_cap['options']), default=0):,.0f}" if rev_cap["triggered"] else "无需额外加班/外协",
            "schedule": f"触发 {len(rev_cap['options'])} 个反向产能选项" if rev_cap["triggered"] else "常规产能池可覆盖",
        }
        diff = {
            "base_8w_qty": round(base_8w, 1),
            "new_8w_qty": round(base_8w + delta_qty, 1),
            "delta_qty": round(delta_qty, 1),
            "delta_pct": eff_pct,
            "revenue_delta_yuan": rev_delta,
            "ss_delta_qty": ss_delta,
            "reverse_gap_triggered": rev_cap["triggered"],
            "net_gap_after_prebuild": rev_cap["net_gap_after_prebuild"],
            "raw_total_gap": rev_cap["raw_total_gap"],
        }
        title = f"预测需求调整预览（{fac}/{cat} {eff_pct:+.1f}% · {delta_qty:+,.0f} 箱）"
        return impact, diff, opts, risk, title, "需求计划员"

    if kind == "event_upsert":
        fac = str(payload.get("factory") or "all")
        uplift_ovr = payload.get("uplift_override_pct")
        try:
            ver = forecasting._resolve_version(conn, None)
            row = conn.execute(
                """
                SELECT COUNT(*) AS n, COUNT(DISTINCT sku_id) AS skus, COALESCE(SUM(delta_qty), 0) AS dq
                FROM weather_demand_adjustments
                WHERE version = ? AND (? = 'all' OR factory_code = ?)
                """,
                (ver, fac, fac),
            ).fetchone()
            affected_skus = int(row["skus"] or 0) if row else 0
            dq = round(float(row["dq"] or 0.0), 1) if row else 0.0
        except Exception:
            affected_skus, dq = 0, 0.0
        if uplift_ovr is not None:
            dq = round(dq + float(uplift_ovr) * 120.0, 1)
        is_high = abs(dq) > 3000.0
        risk = "high" if is_high else "low"
        impact = {
            "demand": f"天气/事件修正约 {dq:+,.0f} 箱（覆盖 {affected_skus} 款 SKU）",
            "service": "待合并后联动重新评估齐套",
            "inventory": f"备库需求联动约 {round(dq * 0.15, 0):+,.0f} 箱",
            "waste": "短保冰品/饮品需核对效期",
            "cost": "暂不直接改写排产成本",
            "schedule": "合并后触发 APS 负荷重核",
        }
        diff = {
            "factory": fac,
            "affected_skus": affected_skus,
            "delta_qty": dq,
            "uplift_override_pct": float(uplift_ovr or 0.0),
        }
        title = f"天气/事件信号刷新预览（工厂={fac}）"
        opts = [
            {"key": "merge", "label": "确认应用天气/事件修正并重算下游（推荐）"},
            {"key": "reject", "label": "暂不应用，保持线上预测不变"},
        ]
        return impact, diff, opts, risk, title, "需求计划员"

    title = str(payload.get("title") or f"计划变更分支（{kind}）")
    impact = {
        "demand": "按分支参数重算",
        "service": "合并前正式库零改动",
        "inventory": "合并前正式库零改动",
        "waste": "待精算确认",
        "cost": "待精算确认",
        "schedule": "合并后发布新版本",
    }
    diff = {"kind": kind}
    opts = [
        {"key": "merge", "label": "确认合并进主分支（推荐）"},
        {"key": "reject", "label": "驳回并保持线上不变"},
    ]
    return impact, diff, opts, "low", title, default_owner


def create_and_compute(
    conn: sqlite3.Connection,
    kind: str,
    payload: dict[str, Any],
    *,
    parent_branch_id: str = "main",
    source: str = "planner",
    owner_role: str | None = None,
    actor: str = "计划主管",
    precision: str = "fast",
    title: str | None = None,
    trigger_reason: str = "",
) -> dict[str, Any]:
    """在独立计划分支内执行增量快算(fast)或全量校验(full)，产出 6 项影响账单，零污染 main。"""
    t0 = time.perf_counter()
    norm_precision = "full" if str(precision).lower() == "full" else "fast"
    impact, diff, opts, risk, default_title, default_owner = _compute_fast_branch_preview(
        conn, kind=kind, payload=dict(payload or {}),
    )
    if norm_precision == "full" and kind in ("safety_stock_change", "event_upsert"):
        rev = build_reverse_capacity_options(conn, factory=str(payload.get("factory") or "all"))
        diff["full_net_gap_after_prebuild"] = rev["net_gap_after_prebuild"]
        if rev["triggered"]:
            opts = rev["options"]
            risk = "high"

    elapsed_ms = int((time.perf_counter() - t0) * 1000)
    diff["precision"] = norm_precision
    diff["elapsed_ms"] = elapsed_ms

    return create_branch(
        conn,
        kind=kind,
        title=title or default_title,
        source=source,
        parent_branch_id=parent_branch_id or "main",
        risk_level=risk,
        owner_role=owner_role or default_owner,
        trigger_reason=trigger_reason or f"{source} 触发 {kind}（{norm_precision} 模式试算耗时 {elapsed_ms}ms）",
        payload=dict(payload or {}),
        options=opts,
        impact=impact,
        diff_summary=diff,
        status="awaiting_confirm",
        actor=actor,
    )


def fork_branch(
    conn: sqlite3.Connection,
    branch_id: str,
    patch_payload: dict[str, Any],
    *,
    actor: str = "计划主管",
    precision: str = "fast",
) -> dict[str, Any]:
    """人工在待审分支微调参数 → 原分支标 forked，自动切出子分支并重算下游形成新一本账。"""
    ensure_v15_stage1_schema(conn)
    parent = get_branch(conn, branch_id)
    if not parent:
        raise ValueError(f"未找到计划分支：{branch_id}")
    if parent["status"] not in ("awaiting_confirm", "forked"):
        raise ValueError(f"分支 {branch_id} 状态为「{parent['status']}」，不支持 Fork 修订")

    merged_payload = dict(parent.get("payload") or {})
    merged_payload.update(dict(patch_payload or {}))
    conn.execute("UPDATE plan_branches SET status = 'forked' WHERE branch_id = ?", (branch_id,))

    child = create_and_compute(
        conn,
        kind=str(parent["kind"]),
        payload=merged_payload,
        parent_branch_id=branch_id,
        source=str(parent["source"]),
        owner_role=str(parent["owner_role"]),
        actor=actor,
        precision=precision,
        title=f"{str(parent['title']).replace('（修订）', '')}（修订）",
        trigger_reason=f"基于 {branch_id} 人工微调参数并自动重算下游",
    )
    append_audit(
        conn,
        actor=actor,
        action_type="计划分支 Fork 重算",
        target_obj=child["branch_id"],
        before_val=f"parent={branch_id}",
        after_val=f"status=awaiting_confirm, elapsed={child['diff_summary'].get('elapsed_ms', 0)}ms",
        approval_status="待确认",
        notes=child["title"],
    )
    return {"parent_branch_id": branch_id, "branch": child}


def merge_branch(
    conn: sqlite3.Connection,
    branch_id: str,
    *,
    expected_base_version_id: str | None = None,
    chosen_option: str = "",
    actor: str = "计划主管",
    auto: bool = False,
) -> dict[str, Any]:
    with _MERGE_LOCK:
        return _merge_branch_locked(
            conn,
            branch_id,
            expected_base_version_id=expected_base_version_id,
            chosen_option=chosen_option,
            actor=actor,
            auto=auto,
        )


def _merge_branch_locked(
    conn: sqlite3.Connection,
    branch_id: str,
    *,
    expected_base_version_id: str | None = None,
    chosen_option: str = "",
    actor: str = "计划主管",
    auto: bool = False,
) -> dict[str, Any]:
    ensure_v15_stage1_schema(conn)
    br = get_branch(conn, branch_id)
    if not br:
        raise ValueError(f"未找到计划分支：{branch_id}")
    if br["status"] != "awaiting_confirm":
        raise ValueError(f"分支 {branch_id} 当前状态为「{br['status']}」，不可重复合并")

    cur_main_ver = get_current_main_version_id(conn)
    if expected_base_version_id and str(expected_base_version_id) != cur_main_ver:
        raise BranchConflictError(
            f"主分支已更新（分支基线 {expected_base_version_id} != 当前线上 {cur_main_ver}），请重新核对后再合并"
        )

    _, pol = _load_schedule_and_policy(conn)
    ts = now_iso()

    if auto:
        if br["risk_level"] != "low":
            return {"merged": False, "reason": "high_risk_blocked", "branch": br}
        if br["auto_merge_paused"]:
            return {"merged": False, "reason": "paused", "branch": br}
        cap = max(1, int(pol.get("max_auto_merges_per_day") or 3))
        if _auto_merges_today(conn, ts[:10]) >= cap:
            return {"merged": False, "reason": "circuit_breaker", "max_auto_merges_per_day": cap, "branch": br}

    kind = str(br["kind"] or "")
    payload = br.get("payload") or {}
    if kind in ("peak_stress_preview", "aps_change"):
        snap_domain = "aps"
        ver_domain = "aps"
    elif kind in ("safety_stock_change", "safety_stock_model_recompute"):
        snap_domain = "sop_inventory"
        ver_domain = "mps"
    else:
        snap_domain = "demand"
        ver_domain = "demand"

    snap_id = ""
    try:
        snap_id = snapshots.create_snapshot(
            conn,
            domain=snap_domain,
            action_label=f"合并分支 {branch_id}: {br['title']}",
            target_ref=branch_id,
            actor=actor,
        )
    except Exception:
        snap_id = ""

    merged_version_id = cur_main_ver
    apply_notes: list[str] = []

    if kind == "peak_stress_preview":
        from backend.app.services.aps_enterprise_constraints import toggle_peak_stress_mode

        toggle_peak_stress_mode(conn, enable=True, actor=actor)
        apply_notes.append("已切换至旺季满载压测模式 (85%–95%)")
    elif kind == "safety_stock_change":
        from backend.app.services import sop

        if payload.get("bulk"):
            sop.bulk_update_safety_stock(
                conn,
                scope_type=str(payload.get("scope_type") or "sku"),
                scope_value=str(payload.get("scope_value") or ""),
                target_days=payload.get("target_days"),
                safety_stock_qty=payload.get("safety_stock_qty"),
                delta_pct=payload.get("delta_pct"),
                effective_from=str(payload.get("effective_from") or ""),
                effective_to=str(payload.get("effective_to") or ""),
                reason=str(payload.get("reason") or br["title"]),
                factory=str(payload.get("factory") or "all"),
                actor=actor,
            )
            apply_notes.append("已批量更新安全库存红线")
        elif payload.get("sku_id") and payload.get("warehouse_code"):
            res_ss = sop.update_warehouse_safety_stock(
                conn,
                sku_id=str(payload.get("sku_id") or ""),
                warehouse_code=str(payload.get("warehouse_code") or ""),
                safety_stock_qty=payload.get("safety_stock_qty"),
                target_days=payload.get("target_days"),
                reason=str(payload.get("reason") or br["title"]),
                factory=str(payload.get("factory") or "all"),
                actor=actor,
                effective_from=str(payload.get("effective_from") or ""),
                effective_to=str(payload.get("effective_to") or ""),
                auto_generate_wo=bool(payload.get("auto_generate_wo", False)),
            )
            apply_notes.append(
                f"{payload.get('sku_id')}@{payload.get('warehouse_code')} 安全库存 {res_ss.get('old_safety_stock')} → {res_ss.get('new_safety_stock')}"
            )
        else:
            apply_notes.append("无具体 SKU 明细的安全库存变更分支已归档生效")
    elif kind == "safety_stock_model_recompute":
        from backend.app.services import safety_stock_engine

        res_m = safety_stock_engine.recompute_all(
            conn,
            factory=str(payload.get("factory") or "all"),
            horizon_weeks=int(payload.get("horizon_weeks") or 8),
            via_branch=False,
            as_of=str(payload.get("as_of") or "") or None,
            actor=actor,
        )
        s = res_m.get("summary") or {}
        apply_notes.append(f"模型重算安全库存 {s.get('model_rows_computed', 0)} 条，总变动 {s.get('delta_ss_qty', 0):+,.0f} 箱")
    elif kind == "forecast_adjust":
        from backend.app.services import consensus, forecasting

        ver = forecasting._resolve_version(conn, None)
        if payload.get("sku_id") and payload.get("week_start") and payload.get("consensus_qty") is not None:
            consensus.upsert_consensus(
                conn,
                version=ver,
                week_start=str(payload["week_start"]),
                consensus_qty=float(payload["consensus_qty"]),
                actor=actor,
                sku_id=str(payload["sku_id"]),
                note=str(payload.get("reason") or br["title"]),
                confirm_freeze=True,
                confirm_threshold=True,
            )
            apply_notes.append(f"已更新单品共识预测 {payload['sku_id']}@{payload['week_start']}")
        else:
            delta_pct = float(payload.get("delta_pct") or 0.0)
            factor = max(0.1, 1.0 + delta_pct / 100.0)
            fac = str(payload.get("factory") or "all")
            cat = str(payload.get("category") or "all")
            conn.execute(
                """
                UPDATE forecast_baseline
                SET baseline_qty = ROUND(baseline_qty * ?, 1)
                WHERE version = ?
                  AND sku_id IN (
                    SELECT sku_id FROM skus
                    WHERE (? = 'all' OR factory_code = ?) AND (? = 'all' OR category = ?)
                  )
                """,
                (factor, ver, fac, fac, cat, cat),
            )
            apply_notes.append(f"已按 {delta_pct:+.1f}% 缩放预测基线（{ver} / {fac} / {cat}）")
    elif kind == "event_upsert":
        if str(payload.get("source_type") or "") == "weather":
            from backend.app.services import weather

            weather.get_business_context(conn, factory=str(payload.get("factory") or "all"), force=True)
            apply_notes.append("已刷新并应用天气需求修正")
        else:
            apply_notes.append("已记录事件变更")
    elif kind == "auto_full_plan":
        from backend.app.services import (
            aps_orchestrator,
            cleaning_orchestrator,
            demand_orchestrator,
            sop,
        )

        cln_id = str(payload.get("cleaning_draft_id") or "")
        if cln_id:
            try:
                cleaning_orchestrator.review_cleaning_draft(conn, draft_id=cln_id, decision="approve", actor=actor)
                apply_notes.append(f"清洗草案 {cln_id} 已生效")
            except Exception as exc:
                apply_notes.append(f"清洗草案跳过：{exc}")

        dem_id = str(payload.get("demand_draft_id") or "")
        if dem_id:
            try:
                res_d = demand_orchestrator.review_demand_draft(conn, draft_id=dem_id, decision="approve", actor=actor)
                pub = res_d.get("published") or {}
                if pub.get("version"):
                    merged_version_id = str(pub["version"])
                apply_notes.append(f"预测草案 {dem_id} 已发布 ({merged_version_id})")
            except Exception as exc:
                apply_notes.append(f"预测草案跳过：{exc}")

        if payload.get("mps_commit"):
            try:
                sop.commit_mps_work_orders(conn, factory=str(payload.get("factory") or "all"), actor=actor)
                apply_notes.append("MPS 建议工单已下发排产池")
            except Exception as exc:
                apply_notes.append(f"MPS 下发跳过：{exc}")

        aps_id = str(payload.get("aps_draft_id") or "")
        if aps_id:
            try:
                aps_orchestrator.review_aps_draft(conn, draft_id=aps_id, decision="approve", actor=actor)
                apply_notes.append(f"APS 排产草案 {aps_id} 已落库")
            except Exception as exc:
                apply_notes.append(f"APS 草案跳过：{exc}")

    # 原子发布新激活 plan_versions 记录，确保并发同基线 Merge 第 2 笔必然触发 409 Conflict
    merged_version_id = _publish_branch_version(
        conn,
        domain=ver_domain,
        branch_id=branch_id,
        title=br["title"],
        actor=actor,
        impact=br.get("impact") or {},
    )

    new_status = "auto_merged" if auto else "merged"
    options = br.get("options") or []
    rec_opt = ""
    if options:
        first = options[0]
        rec_opt = str(first.get("label") or first.get("key") or first) if isinstance(first, dict) else str(first)
    final_opt = chosen_option or rec_opt or ("超时自动合并" if auto else "确认合并")

    conn.execute(
        """
        UPDATE plan_branches
        SET status = ?, chosen_option = ?, snapshot_id = ?, merged_version_id = ?, merged_at = ?
        WHERE branch_id = ?
        """,
        (new_status, final_opt, snap_id, merged_version_id, ts, branch_id),
    )

    outcome_id = _record_outcome(
        conn,
        branch_id=branch_id,
        decision_type=kind,
        action=new_status,
        recommended_option=rec_opt or "确认合并",
        chosen_option=final_opt,
        adopted_recommended=(not chosen_option or chosen_option == rec_opt),
        reason="；".join(apply_notes),
        actor=actor,
    )

    bump_write_version(conn)
    append_audit(
        conn,
        actor=actor,
        action_type="计划分支自动合并" if auto else "计划分支确认合并",
        target_obj=branch_id,
        before_val=f"base={br['base_version_id']}",
        after_val=f"status={new_status}, ver={merged_version_id}",
        approval_status="已生效",
        notes="；".join(apply_notes) or br["title"],
    )
    return {
        "merged": True,
        "outcome_id": outcome_id,
        "branch": get_branch(conn, branch_id),
        "notes": apply_notes,
    }


def reject_branch(
    conn: sqlite3.Connection,
    branch_id: str,
    *,
    reason: str = "",
    actor: str = "计划主管",
) -> dict[str, Any]:
    ensure_v15_stage1_schema(conn)
    br = get_branch(conn, branch_id)
    if not br:
        raise ValueError(f"未找到计划分支：{branch_id}")
    if br["status"] != "awaiting_confirm":
        raise ValueError(f"分支 {branch_id} 当前状态为「{br['status']}」，不可驳回")
    conn.execute(
        "UPDATE plan_branches SET status = 'rejected', chosen_option = ? WHERE branch_id = ?",
        (reason or "人工驳回", branch_id),
    )
    outcome_id = _record_outcome(
        conn,
        branch_id=branch_id,
        decision_type=str(br["kind"] or ""),
        action="rejected",
        recommended_option="确认合并",
        chosen_option="驳回",
        adopted_recommended=False,
        reason=reason or "人工驳回",
        actor=actor,
    )
    append_audit(
        conn,
        actor=actor,
        action_type="计划分支驳回",
        target_obj=branch_id,
        before_val="awaiting_confirm",
        after_val="rejected",
        approval_status="已驳回",
        notes=reason or br["title"],
    )
    return {"outcome_id": outcome_id, "branch": get_branch(conn, branch_id)}


def revert_branch(
    conn: sqlite3.Connection,
    branch_id: str,
    *,
    actor: str = "计划主管",
) -> dict[str, Any]:
    ensure_v15_stage1_schema(conn)
    br = get_branch(conn, branch_id)
    if not br:
        raise ValueError(f"未找到计划分支：{branch_id}")
    if br["status"] not in ("merged", "auto_merged"):
        raise ValueError(f"分支 {branch_id} 当前状态为「{br['status']}」，不可撤销")

    _, pol = _load_schedule_and_policy(conn)
    if br["status"] == "auto_merged" and br.get("merged_at"):
        merged_dt = _parse_dt(str(br["merged_at"]))
        win_h = max(1, int(pol.get("revert_window_hours") or 48))
        if merged_dt and (datetime.now() - merged_dt) > timedelta(hours=win_h):
            raise ValueError(f"已超过自动合并可撤销窗口（{win_h} 小时）")

    detail = ""
    if br["kind"] == "peak_stress_preview":
        from backend.app.services.aps_enterprise_constraints import toggle_peak_stress_mode

        toggle_peak_stress_mode(conn, enable=False, actor=actor)
        detail = "已还原至常态平稳基线"
    elif br.get("snapshot_id"):
        try:
            res = snapshots.rollback_snapshot(conn, snapshot_id=str(br["snapshot_id"]), actor=actor)
            detail = str(res.get("detail") or f"已回滚快照 {br['snapshot_id']}")
        except Exception as exc:
            detail = f"快照回滚跳过：{exc}"

    conn.execute("UPDATE plan_branches SET status = 'reverted' WHERE branch_id = ?", (branch_id,))
    # 同步回退 plan_versions 激活指针
    merged_vid = str(br.get("merged_version_id") or "")
    base_vid = str(br.get("base_version_id") or "")
    if merged_vid:
        try:
            conn.execute("UPDATE plan_versions SET is_active = 0 WHERE version_id = ?", (merged_vid,))
            if base_vid:
                conn.execute("UPDATE plan_versions SET is_active = 1 WHERE version_id = ?", (base_vid,))
        except Exception:
            pass
    bump_write_version(conn)
    _record_outcome(
        conn,
        branch_id=branch_id,
        decision_type=str(br["kind"] or ""),
        action="reverted",
        recommended_option="保持合并",
        chosen_option="撤销回滚",
        adopted_recommended=False,
        reason=detail,
        actor=actor,
    )
    append_audit(
        conn,
        actor=actor,
        action_type="计划分支一键撤销",
        target_obj=branch_id,
        before_val=br["status"],
        after_val="reverted",
        approval_status="已回滚",
        notes=detail or br["title"],
    )
    return {"reverted": True, "detail": detail, "branch": get_branch(conn, branch_id)}


def get_trust_summary(conn: sqlite3.Connection) -> dict[str, Any]:
    ensure_v15_stage1_schema(conn)
    _, pol = _load_schedule_and_policy(conn)
    win_days = max(1, int(pol.get("trust_window_days") or 14))
    min_samples = max(1, int(pol.get("trust_min_samples") or 10))
    threshold = float(pol.get("trust_adoption_threshold") or 0.90)
    cutoff = _fmt_dt(datetime.now() - timedelta(days=win_days))

    rows = conn.execute(
        "SELECT * FROM decision_outcomes WHERE created_at >= ? ORDER BY created_at DESC",
        (cutoff,),
    ).fetchall()
    sample_count = len(rows)
    adopted_count = sum(1 for r in rows if int(r["adopted_recommended"] or 0) == 1)
    adoption_rate = round(adopted_count / sample_count, 4) if sample_count > 0 else 0.0
    recommend_upgrade = (
        str(pol.get("autonomy_mode") or "branch_confirm") in ("branch_confirm", "timeout_auto_merge")
        and sample_count >= min_samples
        and adoption_rate >= threshold
    )
    recent_outcomes = [dict(r) for r in conn.execute("SELECT * FROM decision_outcomes ORDER BY created_at DESC LIMIT 12").fetchall()]
    return {
        "autonomy_mode": str(pol.get("autonomy_mode") or "branch_confirm"),
        "trust_window_days": win_days,
        "trust_min_samples": min_samples,
        "trust_adoption_threshold": threshold,
        "sample_count": sample_count,
        "adopted_count": adopted_count,
        "adoption_rate": adoption_rate,
        "adoption_rate_pct": round(adoption_rate * 100.0, 1),
        "recommend_upgrade": recommend_upgrade,
        "upgrade_hint": (
            f"近 {win_days} 天直接采纳率达 {adoption_rate * 100:.1f}%（样本 {sample_count} 条），建议将低风险常规变动升级为 L2 护栏自动合并。"
            if recommend_upgrade
            else ""
        ),
        "recent_outcomes": recent_outcomes,
        "auto_merges_today": _auto_merges_today(conn, now_iso()[:10]),
        "max_auto_merges_per_day": int(pol.get("max_auto_merges_per_day") or 3),
    }


def rate_decision_outcome(
    conn: sqlite3.Connection,
    outcome_id: str,
    *,
    rating: str,
    note: str = "",
    actor: str = "计划主管",
) -> dict[str, Any]:
    ensure_v15_stage1_schema(conn)
    norm_rating = rating if rating in ("符合预期", "有偏差", "需纠偏") else "符合预期"
    row = conn.execute("SELECT * FROM decision_outcomes WHERE outcome_id = ?", (outcome_id,)).fetchone()
    if not row:
        raise ValueError(f"未找到决策回执：{outcome_id}")
    ts = now_iso()
    conn.execute(
        "UPDATE decision_outcomes SET rating = ?, rating_note = ?, rated_at = ? WHERE outcome_id = ?",
        (norm_rating, note or "", ts, outcome_id),
    )
    append_audit(
        conn,
        actor=actor,
        action_type="决策结果复盘打标",
        target_obj=outcome_id,
        before_val=str(row["rating"] or ""),
        after_val=norm_rating,
        approval_status="已生效",
        notes=note,
    )
    updated = conn.execute("SELECT * FROM decision_outcomes WHERE outcome_id = ?", (outcome_id,)).fetchone()
    return dict(updated)


# ============================================================================
# 后台定时调度扫描器（幂等，由 main.py _auto_plan_scheduler_loop 每 60s 调用）
# ============================================================================


def process_due_branch_notifications(conn: sqlite3.Connection, *, now_dt: datetime | None = None) -> dict[str, Any]:
    ensure_v15_stage1_schema(conn)
    sched, _ = _load_schedule_and_policy(conn)
    cur_dt = now_dt or datetime.now()
    cur_str = _fmt_dt(cur_dt)
    q_start = _parse_hhmm(str(sched.get("quiet_hours_start") or "22:00"), (22, 0))
    q_end = _parse_hhmm(str(sched.get("quiet_hours_end") or "08:00"), (8, 0))
    remind_mins = max(5, int(sched.get("remind_before_auto_merge_minutes") or 30))

    if _in_quiet_hours(cur_dt, q_start, q_end):
        return {"notified": [], "reminded": [], "skipped_quiet_hours": True}

    notified: list[str] = []
    rows = conn.execute(
        """
        SELECT branch_id, title, owner_role FROM plan_branches
        WHERE status = 'awaiting_confirm' AND notified_at = '' AND notify_at != '' AND notify_at <= ?
        """,
        (cur_str,),
    ).fetchall()
    for r in rows:
        bid = str(r["branch_id"])
        conn.execute("UPDATE plan_branches SET notified_at = ? WHERE branch_id = ?", (cur_str, bid))
        append_audit(
            conn,
            actor="通知调度器",
            action_type="计划分支待确认通知",
            target_obj=bid,
            before_val="",
            after_val=f"已通知 {r['owner_role']}",
            approval_status="已发送",
            notes=str(r["title"]),
        )
        notified.append(bid)

    reminded: list[str] = []
    remind_cutoff = _fmt_dt(cur_dt + timedelta(minutes=remind_mins))
    rem_rows = conn.execute(
        """
        SELECT branch_id, title, owner_role, auto_merge_at FROM plan_branches
        WHERE status = 'awaiting_confirm' AND risk_level = 'low' AND auto_merge_paused = 0
          AND pre_merge_reminded_at = '' AND auto_merge_at != '' AND auto_merge_at <= ?
        """,
        (remind_cutoff,),
    ).fetchall()
    for r in rem_rows:
        bid = str(r["branch_id"])
        conn.execute("UPDATE plan_branches SET pre_merge_reminded_at = ? WHERE branch_id = ?", (cur_str, bid))
        append_audit(
            conn,
            actor="通知调度器",
            action_type="自动合并前二次预警",
            target_obj=bid,
            before_val="",
            after_val=f"预计 {r['auto_merge_at']} 自动合并",
            approval_status="已发送",
            notes=str(r["title"]),
        )
        reminded.append(bid)

    return {"notified": notified, "reminded": reminded, "skipped_quiet_hours": False}


def process_due_branch_auto_merges(conn: sqlite3.Connection, *, now_dt: datetime | None = None) -> dict[str, Any]:
    ensure_v15_stage1_schema(conn)
    cur_str = _fmt_dt(now_dt or datetime.now())
    rows = conn.execute(
        """
        SELECT branch_id FROM plan_branches
        WHERE status = 'awaiting_confirm' AND risk_level = 'low' AND auto_merge_paused = 0
          AND auto_merge_at != '' AND auto_merge_at <= ?
        ORDER BY auto_merge_at ASC
        """,
        (cur_str,),
    ).fetchall()
    merged: list[str] = []
    skipped: list[dict[str, str]] = []
    for r in rows:
        bid = str(r["branch_id"])
        try:
            res = merge_branch(conn, bid, actor="超时自动合并器", auto=True)
            if res.get("merged"):
                merged.append(bid)
            else:
                skipped.append({"branch_id": bid, "reason": str(res.get("reason") or "skipped")})
        except Exception as exc:
            skipped.append({"branch_id": bid, "reason": str(exc)})
    return {"merged": merged, "skipped": skipped}


def process_due_branch_escalations(conn: sqlite3.Connection, *, now_dt: datetime | None = None) -> dict[str, Any]:
    ensure_v15_stage1_schema(conn)
    sched, _ = _load_schedule_and_policy(conn)
    target_role = str(sched.get("escalate_target_role") or "管理层")
    cur_str = _fmt_dt(now_dt or datetime.now())
    rows = conn.execute(
        """
        SELECT branch_id, title, risk_level FROM plan_branches
        WHERE status = 'awaiting_confirm' AND escalated_at = '' AND escalate_at != '' AND escalate_at <= ?
        """,
        (cur_str,),
    ).fetchall()
    escalated: list[str] = []
    for r in rows:
        bid = str(r["branch_id"])
        conn.execute("UPDATE plan_branches SET escalated_at = ? WHERE branch_id = ?", (cur_str, bid))
        append_audit(
            conn,
            actor="催办调度器",
            action_type="计划分支超时升级催办",
            target_obj=bid,
            before_val="awaiting_confirm",
            after_val=f"已升级催办 {target_role}",
            approval_status="待主管拍板",
            notes=f"[{r['risk_level']}] {r['title']}",
        )
        escalated.append(bid)
    return {"escalated": escalated, "target_role": target_role}
