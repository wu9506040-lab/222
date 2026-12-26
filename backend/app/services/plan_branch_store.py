"""Plan Branch 存储原语与绿区静默日志表（低耦合底座模块，消除 L3 services 多向互引）。

仅依赖 L1 db 层，供 safety_stock_engine / inventory_truth / aps_enterprise_constraints /
factor_studio / aps_smart_batching / plan_branch / autonomy_and_docs 单向向下调用。
"""

from __future__ import annotations

import json
import sqlite3
import uuid
from datetime import datetime, time as dt_time, timedelta
from typing import Any

from backend.app.db.connection import append_audit, now_iso
from backend.app.db.migrations import ensure_v15_2_industrial_schema, ensure_v15_stage1_schema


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
    for _ in range(45):
        iso_wd = cur.isoweekday()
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


def record_green_auto_adjustment(
    conn: sqlite3.Connection,
    *,
    action_type: str,
    summary: str,
    sku_id: str = "",
    mo_id: str = "",
    line_code: str = "",
    qty_delta: float = 0.0,
    detail: dict[str, Any] | None = None,
) -> None:
    ensure_v15_2_industrial_schema(conn)
    ts = now_iso()
    digest_date = ts[:10]
    conn.execute(
        """
        INSERT INTO autonomy_green_digest
        (digest_date, zone, action_type, sku_id, mo_id, line_code, qty_delta, summary, detail_json, created_at)
        VALUES (?, 'green', ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            digest_date,
            str(action_type or "auto_adjust"),
            str(sku_id or ""),
            str(mo_id or ""),
            str(line_code or ""),
            round(float(qty_delta or 0.0), 1),
            str(summary or "")[:300],
            json.dumps(detail or {}, ensure_ascii=False),
            ts,
        ),
    )
