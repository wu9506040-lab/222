"""Wave 2B 协同与治理中台服务：9 角色权限矩阵、个人待办 SLA、对象评论/@提及置顶、计划变更通知回执、审计筛选导出。"""

from __future__ import annotations

import csv
import io
import json
import logging
import re
import secrets
import sqlite3
from datetime import datetime
from typing import Any

from backend.app.api.auth_guard import ROLE_ALLOWED_ROUTES
from backend.app.db.connection import append_audit, now_iso

_LOG = logging.getLogger(__name__)
_MENTION_RE = re.compile(r"@([A-Za-z0-9_.-]+)")


def _ensure_tables(conn: sqlite3.Connection) -> None:
    from backend.app.db.adapter import is_readonly_conn

    if is_readonly_conn(conn):
        return
    from backend.app.db.migrations import ensure_v16_wave2b_collab_schema

    ensure_v16_wave2b_collab_schema(conn)


def get_rbac_matrix() -> list[dict[str, Any]]:
    """返回 9 大岗位权威权限矩阵（A14/A17）。"""
    spec: list[dict[str, Any]] = [
        {
            "role": "管理层",
            "label": "管理层（总经理/总监）",
            "view_domains": ["全站经营总览", "需求预测", "S&OP/MPS/APS", "库存齐套", "执行闭环", "协同审批", "系统配置与租户"],
            "edit_domains": ["全部业务域", "账号管理", "多租户切换/删除"],
            "approve_domains": ["统一变更单审批", "拍板结论置顶", "快照回滚"],
            "config_access": "完全管理",
        },
        {
            "role": "需求计划员",
            "label": "需求计划员",
            "view_domains": ["经营总览", "需求预测", "S&OP", "MPS", "APS(只读/协同)", "库存齐套", "协同工作台"],
            "edit_domains": ["需求预测", "销售申报", "事件采纳", "S&OP平衡", "待办与评论"],
            "approve_domains": ["发起变更单", "催办/转交"],
            "config_access": "受限查看",
        },
        {
            "role": "排程主管",
            "label": "排程主管",
            "view_domains": ["经营总览", "需求预测(只读)", "S&OP", "MPS", "APS", "库存齐套", "执行闭环", "协同工作台"],
            "edit_domains": ["MPS/APS排程", "急单插单", "工单锁单/重排", "车间安灯", "待办与评论"],
            "approve_domains": ["发起排程变更单", "催办/转交"],
            "config_access": "禁止修改全局参数/回滚快照",
        },
        {
            "role": "数据管理员",
            "label": "数据管理员",
            "view_domains": ["经营总览", "库存齐套", "异常决策", "协同工作台", "配置与数据治理"],
            "edit_domains": ["主数据治理", "异常隔离修复", "连接器与Outbox重试", "采购主数据", "待办与评论"],
            "approve_domains": ["变更单审批(非自提)", "全局快照回滚"],
            "config_access": "数据与治理管理",
        },
        {
            "role": "销售专员",
            "label": "销售专员",
            "view_domains": ["经营总览", "需求预测(只读)", "执行闭环(订单/申报)", "异常决策", "协同工作台"],
            "edit_domains": ["客户主数据", "多行销售订单录入/取消", "销售真实申报", "待办与评论"],
            "approve_domains": ["无"],
            "config_access": "无",
        },
        {
            "role": "采购专员",
            "label": "采购专员",
            "view_domains": ["经营总览", "产销平衡(只读)", "库存齐套", "执行闭环(供应商/采购)", "协同工作台"],
            "edit_domains": ["供应商主数据", "采购PO下达", "PO到货质检收货", "待办与评论"],
            "approve_domains": ["无"],
            "config_access": "无",
        },
        {
            "role": "仓库管理员",
            "label": "仓库管理员",
            "view_domains": ["经营总览", "库存齐套", "执行闭环(收货/一本账)", "异常决策", "协同工作台"],
            "edit_domains": ["PO到货入库", "库存一本账对账同步", "待办与评论"],
            "approve_domains": ["无"],
            "config_access": "无",
        },
        {
            "role": "车间班长",
            "label": "车间班长",
            "view_domains": ["经营总览", "APS甘特(只读)", "执行闭环(车间报工/安灯)", "异常决策", "协同工作台"],
            "edit_domains": ["车间安灯异常上报", "工单报工协同", "待办与评论"],
            "approve_domains": ["无"],
            "config_access": "无",
        },
        {
            "role": "高管只读",
            "label": "高管只读（老板视角）",
            "view_domains": ["经营总览", "需求预测", "S&OP/MPS/APS", "库存齐套", "执行闭环", "异常决策", "协同工作台"],
            "edit_domains": ["无（全站写操作拦截403）"],
            "approve_domains": ["仅通知已读回执"],
            "config_access": "无",
        },
    ]
    return [
        {**row, "allowed_routes": ROLE_ALLOWED_ROUTES.get(row["role"], ["/"])}
        for row in spec
    ]


