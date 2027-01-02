"""SCM v2 控制面 / 业务数据字典 / AI 经验规则 API（P1-3）。"""
from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, Body, Depends, Query
from pydantic import BaseModel, Field

from backend.app.api.auth_guard import (
    ROLE_DATA_OR_DEMAND,
    ROLE_DATA_WRITE,
    assert_tenant_access,
    require_roles,
    resolve_v2_read_user,
    trusted_actor_name,
)
from backend.app.api.deps import err, ok, warehouse_unavailable_response
from backend.app.db.connection import db_session
from backend.app.db.warehouse_client import WarehouseError
from backend.app.services import (
    v2_business_dictionary as dict_svc,
    v2_control_plane as cp_svc,
    v2_experience_rules as rule_svc,
)
from backend.app.services.v2_time import validate_iso_date

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/v2", tags=["v2-control-plane"])


def _check_date(value: str | None, field_name: str) -> None:
    try:
        validate_iso_date(value, field_name)
    except ValueError as exc:
        raise ValueError(str(exc)) from exc


class ControlPlaneVersionCreateReq(BaseModel):
    tenant_id: str
    config_domain: str
    payload_json: dict[str, Any]
    version_no: int | None = None
    effective_from: str | None = None
    status: str = "DRAFT"
    change_summary: str = ""
    actor: str = "planner"


class DictionaryDraftReq(BaseModel):
    tenant_id: str
    display_name_zh: str
    plain_explanation_zh: str
    formula_expression: str = ""
    formula_inputs_json: dict[str, Any] | None = None
    effective_from: str | None = None
    updated_by: str = "planner"
    date_to: str | None = None
    days: int = Field(default=30, ge=1, le=365)
    term_category: str | None = None


class ExperienceRuleCompileReq(BaseModel):
    raw_nl_text: str
    explicit_hard_escalation: bool = False
    factory_code: str | None = None
    customer_code: str | None = None


class ExperienceRuleCreateReq(BaseModel):
    tenant_id: str
    rule_code: str
    raw_nl_text: str
    title_zh: str | None = None
    constraint_strength: str = "SOFT"
    priority_weight: int | None = None
    scope_json: dict[str, Any] | None = None
    compiled_dsl_json: dict[str, Any] | None = None
    source_exception_id: str | None = None
    explicit_hard_escalation: bool = False
    created_by: str = "planner"
    factory_code: str | None = None
    customer_code: str | None = None


@router.get("/control-plane/versions")
def list_control_plane_versions(
    tenant_id: str = Query(...),
    config_domain: str | None = Query(default=None),
    status: str | None = Query(default=None),
    _user: dict[str, Any] | None = Depends(resolve_v2_read_user),
) -> dict[str, Any]:
    try:
        assert_tenant_access(_user, tenant_id)
        with db_session() as conn:
            return ok(cp_svc.list_control_plane_versions(conn, tenant_id, config_domain=config_domain, status=status))
    except (cp_svc.ControlPlaneError, ValueError) as exc:
        return err("CONTROL_PLANE_ERROR", str(exc), 422)


@router.get("/control-plane/active")
def get_active_control_plane(
    tenant_id: str = Query(...),
    config_domain: str = Query(...),
    effective_on: str | None = Query(default=None),
    _user: dict[str, Any] | None = Depends(resolve_v2_read_user),
) -> dict[str, Any]:
    try:
        assert_tenant_access(_user, tenant_id)
        _check_date(effective_on, "effective_on")
        with db_session() as conn:
            return ok(cp_svc.get_active_control_plane(conn, tenant_id, config_domain, effective_on=effective_on))
    except (cp_svc.ControlPlaneError, ValueError) as exc:
        return err("CONTROL_PLANE_ERROR", str(exc), 422)


