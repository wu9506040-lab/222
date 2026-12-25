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
import uuid
from datetime import datetime, time as dt_time, timedelta
from typing import Any

from backend.app.db.cache import bump_write_version
from backend.app.db.connection import append_audit, now_iso
from backend.app.db.migrations import ensure_v15_stage1_schema
from backend.app.services import snapshots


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


def merge_branch(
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
    snap_domain = "aps" if kind in ("peak_stress_preview", "aps_change") else "demand"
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