def _parse_iso_dt(raw: str) -> datetime | None:
    text = (raw or "").strip()
    if not text:
        return None
    normalized = text.replace("T", " ").replace("Z", "")
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            return datetime.strptime(normalized[: len(fmt) + 2].strip(), fmt)
        except ValueError:
            continue
    return None


def _compute_overdue(due_at: str, status: str) -> tuple[bool, float]:
    if status in ("已完成", "已关闭"):
        return (False, 0.0)
    due_dt = _parse_iso_dt(due_at)
    if due_dt is None:
        return (False, 0.0)
    now_dt = _parse_iso_dt(now_iso()) or datetime.now()
    diff_h = (now_dt - due_dt).total_seconds() / 3600.0
    if diff_h > 0:
        return (True, round(diff_h, 1))
    return (False, 0.0)


def _lookup_user(conn: sqlite3.Connection, username: str) -> dict[str, str] | None:
    uname = (username or "").strip()
    if not uname:
        return None
    try:
        row = conn.execute(
            "SELECT username, display_name, role FROM local_users WHERE lower(username) = lower(?) AND is_active = 1",
            (uname,),
        ).fetchone()
        if row is None:
            return None
        return {
            "username": str(row["username"]),
            "display_name": str(row["display_name"] or row["username"]),
            "role": str(row["role"] or ""),
        }
    except Exception as exc:
        _LOG.debug("lookup user failed for %s: %s", uname, exc)
        return None


def emit_plan_change_notice(
    conn: sqlite3.Connection,
    *,
    event_type: str = "排程变更",
    target_obj: str = "",
    summary: str,
    detail: str = "",
    target_roles: list[str] | None = None,
    target_users: list[str] | None = None,
    route: str = "/aps",
    creator: str = "系统",
) -> dict[str, Any]:
    _ensure_tables(conn)
    clean_summary = (summary or "").strip()
    if not clean_summary:
        raise ValueError("通知摘要不能为空")
    nid = f"NTC-{secrets.token_hex(4).upper()}"
    ts = now_iso()
    roles = [str(r).strip() for r in (target_roles or []) if str(r).strip()]
    users = [str(u).strip() for u in (target_users or []) if str(u).strip()]
    if not roles and not users:
        roles = ["all"]
    conn.execute(
        """
        INSERT INTO plan_change_notices
        (notice_id, event_type, target_obj, summary, detail, target_roles_json, target_users_json, ack_users_json, route, creator, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, '[]', ?, ?, ?)
        """,
        (
            nid,
            (event_type or "排程变更").strip(),
            (target_obj or "").strip(),
            clean_summary,
            (detail or "").strip(),
            json.dumps(roles, ensure_ascii=False),
            json.dumps(users, ensure_ascii=False),
            (route or "/aps").strip(),
            (creator or "系统").strip(),
            ts,
        ),
    )
    return {
        "notice_id": nid,
        "event_type": event_type,
        "target_obj": target_obj,
        "summary": clean_summary,
        "detail": detail,
        "target_roles": roles,
        "target_users": users,
        "ack_users": [],
        "ack_count": 0,
        "route": route,
        "creator": creator,
        "created_at": ts,
    }


