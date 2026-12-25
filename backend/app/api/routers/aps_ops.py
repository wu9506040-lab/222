"""APS 产线产能、日历、停机、工单拖拽/拆分/合并与撤销路由。"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field

from backend.app.api.auth_guard import (
    ROLE_ALL_OPERATORS,
    ROLE_APS_WRITE,
    require_roles,
)
from backend.app.api.deps import err, ok
from backend.app.api.routers._common import _ensure_plan_version_writable
from backend.app.db.connection import db_session
from backend.app.services import aps

router = APIRouter()


class WorkOrderMoveReq(BaseModel):
    new_line_code: str | None = None
    new_due_date: str | None = None
    new_priority: str | None = None
    actor: str = "排程员"


class ApsCreateWorkOrderReq(BaseModel):
    is_new_sku: bool = False
    sku_id: str = ""
    new_sku_name: str = ""
    category: str = ""
    line_code: str = ""
    copy_from_sku_id: str = ""
    qty: float = Field(..., gt=0)
    due_date: str
    priority: str = "高"
    actor: str = "排程主管"


class ApsBatchMoveReq(BaseModel):
    mo_ids: list[str]
    new_line_code: str | None = None
    new_due_date: str | None = None
    new_priority: str | None = None
    actor: str = "排程主管"


class WoInterventionReq(BaseModel):
    action: str
    new_eta_date: str = ""
    donor_mo_id: str = ""
    material_id: str = ""
    split_qty: float = 0.0
    overtime_hours: int = 0
    reason: str = ""
    factory: str = "all"
    actor: str = "排程员"


class DragMoveWoReq(BaseModel):
    target_line_code: str
    target_start_date: str
    target_due_date: str | None = None
    target_start_hour: float | None = Field(default=None, ge=0.0, le=16.0)
    factory: str = "all"
    actor: str = "排程员"


class WoQtyLockReq(BaseModel):
    new_qty: float | None = Field(default=None, gt=0)
    is_locked: bool | None = None
    factory: str = "all"
    actor: str = "排程员"


class ManagedWoCreateReq(BaseModel):
    sku_id: str
    line_code: str = ""
    qty: float = Field(..., gt=0)
    due_date: str
    priority: str = "高"
    is_urgent_insert: bool = False
    pinned_start_date: str = ""
    factory: str = "all"
    actor: str = "排程员"


class WoSplitReq(BaseModel):
    split_qty: float = Field(..., gt=0)
    target_line_code: str = ""
    target_due_date: str = ""
    factory: str = "all"
    actor: str = "排程员"


class WoMergeReq(BaseModel):
    mo_ids: list[str]
    target_due_date: str = ""
    factory: str = "all"
    actor: str = "排程员"


class ShortageAllocReq(BaseModel):
    sku_id: str
    allocations: list[dict[str, Any]]
    factory: str = "all"
    actor: str = "排程员"


class ApsUndoReq(BaseModel):
    snapshot_id: str | None = None
    factory: str = "all"
    actor: str = "排程员"


class UnfreezeWoReq(BaseModel):
    reason: str


class SmartBatchingApplyReq(BaseModel):
    factory: str = "all"
    horizon_days: int = 14
    apply_absorptions: bool = True
    apply_splits: bool = True
    apply_campaigns: bool = True
    actor: str = "智能排程引擎"


@router.post("/aps/smart-batching/apply")
def aps_smart_batching_apply(
    body: SmartBatchingApplyReq,
    _user: dict[str, Any] = Depends(require_roles(*ROLE_APS_WRITE)),
) -> Any:
    from backend.app.services import aps_smart_batching

    try:
        with db_session() as conn:
            _ensure_plan_version_writable(conn)
            res = aps_smart_batching.apply_smart_batching(
                conn,
                factory=body.factory,
                horizon_days=body.horizon_days,
                apply_absorptions=body.apply_absorptions,
                apply_splits=body.apply_splits,
                apply_campaigns=body.apply_campaigns,
                actor=body.actor or str(_user.get("display_name") or "排程主管"),
            )
            res["overview"] = aps.get_aps_overview(conn, factory=body.factory, horizon_days=body.horizon_days)
            return ok(res)
    except ValueError as exc:
        return err("SMART_BATCHING_ERROR", str(exc), 422)
    factory: str = "all"
    horizon_days: int = Field(default=14, ge=3, le=60)
    actor: str = ""


class WoOverlapReq(BaseModel):
    overlap_ratio: float | None = None
    station_slot: int | None = None
    manual_override_note: str | None = None
    factory: str = "all"
    actor: str = "排程员"


class PartialDeliveryReq(BaseModel):
    first_batch_qty: float
    backorder_due_date: str
    reason: str = ""
    factory: str = "all"
    actor: str = "排程员"


@router.post("/aps/work-orders/{mo_id}/intervene")
def aps_intervene_work_order(
    mo_id: str,
    body: WoInterventionReq,
    _user: dict[str, Any] = Depends(require_roles(*ROLE_APS_WRITE)),
) -> Any:
    from backend.app.services import aps_closed_loop

    try:
        with db_session() as conn:
            _ensure_plan_version_writable(conn, "aps")
            return ok(
                aps_closed_loop.apply_wo_intervention(
                    conn,
                    mo_id=mo_id,
                    action=body.action,
                    new_eta_date=body.new_eta_date,
                    donor_mo_id=body.donor_mo_id,
                    material_id=body.material_id,
                    split_qty=body.split_qty,
                    overtime_hours=body.overtime_hours,
                    reason=body.reason,
                    factory=body.factory,
                    actor=body.actor,
                )
            )
    except ValueError as exc:
        return err("WO_INTERVENE_ERROR", str(exc), 422)


@router.post("/aps/orders/{mo_id}/unfreeze")
def aps_unfreeze_wo(
    mo_id: str,
    body: UnfreezeWoReq,
    user: dict[str, Any] = Depends(require_roles("管理层", "排程主管")),
) -> Any:
    from backend.app.services import aps_closed_loop

    try:
        with db_session() as conn:
            _ensure_plan_version_writable(conn, "aps")
            eff_actor = (body.actor or "").strip() or str(user.get("display_name") or "排程主管")
            return ok(
                aps_closed_loop.unfreeze_work_order(
                    conn,
                    mo_id=mo_id,
                    reason=body.reason,
                    factory=body.factory,
                    horizon_days=body.horizon_days,
                    actor=eff_actor,
                )
            )
    except ValueError as exc:
        return err("WO_UNFREEZE_REJECTED", str(exc), 422)


@router.post("/aps/work-orders/{mo_id}/drag-move")
def aps_drag_move_wo(
    mo_id: str,
    body: DragMoveWoReq,
    _user: dict[str, Any] = Depends(require_roles(*ROLE_APS_WRITE)),
) -> Any:
    from backend.app.services import aps_closed_loop

    try:
        with db_session() as conn:
            _ensure_plan_version_writable(conn, "aps")
            return ok(
                aps_closed_loop.drag_move_work_order(
                    conn,
                    mo_id=mo_id,
                    target_line_code=body.target_line_code,
                    target_start_date=body.target_start_date,
                    target_due_date=body.target_due_date,
                    target_start_hour=body.target_start_hour,
                    factory=body.factory,
                    actor=body.actor,
                )
            )
    except ValueError as exc:
        return err("WO_DRAG_MOVE_REJECTED", str(exc), 422)


@router.put("/aps/work-orders/{mo_id}/qty-lock")
def aps_update_wo_qty_lock(
    mo_id: str,
    body: WoQtyLockReq,
    _user: dict[str, Any] = Depends(require_roles(*ROLE_APS_WRITE)),
) -> Any:
    from backend.app.services import aps_closed_loop

    try:
        with db_session() as conn:
            _ensure_plan_version_writable(conn, "aps")
            return ok(
                aps_closed_loop.update_work_order_qty_or_lock(
                    conn,
                    mo_id=mo_id,
                    new_qty=body.new_qty,
                    is_locked=body.is_locked,
                    factory=body.factory,
                    actor=body.actor,
                )
            )
    except ValueError as exc:
        return err("WO_QTY_LOCK_ERROR", str(exc), 422)


@router.put("/aps/work-orders/{mo_id}/overlap")
def aps_update_wo_overlap(
    mo_id: str,
    body: WoOverlapReq,
    _user: dict[str, Any] = Depends(require_roles(*ROLE_APS_WRITE)),
) -> Any:
    from backend.app.services import aps_closed_loop

    try:
        with db_session() as conn:
            _ensure_plan_version_writable(conn, "aps")
            return ok(
                aps_closed_loop.update_wo_overlap_and_station(
                    conn,
                    mo_id=mo_id,
                    overlap_ratio=body.overlap_ratio,
                    station_slot=body.station_slot,
                    manual_override_note=body.manual_override_note,
                    factory=body.factory,
                    actor=body.actor,
                )
            )
    except ValueError as exc:
        return err("WO_OVERLAP_ERROR", str(exc), 422)


@router.post("/aps/work-orders/{mo_id}/partial-delivery")
def aps_partial_delivery(
    mo_id: str,
    body: PartialDeliveryReq,
    _user: dict[str, Any] = Depends(require_roles(*ROLE_APS_WRITE)),
) -> Any:
    from backend.app.services import aps_closed_loop

    try:
        with db_session() as conn:
            _ensure_plan_version_writable(conn, "aps")
            return ok(
                aps_closed_loop.apply_partial_delivery(
                    conn,
                    mo_id=mo_id,
                    first_batch_qty=body.first_batch_qty,
                    backorder_due_date=body.backorder_due_date,
                    reason=body.reason,
                    factory=body.factory,
                    actor=body.actor,
                )
            )
    except ValueError as exc:
        return err("PARTIAL_DELIVERY_ERROR", str(exc), 422)


@router.post("/aps/work-orders/manage")
def aps_create_managed_wo(
    body: ManagedWoCreateReq,
    _user: dict[str, Any] = Depends(require_roles(*ROLE_APS_WRITE)),
) -> Any:
    from backend.app.services import aps_closed_loop

    try:
        with db_session() as conn:
            _ensure_plan_version_writable(conn, "aps")
            return ok(
                aps_closed_loop.create_work_order_managed(
                    conn,
                    sku_id=body.sku_id,
                    line_code=body.line_code,
                    qty=body.qty,
                    due_date=body.due_date,
                    priority=body.priority,
                    is_urgent_insert=body.is_urgent_insert,
                    pinned_start_date=body.pinned_start_date,
                    factory=body.factory,
                    actor=body.actor,
                )
            )
    except ValueError as exc:
        return err("WO_CREATE_ERROR", str(exc), 422)


@router.delete("/aps/work-orders/{mo_id}")
def aps_cancel_wo(
    mo_id: str,
    factory: str = Query(default="all"),
    actor: str = Query(default="排程员"),
    reason: str = Query(default=""),
    _user: dict[str, Any] = Depends(require_roles(*ROLE_APS_WRITE)),
) -> Any:
    from backend.app.services import aps_closed_loop

    try:
        with db_session() as conn:
            _ensure_plan_version_writable(conn, "aps")
            return ok(
                aps_closed_loop.cancel_work_order(
                    conn,
                    mo_id=mo_id,
                    reason=reason,
                    factory=factory,
                    actor=actor,
                )
            )
    except ValueError as exc:
        return err("WO_CANCEL_ERROR", str(exc), 422)


@router.post("/aps/work-orders/{mo_id}/split")
def aps_split_wo(
    mo_id: str,
    body: WoSplitReq,
    _user: dict[str, Any] = Depends(require_roles(*ROLE_APS_WRITE)),
) -> Any:
    from backend.app.services import aps_closed_loop

    try:
        with db_session() as conn:
            _ensure_plan_version_writable(conn, "aps")
            return ok(
                aps_closed_loop.split_work_order(
                    conn,
                    mo_id=mo_id,
                    split_qty=body.split_qty,
                    target_line_code=body.target_line_code,
                    target_due_date=body.target_due_date,
                    factory=body.factory,
                    actor=body.actor,
                )
            )
    except ValueError as exc:
        return err("WO_SPLIT_ERROR", str(exc), 422)


@router.post("/aps/work-orders/merge")
def aps_merge_wos(
    body: WoMergeReq,
    _user: dict[str, Any] = Depends(require_roles(*ROLE_APS_WRITE)),
) -> Any:
    from backend.app.services import aps_closed_loop

    try:
        with db_session() as conn:
            _ensure_plan_version_writable(conn, "aps")
            return ok(
                aps_closed_loop.merge_work_orders(
                    conn,
                    mo_ids=body.mo_ids,
                    target_due_date=body.target_due_date,
                    factory=body.factory,
                    actor=body.actor,
                )
            )
    except ValueError as exc:
        return err("WO_MERGE_ERROR", str(exc), 422)


@router.get("/aps/shortage-allocation")
def aps_shortage_allocation_get(factory: str = Query(default="all")) -> dict[str, Any]:
    from backend.app.services import aps_closed_loop

    with db_session() as conn:
        return ok(aps_closed_loop.get_shortage_allocations(conn, factory=factory))


@router.put("/aps/shortage-allocation")
def aps_shortage_allocation_put(
    body: ShortageAllocReq,
    _user: dict[str, Any] = Depends(require_roles(*ROLE_APS_WRITE)),
) -> Any:
    from backend.app.services import aps_closed_loop

    try:
        with db_session() as conn:
            return ok(
                aps_closed_loop.update_shortage_allocations(
                    conn,
                    sku_id=body.sku_id,
                    allocations=body.allocations,
                    factory=body.factory,
                    actor=body.actor,
                )
            )
    except ValueError as exc:
        return err("SHORTAGE_ALLOC_ERROR", str(exc), 422)


@router.get("/aps/undo-history")
def aps_undo_history(limit: int = Query(default=10, ge=1, le=30)) -> dict[str, Any]:
    from backend.app.services import aps_closed_loop

    with db_session() as conn:
        return ok({"items": aps_closed_loop.get_undo_history(conn, limit=limit)})


@router.post("/aps/undo")
def aps_undo_action(
    body: ApsUndoReq,
    _user: dict[str, Any] = Depends(require_roles(*ROLE_ALL_OPERATORS)),
) -> Any:
    from backend.app.services import aps_closed_loop

    try:
        with db_session() as conn:
            return ok(
                aps_closed_loop.undo_last_aps_action(
                    conn,
                    snapshot_id=body.snapshot_id,
                    factory=body.factory,
                    actor=body.actor,
                )
            )
    except ValueError as exc:
        return err("APS_UNDO_ERROR", str(exc), 422)


@router.post("/aps/work-orders")
def aps_create_work_order(
    body: ApsCreateWorkOrderReq,
    _user: dict[str, Any] = Depends(require_roles("管理层", "排程主管", "需求计划员")),
) -> Any:
    try:
        with db_session() as conn:
            _ensure_plan_version_writable(conn, "aps")
            return ok(
                aps.create_work_order_or_new_sku(
                    conn,
                    is_new_sku=body.is_new_sku,
                    sku_id=body.sku_id,
                    new_sku_name=body.new_sku_name,
                    category=body.category,
                    line_code=body.line_code,
                    copy_from_sku_id=body.copy_from_sku_id,
                    qty=body.qty,
                    due_date=body.due_date,
                    priority=body.priority,
                    actor=body.actor,
                )
            )
    except ValueError as exc:
        return err("APS_CREATE_WO_ERROR", str(exc), 422)


@router.post("/aps/work-orders/batch-move")
def aps_batch_move_work_orders(
    body: ApsBatchMoveReq,
    _user: dict[str, Any] = Depends(require_roles("管理层", "排程主管")),
) -> Any:
    try:
        with db_session() as conn:
            _ensure_plan_version_writable(conn, "aps")
            return ok(
                aps.batch_move_work_orders(
                    conn,
                    mo_ids=body.mo_ids,
                    new_line_code=body.new_line_code,
                    new_due_date=body.new_due_date,
                    new_priority=body.new_priority,
                    actor=body.actor,
                )
            )
    except ValueError as exc:
        return err("APS_BATCH_MOVE_ERROR", str(exc), 422)


@router.post("/aps/work-orders/{mo_id}/move")
def aps_move_work_order(
    mo_id: str,
    body: WorkOrderMoveReq,
    _user: dict[str, Any] = Depends(require_roles(*ROLE_APS_WRITE)),
) -> Any:
    try:
        with db_session() as conn:
            _ensure_plan_version_writable(conn, "aps")
            return ok(
                aps.move_work_order(
                    conn,
                    mo_id=mo_id,
                    new_line_code=body.new_line_code,
                    new_due_date=body.new_due_date,
                    new_priority=body.new_priority,
                    actor=body.actor,
                )
            )
    except ValueError as exc:
        return err("WORK_ORDER_MOVE_REJECTED", str(exc), 422)


class ConsolidateBatchesReq(BaseModel):
    factory: str = "all"
    merge_window_days: int = Field(default=7, ge=1, le=21)
    min_batch_qty: float = Field(default=800.0, ge=0.0, le=50000.0)
    top_up_small: bool = True
    actor: str = "计划员"


@router.post("/aps/consolidate-batches")
def aps_consolidate_batches(
    body: ConsolidateBatchesReq,
    _user: dict[str, Any] = Depends(require_roles(*ROLE_APS_WRITE)),
) -> Any:
    try:
        with db_session() as conn:
            _ensure_plan_version_writable(conn, "aps")
            return ok(
                aps.consolidate_small_batches(
                    conn,
                    factory=body.factory,
                    merge_window_days=body.merge_window_days,
                    min_batch_qty=body.min_batch_qty,
                    top_up_small=body.top_up_small,
                    actor=body.actor,
                )
            )
    except ValueError as exc:
        return err("CONSOLIDATE_BATCHES_ERROR", str(exc), 422)
