"""批次质量放行、软锁 Pegging、配额模拟与执行回写路由。"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, File, Query, UploadFile
from pydantic import BaseModel, Field

from backend.app.api.auth_guard import (
    ROLE_EXEC_WRITE,
    ROLE_SOP_WRITE,
    require_roles,
)
from backend.app.api.deps import UploadTooLargeError, err, ok, read_upload_bytes_limited
from backend.app.db.connection import db_read_session, db_session
from backend.app.services import core_loop, execution

router = APIRouter()

class ExecutionFeedbackReq(BaseModel):
    cause_code: str
    actor: str = "生产主管"


class WorkOrderReportReq(BaseModel):
    mo_id: str
    actual_qty: float = Field(..., ge=0)
    actual_hours: float = Field(..., ge=0)
    dev_cause: str = "正常"
    actor: str = "车间班长"


class MesRateCalibrateReq(BaseModel):
    line_code: str
    new_net_rate: float | None = None
    actor: str = "生产主管"


@router.get("/execution/overview")
def execution_overview(factory: str = Query(default="all")) -> dict[str, Any]:
    with db_session() as conn:
        return ok(execution.get_execution_overview(conn, factory=factory))


@router.post("/execution/feedback")
def execution_feedback(
    body: ExecutionFeedbackReq,
    _user: dict[str, Any] = Depends(require_roles(*ROLE_EXEC_WRITE)),
) -> Any:
    try:
        with db_session() as conn:
            return ok(execution.apply_execution_feedback(conn, cause_code=body.cause_code, actor=body.actor))
    except ValueError as exc:
        return err("FEEDBACK_ERROR", str(exc), 404)


@router.post("/execution/calibrate-rate")
def execution_calibrate_rate(
    body: MesRateCalibrateReq,
    _user: dict[str, Any] = Depends(require_roles(*ROLE_EXEC_WRITE)),
) -> Any:
    try:
        with db_session() as conn:
            return ok(
                execution.apply_mes_rate_calibration(
                    conn,
                    line_code=body.line_code,
                    new_net_rate=body.new_net_rate,
                    actor=body.actor,
                )
            )
    except ValueError as exc:
        return err("CALIBRATE_RATE_ERROR", str(exc), 422)


@router.post("/execution/rolling-replan")
def execution_rolling_replan(
    _user: dict[str, Any] = Depends(require_roles(*ROLE_EXEC_WRITE)),
) -> dict[str, Any]:
    with db_session() as conn:
        return ok(execution.rolling_replan(conn))


@router.post("/execution/reports")
def execution_submit_report(
    body: WorkOrderReportReq,
    _user: dict[str, Any] = Depends(require_roles(*ROLE_EXEC_WRITE)),
) -> Any:
    try:
        with db_session() as conn:
            return ok(
                execution.submit_work_order_report(
                    conn,
                    mo_id=body.mo_id,
                    actual_qty=body.actual_qty,
                    actual_hours=body.actual_hours,
                    dev_cause=body.dev_cause,
                    actor=body.actor,
                )
            )
    except ValueError as exc:
        return err("REPORT_SUBMIT_ERROR", str(exc), 422)


@router.get("/execution/dashboard")
def execution_dashboard(factory: str = Query(default="all")) -> dict[str, Any]:
    with db_read_session() as conn:
        return ok(core_loop.get_execution_dashboard(conn, factory=factory))


@router.post("/execution/mes-reports")
def execution_mes_report_post(
    body: dict[str, Any],
    _user: Any = Depends(require_roles(*ROLE_EXEC_WRITE)),
) -> Any:
    try:
        with db_session() as conn:
            return ok(
                core_loop.report_work_order(
                    conn,
                    mo_id=str(body.get("mo_id") or ""),
                    good_qty=float(body.get("good_qty") or 0.0),
                    scrap_qty=float(body.get("scrap_qty") or 0.0),
                    actual_hours=float(body.get("actual_hours") or 0.0),
                    report_date=body.get("report_date"),
                    operator=str(body.get("operator") or "车间班长"),
                    notes=str(body.get("notes") or ""),
                )
            )
    except (ValueError, TypeError) as exc:
        return err("MES_REPORT_ERROR", str(exc), 422)


@router.post("/execution/mes-reports/import")
async def execution_mes_reports_import(
    file: UploadFile = File(...),
    _user: Any = Depends(require_roles(*ROLE_EXEC_WRITE)),
) -> Any:
    try:
        content = await read_upload_bytes_limited(file)
        with db_session() as conn:
            return ok(core_loop.import_reports_bulk(conn, content, file.filename or "reports.csv"))
    except UploadTooLargeError as exc:
        return err("UPLOAD_TOO_LARGE", str(exc), 413)
    except ValueError as exc:
        return err("MES_REPORT_IMPORT_ERROR", str(exc), 422)


@router.post("/execution/receipts")
def execution_receipt_post(
    body: dict[str, Any],
    _user: Any = Depends(require_roles(*ROLE_EXEC_WRITE, *ROLE_SOP_WRITE)),
) -> Any:
    try:
        with db_session() as conn:
            return ok(
                core_loop.receipt_finished_goods(
                    conn,
                    mo_id=str(body.get("mo_id") or ""),
                    qty=float(body.get("qty") or 0.0),
                    warehouse_code=str(body.get("warehouse_code") or "WH-DG"),
                    production_date=body.get("production_date"),
                    auto_release=bool(body.get("auto_release") or False),
                    operator=str(body.get("operator") or "仓库管理员"),
                )
            )
    except (ValueError, TypeError) as exc:
        return err("RECEIPT_ERROR", str(exc), 422)


@router.post("/execution/qa-release")
def execution_qa_release_post(
    body: dict[str, Any],
    _user: Any = Depends(require_roles(*ROLE_EXEC_WRITE, *ROLE_SOP_WRITE)),
) -> Any:
    try:
        with db_session() as conn:
            return ok(
                core_loop.release_finished_batch(
                    conn,
                    batch_no=str(body.get("batch_no") or ""),
                    mo_id=str(body.get("mo_id") or ""),
                    decision=str(body.get("decision") or "release"),
                    actor=str(body.get("actor") or "质检员"),
                )
            )
    except ValueError as exc:
        return err("QA_RELEASE_ERROR", str(exc), 422)


@router.post("/execution/shipments")
def execution_shipment_post(
    body: dict[str, Any],
    _user: Any = Depends(require_roles(*ROLE_EXEC_WRITE, *ROLE_SOP_WRITE)),
) -> Any:
    try:
        with db_session() as conn:
            return ok(
                core_loop.ship_sales_order(
                    conn,
                    order_id=(str(body.get("order_id")) if body.get("order_id") else None),
                    sku_id=(str(body.get("sku_id")) if body.get("sku_id") else None),
                    qty=(float(body.get("qty")) if body.get("qty") is not None else None),
                    customer=str(body.get("customer") or ""),
                    channel=str(body.get("channel") or ""),
                    ship_date=body.get("ship_date"),
                    warehouse_code=(str(body.get("warehouse_code")) if body.get("warehouse_code") else None),
                    actor=str(body.get("actor") or "仓库发货员"),
                    refresh_forecast=bool(body.get("refresh_forecast", True)),
                )
            )
    except (ValueError, TypeError) as exc:
        return err("SHIPMENT_ERROR", str(exc), 422)


@router.post("/execution/receipts/import")
async def execution_receipts_import(
    file: UploadFile = File(...),
    _user: Any = Depends(require_roles(*ROLE_EXEC_WRITE, *ROLE_SOP_WRITE)),
) -> Any:
    try:
        content = await read_upload_bytes_limited(file)
        with db_session() as conn:
            return ok(core_loop.import_receipts_bulk(conn, content, file.filename or "receipts.csv"))
    except UploadTooLargeError as exc:
        return err("UPLOAD_TOO_LARGE", str(exc), 413)
    except ValueError as exc:
        return err("RECEIPT_IMPORT_ERROR", str(exc), 422)


@router.post("/execution/shipments/import")
async def execution_shipments_import(
    file: UploadFile = File(...),
    refresh_forecast: bool = Query(default=True),
    _user: Any = Depends(require_roles(*ROLE_EXEC_WRITE, *ROLE_SOP_WRITE)),
) -> Any:
    try:
        content = await read_upload_bytes_limited(file)
        with db_session() as conn:
            return ok(core_loop.import_shipments_bulk(conn, content, file.filename or "shipments.csv", refresh_forecast=refresh_forecast))
    except UploadTooLargeError as exc:
        return err("UPLOAD_TOO_LARGE", str(exc), 413)
    except ValueError as exc:
        return err("SHIPMENT_IMPORT_ERROR", str(exc), 422)


@router.get("/sop/lots")
def get_sop_lots_api(
    warehouse: str = Query(default="all"),
    sku_id: str | None = Query(default=None),
    qc_status: str = Query(default="all"),
    limit: int = Query(default=80, ge=1, le=500),
) -> Any:
    from backend.app.services import lot_lifecycle

    with db_session() as conn:
        return ok(
            lot_lifecycle.get_lot_lifecycle_overview(
                conn,
                warehouse=warehouse,
                sku_id=sku_id,
                qc_status=qc_status,
                limit=limit,
            )
        )


@router.post("/sop/lots/{lot_id}/release")
def post_sop_lot_release_api(
    lot_id: str,
    body: dict[str, Any] | None = None,
    _user: dict[str, Any] = Depends(require_roles(*ROLE_SOP_WRITE)),
) -> Any:
    from backend.app.services import lot_lifecycle

    try:
        actor = str((body or {}).get("actor") or _user.get("display_name") or "品控主管")
        with db_session() as conn:
            return ok(lot_lifecycle.release_qa_lot(conn, lot_id=lot_id, actor=actor))
    except ValueError as exc:
        return err("LOT_RELEASE_ERROR", str(exc), 422)


@router.put("/sop/eligibility-rules")
def put_sop_eligibility_rules_api(
    body: dict[str, Any],
    _user: dict[str, Any] = Depends(require_roles(*ROLE_SOP_WRITE)),
) -> Any:
    from backend.app.services import lot_lifecycle

    try:
        channel_name = str(body.get("channel_name") or body.get("channel_code") or "").strip()
        min_rem_ratio = float(body.get("min_remaining_ratio", body.get("min_rem_ratio", 0.5)))
        hold_h = float(body.get("hold_hours_default", 48.0))
        desc = str(body.get("description") or "")
        actor = str(body.get("actor") or _user.get("display_name") or "品控主管")
        with db_session() as conn:
            return ok(
                lot_lifecycle.update_eligibility_rule(
                    conn,
                    channel_name=channel_name,
                    min_remaining_ratio=min_rem_ratio,
                    hold_hours_default=hold_h,
                    description=desc,
                    actor=actor,
                )
            )
    except ValueError as exc:
        return err("ELIGIBILITY_RULE_ERROR", str(exc), 422)


@router.get("/orders/soft-pegs")
def get_order_soft_pegs_api(
    sku_id: str | None = Query(default=None),
    active_only: bool = Query(default=True),
) -> Any:
    from backend.app.services import order_feasibility

    with db_session() as conn:
        items = order_feasibility.list_soft_pegs(conn, sku_id=sku_id, active_only=active_only)
        return ok({"items": items, "count": len(items)})


@router.post("/orders/soft-pegs")
def post_order_soft_peg_api(
    body: dict[str, Any],
    _user: dict[str, Any] = Depends(require_roles(*ROLE_SOP_WRITE)),
) -> Any:
    from backend.app.services import order_feasibility

    try:
        actor = str(body.get("actor") or _user.get("display_name") or "销售计划员")
        with db_session() as conn:
            return ok(
                order_feasibility.create_soft_peg(
                    conn,
                    sku_id=str(body.get("sku_id") or "").strip(),
                    qty=float(body.get("qty") or 0),
                    customer=str(body.get("customer") or body.get("customer_name") or "大客户意向单").strip(),
                    channel=str(body.get("channel") or "").strip(),
                    warehouse_code=str(body.get("warehouse_code") or "").strip().upper(),
                    requested_due_date=str(body.get("requested_due_date") or body.get("requested_date") or "").strip(),
                    ttl_hours=int(body.get("ttl_hours") or 24),
                    actor=actor,
                )
            )
    except ValueError as exc:
        return err("SOFT_PEG_CREATE_ERROR", str(exc), 422)


@router.post("/orders/soft-pegs/{peg_id}/confirm")
def post_order_soft_peg_confirm_api(
    peg_id: str,
    body: dict[str, Any] | None = None,
    _user: dict[str, Any] = Depends(require_roles(*ROLE_SOP_WRITE)),
) -> Any:
    from backend.app.services import order_feasibility

    try:
        actor = str((body or {}).get("actor") or _user.get("display_name") or "销售计划员")
        with db_session() as conn:
            return ok(order_feasibility.confirm_soft_peg(conn, peg_id=peg_id, actor=actor))
    except ValueError as exc:
        return err("SOFT_PEG_CONFIRM_ERROR", str(exc), 422)


@router.post("/orders/soft-pegs/{peg_id}/release")
def post_order_soft_peg_release_api(
    peg_id: str,
    body: dict[str, Any] | None = None,
    _user: dict[str, Any] = Depends(require_roles(*ROLE_SOP_WRITE)),
) -> Any:
    from backend.app.services import order_feasibility

    try:
        actor = str((body or {}).get("actor") or _user.get("display_name") or "销售计划员")
        with db_session() as conn:
            return ok(order_feasibility.release_soft_peg(conn, peg_id=peg_id, actor=actor))
    except ValueError as exc:
        return err("SOFT_PEG_RELEASE_ERROR", str(exc), 422)


@router.get("/allocation/rules")
def api_v127_allocation_rules(sku_id: str = Query(default="*")) -> dict[str, Any]:
    from backend.app.services import allocation as alloc_svc
    with db_session() as conn:
        return ok(alloc_svc.list_allocation_rules(conn, sku_id=sku_id))


@router.put("/allocation/rules")
def api_v127_allocation_rules_put(
    payload: dict[str, Any],
    user: dict[str, Any] = Depends(require_roles(*ROLE_SOP_WRITE)),
) -> Any:
    from backend.app.services import allocation as alloc_svc
    try:
        with db_session() as conn:
            return ok(
                alloc_svc.upsert_allocation_rules(
                    conn,
                    sku_id=str(payload.get("sku_id") or "*"),
                    rules=list(payload.get("rules") or []),
                    actor=str(user.get("display_name") or "S&OP计划员"),
                )
            )
    except ValueError as exc:
        return err("ALLOCATION_INVALID", str(exc), 422)


@router.post("/allocation/simulate")
def api_v127_allocation_simulate(
    payload: dict[str, Any],
    _user: dict[str, Any] = Depends(require_roles(*ROLE_SOP_WRITE)),
) -> dict[str, Any]:
    from backend.app.services import allocation as alloc_svc
    with db_session() as conn:
        return ok(
            alloc_svc.simulate_shortage_allocation(
                conn,
                sku_id=str(payload.get("sku_id") or "SKU-1001"),
                total_available_qty=float(payload.get("total_available_qty") or 500.0),
                channel_demands=payload.get("channel_demands"),
            )
        )


@router.get("/inventory-truth/kitting")
def api_inventory_truth_kitting(factory: str = Query(default="all")) -> dict[str, Any]:
    from backend.app.services import inventory_truth

    with db_session() as conn:
        return ok(inventory_truth.evaluate_wo_kitting(conn, factory=factory))


@router.get("/inventory-truth/fefo/{material_id}")
def api_inventory_truth_fefo(
    material_id: str,
    required_qty: float = Query(default=100.0, ge=0.0),
) -> dict[str, Any]:
    from backend.app.services import inventory_truth

    with db_session() as conn:
        return ok(inventory_truth.allocate_material_fefo(conn, material_id, required_qty=required_qty))


@router.get("/inventory-truth/shelf-life-risks")
def api_inventory_truth_shelf_life_risks() -> dict[str, Any]:
    from backend.app.services import inventory_truth

    with db_session() as conn:
        return ok(inventory_truth.scan_near_expiry_branches(conn, create_branches=False))


@router.post("/inventory-truth/near-expiry/scan")
def api_inventory_truth_near_expiry_scan(
    payload: dict[str, Any] | None = None,
    _user: dict[str, Any] = Depends(require_roles(*ROLE_SOP_WRITE)),
) -> dict[str, Any]:
    from backend.app.services import inventory_truth

    p = payload or {}
    with db_session() as conn:
        return ok(
            inventory_truth.scan_near_expiry_branches(
                conn,
                create_branches=bool(p.get("create_branches", True)),
                actor=str(p.get("actor") or _user.get("display_name") or "临期闭环引擎"),
            )
        )