@router.post("/control-plane/versions")
def create_control_plane_version(
    body: ControlPlaneVersionCreateReq,
    _user: dict[str, Any] = Depends(require_roles(*ROLE_DATA_WRITE)),
) -> Any:
    try:
        assert_tenant_access(_user, body.tenant_id)
        _check_date(body.effective_from, "effective_from")
        with db_session() as conn:
            row = cp_svc.create_control_plane_version(
                conn,
                body.tenant_id,
                body.config_domain,
                body.payload_json,
                version_no=body.version_no,
                effective_from=body.effective_from,
                status=body.status,
                change_summary=body.change_summary,
                created_by=trusted_actor_name(_user),
            )
            return ok(row)
    except cp_svc.ControlPlaneError as exc:
        return err("CONTROL_PLANE_ERROR", str(exc), 422)
    except ValueError as exc:
        return err("CONTROL_PLANE_ERROR", str(exc), 422)


@router.post("/control-plane/versions/{config_domain}/{version_no}/activate")
def activate_control_plane_version(
    config_domain: str,
    version_no: int,
    tenant_id: str = Query(...),
    _user: dict[str, Any] = Depends(require_roles(*ROLE_DATA_WRITE)),
) -> Any:
    try:
        assert_tenant_access(_user, tenant_id)
        with db_session() as conn:
            return ok(
                cp_svc.activate_control_plane_version(
                    conn, tenant_id, config_domain, version_no, approved_by=trusted_actor_name(_user)
                )
            )
    except cp_svc.ControlPlaneError as exc:
        return err("CONTROL_PLANE_ERROR", str(exc), 422)


@router.get("/control-plane/planning-mode")
def get_planning_mode(
    tenant_id: str = Query(...),
    item_code: str | None = Query(default=None),
    effective_on: str | None = Query(default=None),
    _user: dict[str, Any] | None = Depends(resolve_v2_read_user),
) -> dict[str, Any]:
    try:
        assert_tenant_access(_user, tenant_id)
        _check_date(effective_on, "effective_on")
        with db_session() as conn:
            return ok(cp_svc.get_planning_mode(conn, tenant_id, item_code=item_code, effective_on=effective_on))
    except (cp_svc.ControlPlaneError, ValueError) as exc:
        return err("CONTROL_PLANE_ERROR", str(exc), 422)


@router.get("/control-plane/constraints")
def get_constraints_5m1e(
    tenant_id: str = Query(...), effective_on: str | None = Query(default=None),
    _user: dict[str, Any] | None = Depends(resolve_v2_read_user),
) -> dict[str, Any]:
    try:
        assert_tenant_access(_user, tenant_id)
        _check_date(effective_on, "effective_on")
        with db_session() as conn:
            return ok(cp_svc.get_constraints_5m1e(conn, tenant_id, effective_on=effective_on))
    except (cp_svc.ControlPlaneError, ValueError) as exc:
        return err("CONTROL_PLANE_ERROR", str(exc), 422)


@router.get("/control-plane/lines")
def get_lines(
    tenant_id: str = Query(...), effective_on: str | None = Query(default=None),
    _user: dict[str, Any] | None = Depends(resolve_v2_read_user),
) -> dict[str, Any]:
    try:
        assert_tenant_access(_user, tenant_id)
        _check_date(effective_on, "effective_on")
        with db_session() as conn:
            return ok(cp_svc.get_lines(conn, tenant_id, effective_on=effective_on))
    except (cp_svc.ControlPlaneError, ValueError) as exc:
        return err("CONTROL_PLANE_ERROR", str(exc), 422)


@router.get("/control-plane/shifts")
def get_shifts(
    tenant_id: str = Query(...), effective_on: str | None = Query(default=None),
    _user: dict[str, Any] | None = Depends(resolve_v2_read_user),
) -> dict[str, Any]:
    try:
        assert_tenant_access(_user, tenant_id)
        _check_date(effective_on, "effective_on")
        with db_session() as conn:
            return ok(cp_svc.get_shifts_calendar(conn, tenant_id, effective_on=effective_on))
    except (cp_svc.ControlPlaneError, ValueError) as exc:
        return err("CONTROL_PLANE_ERROR", str(exc), 422)