def list_plan_change_notices(
    conn: sqlite3.Connection,
    *,
    username: str = "",
    role: str = "",
    limit: int = 30,
) -> dict[str, Any]:
    from backend.app.db.adapter import safe_execute_optional

    cur = safe_execute_optional(
        conn,
        """
        SELECT notice_id, event_type, target_obj, summary, detail,
               target_roles_json, target_users_json, ack_users_json, route, creator, created_at
        FROM plan_change_notices
        ORDER BY created_at DESC
        LIMIT ?
        """,
        (max(1, min(100, int(limit))),),
    )
    rows = cur.fetchall() if cur is not None else []
    uname = (username or "").strip().lower()
    urole = (role or "").strip()
    items: list[dict[str, Any]] = []
    for r in rows:
        try:
            roles = [str(x) for x in json.loads(str(r["target_roles_json"] or "[]"))]
        except Exception as exc:
            _LOG.debug("parse notice roles failed: %s", exc)
            roles = []
        try:
            users = [str(x) for x in json.loads(str(r["target_users_json"] or "[]"))]
        except Exception as exc:
            _LOG.debug("parse notice users failed: %s", exc)
            users = []
        try:
            acks = json.loads(str(r["ack_users_json"] or "[]"))
            if not isinstance(acks, list):
                acks = []
        except Exception as exc:
            _LOG.debug("parse notice acks failed: %s", exc)
            acks = []
        if urole and urole != "管理层":
            visible = ("all" in roles) or (urole in roles) or (uname and uname in [u.lower() for u in users])
            if not visible:
                continue
        acked_by_me = bool(
            uname and any(str(a.get("username") or "").lower() == uname for a in acks if isinstance(a, dict))
        )
        items.append({
            "notice_id": str(r["notice_id"]),
            "event_type": str(r["event_type"]),
            "target_obj": str(r["target_obj"]),
            "summary": str(r["summary"]),
            "detail": str(r["detail"]),
            "target_roles": roles,
            "target_users": users,
            "ack_users": acks,
            "ack_count": len(acks),
            "acked_by_me": acked_by_me,
            "route": str(r["route"] or "/aps"),
            "creator": str(r["creator"]),
            "created_at": str(r["created_at"]),
        })
    return {
        "items": items,
        "total": len(items),
        "unacked_count": sum(1 for x in items if not x["acked_by_me"]),
    }


def ack_plan_change_notice(
    conn: sqlite3.Connection,
    notice_id: str,
    *,
    username: str,
    display_name: str,
) -> dict[str, Any]:
    _ensure_tables(conn)
    row = conn.execute(
        "SELECT notice_id, summary, ack_users_json FROM plan_change_notices WHERE notice_id = ?",
        (notice_id,),
    ).fetchone()
    if row is None:
        raise ValueError(f"未找到计划变更通知 {notice_id}")
    try:
        acks = json.loads(str(row["ack_users_json"] or "[]"))
        if not isinstance(acks, list):
            acks = []
    except Exception as exc:
        _LOG.debug("parse ack_users_json failed: %s", exc)
        acks = []
    uname = (username or "").strip()
    if not any(isinstance(a, dict) and str(a.get("username") or "").lower() == uname.lower() for a in acks):
        ts = now_iso()
        acks.append({"username": uname, "display_name": display_name or uname, "acked_at": ts})
        conn.execute(
            "UPDATE plan_change_notices SET ack_users_json = ? WHERE notice_id = ?",
            (json.dumps(acks, ensure_ascii=False), notice_id),
        )
        append_audit(
            conn,
            actor=display_name or uname,
            action_type="计划变更通知已读回执",
            target_obj=notice_id,
            before_val="未确认",
            after_val="已读回执",
            approval_status="已生效",
            notes=str(row["summary"] or ""),
        )
    return {"notice_id": notice_id, "acked": True, "ack_count": len(acks), "ack_users": acks}


