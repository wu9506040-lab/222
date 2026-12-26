"""数据治理中心、ERP/MES 连接器与上线影子运行路由。"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, Depends, Query
from pydantic import BaseModel, Field

from backend.app.api.auth_guard import (
    ROLE_ALL_OPERATORS,
    ROLE_DATA_OR_DEMAND,
    ROLE_DATA_WRITE,
    require_authenticated,
    require_authenticated_in_production,
    require_roles,
)
from backend.app.api.deps import err, ok
from backend.app.api.routers._common import ConfigDecisionReq
from backend.app.db.connection import db_session
from backend.app.services import config_center, governance_center as governance_center_service

router = APIRouter()

class GovPolicyUpdateReq(BaseModel):
    policy_key: str
    value_num: float
    actor: str = "企业管理员"


class GovFlagUpdateReq(BaseModel):
    enabled: bool
    actor: str = "企业管理员"


class GovQuarantineResolveReq(BaseModel):
    action: str = Field(default="fix", pattern="^(fix|ignore)$")
    actor: str = "数据管理员"
    fields: dict[str, Any] | None = None


class GovChangeRequestReq(BaseModel):
    scenario: str = ""
    scope: str = ""
    kpi_preview: dict[str, Any] = Field(default_factory=dict)
    actor: str = "计划主管"
    note: str = ""
    cr_no: str | None = None
    kind: str = "policy"
    patch: dict[str, Any] | None = None
    payload: dict[str, Any] | None = None


@router.get("/governance/center", dependencies=[Depends(require_authenticated_in_production)])
def governance_center() -> dict[str, Any]:
    with db_session() as conn:
        return ok(governance_center_service.get_governance_center(conn))


@router.post("/governance/reconciliation/run")
def governance_reconciliation_run(
    _user: dict[str, Any] = Depends(require_roles(*ROLE_DATA_OR_DEMAND)),
) -> Any:
    with db_session() as conn:
        return ok(governance_center_service.run_reconciliation(conn, actor="数据管理员"))


@router.post("/governance/quarantine/{item_id}/resolve")
def governance_resolve_quarantine(
    item_id: str,
    body: GovQuarantineResolveReq,
    _user: dict[str, Any] = Depends(require_roles(*ROLE_DATA_WRITE)),
) -> Any:
    try:
        with db_session() as conn:
            if body.action == "fix" and body.fields:
                return ok(config_center.fix_quarantine_item(conn, item_id=item_id, fields=body.fields, actor=body.actor))
            return ok(governance_center_service.resolve_quarantine(conn, item_id, body.action, actor=body.actor))
    except ValueError as exc:
        return err("QUARANTINE_ERROR", str(exc), 422)


@router.put("/governance/policies")
def governance_update_policy(
    body: GovPolicyUpdateReq,
    _user: dict[str, Any] = Depends(require_roles(*ROLE_DATA_WRITE)),
) -> Any:
    try:
        with db_session() as conn:
            return ok(governance_center_service.update_policy(conn, body.policy_key, body.value_num, actor=body.actor))
    except ValueError as exc:
        return err("POLICY_ERROR", str(exc), 422)


@router.put("/governance/flags/{flag_key}")
def governance_set_flag(
    flag_key: str,
    body: GovFlagUpdateReq,
    _user: dict[str, Any] = Depends(require_roles(*ROLE_DATA_WRITE)),
) -> Any:
    try:
        with db_session() as conn:
            return ok(governance_center_service.set_flag(conn, flag_key, body.enabled, actor=body.actor))
    except ValueError as exc:
        return err("FLAG_ERROR", str(exc), 422)


@router.post("/governance/unit-conversions/{record_id}/replay")
def governance_replay_unit_conversion(
    record_id: str,
    _user: dict[str, Any] = Depends(require_roles(*ROLE_ALL_OPERATORS)),
) -> Any:
    try:
        with db_session() as conn:
            return ok(governance_center_service.replay_unit_conversion(conn, record_id, actor="运维工程师"))
    except ValueError as exc:
        return err("REPLAY_ERROR", str(exc), 422)


@router.get("/governance/change-requests")
def governance_change_requests(
    limit: int = Query(default=8, ge=1, le=50),
    _user: dict[str, Any] = Depends(require_authenticated),
) -> dict[str, Any]:
    with db_session() as conn:
        return ok(governance_center_service.get_change_requests(conn, limit=limit))


@router.get("/governance/change-requests/next", dependencies=[Depends(require_authenticated_in_production)])
def governance_next_change_request() -> dict[str, Any]:
    with db_session() as conn:
        return ok(governance_center_service.next_change_request_no(conn))


@router.post("/governance/change-requests")
def governance_create_change_request(
    body: GovChangeRequestReq,
    _user: dict[str, Any] = Depends(require_roles(*ROLE_ALL_OPERATORS)),
) -> Any:
    try:
        with db_session() as conn:
            return ok(
                governance_center_service.create_change_request(
                    conn,
                    scenario=body.scenario,
                    scope=body.scope,
                    kpi_preview=body.kpi_preview,
                    actor=body.actor,
                    note=body.note,
                    cr_no=body.cr_no,
                    kind=body.kind,
                    patch=body.patch,
                    payload=body.payload,
                )
            )
    except ValueError as exc:
        return err("CHANGE_REQUEST_ERROR", str(exc), 422)


@router.post("/governance/change-requests/{cr_no}/approve")
def governance_approve_change_request(cr_no: str, body: ConfigDecisionReq | None = None, _user: dict[str, Any] = Depends(require_roles("管理层", "数据管理员"))) -> Any:
    try:
        actor = (body.actor if body else "企业管理员") or "企业管理员"
        with db_session() as conn:
            return ok(config_center.approve_change_request(conn, cr_no, actor=actor))
    except ValueError as exc:
        return err("CHANGE_APPROVE_ERROR", str(exc), 422)


@router.post("/governance/change-requests/{cr_no}/reject")
def governance_reject_change_request(cr_no: str, body: ConfigDecisionReq | None = None, _user: dict[str, Any] = Depends(require_roles("管理层", "数据管理员"))) -> Any:
    try:
        actor = (body.actor if body else "企业管理员") or "企业管理员"
        reason = (body.reason if body else "") or ""
        with db_session() as conn:
            return ok(config_center.reject_change_request(conn, cr_no, actor=actor, reason=reason))
    except ValueError as exc:
        return err("CHANGE_REJECT_ERROR", str(exc), 422)


@router.get("/connectors/dashboard")
def api_v127_connectors_dashboard(
    _user: dict[str, Any] = Depends(require_authenticated),
) -> dict[str, Any]:
    from backend.app.services import connectors as conn_svc
    with db_session() as conn:
        return ok(conn_svc.get_connectors_dashboard(conn))


@router.post("/connectors/outbox/dispatch")
def api_v127_connectors_outbox_dispatch(
    payload: dict[str, Any] | None = None,
    _user: dict[str, Any] = Depends(require_roles(*ROLE_DATA_WRITE)),
) -> dict[str, Any]:
    from backend.app.services import connectors as conn_svc
    body = payload or {}
    with db_session() as conn:
        return ok(
            conn_svc.dispatch_outbox_sandbox(
                conn,
                sandbox_mode=bool(body.get("sandbox_mode", True)),
                limit=int(body.get("limit") or 10),
            )
        )


@router.post("/connectors/outbox/{outbox_id}/replay")
def api_v127_connectors_outbox_replay(
    outbox_id: str,
    user: dict[str, Any] = Depends(require_roles(*ROLE_DATA_WRITE)),
) -> Any:
    from backend.app.services import connectors as conn_svc
    try:
        with db_session() as conn:
            return ok(
                conn_svc.replay_outbox_item(
                    conn,
                    outbox_id=outbox_id,
                    actor=str(user.get("display_name") or "系统管理员"),
                )
            )
    except ValueError as exc:
        return err("OUTBOX_REPLAY_ERROR", str(exc), 404)


@router.get("/rollout/templates")
def api_v136_rollout_templates() -> Any:
    from backend.app.services import enterprise_rollout as ro_svc
    return ok({"templates": ro_svc.list_master_data_templates()})


@router.get("/rollout/templates/{template_key}/download")
def api_v136_rollout_template_download(template_key: str) -> Any:
    from fastapi.responses import Response
    from backend.app.services import enterprise_rollout as ro_svc
    try:
        filename, csv_content = ro_svc.render_template_csv(template_key)
        return Response(
            content=csv_content.encode("utf-8"),
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )
    except ValueError as exc:
        return err("TEMPLATE_NOT_FOUND", str(exc), 404)


@router.post("/rollout/validate-csv")
def api_v136_rollout_validate_csv(
    body: dict[str, Any] = Body(...),
    _user: dict[str, Any] = Depends(require_roles(*ROLE_DATA_WRITE)),
) -> Any:
    from backend.app.services import enterprise_rollout as ro_svc
    try:
        with db_session() as conn:
            res = ro_svc.validate_master_data_csv(
                conn,
                template_key=str(body.get("template_key") or "skus"),
                csv_text=str(body.get("csv_text") or ""),
            )
            return ok(res)
    except ValueError as exc:
        return err("CSV_VALIDATE_ERROR", str(exc), 400)


@router.get("/rollout/shadow-run-report")
def api_v136_shadow_run_report() -> Any:
    from backend.app.services import enterprise_rollout as ro_svc
    with db_session() as conn:
        return ok(ro_svc.compute_shadow_run_report(conn))


@router.post("/rollout/shadow-run-snapshot")
def api_v136_shadow_run_snapshot(
    body: dict[str, Any] = Body(default={}),
    user: dict[str, Any] = Depends(require_roles(*ROLE_DATA_WRITE)),
) -> Any:
    from backend.app.services import enterprise_rollout as ro_svc
    with db_session() as conn:
        snap = ro_svc.save_shadow_run_snapshot(
            conn,
            actor=str(user.get("display_name") or "厂长"),
            note=str(body.get("note") or ""),
        )
        return ok({"snapshot": snap, "snapshots": ro_svc.list_shadow_run_snapshots(conn)})


@router.get("/rollout/outbox-status")
def api_v136_outbox_status() -> Any:
    from backend.app.services import enterprise_rollout as ro_svc
    with db_session() as conn:
        return ok(ro_svc.get_outbox_status(conn))


@router.post("/rollout/outbox/{outbox_id}/retry")
def api_v136_outbox_retry(
    outbox_id: str,
    user: dict[str, Any] = Depends(require_roles(*ROLE_DATA_WRITE)),
) -> Any:
    from backend.app.services import enterprise_rollout as ro_svc
    try:
        with db_session() as conn:
            res = ro_svc.retry_outbox_entry(
                conn,
                outbox_id=outbox_id,
                actor=str(user.get("display_name") or "系统管理员"),
            )
            return ok(res)
    except ValueError as exc:
        return err("OUTBOX_RETRY_ERROR", str(exc), 404)


@router.post("/rollout/outbox/test-idempotency")
def api_v136_outbox_test_idempotency(
    user: dict[str, Any] = Depends(require_roles(*ROLE_DATA_WRITE)),
) -> Any:
    from backend.app.services import enterprise_rollout as ro_svc
    with db_session() as conn:
        res = ro_svc.test_outbox_idempotency(
            conn,
            actor=str(user.get("display_name") or "系统管理员"),
        )
        return ok(res)