# ───────────────────────── 业务数据字典（GS-07） ─────────────────────────

@router.get("/dictionary/preview-metrics")
def list_dictionary_preview_metrics(
    _user: dict[str, Any] | None = Depends(resolve_v2_read_user),
) -> dict[str, Any]:
    return ok({
        "supported_metrics": dict_svc.supported_preview_metrics(),
        "supported_term_codes": list(dict_svc.SUPPORTED_PREVIEW_METRICS),
    })


@router.get("/dictionary/terms")
def list_dictionary_terms(
    tenant_id: str = Query(...),
    term_code: str | None = Query(default=None),
    status: str | None = Query(default=None),
    _user: dict[str, Any] | None = Depends(resolve_v2_read_user),
) -> dict[str, Any]:
    try:
        assert_tenant_access(_user, tenant_id)
        with db_session() as conn:
            return ok(dict_svc.list_dictionary_terms(conn, tenant_id, term_code=term_code, status=status))
    except dict_svc.DictionaryError as exc:
        return err("DICTIONARY_ERROR", str(exc), 422)


@router.get("/dictionary/display")
def get_dictionary_display(
    tenant_id: str = Query(...),
    _user: dict[str, Any] | None = Depends(resolve_v2_read_user),
) -> dict[str, Any]:
    try:
        assert_tenant_access(_user, tenant_id)
        with db_session() as conn:
            return ok(dict_svc.get_effective_dictionary_for_display(conn, tenant_id))
    except dict_svc.DictionaryError as exc:
        return err("DICTIONARY_ERROR", str(exc), 422)


@router.get("/dictionary/terms/{term_code}")
def get_dictionary_term(
    term_code: str,
    tenant_id: str = Query(...),
    version_no: int | None = Query(default=None),
    effective_on: str | None = Query(default=None),
    _user: dict[str, Any] | None = Depends(resolve_v2_read_user),
) -> Any:
    try:
        assert_tenant_access(_user, tenant_id)
        _check_date(effective_on, "effective_on")
        with db_session() as conn:
            if version_no is not None:
                row = dict_svc.get_dictionary_term_version(conn, tenant_id, term_code, version_no)
            else:
                row = dict_svc.get_active_dictionary_term(conn, tenant_id, term_code, effective_on=effective_on)
            if not row:
                return err("DICTIONARY_NOT_FOUND", f"字典条目不存在: {term_code}", 404)
            return ok(row)
    except (dict_svc.DictionaryError, ValueError) as exc:
        return err("DICTIONARY_ERROR", str(exc), 422)


@router.get("/dictionary/terms/{term_code}/preview")
def preview_dictionary_formula(
    term_code: str,
    tenant_id: str = Query(...),
    candidate_formula_expression: str = Query(default=""),
    base_version_no: int | None = Query(default=None),
    candidate_version_no: int | None = Query(default=None),
    date_to: str | None = Query(default=None),
    days: int = Query(default=30, ge=1, le=365),
    _user: dict[str, Any] | None = Depends(resolve_v2_read_user),
) -> Any:
    try:
        assert_tenant_access(_user, tenant_id)
        _check_date(date_to, "date_to")
        with db_session() as conn:
            result = dict_svc.preview_formula_version_30d(
                conn,
                tenant_id,
                term_code,
                candidate_formula_expression,
                base_version_no=base_version_no,
                candidate_version_no=candidate_version_no,
                date_to=date_to,
                days=days,
                persist=False,
            )
            return ok(result)
    except WarehouseError as exc:
        logger.warning("dictionary preview warehouse unavailable: %s", exc)
        return warehouse_unavailable_response(exc)
    except (dict_svc.DictionaryError, ValueError) as exc:
        return err("DICTIONARY_PREVIEW_ERROR", str(exc), 422)