def list_todos(
    conn: sqlite3.Connection,
    *,
    username: str = "",
    role: str = "",
    scope: str = "mine",
    status: str = "",
    target_type: str = "",
    target_id: str = "",
) -> dict[str, Any]:
    from backend.app.db.adapter import safe_execute_optional

    cur = safe_execute_optional(
        conn,
        """
        SELECT todo_id, title, category, target_type, target_id, target_route,
               assignee_username, assignee_name, assignee_role, creator,
               priority, due_at, status, resolution_note, created_at, updated_at, completed_at
        FROM collaboration_todos
        ORDER BY created_at DESC
        """,
    )
    rows = cur.fetchall() if cur is not None else []
    uname = (username or "").strip().lower()
    urole = (role or "").strip()
    all_items: list[dict[str, Any]] = []
    for r in rows:
        st = str(r["status"] or "待处理")
        is_overdue, overdue_h = _compute_overdue(str(r["due_at"] or ""), st)
        all_items.append({
            **dict(r),
            "is_overdue": is_overdue,
            "overdue_hours": overdue_h,
        })

    mine_open = sum(
        1
        for x in all_items
        if x["status"] not in ("已完成", "已关闭")
        and (
            (uname and str(x["assignee_username"] or "").lower() == uname)
            or (urole and str(x["assignee_role"] or "") == urole)
        )
    )
    all_open = sum(1 for x in all_items if x["status"] not in ("已完成", "已关闭"))
    overdue_cnt = sum(1 for x in all_items if x["is_overdue"])
    completed_cnt = sum(1 for x in all_items if x["status"] in ("已完成", "已关闭"))

    filtered = list(all_items)
    if scope == "mine":
        filtered = [
            x
            for x in filtered
            if (uname and str(x["assignee_username"] or "").lower() == uname)
            or (urole and str(x["assignee_role"] or "") == urole)
        ]
    elif scope == "overdue":
        filtered = [x for x in filtered if x["is_overdue"]]
    elif scope == "completed":
        filtered = [x for x in filtered if x["status"] in ("已完成", "已关闭")]

    if status:
        filtered = [x for x in filtered if x["status"] == status]
    if target_type:
        filtered = [x for x in filtered if x["target_type"] == target_type]
    if target_id:
        filtered = [x for x in filtered if x["target_id"] == target_id]

    filtered.sort(key=lambda x: (0 if x["is_overdue"] else 1, 0 if x["status"] != "已完成" else 1, x["due_at"] or "9999"))
    return {
        "items": filtered,
        "summary": {
            "mine_open": mine_open,
            "all_open": all_open,
            "overdue_count": overdue_cnt,
            "completed_count": completed_cnt,
            "total": len(all_items),
        },
    }


def create_todo(
    conn: sqlite3.Connection,
    *,
    title: str,
    category: str = "异常处置",
    target_type: str = "exception",
    target_id: str = "",
    target_route: str = "/decisions",
    assignee_username: str = "",
    assignee_role: str = "",
    priority: str = "中",
    due_at: str = "",
    creator: str = "系统",
) -> dict[str, Any]:
    _ensure_tables(conn)
    clean_title = (title or "").strip()
    if not clean_title:
        raise ValueError("待办标题不能为空")
    tid = f"TD-{secrets.token_hex(4).upper()}"
    ts = now_iso()
    uinfo = _lookup_user(conn, assignee_username)
    eff_uname = uinfo["username"] if uinfo else (assignee_username or "").strip()
    eff_name = uinfo["display_name"] if uinfo else eff_uname
    eff_role = (assignee_role or "").strip() or (uinfo["role"] if uinfo else "")
    prio = priority if priority in ("高", "中", "低") else "中"

    conn.execute(
        """
        INSERT INTO collaboration_todos
        (todo_id, title, category, target_type, target_id, target_route,
         assignee_username, assignee_name, assignee_role, creator,
         priority, due_at, status, resolution_note, created_at, updated_at, completed_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, '待处理', '', ?, ?, '')
        """,
        (
            tid,
            clean_title,
            (category or "异常处置").strip(),
            (target_type or "exception").strip(),
            (target_id or "").strip(),
            (target_route or "/decisions").strip(),
            eff_uname,
            eff_name,
            eff_role,
            (creator or "系统").strip(),
            prio,
            (due_at or "").strip(),
            ts,
            ts,
        ),
    )
    if eff_uname or eff_role:
        emit_plan_change_notice(
            conn,
            event_type="待办指派",
            target_obj=target_id or tid,
            summary=f"新指派待办：{clean_title}",
            detail=f"指派给 {eff_name or eff_role} · 优先级 {prio}" + (f" · 截止 {due_at}" if due_at else ""),
            target_roles=[eff_role] if eff_role and not eff_uname else [],
            target_users=[eff_uname] if eff_uname else [],
            route="/workspace?tab=todos",
            creator=creator,
        )
    append_audit(
        conn,
        actor=creator,
        action_type="创建协同待办",
        target_obj=target_id or tid,
        before_val="",
        after_val=f"{clean_title} -> {eff_name or eff_role or '未指派'}",
        approval_status="待处理",
        notes=f"deadline={due_at or '无'}",
    )
    row = conn.execute("SELECT * FROM collaboration_todos WHERE todo_id = ?", (tid,)).fetchone()
    is_overdue, overdue_h = _compute_overdue(str(row["due_at"] or ""), str(row["status"] or "待处理"))
    return {**dict(row), "is_overdue": is_overdue, "overdue_hours": overdue_h}


