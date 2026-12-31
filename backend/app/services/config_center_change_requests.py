"""配置中心统一变更单（真实 Diff / 批准生效 / 驳回不生效 / 快照回滚）。"""

from __future__ import annotations

import json
import sqlite3
from typing import Any

from backend.app.db.connection import append_audit, now_iso
from backend.app.db.repositories import platform_ops_repo


# ============================================================================
# 5. 统一变更单（真实 Diff / 批准生效 / 驳回不生效 / 快照回滚）
# ============================================================================

def _next_cr_no(conn: sqlite3.Connection) -> str:
    from backend.app.db.adapter import cn_today
    from backend.app.db.connection import get_as_of_date
    as_of = (get_as_of_date(conn) or cn_today().isoformat()).replace("-", "")[:8]
    prefix = f"CR-{as_of}-"
    n = int(conn.execute("SELECT COUNT(*) AS c FROM gov_change_requests WHERE cr_no LIKE ?", (f"{prefix}%",)).fetchone()["c"] or 0) + 1
    while conn.execute("SELECT 1 FROM gov_change_requests WHERE cr_no = ?", (f"{prefix}{n:02d}",)).fetchone():
        n += 1
    return f"{prefix}{n:02d}"


def policy_diff(before: dict[str, Any], after: dict[str, Any]) -> list[dict[str, Any]]:
    from backend.app.services import planning_policy

    labels: dict[str, tuple[str, str]] = {}
    for gr in planning_policy.POLICY_GROUPS:
        for f in gr.get("fields", []):
            labels[str(f["key"])] = (str(f.get("label") or f["key"]), str(f.get("unit") or ""))
    out: list[dict[str, Any]] = []
    for k in sorted(set(before.keys()) | set(after.keys())):
        if k in ("template_code", "template_name", "updated_at", "updated_by"):
            continue
        if before.get(k) != after.get(k):
            label, unit = labels.get(k, (k, ""))
            out.append({
                "key": k,
                "label": label,
                "unit": unit,
                "before": before.get(k),
                "after": after.get(k),
                "text": f"{label}: {before.get(k)} → {after.get(k)}{(' ' + unit) if unit else ''}",
            })
    return out