@router.post("/dictionary/terms/{term_code}/drafts")
def create_dictionary_draft(
    term_code: str,
    body: DictionaryDraftReq,
    _user: dict[str, Any] = Depends(require_roles(*ROLE_DATA_WRITE)),
) -> Any:
    try:
        assert_tenant_access(_user, body.tenant_id)
        _check_date(body.effective_from, "effective_from")
        _check_date(body.date_to, "date_to")
        with db_session() as conn:
            result = dict_svc.create_dictionary_draft_with_preview(
                conn,
                body.tenant_id,
                term_code,
                body.display_name_zh,
                body.plain_explanation_zh,
                body.formula_expression,
                formula_inputs_json=body.formula_inputs_json,
                effective_from=body.effective_from,
                updated_by=trusted_actor_name(_user),
                date_to=body.date_to,
                days=body.days,
                term_category=body.term_category,
            )
            return ok(result)
    except WarehouseError as exc:
        logger.warning("dictionary draft warehouse unavailable: %s", exc)
        return warehouse_unavailable_response(exc)
    except (dict_svc.DictionaryError, ValueError) as exc:
        return err("DICTIONARY_DRAFT_ERROR", str(exc), 422)


@router.post("/dictionary/terms/{term_code}/versions/{version_no}/activate")
def activate_dictionary_version(
    term_code: str,
    version_no: int,
    tenant_id: str = Query(...),
    _user: dict[str, Any] = Depends(require_roles(*ROLE_DATA_WRITE)),
) -> Any:
    try:
        assert_tenant_access(_user, tenant_id)
        with db_session() as conn:
            return ok(
                dict_svc.activate_dictionary_version(
                    conn, tenant_id, term_code, version_no, actor=trusted_actor_name(_user)
                )
            )
    except dict_svc.DictionaryError as exc:
        return err("DICTIONARY_ACTIVATE_ERROR", str(exc), 422)


# ───────────────────────── AI 经验规则（GS-06） ─────────────────────────

@router.get("/experience-rules")
def list_experience_rules(
    tenant_id: str = Query(...),
    status: str | None = Query(default=None),
    constraint_strength: str | None = Query(default=None),
    _user: dict[str, Any] | None = Depends(resolve_v2_read_user),
) -> dict[str, Any]:
    assert_tenant_access(_user, tenant_id)
    with db_session() as conn:
        return ok(
            rule_svc.list_experience_rules(
                conn, tenant_id, status=status, constraint_strength=constraint_strength
            )
        )


@router.get("/experience-rules/match")
def match_experience_rules(
    tenant_id: str = Query(...),
    factory_code: str | None = Query(default=None),
    customer_code: str | None = Query(default=None),
    line_code: str | None = Query(default=None),
    event_type: str | None = Query(default=None),
    _user: dict[str, Any] | None = Depends(resolve_v2_read_user),
) -> dict[str, Any]:
    assert_tenant_access(_user, tenant_id)
    with db_session() as conn:
        return ok(
            rule_svc.get_active_rules_for_context(
                conn,
                tenant_id,
                factory_code=factory_code,
                customer_code=customer_code,
                line_code=line_code,
                event_type=event_type,
            )
        )


@router.get("/experience-rules/{rule_code}")
def get_experience_rule(
    rule_code: str, tenant_id: str = Query(...),
    _user: dict[str, Any] | None = Depends(resolve_v2_read_user),
) -> Any:
    assert_tenant_access(_user, tenant_id)
    with db_session() as conn:
        row = rule_svc.get_experience_rule(conn, tenant_id, rule_code)
        if not row:
            return err("RULE_NOT_FOUND", f"经验规则不存在: {rule_code}", 404)
        return ok(row)