def claim_todo(
    conn: sqlite3.Connection,
    todo_id: str,
    *,
    username: str,
    display_name: str,
    role: str,
) -> dict[str, Any]:
    _ensure_tables(conn)
    row = conn.execute("SELECT * FROM collaboration_todos WHERE todo_id = ?", (todo_id,)).fetchone()
    if row is None:
        raise ValueError(f"未找到待办 {todo_id}")
    ts = now_iso()
    conn.execute(
        """
        UPDATE collaboration_todos
        SET assignee_username = ?, assignee_name = ?, assignee_role = ?, status = '处理中', updated_at = ?
        WHERE todo_id = ?
        """,
        (username, display_name or username, role, ts, todo_id),
    )
    append_audit(
        conn,
        actor=display_name or username,
        action_type="认领协同待办",
        target_obj=str(row["target_id"] or todo_id),
        before_val=str(row["assignee_name"] or "未指派"),
        after_val=f"{display_name or username}（处理中）",
        approval_status="处理中",
        notes=str(row["title"] or ""),
    )
    nxt = conn.execute("SELECT * FROM collaboration_todos WHERE todo_id = ?", (todo_id,)).fetchone()
    is_overdue, overdue_h = _compute_overdue(str(nxt["due_at"] or ""), str(nxt["status"]))
    return {**dict(nxt), "is_overdue": is_overdue, "overdue_hours": overdue_h}


def complete_todo(
    conn: sqlite3.Connection,
    todo_id: str,
    *,
    resolution_note: str = "",
    actor: str = "用户",
) -> dict[str, Any]:
    _ensure_tables(conn)
    row = conn.execute("SELECT * FROM collaboration_todos WHERE todo_id = ?", (todo_id,)).fetchone()
    if row is None:
        raise ValueError(f"未找到待办 {todo_id}")
    ts = now_iso()
    note = (resolution_note or "已确认闭环完成").strip()
    conn.execute(
        """
        UPDATE collaboration_todos
        SET status = '已完成', resolution_note = ?, updated_at = ?, completed_at = ?
        WHERE todo_id = ?
        """,
        (note, ts, ts, todo_id),
    )
    append_audit(
        conn,
        actor=actor,
        action_type="完成协同待办",
        target_obj=str(row["target_id"] or todo_id),
        before_val=str(row["status"] or "待处理"),
        after_val="已完成",
        approval_status="已闭环",
        notes=note,
    )
    nxt = conn.execute("SELECT * FROM collaboration_todos WHERE todo_id = ?", (todo_id,)).fetchone()
    return {**dict(nxt), "is_overdue": False, "overdue_hours": 0.0}


def reassign_todo(
    conn: sqlite3.Connection,
    todo_id: str,
    *,
    assignee_username: str = "",
    assignee_role: str = "",
    actor: str = "用户",
) -> dict[str, Any]:
    _ensure_tables(conn)
    row = conn.execute("SELECT * FROM collaboration_todos WHERE todo_id = ?", (todo_id,)).fetchone()
    if row is None:
        raise ValueError(f"未找到待办 {todo_id}")
    uinfo = _lookup_user(conn, assignee_username)
    eff_uname = uinfo["username"] if uinfo else (assignee_username or "").strip()
    eff_name = uinfo["display_name"] if uinfo else eff_uname
    eff_role = (assignee_role or "").strip() or (uinfo["role"] if uinfo else "")
    ts = now_iso()
    conn.execute(
        """
        UPDATE collaboration_todos
        SET assignee_username = ?, assignee_name = ?, assignee_role = ?, updated_at = ?
        WHERE todo_id = ?
        """,
        (eff_uname, eff_name, eff_role, ts, todo_id),
    )
    if eff_uname or eff_role:
        emit_plan_change_notice(
            conn,
            event_type="待办转派",
            target_obj=str(row["target_id"] or todo_id),
            summary=f"待办已转派：{row['title']}",
            detail=f"转派人：{actor} -> 接收人：{eff_name or eff_role}",
            target_roles=[eff_role] if eff_role and not eff_uname else [],
            target_users=[eff_uname] if eff_uname else [],
            route="/workspace?tab=todos",
            creator=actor,
        )
    append_audit(
        conn,
        actor=actor,
        action_type="转派协同待办",
        target_obj=str(row["target_id"] or todo_id),
        before_val=str(row["assignee_name"] or ""),
        after_val=eff_name or eff_role,
        approval_status="已生效",
        notes=str(row["title"] or ""),
    )
    nxt = conn.execute("SELECT * FROM collaboration_todos WHERE todo_id = ?", (todo_id,)).fetchone()
    is_overdue, overdue_h = _compute_overdue(str(nxt["due_at"] or ""), str(nxt["status"]))
    return {**dict(nxt), "is_overdue": is_overdue, "overdue_hours": overdue_h}


