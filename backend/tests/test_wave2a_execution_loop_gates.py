"""Wave 2A（Batch 2：A1-A9, A24）真实新建多行订单端到端闭环门禁测试。"""

from __future__ import annotations

from backend.app.db.connection import db_session
from backend.app.services import core_loop, execution_loop


def test_wave2a_end_to_end_order_to_shipment_closure() -> None:
    """用一张全新创建的 2 行销售订单从头走到底：客户→多行订单→申报→供应商→PO部分收货→报工→入库建批→按单发货→Outbox重试→安灯→一本账。"""
    with db_session() as conn:
        execution_loop.ensure_wave2a_schema(conn)

        # A1: 新建客户 + 2 行多品销售订单
        cust = execution_loop.upsert_customer(
            conn, customer_code="C-TEST-2A", customer_name="华东联华测试", channel="商超", tier="KA", actor="测试员"
        )
        assert cust["customer_code"] == "C-TEST-2A"

        so = execution_loop.create_multiline_sales_order(
            conn,
            customer_name="华东联华测试",
            customer_code="C-TEST-2A",
            channel="商超",
            due_date="2026-12-28",
            lines=[{"sku_id": "SKU-1001", "qty": 20}, {"sku_id": "SKU-1002", "qty": 15}],
            actor="测试员",
        )
        assert len(so["lines"]) == 2
        oid1 = so["lines"][0]["order_id"]

        # A2: 真实销售申报
        decl = execution_loop.upsert_sales_declaration(
            conn, sku_id="SKU-1001", week_start="2026-12-14", channel="全渠道", declared_qty=1234, actor="销售员"
        )
        assert float(decl["declared_qty"]) == 1234.0

        # A4 + A3: 新建供应商 + PO 下发 + 部分收货
        mat_row = conn.execute("SELECT material_id, on_hand, in_transit FROM material_inventory ORDER BY material_id LIMIT 1").fetchone()
        assert mat_row is not None
        mid = str(mat_row["material_id"])
        oh0 = float(mat_row["on_hand"] or 0.0)
        it0 = float(mat_row["in_transit"] or 0.0)

        execution_loop.upsert_supplier(
            conn, supplier_code="SUP-2A", supplier_name="测试主供2A", material_id=mid, lead_time_days=5, moq=50, actor="采购员"
        )
        po_res = execution_loop.create_purchase_order(
            conn, supplier_code="SUP-2A", supplier_name="测试主供2A", material_id=mid, ordered_qty=200, actor="采购员"
        )
        po_id = po_res["po"]["po_id"]
        assert abs(po_res["in_transit_after"] - (it0 + 200.0)) < 0.01

        rcv = execution_loop.receive_purchase_order(conn, po_id=po_id, receive_qty=80, qc_passed=True, actor="收货员")
        assert rcv["status"] == "部分到货"
        assert abs(rcv["on_hand_after"] - (oh0 + 80.0)) < 0.01
        assert abs(rcv["in_transit_after"] - (it0 + 120.0)) < 0.01

        # A6 + A7: 找一张 SKU-1001 未完工工单执行报工 + 完工入库放行
        wo_row = conn.execute(
            "SELECT mo_id, plan_qty FROM work_orders WHERE sku_id = 'SKU-1001' AND plan_qty >= 25 ORDER BY mo_id LIMIT 1"
        ).fetchone()
        assert wo_row is not None
        mo_id = str(wo_row["mo_id"])
        rpt = core_loop.report_work_order(conn, mo_id=mo_id, good_qty=25, scrap_qty=1, actual_hours=1.5, operator="班长")
        assert float(rpt["completed_qty"]) >= 25.0

        rcp = core_loop.receipt_finished_goods(
            conn, mo_id=mo_id, qty=25, warehouse_code="WH-DG", auto_release=True, operator="仓管员"
        )
        assert rcp["status"] == "已放行"

        # A8: 对新建的销售订单行按单发货 + 核算真实发货准时率
        ship = core_loop.ship_sales_order(
            conn, order_id=oid1, qty=20, warehouse_code="WH-DG", actor="发货员", refresh_forecast=False
        )
        assert float(ship.get("qty") or 0.0) >= 20.0
        otd = execution_loop.get_real_shipment_otd(conn)
        assert otd["shipped_count"] >= 1
        assert otd["real_shipment_otd_pct"] is not None

        # A5: Outbox 死信重试
        conn.execute(
            "INSERT OR REPLACE INTO connector_outbox (outbox_id, connector_id, idempotency_key, payload_json, status, retry_count, max_retries, next_retry_at, last_http_code, last_error, created_at, delivered_at) "
            "VALUES ('OBX-TEST-2A', 'MES-01', 'idem-2a', '{}', 'dead_letter', 0, 3, '', 500, 'timeout', '2026-12-07', '')"
        )
        retried = execution_loop.retry_outbox_item(conn, "OBX-TEST-2A", actor="排程主管")
        assert retried["status"] == "delivered"

        # A24: 车间安灯上报
        andon = execution_loop.create_andon_report(
            conn, line_code="L1", mo_id=mo_id, incident_type="设备异常", severity="高", description="封口机温度波动", actor="操作工"
        )
        assert andon["andon_id"].startswith("ANDON-")

        # A9: 库存一本账对账
        bk = execution_loop.get_inventory_single_book(conn, sku_id="SKU-1001", limit=5)
        assert len(bk["items"]) == 1
        assert len(bk["ledgers"]) >= 1

        # 事务回滚，保持测试库干净
        conn.rollback()
