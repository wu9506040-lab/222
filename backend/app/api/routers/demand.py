"""需求预测、共识计划、促销模拟与净需求路由。"""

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
from backend.app.api.routers._common import _ensure_plan_version_writable, _validate_date_range, _validate_factory
from backend.app.db.connection import db_read_session, db_session
from backend.app.services import consensus, forecasting

router = APIRouter()

class PipelineRunReq(BaseModel):
    trigger_by: str = "手动重算"
    actor: str = "计划员"


class ConsensusCellReq(BaseModel):
    version: str = ""
    week_start: str
    consensus_qty: float = Field(ge=0)
    sku_id: str = "ALL"
    note: str = ""
    reason_code: str = ""
    reason_text: str = ""
    confirm_freeze: bool = False
    confirm_threshold: bool = False
    dry_run: bool = False
    actor: str = "需求计划员"


class ConsensusPreviewReq(BaseModel):
    version: str = ""
    week_start: str
    consensus_qty: float = Field(ge=0)
    sku_id: str = "ALL"


class ConsensusRevertReq(BaseModel):
    log_id: str
    actor: str = "需求计划员"


class DemandBulkAdjustReq(BaseModel):
    version: str | None = None
    factory: str = "all"
    scope_type: str = "all"
    scope_value: str = ""
    sku_ids: list[str] | None = None
    weeks: list[str] | None = None
    pct: float = Field(..., ge=-50.0, le=100.0)
    note: str = ""
    actor: str = "需求计划员"


class DemandPromoReq(BaseModel):
    version: str | None = None
    factory: str = "all"
    sku_ids: list[str]
    weeks: list[str] | None = None
    lift_pct: float = Field(default=20.0, ge=-50.0, le=200.0)
    extra_qty_per_sku: float = Field(default=0.0, ge=0.0)
    discount_rate: float = Field(default=0.92, ge=0.5, le=1.0)
    promo_cost_yuan: float = Field(default=15000.0, ge=0.0)
    promo_name: str = "临时大促活动"
    actor: str = "需求计划员"


class ConsensusSplitReq(BaseModel):
    version: str = ""
    week_start: str
    actor: str = "需求计划员"


class ConsensusPublishReq(BaseModel):
    version: str = ""
    weeks: list[str] = Field(default_factory=list)
    actor: str = "需求计划员"


class ForecastConfigReq(BaseModel):
    sku_id: str = ""
    forced_model: str = "auto"
    enable_stockout_restore: bool = True
    enable_outlier_3sigma: bool = True
    pullforward_ratio: float = 0.15
    ci_level: int = 90
    reason: str = ""
    factory: str = "all"
    actor: str = "需求计划员"


class GenerateWorkOrdersReq(BaseModel):
    version: str | None = None
    factory: str = "all"
    safety_stock_days: float | None = None
    transit_lead_days: int | None = None
    sku_safety_overrides: dict[str, float] | None = None
    actor: str = "需求计划员"


@router.get("/demand/scope")
def demand_scope(
    version: str | None = Query(default=None),
    factory: str = Query(default="all"),
    horizon_weeks: int = Query(default=8, ge=2, le=52),
    start_date: str | None = Query(default=None),
    end_date: str | None = Query(default=None),
) -> Any:
    if (bad := _validate_date_range(start_date, end_date)) is not None:
        return bad
    with db_session() as conn:
        if (bad_f := _validate_factory(conn, factory)) is not None:
            return bad_f
        return ok(
            consensus.get_scope(
                conn,
                version=version,
                factory=factory,
                horizon_weeks=horizon_weeks,
                start_date=start_date,
                end_date=end_date,
            )
        )


@router.get("/demand/forecast-config", dependencies=[Depends(require_authenticated_in_production)])
def demand_get_forecast_config(
    factory: str = Query(default="all"),
    sku_id: str = Query(default=""),
) -> dict[str, Any]:
    with db_session() as conn:
        return ok(consensus.get_forecast_config(conn, factory=factory, sku_id=sku_id))


@router.put("/demand/forecast-config")
def demand_update_forecast_config(
    body: ForecastConfigReq,
    _user: dict[str, Any] = Depends(require_roles(*ROLE_DEMAND_WRITE)),
) -> Any:
    try:
        with db_session() as conn:
            _ensure_plan_version_writable(conn, "demand")
            return ok(
                consensus.update_forecast_config(
                    conn,
                    sku_id=body.sku_id,
                    forced_model=body.forced_model,
                    enable_stockout_restore=body.enable_stockout_restore,
                    enable_outlier_3sigma=body.enable_outlier_3sigma,
                    pullforward_ratio=body.pullforward_ratio,
                    ci_level=body.ci_level,
                    reason=body.reason,
                    factory=body.factory,
                    actor=body.actor,
                )
            )
    except ValueError as exc:
        return err("FORECAST_CONFIG_ERROR", str(exc), 400)