def list_comments(
    conn: sqlite3.Connection,
    *,
    target_type: str = "",
    target_id: str = "",
    limit: int = 100,
) -> dict[str, Any]:
    from backend.app.db.adapter import safe_execute_optional

    clauses: list[str] = []
    params: list[Any] = []
    if target_type:
        clauses.append("target_type = ?")
        params.append(target_type.strip())
    if target_id:
        clauses.append("target_id = ?")
        params.append(target_id.strip())
    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    params.append(max(1, min(200, int(limit))))
    cur = safe_execute_optional(
        conn,
        f"""
        SELECT comment_id, target_type, target_id, author_username, author_name,
               body, mentions_json, attachment_name, attachment_note, is_pinned_decision, created_at
        FROM object_comments
        {where}
        ORDER BY is_pinned_decision DESC, created_at DESC
        LIMIT ?
        """,
        tuple(params),
    )
    rows = cur.fetchall() if cur is not None else []
    items: list[dict[str, Any]] = []
    for r in rows:
        try:
            mentions = json.loads(str(r["mentions_json"] or "[]"))
        except Exception as exc:
            _LOG.debug("parse mentions_json failed: %s", exc)
            mentions = []
        items.append({
            **dict(r),
            "mentions": mentions if isinstance(mentions, list) else [],
            "is_pinned_decision": bool(int(r["is_pinned_decision"] or 0)),
        })
    return {
        "items": items,
        "pinned_count": sum(1 for x in items if x["is_pinned_decision"]),
        "total": len(items),
    }