@router.post("/experience-rules/compile")
def compile_experience_rule(
    body: ExperienceRuleCompileReq,
    _user: dict[str, Any] = Depends(require_roles(*ROLE_DATA_OR_DEMAND)),
) -> Any:
    try:
        return ok(
            rule_svc.compile_experience_rule(
                body.raw_nl_text,
                explicit_hard_escalation=body.explicit_hard_escalation,
                factory_code=body.factory_code,
                customer_code=body.customer_code,
            )
        )
    except rule_svc.ExperienceRuleError as exc:
        return err("RULE_COMPILE_ERROR", str(exc), 422)


@router.post("/experience-rules")
def create_experience_rule(
    body: ExperienceRuleCreateReq,
    _user: dict[str, Any] = Depends(require_roles(*ROLE_DATA_OR_DEMAND)),
) -> Any:
    assert_tenant_access(_user, body.tenant_id)
    if body.constraint_strength == "HARD" and not body.explicit_hard_escalation:
        return err(
            "RULE_STRENGTH_GUARD",
            "ADR-04 默认经验规则必须为 SOFT；如确需 HARD 请显式设置 explicit_hard_escalation=true",
            422,
        )
    try:
        compiled = rule_svc.compile_experience_rule(
            body.raw_nl_text,
            explicit_hard_escalation=body.explicit_hard_escalation,
            factory_code=body.factory_code,
            customer_code=body.customer_code,
        )
        with db_session() as conn:
            row = rule_svc.create_experience_rule(
                conn,
                body.tenant_id,
                body.rule_code,
                title_zh=body.title_zh or compiled["title_zh"],
                raw_nl_text=body.raw_nl_text,
                constraint_strength=body.constraint_strength or compiled["constraint_strength"],
                priority_weight=body.priority_weight or compiled["priority_weight"],
                scope_json=body.scope_json or compiled["scope_json"],
                compiled_dsl_json=body.compiled_dsl_json or compiled["compiled_dsl_json"],
                source_exception_id=body.source_exception_id,
                created_by=trusted_actor_name(_user),
                run_conflict_check=True,
            )
            return ok(row)
    except rule_svc.ExperienceRuleError as exc:
        return err("RULE_CREATE_ERROR", str(exc), 422)


@router.post("/experience-rules/{rule_code}/conflict-check")
def check_experience_rule_conflict(
    rule_code: str,
    tenant_id: str = Query(...),
    _user: dict[str, Any] = Depends(require_roles(*ROLE_DATA_OR_DEMAND)),
) -> Any:
    try:
        assert_tenant_access(_user, tenant_id)
        with db_session() as conn:
            return ok(rule_svc.check_rule_conflict(conn, tenant_id, rule_code, persist=True))
    except rule_svc.ExperienceRuleError as exc:
        return err("RULE_CONFLICT_ERROR", str(exc), 422)


@router.post("/experience-rules/{rule_code}/activate")
def activate_experience_rule(
    rule_code: str,
    tenant_id: str = Query(...),
    _user: dict[str, Any] = Depends(require_roles(*ROLE_DATA_OR_DEMAND)),
) -> Any:
    try:
        assert_tenant_access(_user, tenant_id)
        with db_session() as conn:
            return ok(
                rule_svc.confirm_activate_rule(
                    conn, tenant_id, rule_code, approved_by=trusted_actor_name(_user)
                )
            )
    except rule_svc.ExperienceRuleError as exc:
        return err("RULE_ACTIVATE_ERROR", str(exc), 422)


@router.post("/experience-rules/{rule_code}/disable")
def disable_experience_rule(
    rule_code: str,
    tenant_id: str = Query(...),
    _user: dict[str, Any] = Depends(require_roles(*ROLE_DATA_OR_DEMAND)),
) -> Any:
    try:
        assert_tenant_access(_user, tenant_id)
        with db_session() as conn:
            return ok(
                rule_svc.disable_experience_rule(
                    conn, tenant_id, rule_code, actor=trusted_actor_name(_user)
                )
            )
    except rule_svc.ExperienceRuleError as exc:
        return err("RULE_DISABLE_ERROR", str(exc), 422)
