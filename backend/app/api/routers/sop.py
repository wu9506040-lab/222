"""S&OP 产销平衡、物料齐套、DRP、MPS 与库龄工作台路由。"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, Depends, Query
from pydantic import BaseModel, Field

from backend.app.api.auth_guard import (
    ROLE_SOP_WRITE,
    require_roles,
)
from backend.app.api.deps import err, ok
from backend.app.api.routers._common import _ensure_plan_version_writable, _call_with_supported_kwargs, _validate_date_range, _validate_factory, _validate_warehouse
from backend.app.db.connection import db_session
from backend.app.services import sop

router = APIRouter()

class ScenarioSelectReq(BaseModel):
    scenario_name: str
    actor: str = "计划员"


class AdviceAdoptReq(BaseModel):
    actor: str = "计划员"


class MpsCommitReq(BaseModel):
    selected_skus: list[str] | None = None
    version: str | None = None
    factory: str = "all"
    horizon_weeks: int = Field(default=1, ge=1, le=4)
    actor: str = "计划员"


class AlternateToggleReq(BaseModel):
    enabled: bool
    actor: str = "计划员"


class SafetyStockUpdateReq(BaseModel):
    sku_id: str
    warehouse_code: str
    safety_stock_qty: float | None = None
    target_days: float | None = None
    reason: str = ""
    factory: str = "all"
    actor: str = "库存计划员"
    effective_from: str = ""
    effective_to: str = ""
    auto_generate_wo: bool = False
    via_branch: bool = False


class SafetyStockBulkReq(BaseModel):
    scope_type: str = "sku"
    scope_value: str = ""
    target_days: float | None = None
    safety_stock_qty: float | None = None
    delta_pct: float | None = None
    effective_from: str = ""
    effective_to: str = ""
    reason: str = ""
    factory: str = "all"
    actor: str = "库存计划员"
    via_branch: bool = False


class DrpApproveReq(BaseModel):
    proposal_ids: list[str]
    factory: str = "all"
    actor: str = "库存计划员"
    note: str = ""


class MaterialSafetyOverrideReq(BaseModel):
    material_id: str
    relax_safety_pct: float = 0.0
    new_eta_date: str = ""
    reason: str = ""
    factory: str = "all"
    actor: str = "物控专员"


class SkuInventoryParamsReq(BaseModel):
    reorder_mode: str | None = None
    moq_qty: float | None = None
    max_stock_days: float | None = None
    transfer_floor_days: float | None = None
    actor: str = "库存计划员"


@router.get("/sop/overview")
def sop_overview(
    version: str | None = Query(default=None),
    factory: str = Query(default="all"),
    focus_month: str | None = Query(default=None),
) -> dict[str, Any]:
    from backend.app.services import metrics_registry

    with db_session() as conn:
        raw = sop.get_sop_overview(conn, version=version, factory=factory, focus_month=focus_month)
        payload = dict(raw) if isinstance(raw, dict) else {"data": raw}
        payload["meta"] = metrics_registry.build_response_meta(conn, version_id=version, trace_prefix="sop")
        return ok(payload)


@router.get("/sop/materials")
def sop_materials(
    version: str | None = Query(default=None),
    factory: str = Query(default="all"),
) -> dict[str, Any]:
    with db_session() as conn:
        return ok(sop.get_materials_and_kitting(conn, version=version, factory=factory))


@router.get("/sop/health")
def sop_health_v3(
    version: str | None = Query(default=None),
    factory: str = Query(default="all"),
    warehouse: str = Query(default="all"),
    category: str = Query(default="all"),
    single_warehouse: bool = Query(default=False),
    horizon_weeks: int = Query(default=8, ge=2, le=52),
    start_date: str | None = Query(default=None),
    end_date: str | None = Query(default=None),
) -> Any:
    if (bad := _validate_date_range(start_date, end_date)) is not None:
        return bad
    with db_session() as conn:
        if (bad_f := _validate_factory(conn, factory)) is not None:
            return bad_f
        if (bad_w := _validate_warehouse(conn, warehouse)) is not None:
            return bad_w
        return ok(
            _call_with_supported_kwargs(
                sop.get_inventory_health_v3,
                conn,
                version=version,
                factory=factory,
                warehouse=warehouse,
                category=category,
                single_warehouse=single_warehouse,
                horizon_weeks=horizon_weeks,
                start_date=start_date,
                end_date=end_date,
            )
        )


@router.get("/sop/materials-v3")
def sop_materials_v3(
    version: str | None = Query(default=None),
    factory: str = Query(default="all"),
) -> dict[str, Any]:
    with db_session() as conn:
        return ok(sop.get_materials_v3(conn, version=version, factory=factory))


@router.put("/sop/safety-stock")
def sop_update_safety_stock(
    body: SafetyStockUpdateReq,
    _user: dict[str, Any] = Depends(require_roles(*ROLE_SOP_WRITE)),
) -> Any:
    try:
        with db_session() as conn:
            if body.via_branch:
                from backend.app.services import plan_branch

                br = plan_branch.create_and_compute(
                    conn,
                    kind="safety_stock_change",
                    payload={
                        "sku_id": body.sku_id,
                        "warehouse_code": body.warehouse_code,
                        "safety_stock_qty": body.safety_stock_qty,
                        "target_days": body.target_days,
                        "reason": body.reason,
                        "factory": body.factory,
                        "effective_from": body.effective_from,
                        "effective_to": body.effective_to,
                        "auto_generate_wo": body.auto_generate_wo,
                    },
                    source="planner",
                    actor=body.actor,
                    precision="fast",
                )
                return ok({
                    "via_branch": True,
                    "main_untouched": True,
                    "branch_id": br["branch_id"],
                    "branch": br,
                    "impact": br["impact"],
                    "diff_summary": br["diff_summary"],
                })
            return ok(
                sop.update_warehouse_safety_stock(
                    conn,
                    sku_id=body.sku_id,
                    warehouse_code=body.warehouse_code,
                    safety_stock_qty=body.safety_stock_qty,
                    target_days=body.target_days,
                    reason=body.reason,
                    factory=body.factory,
                    actor=body.actor,
                    effective_from=body.effective_from,
                    effective_to=body.effective_to,
                    auto_generate_wo=body.auto_generate_wo,
                )
            )
    except ValueError as exc:
        return err("SAFETY_STOCK_UPDATE_ERROR", str(exc), 400)


@router.post("/sop/safety-stock/bulk")
def sop_bulk_update_safety_stock(
    body: SafetyStockBulkReq,
    _user: dict[str, Any] = Depends(require_roles(*ROLE_SOP_WRITE)),
) -> Any:
    try:
        with db_session() as conn:
            if body.via_branch:
                from backend.app.services import plan_branch

                br = plan_branch.create_and_compute(
                    conn,
                    kind="safety_stock_change",
                    payload={
                        "bulk": True,
                        "scope_type": body.scope_type,
                        "scope_value": body.scope_value,
                        "target_days": body.target_days,
                        "safety_stock_qty": body.safety_stock_qty,
                        "delta_pct": body.delta_pct,
                        "effective_from": body.effective_from,
                        "effective_to": body.effective_to,
                        "reason": body.reason,
                        "factory": body.factory,
                    },
                    source="planner",
                    actor=body.actor,
                    precision="fast",
                )
                return ok({
                    "via_branch": True,
                    "main_untouched": True,
                    "branch_id": br["branch_id"],
                    "branch": br,
                    "impact": br["impact"],
                    "diff_summary": br["diff_summary"],
                })
            return ok(
                sop.bulk_update_safety_stock(
                    conn,
                    scope_type=body.scope_type,
                    scope_value=body.scope_value,
                    target_days=body.target_days,
                    safety_stock_qty=body.safety_stock_qty,
                    delta_pct=body.delta_pct,
                    effective_from=body.effective_from,
                    effective_to=body.effective_to,
                    reason=body.reason,
                    factory=body.factory,
                    actor=body.actor,
                )
            )
    except ValueError as exc:
        return err("SAFETY_STOCK_BULK_ERROR", str(exc), 400)


@router.get("/safety-stock/model")
def get_safety_stock_model_api(
    factory: str = Query(default="all"),
    limit: int = Query(default=120, ge=10, le=500),
) -> dict[str, Any]:
    from backend.app.services import safety_stock_engine

    with db_session() as conn:
        return ok(safety_stock_engine.get_model_overview(conn, factory=factory, limit=limit))


@router.post("/safety-stock/recompute")
def recompute_safety_stock_model_api(
    body: dict[str, Any] | None = None,
    _user: dict[str, Any] = Depends(require_roles(*ROLE_SOP_WRITE)),
) -> dict[str, Any]:
    from backend.app.services import safety_stock_engine

    p = body or {}
    with db_session() as conn:
        return ok(
            safety_stock_engine.recompute_all(
                conn,
                factory=str(p.get("factory") or "all"),
                horizon_weeks=int(p.get("horizon_weeks") or 8),
                via_branch=bool(p.get("via_branch", False)),
                as_of=str(p.get("as_of") or "") or None,
                actor=str(p.get("actor") or _user.get("display_name") or "安全库存引擎"),
            )
        )


@router.get("/safety-stock/ddmrp-bands")
def get_safety_stock_ddmrp_bands_api(
    factory: str = Query(default="all"),
) -> dict[str, Any]:
    from backend.app.services import safety_stock_engine

    with db_session() as conn:
        bands = safety_stock_engine.get_sku_ddmrp_bands(conn, factory=factory)
        items = list(bands.values())
        return ok(
            {
                "factory": factory,
                "counts": {
                    "red": sum(1 for x in items if x["zone"] == "red"),
                    "yellow": sum(1 for x in items if x["zone"] == "yellow"),
                    "green": sum(1 for x in items if x["zone"] == "green"),
                    "total": len(items),
                },
                "items": items,
            }
        )


@router.get("/sop/drp/plan")
def sop_drp_plan(factory: str = Query(default="all")) -> dict[str, Any]:
    with db_session() as conn:
        return ok(sop.get_drp_plan(conn, factory=factory))


@router.post("/sop/drp/approve")
def sop_drp_approve(
    body: DrpApproveReq,
    _user: dict[str, Any] = Depends(require_roles(*ROLE_SOP_WRITE)),
) -> Any:
    try:
        with db_session() as conn:
            return ok(
                sop.approve_drp_proposals(
                    conn,
                    proposal_ids=body.proposal_ids,
                    actor=body.actor,
                    factory=body.factory,
                    note=body.note,
                )
            )
    except ValueError as exc:
        return err("DRP_APPROVE_ERROR", str(exc), 400)


@router.post("/sop/materials/safety-override")
def sop_override_material_safety(
    body: MaterialSafetyOverrideReq,
    _user: dict[str, Any] = Depends(require_roles(*ROLE_SOP_WRITE)),
) -> Any:
    try:
        with db_session() as conn:
            return ok(
                sop.override_material_safety_or_eta(
                    conn,
                    material_id=body.material_id,
                    relax_safety_pct=body.relax_safety_pct,
                    new_eta_date=body.new_eta_date,
                    reason=body.reason,
                    factory=body.factory,
                    actor=body.actor,
                )
            )
    except ValueError as exc:
        return err("MATERIAL_OVERRIDE_ERROR", str(exc), 400)


@router.post("/sop/alternates/{material_id}/toggle")
def sop_toggle_alternate(
    material_id: str,
    body: AlternateToggleReq,
    _user: dict[str, Any] = Depends(require_roles(*ROLE_SOP_WRITE)),
) -> Any:
    try:
        with db_session() as conn:
            return ok(sop.toggle_material_alternate(conn, material_id, enabled=body.enabled, actor=body.actor))
    except ValueError as exc:
        return err("ALTERNATE_NOT_FOUND", str(exc), 404)


@router.post("/sop/scenarios/select")
def sop_select_scenario(
    body: ScenarioSelectReq,
    _user: dict[str, Any] = Depends(require_roles(*ROLE_SOP_WRITE)),
) -> dict[str, Any]:
    with db_session() as conn:
        return ok(sop.select_sop_scenario(conn, body.scenario_name, actor=body.actor))


@router.post("/sop/advices/{advice_id}/adopt")
def sop_adopt_advice(
    advice_id: str,
    body: AdviceAdoptReq,
    _user: dict[str, Any] = Depends(require_roles(*ROLE_SOP_WRITE)),
) -> Any:
    try:
        with db_session() as conn:
            return ok(sop.adopt_sop_advice(conn, advice_id, actor=body.actor))
    except ValueError as exc:
        return err("SOP_ADVICE_NOT_FOUND", str(exc), 404)


@router.get("/sop/mps/preview")
def sop_mps_preview(
    version: str | None = Query(default=None),
    factory: str = Query(default="all"),
    horizon_weeks: int = Query(default=1, ge=1, le=4),
) -> dict[str, Any]:
    with db_session() as conn:
        return ok(sop.preview_mps_work_orders(conn, version=version, factory=factory, horizon_weeks=horizon_weeks))


@router.post("/sop/mps/commit")
def sop_mps_commit(
    body: MpsCommitReq,
    _user: dict[str, Any] = Depends(require_roles(*ROLE_SOP_WRITE)),
) -> Any:
    try:
        with db_session() as conn:
            return ok(
                sop.commit_mps_work_orders(
                    conn,
                    selected_skus=body.selected_skus,
                    version=body.version,
                    factory=body.factory,
                    horizon_weeks=body.horizon_weeks,
                    actor=body.actor,
                )
            )
    except ValueError as exc:
        return err("MPS_COMMIT_ERROR", str(exc), 422)


@router.get("/sop/expiry-clearance")
def api_sop_expiry_clearance(factory: str = "all") -> dict[str, Any]:
    from backend.app.services import shelf_life as shelf_life_svc

    with db_session() as conn:
        data = shelf_life_svc.build_expiry_clearance_board(conn, factory=factory)
    return ok(data)


@router.get("/sop/workbench")
def sop_inventory_workbench(
    category: str = Query(default="all"),
    search: str = Query(default=""),
    health: str = Query(default="all"),
    warehouse: str = Query(default="all"),
    factory: str = Query(default="all"),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
) -> dict[str, Any]:
    with db_session() as conn:
        return ok(
            sop.get_inventory_workbench(
                conn,
                category=category,
                search=search,
                health=health,
                warehouse=warehouse,
                factory=factory,
                page=page,
                page_size=page_size,
            )
        )


@router.get("/sop/workbench/sku/{sku_id}")
def sop_inventory_workbench_sku(sku_id: str) -> Any:
    try:
        with db_session() as conn:
            return ok(sop.get_sku_workbench_detail(conn, sku_id))
    except ValueError as exc:
        return err("SKU_NOT_FOUND", str(exc), 404)


@router.put("/sop/workbench/params/{sku_id}")
def sop_inventory_params_update(
    sku_id: str,
    body: SkuInventoryParamsReq,
    _user: dict[str, Any] = Depends(require_roles(*ROLE_SOP_WRITE)),
) -> Any:
    try:
        with db_session() as conn:
            return ok(
                sop.update_sku_inventory_params(
                    conn,
                    sku_id=sku_id,
                    reorder_mode=body.reorder_mode,
                    moq_qty=body.moq_qty,
                    max_stock_days=body.max_stock_days,
                    transfer_floor_days=body.transfer_floor_days,
                    actor=body.actor,
                )
            )
    except ValueError as exc:
        return err("INVENTORY_PARAMS_ERROR", str(exc), 422)


@router.get("/sop/drp/transit")
def get_drp_transit_orders_api(status: str = Query(default="all")) -> Any:
    with db_session() as conn:
        return ok(sop.list_drp_transit_orders(conn, status=status))


@router.post("/sop/drp/transit/{transit_id}/receive")
def post_drp_transit_receive_api(
    transit_id: str,
    body: dict[str, Any] | None = None,
    _user: dict[str, Any] = Depends(require_roles(*ROLE_SOP_WRITE)),
) -> Any:
    try:
        actor = str((body or {}).get("actor") or _user.get("display_name") or "收货仓管员")
        with db_session() as conn:
            return ok(sop.receive_drp_transit_order(conn, transit_id=transit_id, actor=actor))
    except ValueError as exc:
        return err("DRP_TRANSIT_RECEIVE_ERROR", str(exc), 422)


@router.post("/sop/shortage-auto-schedule")
def api_v142_sop_shortage_auto_schedule(
    body: dict[str, Any] = Body(default_factory=dict),
    user: dict[str, Any] = Depends(require_roles(*ROLE_SOP_WRITE)),
) -> Any:
    from backend.app.services import sop as sop_svc
    from backend.app.db.cache import bump_write_version

    try:
        with db_session() as conn:
            _ensure_plan_version_writable(conn, "aps")
            res = sop_svc.auto_schedule_shortage_replenishment(
                conn,
                sku_id=str(body["sku_id"]) if body.get("sku_id") else None,
                warehouse_code=str(body["warehouse_code"]) if body.get("warehouse_code") else None,
                top_n=int(body.get("top_n") or 5),
                actor=str(user.get("display_name") or "计划主管"),
                factory=str(body.get("factory") or "all"),
            )
            return ok(res)
    except ValueError as exc:
        return err("SHORTAGE_AUTO_SCHEDULE_ERROR", str(exc), 400)
    except Exception as exc:
        import logging
        logging.getLogger(__name__).exception("shortage_auto_schedule failed")
        return err("SHORTAGE_AUTO_SCHEDULE_ERROR", f"排产重算异常：{exc}", 500)
