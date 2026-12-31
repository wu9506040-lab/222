"""Wave 2B 协同与治理中台子路由：9角色权限矩阵、待办SLA、评论@提及、变更通知回执、审计筛选导出。"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query
from fastapi.responses import Response
from pydantic import BaseModel

from backend.app.api.auth_guard import (
    ROLE_ALL_AUTHENTICATED,
    ROLE_COLLAB_ALL,
    require_authenticated,
    require_roles,
    trusted_actor_name,
)
from backend.app.api.deps import err, ok, safe_content_disposition
from backend.app.db.connection import db_read_session, db_session
from backend.app.services import collaboration_hub

router = APIRouter()


class CreateTodoReq(BaseModel):
    title: str
    category: str = "异常处置"
    target_type: str = "exception"
    target_id: str = ""
    target_route: str = "/decisions"
    assignee_username: str = ""
    assignee_role: str = ""
    priority: str = "中"
    due_at: str = ""


class CompleteTodoReq(BaseModel):
    resolution_note: str = ""


class ReassignTodoReq(BaseModel):
    assignee_username: str = ""
    assignee_role: str = ""


class CreateCommentReq(BaseModel):
    target_type: str = "exception"
    target_id: str
    body: str
    attachment_name: str = ""
    attachment_note: str = ""
    is_pinned_decision: bool = False


class PinCommentReq(BaseModel):
    pinned: bool = True


class CreateNoticeReq(BaseModel):
    event_type: str = "排程变更"
    target_obj: str = ""
    summary: str
    detail: str = ""
    target_roles: list[str] = []
    target_users: list[str] = []
    route: str = "/aps"


class ApprovalActionReq(BaseModel):
    mode: str = "urge"
    target_username: str = ""
    note: str = ""


@router.get("/collab/rbac-matrix")
def collab_rbac_matrix_api(_user: dict[str, Any] = Depends(require_authenticated)) -> dict[str, Any]:
    return ok({"roles": collaboration_hub.get_rbac_matrix()})


@router.get("/collab/todos")
def collab_list_todos_api(
    scope: str = Query(default="mine"),
    status: str = Query(default=""),
    target_type: str = Query(default=""),
    target_id: str = Query(default=""),
    user: dict[str, Any] = Depends(require_authenticated),
) -> dict[str, Any]:
    with db_read_session() as conn:
        return ok(
            collaboration_hub.list_todos(
                conn,
                username=str(user.get("username") or ""),
                role=str(user.get("role") or ""),
                scope=scope,
                status=status,
                target_type=target_type,
                target_id=target_id,
            )
        )


@router.post("/collab/todos")
def collab_create_todo_api(
    body: CreateTodoReq,
    user: dict[str, Any] = Depends(require_roles(*ROLE_COLLAB_ALL)),
) -> Any:
    try:
        with db_session() as conn:
            return ok(
                collaboration_hub.create_todo(
                    conn,
                    title=body.title,
                    category=body.category,
                    target_type=body.target_type,
                    target_id=body.target_id,
                    target_route=body.target_route,
                    assignee_username=body.assignee_username,
                    assignee_role=body.assignee_role,
                    priority=body.priority,
                    due_at=body.due_at,
                    creator=trusted_actor_name(user),
                )
            )
    except ValueError as exc:
        return err("TODO_CREATE_ERROR", str(exc), 422)


@router.post("/collab/todos/{todo_id}/claim")
def collab_claim_todo_api(
    todo_id: str,
    user: dict[str, Any] = Depends(require_roles(*ROLE_COLLAB_ALL)),
) -> Any:
    try:
        with db_session() as conn:
            return ok(
                collaboration_hub.claim_todo(
                    conn,
                    todo_id,
                    username=str(user.get("username") or ""),
                    display_name=str(user.get("display_name") or user.get("username") or ""),
                    role=str(user.get("role") or ""),
                )
            )
    except ValueError as exc:
        return err("TODO_CLAIM_ERROR", str(exc), 422)


@router.post("/collab/todos/{todo_id}/complete")
def collab_complete_todo_api(
    todo_id: str,
    body: CompleteTodoReq,
    user: dict[str, Any] = Depends(require_roles(*ROLE_COLLAB_ALL)),
) -> Any:
    try:
        with db_session() as conn:
            return ok(
                collaboration_hub.complete_todo(
                    conn,
                    todo_id,
                    resolution_note=body.resolution_note,
                    actor=trusted_actor_name(user),
                )
            )
    except ValueError as exc:
        return err("TODO_COMPLETE_ERROR", str(exc), 422)


@router.post("/collab/todos/{todo_id}/reassign")
def collab_reassign_todo_api(
    todo_id: str,
    body: ReassignTodoReq,
    user: dict[str, Any] = Depends(require_roles(*ROLE_COLLAB_ALL)),
) -> Any:
    try:
        with db_session() as conn:
            return ok(
                collaboration_hub.reassign_todo(
                    conn,
                    todo_id,
                    assignee_username=body.assignee_username,
                    assignee_role=body.assignee_role,
                    actor=trusted_actor_name(user),
                )
            )
    except ValueError as exc:
        return err("TODO_REASSIGN_ERROR", str(exc), 422)


@router.get("/collab/comments")
def collab_list_comments_api(
    target_type: str = Query(default=""),
    target_id: str = Query(default=""),
    _user: dict[str, Any] = Depends(require_authenticated),
) -> dict[str, Any]:
    with db_read_session() as conn:
        return ok(collaboration_hub.list_comments(conn, target_type=target_type, target_id=target_id))


@router.post("/collab/comments")
def collab_create_comment_api(
    body: CreateCommentReq,
    user: dict[str, Any] = Depends(require_roles(*ROLE_COLLAB_ALL)),
) -> Any:
    try:
        with db_session() as conn:
            return ok(
                collaboration_hub.create_comment(
                    conn,
                    target_type=body.target_type,
                    target_id=body.target_id,
                    author_username=str(user.get("username") or ""),
                    author_name=str(user.get("display_name") or user.get("username") or ""),
                    body=body.body,
                    attachment_name=body.attachment_name,
                    attachment_note=body.attachment_note,
                    is_pinned_decision=body.is_pinned_decision,
                )
            )
    except ValueError as exc:
        return err("COMMENT_CREATE_ERROR", str(exc), 422)


@router.post("/collab/comments/{comment_id}/pin")
def collab_pin_comment_api(
    comment_id: str,
    body: PinCommentReq,
    user: dict[str, Any] = Depends(require_roles("管理层", "需求计划员", "排程主管", "数据管理员")),
) -> Any:
    try:
        with db_session() as conn:
            return ok(
                collaboration_hub.toggle_pin_comment(
                    conn,
                    comment_id,
                    pinned=body.pinned,
                    actor=trusted_actor_name(user),
                )
            )
    except ValueError as exc:
        return err("COMMENT_PIN_ERROR", str(exc), 422)


@router.get("/collab/notices")
def collab_list_notices_api(
    limit: int = Query(default=30, ge=1, le=100),
    user: dict[str, Any] = Depends(require_authenticated),
) -> dict[str, Any]:
    with db_read_session() as conn:
        return ok(
            collaboration_hub.list_plan_change_notices(
                conn,
                username=str(user.get("username") or ""),
                role=str(user.get("role") or ""),
                limit=limit,
            )
        )


@router.post("/collab/notices")
def collab_create_notice_api(
    body: CreateNoticeReq,
    user: dict[str, Any] = Depends(require_roles(*ROLE_COLLAB_ALL)),
) -> Any:
    try:
        with db_session() as conn:
            return ok(
                collaboration_hub.emit_plan_change_notice(
                    conn,
                    event_type=body.event_type,
                    target_obj=body.target_obj,
                    summary=body.summary,
                    detail=body.detail,
                    target_roles=body.target_roles,
                    target_users=body.target_users,
                    route=body.route,
                    creator=trusted_actor_name(user),
                )
            )
    except ValueError as exc:
        return err("NOTICE_CREATE_ERROR", str(exc), 422)


@router.post("/collab/notices/{notice_id}/ack")
def collab_ack_notice_api(
    notice_id: str,
    user: dict[str, Any] = Depends(require_roles(*ROLE_ALL_AUTHENTICATED)),
) -> Any:
    try:
        with db_session() as conn:
            return ok(
                collaboration_hub.ack_plan_change_notice(
                    conn,
                    notice_id,
                    username=str(user.get("username") or ""),
                    display_name=str(user.get("display_name") or user.get("username") or ""),
                )
            )
    except ValueError as exc:
        return err("NOTICE_ACK_ERROR", str(exc), 422)


@router.post("/collab/approvals/{cr_no}/action")
def collab_approval_action_api(
    cr_no: str,
    body: ApprovalActionReq,
    user: dict[str, Any] = Depends(require_roles("管理层", "数据管理员", "需求计划员", "排程主管")),
) -> Any:
    try:
        with db_session() as conn:
            return ok(
                collaboration_hub.delegate_or_urge_change_request(
                    conn,
                    cr_no,
                    mode=body.mode,
                    target_username=body.target_username,
                    note=body.note,
                    actor=trusted_actor_name(user),
                )
            )
    except ValueError as exc:
        return err("APPROVAL_ACTION_ERROR", str(exc), 422)


@router.get("/collab/audit-logs")
def collab_audit_logs_api(
    actor: str = Query(default=""),
    action_type: str = Query(default=""),
    target_obj: str = Query(default=""),
    q: str = Query(default=""),
    date_from: str = Query(default=""),
    date_to: str = Query(default=""),
    hide_login: bool = Query(default=True),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=30, ge=1, le=200),
    _user: dict[str, Any] = Depends(require_authenticated),
) -> dict[str, Any]:
    with db_read_session() as conn:
        return ok(
            collaboration_hub.query_audit_logs(
                conn,
                actor=actor,
                action_type=action_type,
                target_obj=target_obj,
                q=q,
                date_from=date_from,
                date_to=date_to,
                hide_login=hide_login,
                page=page,
                page_size=page_size,
            )
        )


@router.get("/collab/audit-logs/export")
def collab_audit_logs_export_api(
    actor: str = Query(default=""),
    action_type: str = Query(default=""),
    target_obj: str = Query(default=""),
    q: str = Query(default=""),
    date_from: str = Query(default=""),
    date_to: str = Query(default=""),
    hide_login: bool = Query(default=True),
    _user: dict[str, Any] = Depends(require_authenticated),
) -> Response:
    with db_read_session() as conn:
        csv_text = collaboration_hub.export_audit_logs_csv(
            conn,
            actor=actor,
            action_type=action_type,
            target_obj=target_obj,
            q=q,
            date_from=date_from,
            date_to=date_to,
            hide_login=hide_login,
        )
    return Response(
        content=csv_text.encode("utf-8"),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": safe_content_disposition("audit_logs.csv")},
    )


@router.get("/collab/audit-logs/timeline")
def collab_audit_timeline_api(
    target_obj: str = Query(default=""),
    _user: dict[str, Any] = Depends(require_authenticated),
) -> dict[str, Any]:
    with db_read_session() as conn:
        return ok(collaboration_hub.get_object_audit_timeline(conn, target_obj))