@router.get("/demand/consensus")
def demand_consensus(
    version: str | None = Query(default=None),
    factory: str = Query(default="all"),
    horizon_weeks: int = Query(default=8, ge=2, le=52),
    start_date: str | None = Query(default=None),
    end_date: str | None = Query(default=None),
) -> Any:
    if (bad := _validate_date_range(start_date, end_date)) is not None:
        return bad
    with db_read_session() as conn:
        if (bad_f := _validate_factory(conn, factory)) is not None:
            return bad_f
        return ok(
            consensus.get_consensus_board(
                conn,
                version=version,
                factory=factory,
                horizon_weeks=horizon_weeks,
                start_date=start_date,
                end_date=end_date,
            )
        )


@router.put("/demand/consensus")
def demand_consensus_update(
    body: ConsensusCellReq,
    _user: dict[str, Any] = Depends(require_roles(*ROLE_DEMAND_WRITE)),
) -> Any:
    try:
        with db_session() as conn:
            if not body.dry_run:
                _ensure_plan_version_writable(conn, "demand")
            return ok(
                consensus.upsert_consensus(
                    conn,
                    version=body.version,
                    week_start=body.week_start,
                    consensus_qty=body.consensus_qty,
                    actor=body.actor,
                    sku_id=body.sku_id,
                    note=body.note,
                    reason_code=body.reason_code,
                    reason_text=body.reason_text,
                    confirm_freeze=body.confirm_freeze,
                    confirm_threshold=body.confirm_threshold,
                    dry_run=body.dry_run,
                )
            )
    except ValueError as exc:
        return err("CONSENSUS_UPDATE_ERROR", str(exc), 422)


@router.post("/demand/consensus/preview")
def demand_consensus_preview(
    body: ConsensusPreviewReq,
    _user: dict[str, Any] = Depends(require_roles(*ROLE_DEMAND_WRITE)),
) -> Any:
    """草稿试算（不落库）：返回人工调整拆解与冻结/越界护栏提示。"""
    try:
        with db_session() as conn:
            return ok(
                consensus.preview_consensus_cell(
                    conn,
                    version=body.version,
                    week_start=body.week_start,
                    consensus_qty=body.consensus_qty,
                    sku_id=body.sku_id,
                )
            )
    except ValueError as exc:
        return err("CONSENSUS_PREVIEW_ERROR", str(exc), 422)


@router.get("/demand/consensus/history")
def demand_consensus_history(
    version: str | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
) -> dict[str, Any]:
    with db_session() as conn:
        return ok(consensus.list_consensus_history(conn, version=version, limit=limit))


@router.post("/demand/consensus/revert")
def demand_consensus_revert(
    body: ConsensusRevertReq,
    _user: dict[str, Any] = Depends(require_roles(*ROLE_DEMAND_WRITE)),
) -> Any:
    try:
        with db_session() as conn:
            _ensure_plan_version_writable(conn, "demand")
            return ok(consensus.revert_consensus_change(conn, log_id=body.log_id, actor=body.actor))
    except ValueError as exc:
        return err("CONSENSUS_REVERT_ERROR", str(exc), 422)


@router.post("/demand/bulk-adjust")
def demand_bulk_adjust(
    body: DemandBulkAdjustReq,
    _user: dict[str, Any] = Depends(require_roles(*ROLE_DEMAND_WRITE)),
) -> Any:
    try:
        with db_session() as conn:
            _ensure_plan_version_writable(conn, "demand")
            return ok(
                consensus.bulk_adjust_demand(
                    conn,
                    version=body.version,
                    factory=body.factory,
                    scope_type=body.scope_type,
                    scope_value=body.scope_value,
                    sku_ids=body.sku_ids,
                    weeks=body.weeks,
                    pct=body.pct,
                    actor=body.actor,
                    note=body.note,
                )
            )
    except ValueError as exc:
        return err("DEMAND_BULK_ADJUST_ERROR", str(exc), 422)


@router.post("/demand/promo-simulate")
def demand_promo_simulate(
    body: DemandPromoReq,
    _user: dict[str, Any] = Depends(require_roles(*ROLE_DEMAND_WRITE)),
) -> Any:
    try:
        with db_session() as conn:
            return ok(
                consensus.simulate_promo_batch(
                    conn,
                    version=body.version,
                    factory=body.factory,
                    sku_ids=body.sku_ids,
                    weeks=body.weeks,
                    lift_pct=body.lift_pct,
                    extra_qty_per_sku=body.extra_qty_per_sku,
                    discount_rate=body.discount_rate,
                    promo_cost_yuan=body.promo_cost_yuan,
                )
            )
    except ValueError as exc:
        return err("DEMAND_PROMO_SIM_ERROR", str(exc), 422)


