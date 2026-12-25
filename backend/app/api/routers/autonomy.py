"""分级自治策略、红/黄/绿三区态势与计划分支（Plan Branch）路由。"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel

from backend.app.api.auth_guard import ROLE_ADMIN, ROLE_ALL_OPERATORS, require_roles
from backend.app.api.deps import err, ok
from backend.app.db.connection import db_session
from backend.app.services import autonomy_and_docs

router = APIRouter()


class AutonomyPolicyReq(BaseModel):
    autonomy_mode: str | None = None
    auto_clean_low_risk: bool | None = None
    max_demand_total_delta_pct: float | None = None
    max_aps_ot_cost_increase: float | None = None
    auto_adopt_clean_factors: bool | None = None
    auto_merge_delay_minutes: int | None = None
    auto_merge_clock_mode: str | None = None
    auto_merge_work_start: str | None = None
    auto_merge_work_end: str | None = None
    auto_merge_risk_ceiling: str | None = None
    revert_window_hours: int | None = None
    max_auto_merges_per_day: int | None = None
    trust_window_days: int | None = None
    trust_min_samples: int | None = None
    trust_adoption_threshold: float | None = None
    actor: str = "管理员"


class AutonomyRuleReq(BaseModel):
    max_demand_delta_pct: float | None = None
    max_ot_cost_increase: float | None = None
    max_inventory_value_delta: float | None = None
    max_waste_cost_delta: float | None = None
    owner_role: str | None = None
    delegate_role: str | None = None
    enabled: bool | None = None
    actor: str = "管理员"


class BranchComputeReq(BaseModel):
    kind: str
    payload: dict[str, Any] = {}
    parent_branch_id: str = "main"
    source: str = "planner"
    owner_role: str | None = None
    precision: str = "fast"
    title: str | None = None
    trigger_reason: str = ""
    actor: str = "计划主管"


class BranchForkReq(BaseModel):
    patch_payload: dict[str, Any] = {}
    precision: str = "fast"
    actor: str = "计划主管"


class BranchMergeReq(BaseModel):
    expected_base_version_id: str | None = None
    chosen_option: str = ""
    actor: str = "计划主管"


class BranchRejectReq(BaseModel):
    reason: str = ""
    actor: str = "计划主管"


class BranchPauseReq(BaseModel):
    paused: bool = True
    actor: str = "计划主管"


class OutcomeRateReq(BaseModel):
    rating: str = "符合预期"
    note: str = ""
    actor: str = "计划主管"


@router.get("/autonomy/policy")
def get_autonomy_policy_api() -> dict[str, Any]:
    with db_session() as conn:
        return ok(autonomy_and_docs.get_autonomy_policy(conn))


@router.put("/autonomy/policy")
def update_autonomy_policy_api(
    body: AutonomyPolicyReq,
    _user: dict[str, Any] = Depends(require_roles(*ROLE_ADMIN)),
) -> dict[str, Any]:
    with db_session() as conn:
        return ok(
            autonomy_and_docs.update_autonomy_policy(
                conn,
                autonomy_mode=body.autonomy_mode,
                auto_clean_low_risk=body.auto_clean_low_risk,
                max_demand_total_delta_pct=body.max_demand_total_delta_pct,
                max_aps_ot_cost_increase=body.max_aps_ot_cost_increase,
                auto_adopt_clean_factors=body.auto_adopt_clean_factors,
                auto_merge_delay_minutes=body.auto_merge_delay_minutes,
                auto_merge_clock_mode=body.auto_merge_clock_mode,
                auto_merge_work_start=body.auto_merge_work_start,
                auto_merge_work_end=body.auto_merge_work_end,
                auto_merge_risk_ceiling=body.auto_merge_risk_ceiling,
                revert_window_hours=body.revert_window_hours,
                max_auto_merges_per_day=body.max_auto_merges_per_day,
                trust_window_days=body.trust_window_days,
                trust_min_samples=body.trust_min_samples,
                trust_adoption_threshold=body.trust_adoption_threshold,
                actor=body.actor,
            )
        )


@router.get("/autonomy/rules")
def list_autonomy_rules_api() -> dict[str, Any]:
    with db_session() as conn:
        return ok({"items": autonomy_and_docs.list_autonomy_rules(conn)})


@router.put("/autonomy/rules/{decision_type}")
def update_autonomy_rule_api(
    decision_type: str,
    body: AutonomyRuleReq,
    _user: dict[str, Any] = Depends(require_roles(*ROLE_ADMIN)),
) -> Any:
    try:
        with db_session() as conn:
            return ok(
                autonomy_and_docs.update_autonomy_rule(
                    conn,
                    decision_type,
                    max_demand_delta_pct=body.max_demand_delta_pct,
                    max_ot_cost_increase=body.max_ot_cost_increase,
                    max_inventory_value_delta=body.max_inventory_value_delta,
                    max_waste_cost_delta=body.max_waste_cost_delta,
                    owner_role=body.owner_role,
                    delegate_role=body.delegate_role,
                    enabled=body.enabled,
                    actor=body.actor,
                )
            )
    except ValueError as exc:
        return err("AUTONOMY_RULE_ERROR", str(exc), 422)


@router.get("/autonomy/trust")
def get_autonomy_trust_api() -> dict[str, Any]:
    from backend.app.services import plan_branch

    with db_session() as conn:
        return ok(plan_branch.get_trust_summary(conn))


@router.get("/autonomy/zone-summary")
def get_autonomy_zone_summary_api(
    factory: str = Query(default="all"),
    days: int = Query(default=7, ge=1, le=30),
) -> dict[str, Any]:
    with db_session() as conn:
        return ok(autonomy_and_docs.get_autonomy_zone_summary(conn, factory=factory, days=days))


@router.post("/autonomy/run-green-sweep")
def run_green_zone_sweep_api(
    body: dict[str, Any] | None = None,
    _user: dict[str, Any] = Depends(require_roles(*ROLE_ALL_OPERATORS)),
) -> Any:
    p = body or {}
    with db_session() as conn:
        return ok(
            autonomy_and_docs.run_green_zone_auto_sweep(
                conn,
                factory=str(p.get("factory") or "all"),
                actor=str(p.get("actor") or _user.get("display_name") or "分级自治引擎"),
            )
        )


@router.post("/autonomy/outcomes/{outcome_id}/rate")
def rate_outcome_api(
    outcome_id: str,
    body: OutcomeRateReq,
    _user: dict[str, Any] = Depends(require_roles(*ROLE_ALL_OPERATORS)),
) -> Any:
    from backend.app.services import plan_branch

    try:
        with db_session() as conn:
            return ok(plan_branch.rate_decision_outcome(conn, outcome_id, rating=body.rating, note=body.note, actor=body.actor))
    except ValueError as exc:
        return err("OUTCOME_RATE_ERROR", str(exc), 404)


@router.get("/plan-branches")
def list_plan_branches_api(
    status: str = Query(default="all"),
    owner_role: str = Query(default="all"),
    limit: int = Query(default=30, ge=1, le=200),
) -> dict[str, Any]:
    from backend.app.services import plan_branch

    with db_session() as conn:
        return ok({"items": plan_branch.list_branches(conn, status=status, owner_role=owner_role, limit=limit)})


@router.get("/plan-branches/badge")
def plan_branches_badge_api(owner_role: str = Query(default="all")) -> dict[str, Any]:
    from backend.app.services import plan_branch

    with db_session() as conn:
        return ok(plan_branch.get_pending_badge_count(conn, owner_role=owner_role))


@router.get("/plan-branches/reverse-capacity-options")
def reverse_capacity_options_api(
    factory: str = Query(default="all"),
    demand_scale_pct: float = Query(default=0.0, ge=-80.0, le=200.0),
) -> dict[str, Any]:
    from backend.app.services import plan_branch

    with db_session() as conn:
        return ok(plan_branch.build_reverse_capacity_options(conn, factory=factory, demand_scale_pct=demand_scale_pct))


@router.post("/plan-branches/compute")
def compute_plan_branch_api(
    body: BranchComputeReq,
    _user: dict[str, Any] = Depends(require_roles(*ROLE_ALL_OPERATORS)),
) -> Any:
    from backend.app.services import plan_branch

    try:
        with db_session() as conn:
            br = plan_branch.create_and_compute(
                conn,
                kind=body.kind,
                payload=body.payload,
                parent_branch_id=body.parent_branch_id,
                source=body.source,
                owner_role=body.owner_role,
                actor=body.actor,
                precision=body.precision,
                title=body.title,
                trigger_reason=body.trigger_reason,
            )
            return ok(br)
    except ValueError as exc:
        return err("BRANCH_COMPUTE_ERROR", str(exc), 422)


@router.post("/plan-branches/{branch_id}/fork")
def fork_plan_branch_api(
    branch_id: str,
    body: BranchForkReq,
    _user: dict[str, Any] = Depends(require_roles(*ROLE_ALL_OPERATORS)),
) -> Any:
    from backend.app.services import plan_branch

    try:
        with db_session() as conn:
            return ok(
                plan_branch.fork_branch(
                    conn,
                    branch_id,
                    body.patch_payload,
                    actor=body.actor,
                    precision=body.precision,
                )
            )
    except ValueError as exc:
        return err("BRANCH_FORK_ERROR", str(exc), 422)


@router.get("/plan-branches/{branch_id}")
def get_plan_branch_api(branch_id: str) -> Any:
    from backend.app.services import plan_branch

    with db_session() as conn:
        br = plan_branch.get_branch(conn, branch_id)
        if not br:
            return err("BRANCH_NOT_FOUND", f"未找到计划分支：{branch_id}", 404)
        return ok(br)


@router.post("/plan-branches/{branch_id}/merge")
def merge_plan_branch_api(
    branch_id: str,
    body: BranchMergeReq,
    _user: dict[str, Any] = Depends(require_roles(*ROLE_ALL_OPERATORS)),
) -> Any:
    from backend.app.services import plan_branch

    try:
        with db_session() as conn:
            return ok(
                plan_branch.merge_branch(
                    conn,
                    branch_id,
                    expected_base_version_id=body.expected_base_version_id,
                    chosen_option=body.chosen_option,
                    actor=body.actor,
                    auto=False,
                )
            )
    except plan_branch.BranchConflictError as exc:
        return err("BRANCH_CONFLICT", str(exc), 409)
    except ValueError as exc:
        return err("BRANCH_MERGE_ERROR", str(exc), 422)


@router.post("/plan-branches/{branch_id}/reject")
def reject_plan_branch_api(
    branch_id: str,
    body: BranchRejectReq,
    _user: dict[str, Any] = Depends(require_roles(*ROLE_ALL_OPERATORS)),
) -> Any:
    from backend.app.services import plan_branch

    try:
        with db_session() as conn:
            return ok(plan_branch.reject_branch(conn, branch_id, reason=body.reason, actor=body.actor))
    except ValueError as exc:
        return err("BRANCH_REJECT_ERROR", str(exc), 422)


@router.post("/plan-branches/{branch_id}/revert")
def revert_plan_branch_api(
    branch_id: str,
    body: BranchRejectReq,
    _user: dict[str, Any] = Depends(require_roles(*ROLE_ALL_OPERATORS)),
) -> Any:
    from backend.app.services import plan_branch

    try:
        with db_session() as conn:
            return ok(plan_branch.revert_branch(conn, branch_id, actor=body.actor))
    except ValueError as exc:
        return err("BRANCH_REVERT_ERROR", str(exc), 422)


@router.post("/plan-branches/{branch_id}/pause-auto-merge")
def pause_plan_branch_auto_merge_api(
    branch_id: str,
    body: BranchPauseReq,
    _user: dict[str, Any] = Depends(require_roles(*ROLE_ALL_OPERATORS)),
) -> Any:
    from backend.app.services import plan_branch

    try:
        with db_session() as conn:
            return ok(plan_branch.pause_branch_auto_merge(conn, branch_id, paused=body.paused, actor=body.actor))
    except ValueError as exc:
        return err("BRANCH_PAUSE_ERROR", str(exc), 422)
