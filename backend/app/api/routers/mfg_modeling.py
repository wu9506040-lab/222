"""Wave 4A 核心制造建模 API 路由（M1/M2/M5/M6/M7/M13/M14）。"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from backend.app.api.auth_guard import ROLE_ALL_OPERATORS, require_roles, trusted_actor_name
from backend.app.api.deps import ok
from backend.app.db.connection import db_session
from backend.app.services import customer_po_trace, mfg_modeling

router = APIRouter(prefix="/mfg-modeling", tags=["mfg-modeling"])


class SplitFamilyForecastReq(BaseModel):
    family_id: str
    total_family_qty: float = Field(..., gt=0)


class RepackTransferReq(BaseModel):
    family_id: str
    from_sku_id: str
    to_sku_id: str
    qty: float = Field(..., gt=0)
    repack_loss_pct: float = Field(2.0, ge=0.0, le=20.0)
    reason: str = ""


class CreateSfgWoReq(BaseModel):
    semi_sku_id: str
    upstream_line_code: str
    plan_qty: float = Field(..., gt=0)
    due_date: str


class UpsertChangeoverCipReq(BaseModel):
    line_code: str
    from_tag: str
    to_tag: str
    duration_min: int = Field(..., ge=5, le=360)
    needs_cip: int = 0
    changeover_type: str = "inter_family"
    cip_station_id: str = "CIP-STATION-1"
    notes: str = ""


class UpdateLineOeeReq(BaseModel):
    oee_availability: float = Field(..., ge=0.3, le=1.0)
    oee_performance: float = Field(..., ge=0.3, le=1.0)
    oee_quality: float = Field(..., ge=0.5, le=1.0)


class CreateDisposalReq(BaseModel):
    batch_no: str
    qty: float = Field(..., gt=0)
    pool_type: str = "折扣特卖池"
    discount_pct: float = Field(35.0, ge=0.0, le=100.0)
    notes: str = ""


class UpsertCustomerReq(BaseModel):
    customer_code: str
    customer_name: str
    channel: str = "商超KA"
    tier: str = "A级核心"
    credit_limit_yuan: float = Field(2000000.0, ge=0.0)
    payment_terms_days: int = Field(30, ge=0, le=180)


class PoLineReq(BaseModel):
    sku_id: str
    qty: float = Field(..., gt=0)
    due_date: str | None = None
    split_batches: int = Field(1, ge=1, le=4)


class CreateMultilinePoReq(BaseModel):
    customer_code: str
    due_date: str
    lines: list[PoLineReq]
    priority: str = "高"
    notes: str = ""
    auto_round_carton: bool = False


class RecordDeliveryReq(BaseModel):
    ship_qty: float = Field(..., gt=0)
    notes: str = ""


class CreateBomVersionReq(BaseModel):
    sku_id: str
    new_version: str
    effective_from: str
    usage_multiplier: float = Field(1.0, ge=0.5, le=2.0)
    notes: str = ""


class LockCustomerBatchReq(BaseModel):
    customer_code: str
    order_id: str
    sku_id: str
    batch_no: str
    locked_qty: float = Field(..., gt=0)
    reason: str = ""


def _actor(user: dict[str, Any]) -> str:
    return trusted_actor_name(user, "计划主管")


# ── M1: 产品族 / 变体同源 ────────────────────────────────────────────────────
@router.get("/families")
def api_get_families() -> dict[str, Any]:
    with db_session() as conn:
        return ok(mfg_modeling.get_product_families(conn))


@router.get("/families/{family_id}/impact")
def api_get_family_impact(family_id: str) -> dict[str, Any]:
    with db_session() as conn:
        return ok(mfg_modeling.get_parent_recipe_impact(conn, family_id=family_id))


@router.post("/families/split-forecast")
def api_split_family_forecast(
    req: SplitFamilyForecastReq,
    user: dict[str, Any] = Depends(require_roles(ROLE_ALL_OPERATORS)),
) -> dict[str, Any]:
    try:
        with db_session() as conn:
            return ok(
                mfg_modeling.split_family_forecast(
                    conn,
                    family_id=req.family_id,
                    total_family_qty=req.total_family_qty,
                    actor=_actor(user),
                )
            )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/families/repack-transfer")
def api_repack_transfer(
    req: RepackTransferReq,
    user: dict[str, Any] = Depends(require_roles(ROLE_ALL_OPERATORS)),
) -> dict[str, Any]:
    try:
        with db_session() as conn:
            return ok(
                mfg_modeling.execute_repack_transfer(
                    conn,
                    family_id=req.family_id,
                    from_sku_id=req.from_sku_id,
                    to_sku_id=req.to_sku_id,
                    qty=req.qty,
                    repack_loss_pct=req.repack_loss_pct,
                    reason=req.reason,
                    actor=_actor(user),
                )
            )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


# ── M2: 半成品库存账与前道工单 ───────────────────────────────────────────────
@router.get("/sfg")
def api_get_sfg() -> dict[str, Any]:
    with db_session() as conn:
        return ok(mfg_modeling.get_sfg_inventory_and_orders(conn))


@router.post("/sfg/work-order")
def api_create_sfg_wo(
    req: CreateSfgWoReq,
    user: dict[str, Any] = Depends(require_roles(ROLE_ALL_OPERATORS)),
) -> dict[str, Any]:
    try:
        with db_session() as conn:
            return ok(
                mfg_modeling.create_sfg_work_order(
                    conn,
                    semi_sku_id=req.semi_sku_id,
                    upstream_line_code=req.upstream_line_code,
                    plan_qty=req.plan_qty,
                    due_date=req.due_date,
                    actor=_actor(user),
                )
            )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


# ── M5: 族间/族内换线矩阵 + 过敏原顺序 + 共享 CIP 站 ─────────────────────────
@router.get("/changeover-cip")
def api_get_changeover_cip() -> dict[str, Any]:
    with db_session() as conn:
        return ok(mfg_modeling.get_changeover_cip_matrix(conn))


@router.post("/changeover-cip")
def api_upsert_changeover_cip(
    req: UpsertChangeoverCipReq,
    user: dict[str, Any] = Depends(require_roles(ROLE_ALL_OPERATORS)),
) -> dict[str, Any]:
    with db_session() as conn:
        return ok(
            mfg_modeling.upsert_changeover_cip_rule(
                conn,
                line_code=req.line_code,
                from_tag=req.from_tag,
                to_tag=req.to_tag,
                duration_min=req.duration_min,
                needs_cip=req.needs_cip,
                changeover_type=req.changeover_type,
                cip_station_id=req.cip_station_id,
                notes=req.notes,
                actor=_actor(user),
            )
        )


# ── M6: OEE 三率折算可用产能 ─────────────────────────────────────────────────
@router.get("/oee")
def api_get_oee(factory: str = Query("all")) -> dict[str, Any]:
    with db_session() as conn:
        return ok(mfg_modeling.get_line_oee_summary(conn, factory=factory))


@router.put("/oee/{line_code}")
def api_update_oee(
    line_code: str,
    req: UpdateLineOeeReq,
    user: dict[str, Any] = Depends(require_roles(ROLE_ALL_OPERATORS)),
) -> dict[str, Any]:
    try:
        with db_session() as conn:
            return ok(
                mfg_modeling.update_line_oee(
                    conn,
                    line_code=line_code,
                    oee_availability=req.oee_availability,
                    oee_performance=req.oee_performance,
                    oee_quality=req.oee_quality,
                    actor=_actor(user),
                )
            )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


# ── M7: 效期 FEFO 硬约束与临期分池处置 ───────────────────────────────────────
@router.get("/fefo-disposal")
def api_get_fefo_disposal() -> dict[str, Any]:
    with db_session() as conn:
        return ok(mfg_modeling.get_fefo_pool_board(conn))


@router.post("/fefo-disposal")
def api_create_fefo_disposal(
    req: CreateDisposalReq,
    user: dict[str, Any] = Depends(require_roles(ROLE_ALL_OPERATORS)),
) -> dict[str, Any]:
    try:
        with db_session() as conn:
            return ok(
                mfg_modeling.create_near_expiry_disposal(
                    conn,
                    batch_no=req.batch_no,
                    qty=req.qty,
                    pool_type=req.pool_type,
                    discount_pct=req.discount_pct,
                    notes=req.notes,
                    actor=_actor(user),
                )
            )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


# ── M13: 客户主数据 + 多行 PO + MOQ/整箱校验 + 分批交付 ──────────────────────
@router.get("/customers-po")
def api_get_customers_po() -> dict[str, Any]:
    with db_session() as conn:
        return ok(customer_po_trace.get_customer_po_board(conn))


@router.post("/customers")
def api_upsert_customer(
    req: UpsertCustomerReq,
    user: dict[str, Any] = Depends(require_roles(ROLE_ALL_OPERATORS)),
) -> dict[str, Any]:
    try:
        with db_session() as conn:
            return ok(
                customer_po_trace.upsert_customer(
                    conn,
                    customer_code=req.customer_code,
                    customer_name=req.customer_name,
                    channel=req.channel,
                    tier=req.tier,
                    credit_limit_yuan=req.credit_limit_yuan,
                    payment_terms_days=req.payment_terms_days,
                    actor=_actor(user),
                )
            )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/po")
def api_create_po(
    req: CreateMultilinePoReq,
    user: dict[str, Any] = Depends(require_roles(ROLE_ALL_OPERATORS)),
) -> dict[str, Any]:
    try:
        with db_session() as conn:
            return ok(
                customer_po_trace.create_multiline_po(
                    conn,
                    customer_code=req.customer_code,
                    due_date=req.due_date,
                    lines=[x.model_dump() for x in req.lines],
                    priority=req.priority,
                    notes=req.notes,
                    auto_round_carton=req.auto_round_carton,
                    actor=_actor(user),
                )
            )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/po/{order_id}/deliver")
def api_deliver_po_batch(
    order_id: str,
    req: RecordDeliveryReq,
    user: dict[str, Any] = Depends(require_roles(ROLE_ALL_OPERATORS)),
) -> dict[str, Any]:
    try:
        with db_session() as conn:
            return ok(
                customer_po_trace.record_po_batch_delivery(
                    conn,
                    order_id=order_id,
                    ship_qty=req.ship_qty,
                    notes=req.notes,
                    actor=_actor(user),
                )
            )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


# ── M14: BOM 版本生效日 + 批次谱系 + 客户锁批 ────────────────────────────────
@router.get("/bom-trace")
def api_get_bom_trace(
    sku_id: str = Query("SKU-1004"),
    trace_query: str = Query(""),
) -> dict[str, Any]:
    with db_session() as conn:
        return ok(customer_po_trace.get_bom_versions_and_genealogy(conn, sku_id=sku_id, trace_query=trace_query))


@router.post("/bom-versions")
def api_create_bom_version(
    req: CreateBomVersionReq,
    user: dict[str, Any] = Depends(require_roles(ROLE_ALL_OPERATORS)),
) -> dict[str, Any]:
    try:
        with db_session() as conn:
            return ok(
                customer_po_trace.create_bom_version(
                    conn,
                    sku_id=req.sku_id,
                    new_version=req.new_version,
                    effective_from=req.effective_from,
                    usage_multiplier=req.usage_multiplier,
                    notes=req.notes,
                    actor=_actor(user),
                )
            )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/batch-locks")
def api_lock_customer_batch(
    req: LockCustomerBatchReq,
    user: dict[str, Any] = Depends(require_roles(ROLE_ALL_OPERATORS)),
) -> dict[str, Any]:
    try:
        with db_session() as conn:
            return ok(
                customer_po_trace.lock_customer_batch(
                    conn,
                    customer_code=req.customer_code,
                    order_id=req.order_id,
                    sku_id=req.sku_id,
                    batch_no=req.batch_no,
                    locked_qty=req.locked_qty,
                    reason=req.reason,
                    actor=_actor(user),
                )
            )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.delete("/batch-locks/{lock_id}")
def api_release_customer_batch_lock(
    lock_id: str,
    user: dict[str, Any] = Depends(require_roles(ROLE_ALL_OPERATORS)),
) -> dict[str, Any]:
    try:
        with db_session() as conn:
            return ok(customer_po_trace.release_customer_batch_lock(conn, lock_id=lock_id, actor=_actor(user)))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