@router.post("/demand/promo-apply")
def demand_promo_apply(
    body: DemandPromoReq,
    _user: dict[str, Any] = Depends(require_roles(*ROLE_DEMAND_WRITE)),
) -> Any:
    try:
        with db_session() as conn:
            _ensure_plan_version_writable(conn, "demand")
            return ok(
                consensus.apply_promo_batch(
                    conn,
                    version=body.version,
                    factory=body.factory,
                    sku_ids=body.sku_ids,
                    weeks=body.weeks,
                    lift_pct=body.lift_pct,
                    extra_qty_per_sku=body.extra_qty_per_sku,
                    discount_rate=body.discount_rate,
                    promo_cost_yuan=body.promo_cost_yuan,
                    promo_name=body.promo_name,
                    actor=body.actor,
                )
            )
    except ValueError as exc:
        return err("DEMAND_PROMO_APPLY_ERROR", str(exc), 422)


@router.post("/demand/consensus/split")
def demand_consensus_split(
    body: ConsensusSplitReq,
    _user: dict[str, Any] = Depends(require_roles(*ROLE_DEMAND_WRITE)),
) -> Any:
    try:
        with db_session() as conn:
            _ensure_plan_version_writable(conn, "demand")
            return ok(
                consensus.split_consensus(
                    conn,
                    version=body.version,
                    week_start=body.week_start,
                    actor=body.actor,
                )
            )
    except ValueError as exc:
        return err("CONSENSUS_SPLIT_ERROR", str(exc), 422)


@router.post("/demand/consensus/publish")
def demand_consensus_publish(
    body: ConsensusPublishReq,
    _user: dict[str, Any] = Depends(require_roles(*ROLE_DEMAND_WRITE)),
) -> Any:
    try:
        with db_session() as conn:
            _ensure_plan_version_writable(conn, "demand")
            _ensure_plan_version_writable(conn, "mps")
            return ok(
                consensus.publish_to_mps(
                    conn,
                    version=body.version,
                    weeks=body.weeks,
                    actor=body.actor,
                )
            )
    except ValueError as exc:
        return err("CONSENSUS_PUBLISH_ERROR", str(exc), 422)


@router.get("/demand/net-requirements")
def demand_net_requirements(
    version: str | None = Query(default=None),
    factory: str = Query(default="all"),
    safety_stock_days: float | None = Query(default=None, ge=0, le=60),
    transit_lead_days: int | None = Query(default=None, ge=0, le=14),
) -> dict[str, Any]:
    with db_session() as conn:
        return ok(
            consensus.compute_net_requirements(
                conn,
                version=version,
                factory=factory,
                safety_stock_days=safety_stock_days,
                transit_lead_days=transit_lead_days,
            )
        )


@router.post("/demand/generate-work-orders")
def demand_generate_work_orders(
    body: GenerateWorkOrdersReq,
    _user: dict[str, Any] = Depends(require_roles(*ROLE_DEMAND_WRITE)),
) -> Any:
    try:
        with db_session() as conn:
            return ok(
                consensus.generate_work_orders_from_demand(
                    conn,
                    version=body.version,
                    factory=body.factory,
                    safety_stock_days=body.safety_stock_days,
                    transit_lead_days=body.transit_lead_days,
                    sku_safety_overrides=body.sku_safety_overrides,
                    actor=body.actor,
                )
            )
    except ValueError as exc:
        return err("GENERATE_WO_ERROR", str(exc), 422)


@router.get("/demand/overview")
def demand_overview(
    version: str | None = Query(default=None),
    factory: str = Query(default="all"),
    mode: str = Query(default="adj"),
) -> dict[str, Any]:
    from backend.app.services import metrics_registry

    with db_session() as conn:
        raw = forecasting.get_demand_overview(conn, version=version, factory=factory, mode=mode)
        payload = dict(raw) if isinstance(raw, dict) else {"data": raw}
        payload["meta"] = metrics_registry.build_response_meta(conn, version_id=version, trace_prefix="demand")
        return ok(payload)


@router.get("/demand/skus/{sku_id}")
def demand_sku_detail(
    sku_id: str,
    version: str | None = Query(default=None),
    horizon_weeks: int = Query(default=12, ge=4, le=52),
) -> Any:
    try:
        with db_session() as conn:
            return ok(forecasting.get_sku_detail(conn, sku_id, version=version, horizon_weeks=horizon_weeks))
    except ValueError as exc:
        return err("SKU_NOT_FOUND", str(exc), 404)


@router.post("/demand/pipeline/run")
def demand_pipeline_run(
    body: PipelineRunReq,
    _user: dict[str, Any] = Depends(require_roles(*ROLE_DEMAND_WRITE)),
) -> dict[str, Any]:
    from datetime import datetime
    from zoneinfo import ZoneInfo

    with db_session() as conn:
        result = forecasting.run_demand_pipeline(conn, trigger_by=body.trigger_by, actor=body.actor)
        now_cst = datetime.now(ZoneInfo("Asia/Shanghai"))
        stamp = now_cst.strftime("%Y-%m-%d %H:%M:%S")
        ver = str(result.get("version") or "v1.0")
        result["version_name"] = f"FC-{now_cst.strftime('%Y%m%d')}-{ver}-即时预测"
        result["computed_at"] = stamp
        return ok(result)
