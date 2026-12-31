"""Wave 2A（Batch 2）：后半段闭环子路由（订单/申报/采购/死信重试/库存一本账/安灯）。"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query

from backend.app.api.auth_guard import (
    ROLE_EXEC_WRITE,
    ROLE_SOP_WRITE,
    require_authenticated,
    require_roles,
    trusted_actor_name,
)
from backend.app.api.deps import err, ok
from backend.app.db.connection import db_read_session, db_session
from backend.app.services import execution_loop

router = APIRouter()


@router.get("/execution/loop/overview")
def execution_loop_overview(
    factory: str = Query(default="all"),
    _user: dict[str, Any] = Depends(require_authenticated),
) -> dict[str, Any]:
    with db_session() as conn:
        return ok(execution_loop.get_execution_loop_overview(conn, factory=factory))


@router.get("/execution/customers")
def list_customers_api(_user: dict[str, Any] = Depends(require_authenticated)) -> dict[str, Any]:
    with db_read_session() as conn:
        return ok({"items": execution_loop.list_customers(conn)})


@router.post("/execution/customers")
def upsert_customer_api(
    body: dict[str, Any],
    user: dict[str, Any] = Depends(require_roles(*ROLE_SOP_WRITE, *ROLE_EXEC_WRITE)),
) -> Any:
    try:
        with db_session() as conn:
            return ok(
                execution_loop.upsert_customer(
                    conn,
                    customer_code=str(body.get("customer_code") or ""),
                    customer_name=str(body.get("customer_name") or ""),
                    channel=str(body.get("channel") or "商超"),
                    tier=str(body.get("tier") or "KA"),
                    credit_limit_yuan=float(body.get("credit_limit_yuan") or 0.0),
                    payment_terms_days=int(body.get("payment_terms_days") or 30),
                    actor=trusted_actor_name(user),
                )
            )
    except (ValueError, TypeError) as exc:
        return err("CUSTOMER_ERROR", str(exc), 422)


@router.get("/execution/sales-orders")
def list_sales_orders_api(
    limit: int = Query(default=80, ge=1, le=200),
    _user: dict[str, Any] = Depends(require_authenticated),
) -> dict[str, Any]:
    with db_read_session() as conn:
        return ok(execution_loop.list_sales_orders(conn, limit=limit))


@router.post("/execution/sales-orders")
def create_sales_order_api(
    body: dict[str, Any],
    user: dict[str, Any] = Depends(require_roles(*ROLE_SOP_WRITE, *ROLE_EXEC_WRITE)),
) -> Any:
    try:
        with db_session() as conn:
            return ok(
                execution_loop.create_multiline_sales_order(
                    conn,
                    customer_name=str(body.get("customer_name") or ""),
                    customer_code=str(body.get("customer_code") or ""),
                    channel=str(body.get("channel") or "商超"),
                    due_date=str(body.get("due_date") or ""),
                    priority=str(body.get("priority") or "高"),
                    lines=list(body.get("lines") or []),
                    notes=str(body.get("notes") or ""),
                    actor=trusted_actor_name(user),
                )
            )
    except (ValueError, TypeError) as exc:
        return err("SALES_ORDER_ERROR", str(exc), 422)


@router.post("/execution/sales-orders/{order_id}/cancel")
def cancel_sales_order_api(
    order_id: str,
    user: dict[str, Any] = Depends(require_roles(*ROLE_SOP_WRITE, *ROLE_EXEC_WRITE)),
) -> Any:
    try:
        with db_session() as conn:
            return ok(execution_loop.cancel_sales_order(conn, order_id, actor=trusted_actor_name(user)))
    except ValueError as exc:
        return err("SALES_ORDER_CANCEL_ERROR", str(exc), 422)


@router.get("/execution/sales-declarations")
def list_sales_declarations_api(_user: dict[str, Any] = Depends(require_authenticated)) -> dict[str, Any]:
    with db_read_session() as conn:
        return ok({"items": execution_loop.list_sales_declarations(conn)})


@router.post("/execution/sales-declarations")
def upsert_sales_declaration_api(
    body: dict[str, Any],
    user: dict[str, Any] = Depends(require_roles(*ROLE_SOP_WRITE)),
) -> Any:
    try:
        with db_session() as conn:
            return ok(
                execution_loop.upsert_sales_declaration(
                    conn,
                    sku_id=str(body.get("sku_id") or ""),
                    week_start=str(body.get("week_start") or ""),
                    channel=str(body.get("channel") or "全渠道"),
                    declared_qty=float(body.get("declared_qty") or 0.0),
                    notes=str(body.get("notes") or ""),
                    actor=trusted_actor_name(user),
                )
            )
    except (ValueError, TypeError) as exc:
        return err("DECLARATION_ERROR", str(exc), 422)


@router.get("/execution/suppliers")
def list_suppliers_api(_user: dict[str, Any] = Depends(require_authenticated)) -> dict[str, Any]:
    with db_read_session() as conn:
        return ok({"items": execution_loop.list_suppliers(conn)})


@router.post("/execution/suppliers")
def upsert_supplier_api(
    body: dict[str, Any],
    user: dict[str, Any] = Depends(require_roles(*ROLE_SOP_WRITE, *ROLE_EXEC_WRITE)),
) -> Any:
    try:
        with db_session() as conn:
            return ok(
                execution_loop.upsert_supplier(
                    conn,
                    supplier_code=str(body.get("supplier_code") or ""),
                    supplier_name=str(body.get("supplier_name") or ""),
                    material_id=str(body.get("material_id") or ""),
                    lead_time_days=int(body.get("lead_time_days") or 7),
                    moq=float(body.get("moq") or 100.0),
                    unit_price=float(body.get("unit_price") or 0.0),
                    weekly_capacity=float(body.get("weekly_capacity") or 0.0),
                    contact=str(body.get("contact") or ""),
                    actor=trusted_actor_name(user),
                )
            )
    except (ValueError, TypeError) as exc:
        return err("SUPPLIER_ERROR", str(exc), 422)


@router.get("/execution/purchase-orders")
def list_purchase_orders_api(_user: dict[str, Any] = Depends(require_authenticated)) -> dict[str, Any]:
    with db_read_session() as conn:
        return ok(execution_loop.list_purchase_orders(conn))


@router.post("/execution/purchase-orders")
def create_purchase_order_api(
    body: dict[str, Any],
    user: dict[str, Any] = Depends(require_roles(*ROLE_SOP_WRITE, *ROLE_EXEC_WRITE)),
) -> Any:
    try:
        with db_session() as conn:
            return ok(
                execution_loop.create_purchase_order(
                    conn,
                    supplier_code=str(body.get("supplier_code") or ""),
                    supplier_name=str(body.get("supplier_name") or ""),
                    material_id=str(body.get("material_id") or ""),
                    ordered_qty=float(body.get("ordered_qty") or 0.0),
                    unit_cost=float(body.get("unit_cost") or 0.0),
                    eta_date=str(body.get("eta_date") or ""),
                    notes=str(body.get("notes") or ""),
                    actor=trusted_actor_name(user),
                )
            )
    except (ValueError, TypeError) as exc:
        return err("PO_CREATE_ERROR", str(exc), 422)


@router.post("/execution/purchase-orders/{po_id}/receive")
def receive_purchase_order_api(
    po_id: str,
    body: dict[str, Any],
    user: dict[str, Any] = Depends(require_roles(*ROLE_EXEC_WRITE, *ROLE_SOP_WRITE)),
) -> Any:
    try:
        with db_session() as conn:
            return ok(
                execution_loop.receive_purchase_order(
                    conn,
                    po_id=po_id,
                    receive_qty=float(body.get("receive_qty") or 0.0),
                    qc_passed=bool(body.get("qc_passed", True)),
                    warehouse_code=str(body.get("warehouse_code") or "WH-DG"),
                    notes=str(body.get("notes") or ""),
                    actor=trusted_actor_name(user),
                )
            )
    except (ValueError, TypeError) as exc:
        return err("PO_RECEIVE_ERROR", str(exc), 422)


@router.post("/execution/outbox/{outbox_id}/retry")
def retry_outbox_api(
    outbox_id: str,
    user: dict[str, Any] = Depends(require_roles(*ROLE_EXEC_WRITE)),
) -> Any:
    try:
        with db_session() as conn:
            return ok(execution_loop.retry_outbox_item(conn, outbox_id, actor=trusted_actor_name(user)))
    except ValueError as exc:
        return err("OUTBOX_RETRY_ERROR", str(exc), 422)


@router.get("/execution/inventory-book")
def inventory_single_book_api(
    sku_id: str | None = Query(default=None),
    limit: int = Query(default=25, ge=1, le=100),
    _user: dict[str, Any] = Depends(require_authenticated),
) -> dict[str, Any]:
    with db_read_session() as conn:
        return ok(execution_loop.get_inventory_single_book(conn, sku_id=sku_id, limit=limit))


@router.post("/execution/inventory-book/{sku_id}/reconcile")
def reconcile_inventory_book_api(
    sku_id: str,
    user: dict[str, Any] = Depends(require_roles(*ROLE_EXEC_WRITE, *ROLE_SOP_WRITE)),
) -> Any:
    try:
        with db_session() as conn:
            return ok(execution_loop.reconcile_sku_single_book(conn, sku_id, actor=trusted_actor_name(user)))
    except ValueError as exc:
        return err("INV_BOOK_RECONCILE_ERROR", str(exc), 422)


@router.get("/execution/andon")
def list_andon_api(_user: dict[str, Any] = Depends(require_authenticated)) -> dict[str, Any]:
    with db_read_session() as conn:
        return ok({"items": execution_loop.list_andon_reports(conn)})


@router.post("/execution/andon")
def create_andon_api(
    body: dict[str, Any],
    user: dict[str, Any] = Depends(require_roles(*ROLE_EXEC_WRITE, *ROLE_SOP_WRITE)),
) -> Any:
    try:
        with db_session() as conn:
            return ok(
                execution_loop.create_andon_report(
                    conn,
                    line_code=str(body.get("line_code") or ""),
                    mo_id=str(body.get("mo_id") or ""),
                    incident_type=str(body.get("incident_type") or "设备异常"),
                    severity=str(body.get("severity") or "中"),
                    description=str(body.get("description") or ""),
                    photo_data_url=str(body.get("photo_data_url") or ""),
                    actor=trusted_actor_name(user),
                )
            )
    except ValueError as exc:
        return err("ANDON_ERROR", str(exc), 422)
