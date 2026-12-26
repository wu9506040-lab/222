"""需求事件审批、需求编排工坊与 FVA 审计路由。"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field

from backend.app.api.auth_guard import (
    ROLE_DEMAND_WRITE,
    require_authenticated_in_production,
    require_roles,
)
from backend.app.api.deps import err, ok
from backend.app.api.routers._common import _ensure_plan_version_writable, ApsOperatorUpdateReq, ApsPlaybookSaveReq, ApsOrchestrateRunReq, ApsDraftReviewReq
from backend.app.db.connection import db_session
from backend.app.services import consensus, demand_orchestrator, events

router = APIRouter()

class EventDraftReq(BaseModel):
    sku_id: str
    reason: str
    start_week: str | None = None
    weeks: int = Field(default=4, ge=1, le=12)
    version: str | None = None


class EventSubmitReq(BaseModel):
    sku_id: str
    event_type: str = "促销"
    reason: str = ""
    weekly_deltas: list[dict[str, Any]]
    owner: str = "计划员"
    source: str = "AI建议"
    auto_adopt: bool = False
    ai_advice_id: str = ""


class EventDecisionReq(BaseModel):
    decision: str
    actor: str = "计划主管"
    notes: str = ""


class EventUpdateReq(BaseModel):
    event_type: str = ""
    reason: str = ""
    weekly_deltas: list[dict[str, Any]] | None = None
    actor: str = "需求计划员"
    auto_adopt: bool = True


@router.get("/demand/events")
def demand_events_list(
    sku_id: str | None = Query(default=None),
    status: str | None = Query(default=None),
    side: str = Query(default="demand"),
    factory: str = Query(default="all"),
) -> dict[str, Any]:
    with db_session() as conn:
        if side == "all":
            return ok(events.list_events(conn, sku_id=sku_id, status=status))
        return ok(consensus.list_demand_events(conn, sku_id=sku_id, status=status, factory=factory))


@router.post("/demand/events/draft")
def demand_event_draft(
    body: EventDraftReq,
    _user: dict[str, Any] = Depends(require_roles(*ROLE_DEMAND_WRITE)),
) -> Any:
    try:
        with db_session() as conn:
            return ok(
                events.draft_event_impact(
                    conn,
                    sku_id=body.sku_id,
                    reason=body.reason,
                    start_week=body.start_week,
                    weeks=body.weeks,
                    version=body.version,
                )
            )
    except ValueError as exc:
        return err("EVENT_DRAFT_ERROR", str(exc), 422)


@router.post("/demand/events")
def demand_event_submit(
    body: EventSubmitReq,
    _user: dict[str, Any] = Depends(require_roles(*ROLE_DEMAND_WRITE)),
) -> Any:
    try:
        with db_session() as conn:
            _ensure_plan_version_writable(conn, "demand")
            return ok(
                events.submit_event(
                    conn,
                    sku_id=body.sku_id,
                    event_type=body.event_type,
                    reason=body.reason,
                    weekly_deltas=body.weekly_deltas,
                    owner=body.owner,
                    source=body.source,
                    auto_adopt=body.auto_adopt,
                    ai_advice_id=body.ai_advice_id,
                )
            )
    except ValueError as exc:
        return err("EVENT_SUBMIT_ERROR", str(exc), 422)


@router.put("/demand/events/{event_id}")
def demand_event_update(
    event_id: str,
    body: EventUpdateReq,
    _user: dict[str, Any] = Depends(require_roles(*ROLE_DEMAND_WRITE)),
) -> Any:
    try:
        with db_session() as conn:
            _ensure_plan_version_writable(conn, "demand")
            return ok(
                events.update_event(
                    conn,
                    event_id=event_id,
                    event_type=body.event_type,
                    reason=body.reason,
                    weekly_deltas=body.weekly_deltas,
                    actor=body.actor,
                    auto_adopt=body.auto_adopt,
                )
            )
    except ValueError as exc:
        return err("EVENT_UPDATE_ERROR", str(exc), 422)


@router.delete("/demand/events/{event_id}")
def demand_event_cancel(
    event_id: str,
    actor: str = Query(default="需求计划员"),
    reason: str = Query(default=""),
    _user: dict[str, Any] = Depends(require_roles(*ROLE_DEMAND_WRITE)),
) -> Any:
    try:
        with db_session() as conn:
            _ensure_plan_version_writable(conn, "demand")
            return ok(events.cancel_event(conn, event_id=event_id, actor=actor, reason=reason))
    except ValueError as exc:
        return err("EVENT_CANCEL_ERROR", str(exc), 422)


@router.post("/demand/events/{event_id}/decision")
def demand_event_decision(
    event_id: str,
    body: EventDecisionReq,
    _user: dict[str, Any] = Depends(require_roles(*ROLE_DEMAND_WRITE)),
) -> Any:
    try:
        with db_session() as conn:
            _ensure_plan_version_writable(conn, "demand")
            return ok(
                events.decide_event(
                    conn,
                    event_id=event_id,
                    decision=body.decision,
                    actor=body.actor,
                    notes=body.notes,
                )
            )
    except ValueError as exc:
        return err("EVENT_DECISION_ERROR", str(exc), 422)


@router.get("/demand/orchestration/studio")
def demand_orchestration_studio(factory: str = Query(default="all")) -> dict[str, Any]:
    with db_session() as conn:
        return ok(demand_orchestrator.get_demand_studio(conn, factory=factory))


@router.put("/demand/orchestration/operators/{op_id}")
def demand_orchestration_update_operator(
    op_id: str,
    body: ApsOperatorUpdateReq,
    _user: dict[str, Any] = Depends(require_roles(*ROLE_DEMAND_WRITE)),
) -> Any:
    try:
        with db_session() as conn:
            return ok(
                demand_orchestrator.update_demand_operator(
                    conn,
                    op_id=op_id,
                    is_enabled=body.is_enabled,
                    seq_order=body.seq_order,
                    params=body.params,
                    actor=body.actor,
                )
            )
    except ValueError as exc:
        return err("DEMAND_OPERATOR_ERROR", str(exc), 422)


@router.post("/demand/orchestration/playbooks")
def demand_orchestration_save_playbook(
    body: ApsPlaybookSaveReq,
    _user: dict[str, Any] = Depends(require_roles(*ROLE_DEMAND_WRITE)),
) -> Any:
    try:
        with db_session() as conn:
            return ok(
                demand_orchestrator.save_demand_playbook(
                    conn,
                    name=body.name,
                    description=body.description,
                    operator_overrides=body.operator_overrides,
                    actor=body.actor,
                )
            )
    except ValueError as exc:
        return err("DEMAND_PLAYBOOK_ERROR", str(exc), 422)


@router.post("/demand/orchestration/run")
def demand_orchestration_run(
    body: ApsOrchestrateRunReq,
    _user: dict[str, Any] = Depends(require_roles(*ROLE_DEMAND_WRITE)),
) -> Any:
    try:
        with db_session() as conn:
            return ok(
                demand_orchestrator.run_ai_demand_orchestration(
                    conn,
                    playbook_id=body.playbook_id,
                    user_intent=body.user_intent,
                    factory=body.factory,
                    actor=body.actor,
                )
            )
    except ValueError as exc:
        return err("DEMAND_ORCHESTRATE_ERROR", str(exc), 422)


@router.post("/demand/orchestration/drafts/{draft_id}/review")
def demand_orchestration_review_draft(
    draft_id: str,
    body: ApsDraftReviewReq,
    _user: dict[str, Any] = Depends(require_roles("管理层", "需求计划员")),
) -> Any:
    try:
        with db_session() as conn:
            return ok(
                demand_orchestrator.review_demand_draft(
                    conn,
                    draft_id=draft_id,
                    decision=body.decision,
                    feedback_text=body.feedback_text,
                    save_as_kb_rule=body.save_as_kb_rule,
                    reorchestrate=body.reorchestrate,
                    actor=body.actor,
                )
            )
    except ValueError as exc:
        return err("DEMAND_DRAFT_REVIEW_ERROR", str(exc), 422)


@router.get("/demand/fva-audit", dependencies=[Depends(require_authenticated_in_production)])
def api_v127_fva_audit(factory: str = Query(default="all")) -> dict[str, Any]:
    from backend.app.services import fva_audit as fva_svc
    with db_session() as conn:
        return ok(fva_svc.get_fva_audit_report(conn, factory=factory))


class FvaAdoptAiReq(BaseModel):
    sku_id: str
    actor: str = "需求计划主管"


@router.post("/demand/fva-adopt-ai")
def api_v1415_fva_adopt_ai(
    body: FvaAdoptAiReq,
    user: dict[str, Any] = Depends(require_roles(*ROLE_DEMAND_WRITE)),
) -> dict[str, Any]:
    from backend.app.services import fva_audit as fva_svc

    try:
        actor = str(user.get("display_name") or body.actor or "需求计划主管")
        with db_session() as conn:
            return ok(fva_svc.adopt_ai_for_sku(conn, sku_id=body.sku_id, actor=actor))
    except ValueError as exc:
        return err("FVA_ADOPT_AI_ERROR", str(exc), 422)