def create_comment(
    conn: sqlite3.Connection,
    *,
    target_type: str,
    target_id: str,
    author_username: str,
    author_name: str,
    body: str,
    attachment_name: str = "",
    attachment_note: str = "",
    is_pinned_decision: bool = False,
) -> dict[str, Any]:
    _ensure_tables(conn)
    clean_body = (body or "").strip()
    if not clean_body:
        raise ValueError("评论内容不能为空")
    t_type = (target_type or "exception").strip()
    t_id = (target_id or "GENERAL").strip()
    cid = f"CMT-{secrets.token_hex(4).upper()}"
    ts = now_iso()

    raw_mentions = list(dict.fromkeys(m.group(1) for m in _MENTION_RE.finditer(clean_body)))
    matched_users: list[dict[str, str]] = []
    for uname in raw_mentions:
        info = _lookup_user(conn, uname)
        if info:
            matched_users.append(info)

    conn.execute(
        """
        INSERT INTO object_comments
        (comment_id, target_type, target_id, author_username, author_name, body,
         mentions_json, attachment_name, attachment_note, is_pinned_decision, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            cid,
            t_type,
            t_id,
            author_username,
            author_name or author_username,
            clean_body,
            json.dumps([u["username"] for u in matched_users], ensure_ascii=False),
            (attachment_name or "").strip(),
            (attachment_note or "").strip(),
            1 if is_pinned_decision else 0,
            ts,
        ),
    )

    created_todos: list[str] = []
    for u in matched_users:
        td = create_todo(
            conn,
            title=f"@{u['username']} 请查阅 {t_type}({t_id})：{clean_body[:40]}",
            category="@提及协同",
            target_type=t_type,
            target_id=t_id,
            target_route="/workspace?tab=comments",
            assignee_username=u["username"],
            assignee_role=u["role"],
            priority="高" if is_pinned_decision else "中",
            due_at="",
            creator=author_name or author_username,
        )
        created_todos.append(str(td["todo_id"]))

    if is_pinned_decision:
        append_audit(
            conn,
            actor=author_name or author_username,
            action_type="拍板结论置顶",
            target_obj=t_id,
            before_val="",
            after_val=clean_body[:120],
            approval_status="已置顶",
            notes=f"type={t_type}, mentions={[u['username'] for u in matched_users]}",
        )
    else:
        append_audit(
            conn,
            actor=author_name or author_username,
            action_type="对象评论留痕",
            target_obj=t_id,
            before_val="",
            after_val=clean_body[:120],
            approval_status="已记录",
            notes=f"type={t_type}, attachment={attachment_name or '无'}",
        )

    return {
        "comment_id": cid,
        "target_type": t_type,
        "target_id": t_id,
        "author_username": author_username,
        "author_name": author_name or author_username,
        "body": clean_body,
        "mentions": [u["username"] for u in matched_users],
        "attachment_name": attachment_name,
        "attachment_note": attachment_note,
        "is_pinned_decision": bool(is_pinned_decision),
        "created_todo_ids": created_todos,
        "created_at": ts,
    }


def toggle_pin_comment(
    conn: sqlite3.Connection,
    comment_id: str,
    *,
    pinned: bool,
    actor: str = "管理层",
) -> dict[str, Any]:
    _ensure_tables(conn)
    row = conn.execute("SELECT * FROM object_comments WHERE comment_id = ?", (comment_id,)).fetchone()
    if row is None:
        raise ValueError(f"未找到评论 {comment_id}")
    conn.execute(
        "UPDATE object_comments SET is_pinned_decision = ? WHERE comment_id = ?",
        (1 if pinned else 0, comment_id),
    )
    append_audit(
        conn,
        actor=actor,
        action_type="拍板结论置顶" if pinned else "取消拍板置顶",
        target_obj=str(row["target_id"] or comment_id),
        before_val=str(bool(int(row["is_pinned_decision"] or 0))),
        after_val=str(bool(pinned)),
        approval_status="已生效",
        notes=str(row["body"] or "")[:80],
    )
    return {"comment_id": comment_id, "is_pinned_decision": bool(pinned)}


def delegate_or_urge_change_request(
    conn: sqlite3.Connection,
    cr_no: str,
    *,
    mode: str,
    target_username: str = "",
    note: str = "",
    actor: str = "用户",
) -> dict[str, Any]:
    _ensure_tables(conn)
    row = conn.execute(
        "SELECT cr_no, scenario, status, actor FROM gov_change_requests WHERE cr_no = ?",
        (cr_no,),
    ).fetchone()
    if row is None:
        raise ValueError(f"未找到变更单 {cr_no}")
    if str(row["status"]) != "待审批":
        raise ValueError(f"变更单 {cr_no} 当前状态为「{row['status']}」，无需催办/转交")
    eff_mode = (mode or "urge").strip().lower()
    if eff_mode == "delegate":
        if not target_username.strip():
            raise ValueError("转交审批必须指定接收人账号")
        td = create_todo(
            conn,
            title=f"转交审批：{cr_no} {row['scenario']}",
            category="审批转交",
            target_type="change_request",
            target_id=cr_no,
            target_route="/workspace?tab=approvals",
            assignee_username=target_username.strip(),
            priority="高",
            creator=actor,
        )
        return {"cr_no": cr_no, "mode": "delegate", "todo_id": td["todo_id"], "target_username": target_username.strip()}
    ntc = emit_plan_change_notice(
        conn,
        event_type="审批催办",
        target_obj=cr_no,
        summary=f"催办审批单 {cr_no}：{row['scenario']}",
        detail=(note or f"{actor} 发起催办，请尽快前往统一审批中心处理。").strip(),
        target_roles=["管理层", "数据管理员"],
        route="/workspace?tab=approvals",
        creator=actor,
    )
    append_audit(
        conn,
        actor=actor,
        action_type="催办统一变更单",
        target_obj=cr_no,
        before_val="待审批",
        after_val="已发送催办通知",
        approval_status="待审批",
        notes=note or "催办提醒",
    )
    return {"cr_no": cr_no, "mode": "urge", "notice_id": ntc["notice_id"]}


_LOGIN_NOISE_TYPES = ("用户密码登录", "用户登录失败", "切换本地角色会话")


def query_audit_logs(
    conn: sqlite3.Connection,
    *,
    actor: str = "",
    action_type: str = "",
    target_obj: str = "",
    q: str = "",
    date_from: str = "",
    date_to: str = "",
    hide_login: bool = True,
    page: int = 1,
    page_size: int = 30,
) -> dict[str, Any]:
    clauses: list[str] = []
    params: list[Any] = []
    if actor.strip():
        clauses.append("actor LIKE ?")
        params.append(f"%{actor.strip()}%")
    if action_type.strip():
        clauses.append("action_type = ?")
        params.append(action_type.strip())
    if target_obj.strip():
        clauses.append("target_obj LIKE ?")
        params.append(f"%{target_obj.strip()}%")
    if q.strip():
        like = f"%{q.strip()}%"
        clauses.append("(actor LIKE ? OR action_type LIKE ? OR target_obj LIKE ? OR notes LIKE ? OR before_val LIKE ? OR after_val LIKE ?)")
        params.extend([like, like, like, like, like, like])
    if date_from.strip():
        clauses.append("substr(logged_at, 1, 10) >= ?")
        params.append(date_from.strip()[:10])
    if date_to.strip():
        clauses.append("substr(logged_at, 1, 10) <= ?")
        params.append(date_to.strip()[:10])

    hidden_login_count = 0
    if hide_login:
        placeholders = ",".join("?" for _ in _LOGIN_NOISE_TYPES)
        hidden_row = conn.execute(
            f"SELECT COUNT(*) AS c FROM audit_logs WHERE action_type IN ({placeholders})",
            _LOGIN_NOISE_TYPES,
        ).fetchone()
        hidden_login_count = int(hidden_row["c"] or 0) if hidden_row else 0
        clauses.append(f"action_type NOT IN ({placeholders})")
        params.extend(_LOGIN_NOISE_TYPES)

    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    total = int(conn.execute(f"SELECT COUNT(*) AS c FROM audit_logs{where}", tuple(params)).fetchone()["c"] or 0)
    ps = max(1, min(200, int(page_size)))
    pg = max(1, int(page))
    offset = (pg - 1) * ps
    rows = conn.execute(
        f"""
        SELECT id, logged_at, actor, action_type, target_obj, before_val, after_val, approval_status, notes
        FROM audit_logs
        {where}
        ORDER BY logged_at DESC, id DESC
        LIMIT ? OFFSET ?
        """,
        tuple(params) + (ps, offset),
    ).fetchall()
    actors = [
        str(r["actor"])
        for r in conn.execute("SELECT DISTINCT actor FROM audit_logs WHERE actor != '' ORDER BY actor LIMIT 80").fetchall()
    ]
    action_types = [
        str(r["action_type"])
        for r in conn.execute("SELECT DISTINCT action_type FROM audit_logs WHERE action_type != '' ORDER BY action_type LIMIT 80").fetchall()
    ]
    return {
        "items": [dict(r) for r in rows],
        "total": total,
        "page": pg,
        "page_size": ps,
        "hide_login": bool(hide_login),
        "hidden_login_count": hidden_login_count,
        "facets": {"actors": actors, "action_types": action_types},
    }


def export_audit_logs_csv(conn: sqlite3.Connection, **filters: Any) -> str:
    res = query_audit_logs(conn, page=1, page_size=200, **filters)
    buf = io.StringIO()
    buf.write("\ufeff")
    writer = csv.writer(buf)
    writer.writerow(["时间", "操作人", "动作类型", "对象", "变更前", "变更后", "审批状态", "备注"])
    for it in res["items"]:
        writer.writerow([
            it.get("logged_at", ""),
            it.get("actor", ""),
            it.get("action_type", ""),
            it.get("target_obj", ""),
            it.get("before_val", ""),
            it.get("after_val", ""),
            it.get("approval_status", ""),
            it.get("notes", ""),
        ])
    return buf.getvalue()


def get_object_audit_timeline(conn: sqlite3.Connection, target_obj: str) -> dict[str, Any]:
    key = (target_obj or "").strip()
    if not key:
        return {"target_obj": "", "items": []}
    rows = conn.execute(
        """
        SELECT id, logged_at, actor, action_type, target_obj, before_val, after_val, approval_status, notes
        FROM audit_logs
        WHERE target_obj LIKE ?
        ORDER BY logged_at DESC, id DESC
        LIMIT 80
        """,
        (f"%{key}%",),
    ).fetchall()
    return {"target_obj": key, "items": [dict(r) for r in rows]}