def create_config_change_request(
    conn: sqlite3.Connection,
    *,
    kind: str = "policy",
    patch: dict[str, Any] | None = None,
    payload: dict[str, Any] | None = None,
    scenario: str = "",
    scope: str = "",
    actor: str = "计划经理",
    note: str = "",
    kpi_preview: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """创建统一变更单：立即计算变更前/后与逐字段 Diff，待审批期间不修改任何生产配置。"""
    from backend.app.services import planning_policy

    kind = str(kind or "policy").strip()
    if kind == "policy":
        cur = planning_policy.get_shared_policy(conn)["policy"]
        desired = planning_policy._coerce_policy_patch(cur, dict(patch or {}))
        diff = policy_diff(cur, desired)
        if not diff:
            raise ValueError("没有检测到任何规则差异，无需生成变更单")
        before = {d["key"]: d["before"] for d in diff}
        after = {d["key"]: d["after"] for d in diff}
        scenario = scenario or f"计划规则变更（{len(diff)} 项）"
        scope = scope or "计划与排程规则（单一来源）"
    elif kind == "aps_move":
        p = dict(payload or {})
        mo_id = str(p.get("mo_id") or "").strip()
        if not mo_id:
            raise ValueError("排程变更单须提供工单号 mo_id")
        wo = conn.execute("SELECT * FROM work_orders WHERE mo_id = ?", (mo_id,)).fetchone()
        if wo is None:
            raise ValueError(f"未找到工单 {mo_id}")
        sched_row = None
        try:
            sched_row = conn.execute("SELECT item_json FROM active_aps_schedule WHERE mo_id = ? LIMIT 1", (mo_id,)).fetchone()
        except Exception:
            sched_row = None
        cur_start = ""
        if sched_row is not None:
            try:
                cur_start = str(json.loads(str(sched_row["item_json"] or "{}")).get("start_date") or "")
            except Exception:
                cur_start = ""
        if not cur_start:
            cur_start = str(wo["pinned_start_date"] or wo["due_date"] or "")
        before = {
            "mo_id": mo_id, "line_code": str(wo["line_code"]), "start_date": cur_start,
            "due_date": str(wo["due_date"]), "priority": str(wo["priority"]),
        }
        after = {
            "mo_id": mo_id,
            "line_code": str(p.get("new_line_code") or before["line_code"]),
            "start_date": str(p.get("new_start_date") or p.get("target_start_date") or before["start_date"]),
            "due_date": str(p.get("new_due_date") or before["due_date"]),
            "priority": str(p.get("new_priority") or before["priority"]),
        }
        diff = [
            {"key": k, "label": {"line_code": "产线", "start_date": "开工日", "due_date": "交期", "priority": "优先级"}.get(k, k), "unit": "", "before": before[k], "after": after[k], "text": f"{k}: {before[k]} → {after[k]}"}
            for k in ("line_code", "start_date", "due_date", "priority") if before[k] != after[k]
        ]
        if not diff:
            raise ValueError("排程前后无任何变化，无需生成变更单")
        p["target_start_date"] = after["start_date"]
        payload = p
        scenario = scenario or f"排程变更（工单 {mo_id}）"
        scope = scope or f"工单 {mo_id}"
    else:
        raise ValueError(f"不支持的变更单类型：{kind}")
    cr_no = _next_cr_no(conn)
    platform_ops_repo.insert_change_request_full(
        conn,
        cr_no=cr_no, created_at=now_iso(), scenario=scenario, scope=scope,
        kpi_preview_json=json.dumps(kpi_preview or {}, ensure_ascii=False),
        status="待审批", actor=actor, note=note, kind=kind,
        before_json=json.dumps(before, ensure_ascii=False),
        after_json=json.dumps(after, ensure_ascii=False),
        diff_json=json.dumps(diff, ensure_ascii=False),
        payload_json=json.dumps(patch if kind == "policy" else payload or {}, ensure_ascii=False),
    )
    append_audit(
        conn, actor=actor, action_type="提交统一变更单", target_obj=cr_no,
        before_val=f"{len(diff)} 项差异待审批", after_val=scenario, approval_status="待审批", notes=note or scope,
    )
    return get_change_request(conn, cr_no)


def _hydrate_cr(row: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
    d = dict(row)
    for src, dest, default in (
        ("kpi_preview_json", "kpi_preview", {}),
        ("before_json", "before", {}),
        ("after_json", "after", {}),
        ("diff_json", "diff", []),
        ("payload_json", "payload", {}),
    ):
        raw = d.pop(src, None)
        try:
            d[dest] = json.loads(str(raw or "null")) if raw not in (None, "") else default
        except Exception:
            d[dest] = default
    if not isinstance(d.get("diff"), list):
        d["diff"] = []
    if not isinstance(d.get("before"), dict):
        d["before"] = {}
    if not isinstance(d.get("after"), dict):
        d["after"] = {}
    if not isinstance(d.get("payload"), dict):
        d["payload"] = {}
    return d


def get_change_request(conn: sqlite3.Connection, cr_no: str) -> dict[str, Any]:
    row = conn.execute("SELECT * FROM gov_change_requests WHERE cr_no = ?", (cr_no,)).fetchone()
    if row is None:
        raise ValueError(f"未找到变更单 {cr_no}")
    return _hydrate_cr(row)


def list_change_requests(conn: sqlite3.Connection, limit: int = 30) -> dict[str, Any]:
    rows = conn.execute(
        "SELECT * FROM gov_change_requests ORDER BY created_at DESC, cr_no DESC LIMIT ?", (limit,)
    ).fetchall()
    items = [_hydrate_cr(r) for r in rows]
    return {
        "items": items,
        "pending_count": len([i for i in items if i.get("status") == "待审批"]),
    }


def approve_change_request(
    conn: sqlite3.Connection,
    cr_no: str,
    actor: str = "企业管理员",
    *,
    drag_move_fn: Any = None,
) -> dict[str, Any]:
    """批准变更单：先拍配置快照，再应用到唯一权威存储/排程；驳回不生效。"""
    from backend.app.services import planning_policy, snapshots

    row = conn.execute("SELECT * FROM gov_change_requests WHERE cr_no = ?", (cr_no,)).fetchone()
    if row is None:
        raise ValueError(f"未找到变更单 {cr_no}")
    if str(row["status"]) != "待审批":
        raise ValueError(f"变更单 {cr_no} 当前状态为「{row['status']}」，不可重复审批")
    submitter = str(row["actor"] or "").strip()
    approver = str(actor or "").strip()
    if submitter and approver and submitter.lower() == approver.lower():
        raise ValueError("发起人与审批人不能为同一人（禁止自审自批），请由其他具备审批权限的账号审核")
    cr = _hydrate_cr(row)
    kind = str(cr.get("kind") or "policy")
    snap_id = ""
    applied_note = ""
    if kind == "policy":
        if not cr.get("payload"):
            raise ValueError(f"变更单 {cr_no} 为历史留痕记录，缺少可执行配置差异，无法批准生效")
        snap_id = snapshots.create_snapshot(
            conn, domain="config",
            action_label=f"批准变更单 {cr_no}：{cr['scenario']}",
            target_ref=cr_no, actor=actor,
        )
        patch = dict(cr.get("payload") or {})
        planning_policy.update_shared_policy(conn, patch=patch, actor=actor)
        applied_note = f"已应用 {len(cr.get('diff') or [])} 项规则差异"
    elif kind == "aps_move":
        p = dict(cr.get("payload") or {})
        # 通过注入的拖拽/移动闭环执行，保持本模块无反向依赖
        if drag_move_fn is None:
            raise ValueError("排程变更单执行需要传入 drag_move_fn")
        res = drag_move_fn(
            conn,
            mo_id=str(p.get("mo_id")),
            target_line_code=str(p.get("new_line_code") or cr["before"].get("line_code")),
            target_start_date=str(p.get("target_start_date") or cr["before"].get("start_date") or ""),
            target_due_date=p.get("new_due_date"),
            actor=actor,
        )
        snap_id = str(res.get("snapshot_id") or "")
        applied_note = f"已执行排程变更（工单 {p.get('mo_id')}）"
    ts = now_iso()
    platform_ops_repo.decide_change_request(
        conn, cr_no, status="已批准", decided_by=actor, decided_at=ts, snapshot_id=snap_id
    )
    append_audit(
        conn, actor=actor, action_type="批准统一变更单", target_obj=cr_no,
        before_val="待审批", after_val=f"已批准生效；{applied_note}" + (f"；快照 {snap_id}" if snap_id else ""),
        approval_status="已生效", notes=cr["scenario"],
    )
    out = get_change_request(conn, cr_no)
    out["applied_note"] = applied_note
    return out


def reject_change_request(conn: sqlite3.Connection, cr_no: str, actor: str = "企业管理员", reason: str = "") -> dict[str, Any]:
    clean_reason = (reason or "").strip()
    if not clean_reason:
        raise ValueError("驳回变更单必须填写驳回原因（不能为空）")
    row = conn.execute("SELECT * FROM gov_change_requests WHERE cr_no = ?", (cr_no,)).fetchone()
    if row is None:
        raise ValueError(f"未找到变更单 {cr_no}")
    if str(row["status"]) != "待审批":
        raise ValueError(f"变更单 {cr_no} 当前状态为「{row['status']}」，不可重复审批")
    platform_ops_repo.decide_change_request(
        conn, cr_no, status="已驳回", decided_by=actor, decided_at=now_iso()
    )
    append_audit(
        conn, actor=actor, action_type="驳回统一变更单", target_obj=cr_no,
        before_val="待审批", after_val=f"已驳回：{clean_reason}", approval_status="已驳回", notes=clean_reason,
    )
    out = get_change_request(conn, cr_no)
    out["rejection_reason"] = clean_reason
    return out
