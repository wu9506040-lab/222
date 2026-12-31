"""Wave 4A 客户订单与谱系追溯服务（M13 客户/多行PO/MOQ整箱/分批交付 & M14 BOM版本生效日/批次谱系/客户锁批）。"""

from __future__ import annotations

import datetime as dt
import math
import sqlite3
import uuid
from typing import Any

from backend.app.db.cache import bump_write_version
from backend.app.db.connection import append_audit
from backend.app.db import wave4a_seed
from backend.app.db.wave4a_seed import ensure_wave4a_demo_seeded
from backend.app.services import execution_loop, mfg_modeling


def _now_iso() -> str:
    return dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


# ─────────────────────────────────────────────────────────────────────────────
# M13: 客户主数据 + 多行 PO 头行 + SKU 级 MOQ / 整箱校验 + 分批交付
# ─────────────────────────────────────────────────────────────────────────────
def get_customer_po_board(conn: sqlite3.Connection) -> dict[str, Any]:
    ensure_wave4a_demo_seeded(conn)
    customers = [
        dict(r)
        for r in conn.execute("SELECT * FROM customers ORDER BY tier, customer_code").fetchall()
    ]
    headers = [
        dict(r)
        for r in conn.execute("SELECT * FROM sales_order_headers ORDER BY order_date DESC, header_id DESC").fetchall()
    ]
    lines_by_hdr: dict[str, list[dict[str, Any]]] = {}
    line_rows = conn.execute(
        """
        SELECT o.order_id, o.header_id, o.customer, o.channel, o.sku_id, o.sku_name,
               o.qty, o.unit, o.due_date, o.priority, o.status,
               COALESCE(o.shipped_qty, 0) AS shipped_qty,
               COALESCE(s.moq_qty, 100) AS moq_qty,
               COALESCE(s.order_multiple_qty, 10) AS order_multiple_qty
        FROM sales_orders o
        LEFT JOIN skus s ON s.sku_id = o.sku_id
        WHERE COALESCE(o.header_id, '') != ''
        ORDER BY o.header_id, o.order_id
        """
    ).fetchall()
    dlv_by_order: dict[str, list[dict[str, Any]]] = {}
    for d in conn.execute("SELECT * FROM sales_order_deliveries ORDER BY order_id, batch_seq").fetchall():
        dlv_by_order.setdefault(str(d["order_id"]), []).append(dict(d))

    for lr in line_rows:
        item = dict(lr)
        item["deliveries"] = dlv_by_order.get(str(lr["order_id"]), [])
        item["remaining_qty"] = round(max(0.0, float(lr["qty"] or 0.0) - float(lr["shipped_qty"] or 0.0)), 1)
        lines_by_hdr.setdefault(str(lr["header_id"]), []).append(item)

    for h in headers:
        h_lines = lines_by_hdr.get(str(h["header_id"]), [])
        h["lines"] = h_lines
        h["line_count"] = len(h_lines)
        h["total_qty"] = round(sum(float(x["qty"] or 0.0) for x in h_lines), 1)
        h["total_shipped_qty"] = round(sum(float(x["shipped_qty"] or 0.0) for x in h_lines), 1)

    sku_rules = [
        dict(r)
        for r in conn.execute(
            """
            SELECT sku_id, sku_name, category, COALESCE(moq_qty, 100) AS moq_qty,
                   COALESCE(order_multiple_qty, 10) AS order_multiple_qty,
                   COALESCE(carton_qty, 12) AS carton_qty
            FROM skus WHERE COALESCE(item_type, 'FG') != 'SFG'
            ORDER BY sku_id LIMIT 25
            """
        ).fetchall()
    ]
    return {"customers": customers, "purchase_orders": headers, "sku_order_rules": sku_rules}


def upsert_customer(
    conn: sqlite3.Connection,
    *,
    customer_code: str,
    customer_name: str,
    channel: str,
    tier: str = "A级核心",
    credit_limit_yuan: float = 2000000.0,
    payment_terms_days: int = 30,
    actor: str = "客服主管",
) -> dict[str, Any]:
    ensure_wave4a_demo_seeded(conn)
    code = customer_code.strip().upper()
    if not code or not customer_name.strip():
        raise ValueError("客户编码与客户名称不能为空")
    now_iso = _now_iso()
    execution_loop.upsert_customer_record(
        conn,
        customer_code=code,
        customer_name=customer_name.strip(),
        channel=channel.strip() or "商超KA",
        tier=tier,
        credit_limit_yuan=float(credit_limit_yuan),
        payment_terms_days=int(payment_terms_days),
        now_iso=now_iso,
    )
    append_audit(
        conn, actor=actor, action_type="维护客户主数据", target_obj=code,
        before_val="", after_val=f"{customer_name} · {channel} · {tier} · 授信 ¥{credit_limit_yuan:,.0f}",
        approval_status="已生效", notes="M13 客户主数据维护",
    )
    return {"customer_code": code, "customer_name": customer_name.strip(), "channel": channel, "tier": tier}


def create_multiline_po(
    conn: sqlite3.Connection,
    *,
    customer_code: str,
    due_date: str,
    lines: list[dict[str, Any]],
    priority: str = "高",
    notes: str = "",
    auto_round_carton: bool = False,
    actor: str = "客服主管",
) -> dict[str, Any]:
    """创建多行 PO 头行，强制执行 SKU 级 MOQ 与整箱倍数校验。"""
    ensure_wave4a_demo_seeded(conn)
    cust = conn.execute("SELECT * FROM customers WHERE customer_code = ?", (customer_code,)).fetchone()
    if not cust:
        raise ValueError(f"未找到客户编码 {customer_code}")
    if not lines:
        raise ValueError("多行 PO 至少需要 1 条订单行")

    validated_lines = []
    violations = []
    for idx, ln in enumerate(lines, start=1):
        sku_id = str(ln.get("sku_id") or "").strip()
        qty = float(ln.get("qty") or 0.0)
        sku = conn.execute(
            "SELECT sku_id, sku_name, unit, COALESCE(moq_qty, 100) AS moq_qty, COALESCE(order_multiple_qty, 10) AS order_multiple_qty FROM skus WHERE sku_id = ?",
            (sku_id,),
        ).fetchone()
        if not sku:
            violations.append(f"第 {idx} 行：SKU {sku_id} 不存在")
            continue
        moq = float(sku["moq_qty"] or 100.0)
        mult = max(1.0, float(sku["order_multiple_qty"] or 10.0))
        if qty < moq:
            if auto_round_carton:
                qty = moq
            else:
                violations.append(f"第 {idx} 行 {sku_id} 数量 {qty} 低于 SKU 最小起订量 MOQ({moq})")
        rem = round(qty % mult, 4)
        if rem > 1e-3 and abs(rem - mult) > 1e-3:
            suggested = math.ceil(qty / mult) * mult
            if auto_round_carton:
                qty = suggested
            else:
                violations.append(f"第 {idx} 行 {sku_id} 数量 {qty} 不满足整箱倍数({mult})，建议向上取整为 {suggested}")
        validated_lines.append({
            "sku_id": sku_id,
            "sku_name": str(sku["sku_name"]),
            "unit": str(sku["unit"] or "箱"),
            "qty": round(qty, 1),
            "due_date": str(ln.get("due_date") or due_date),
            "split_batches": max(1, min(4, int(ln.get("split_batches") or 1))),
        })

    if violations:
        raise ValueError("MOQ/整箱校验未通过：" + "；".join(violations))

    hid = f"PO-{dt.datetime.now().strftime('%Y%m')}-{uuid.uuid4().hex[:4].upper()}"
    today_s = dt.date.today().isoformat()
    now_iso = _now_iso()
    execution_loop.insert_sales_order_header_record(
        conn,
        header_id=hid,
        customer_code=customer_code,
        customer_name=str(cust["customer_name"]),
        channel=str(cust["channel"]),
        order_date=today_s,
        due_date=due_date,
        priority=priority,
        notes=notes,
        actor=actor,
        now_iso=now_iso,
    )
    created_orders = []
    for idx, vl in enumerate(validated_lines, start=1):
        oid = f"SO-{hid[-4:]}-{idx:02d}"
        wave4a_seed.insert_sales_order_line_record(
            conn,
            order_id=oid,
            customer=str(cust["customer_name"]),
            channel=str(cust["channel"]),
            sku_id=vl["sku_id"],
            sku_name=vl["sku_name"],
            qty=vl["qty"],
            unit=vl["unit"],
            order_date=today_s,
            due_date=vl["due_date"],
            priority=priority,
            notes=notes or f"多行PO {hid}",
            header_id=hid,
        )
        # Create partial delivery batches if split_batches > 1
        nb = vl["split_batches"]
        per = round(vl["qty"] / nb, 1)
        for bseq in range(1, nb + 1):
            bqty = round(vl["qty"] - per * (nb - 1), 1) if bseq == nb else per
            conn.execute(
                """
                INSERT INTO sales_order_deliveries
                (delivery_id, order_id, header_id, batch_seq, planned_date, planned_qty, shipped_qty, status, notes, created_at)
                VALUES (?, ?, ?, ?, ?, ?, 0, '待发运', ?, ?)
                """,
                (f"DLV-{oid}-{bseq}", oid, hid, bseq, vl["due_date"], bqty, f"第 {bseq}/{nb} 批交付", now_iso),
            )
        created_orders.append({"order_id": oid, **vl})

    bump_write_version(conn)
    append_audit(
        conn, actor=actor, action_type="创建多行客户PO", target_obj=hid,
        before_val="", after_val=f"{cust['customer_name']} · {len(created_orders)} 行 · 总量 {sum(x['qty'] for x in created_orders)}",
        approval_status="已生效", notes="M13 MOQ/整箱校验通过并建单",
    )
    return {"header_id": hid, "customer_name": str(cust["customer_name"]), "lines": created_orders}


def record_po_batch_delivery(
    conn: sqlite3.Connection,
    *,
    order_id: str,
    ship_qty: float,
    notes: str = "",
    actor: str = "发运专员",
) -> dict[str, Any]:
    """登记分批交付实绩，更新订单行已发数量与订单头交付状态。"""
    ensure_wave4a_demo_seeded(conn)
    if ship_qty <= 0:
        raise ValueError("本次发运数量必须大于 0")
    so = conn.execute("SELECT order_id, header_id, qty, COALESCE(shipped_qty, 0) AS shipped_qty FROM sales_orders WHERE order_id = ?", (order_id,)).fetchone()
    if not so:
        raise ValueError(f"未找到订单行 {order_id}")
    total_qty = float(so["qty"] or 0.0)
    prev_shipped = float(so["shipped_qty"] or 0.0)
    new_shipped = round(min(total_qty, prev_shipped + ship_qty), 1)
    new_status = "已完结" if new_shipped >= total_qty - 1e-6 else "部分交付"
    now_iso = _now_iso()

    wave4a_seed.update_sales_order_shipment_record(
        conn,
        order_id=order_id,
        shipped_qty=new_shipped,
        shipped_at=now_iso,
        status=new_status,
    )
    # Mark earliest pending delivery batch or insert a new batch record
    pending_dlv = conn.execute(
        "SELECT delivery_id FROM sales_order_deliveries WHERE order_id = ? AND status != '已发运' ORDER BY batch_seq ASC LIMIT 1",
        (order_id,),
    ).fetchone()
    if pending_dlv:
        conn.execute(
            "UPDATE sales_order_deliveries SET shipped_qty = ?, status = '已发运', notes = ? WHERE delivery_id = ?",
            (ship_qty, notes or "分批实发完成", str(pending_dlv["delivery_id"])),
        )
    else:
        did = f"DLV-{order_id}-{uuid.uuid4().hex[:3].upper()}"
        conn.execute(
            """
            INSERT INTO sales_order_deliveries
            (delivery_id, order_id, header_id, batch_seq, planned_date, planned_qty, shipped_qty, status, notes, created_at)
            VALUES (?, ?, ?, 9, ?, ?, ?, '已发运', ?, ?)
            """,
            (did, order_id, str(so["header_id"] or ""), dt.date.today().isoformat(), ship_qty, ship_qty, notes or "追加分批实发", now_iso),
        )
    if so["header_id"]:
        rem_lines = conn.execute(
            "SELECT COUNT(*) FROM sales_orders WHERE header_id = ? AND COALESCE(shipped_qty, 0) < qty - 0.01",
            (str(so["header_id"]),),
        ).fetchone()[0]
        hdr_status = "已完结" if rem_lines == 0 else "部分交付"
        execution_loop.update_sales_order_header_status(conn, str(so["header_id"]), hdr_status)
    bump_write_version(conn)
    return {"order_id": order_id, "shipped_qty": new_shipped, "total_qty": total_qty, "status": new_status}


# ─────────────────────────────────────────────────────────────────────────────
# M14: BOM 版本生效日（在制指向旧版）+ 批次谱系 + 客户指定批锁定
# ─────────────────────────────────────────────────────────────────────────────
def get_bom_versions_and_genealogy(
    conn: sqlite3.Connection,
    *,
    sku_id: str = "",
    trace_query: str = "",
) -> dict[str, Any]:
    ensure_wave4a_demo_seeded(conn)
    if not sku_id:
        first_bom = conn.execute("SELECT sku_id FROM bom_versions ORDER BY id ASC LIMIT 1").fetchone()
        sku_id = str(first_bom["sku_id"]) if first_bom else ""
    bom_rows = conn.execute(
        """
        SELECT sku_id, sku_name, COALESCE(bom_version, 'V1.0') AS bom_version,
               COALESCE(effective_from, '2026-01-01') AS effective_from,
               COALESCE(effective_to, '2099-12-31') AS effective_to,
               material_id, material_name, usage_per_unit, unit, scrap_rate, notes
        FROM bom_versions
        WHERE sku_id = ?
        ORDER BY bom_version ASC, material_id ASC
        """,
        (sku_id,),
    ).fetchall()
    versions_map: dict[str, dict[str, Any]] = {}
    for b in bom_rows:
        ver = str(b["bom_version"])
        if ver not in versions_map:
            versions_map[ver] = {
                "bom_version": ver,
                "sku_id": str(b["sku_id"]),
                "sku_name": str(b["sku_name"]),
                "effective_from": str(b["effective_from"]),
                "effective_to": str(b["effective_to"]),
                "notes": str(b["notes"] or ""),
                "items": [],
            }
        versions_map[ver]["items"].append(dict(b))

    # Work orders showing in-progress locked to old version vs new MOs using new version
    mo_versions = [
        dict(r)
        for r in conn.execute(
            """
            SELECT mo_id, sku_id, sku_name, line_code, plan_qty, due_date, is_frozen,
                   COALESCE(exec_status, '待开工') AS exec_status,
                   COALESCE(bom_version_locked, 'V1.0') AS bom_version_locked
            FROM work_orders
            WHERE sku_id = ?
            ORDER BY due_date ASC LIMIT 12
            """,
            (sku_id,),
        ).fetchall()
    ]

    # Batch genealogy (supports forward by material_lot_no or backward by fg_batch_no / mo_id)
    q = trace_query.strip()
    if q:
        like_q = f"%{q}%"
        gen_rows = [
            dict(r)
            for r in conn.execute(
                """
                SELECT * FROM batch_genealogy
                WHERE fg_batch_no LIKE ? OR material_lot_no LIKE ? OR mo_id LIKE ? OR fg_sku_id LIKE ?
                ORDER BY id DESC LIMIT 40
                """,
                (like_q, like_q, like_q, like_q),
            ).fetchall()
        ]
    else:
        gen_rows = [
            dict(r)
            for r in conn.execute("SELECT * FROM batch_genealogy ORDER BY id DESC LIMIT 30").fetchall()
        ]

    locks = [
        dict(r)
        for r in conn.execute("SELECT * FROM customer_batch_locks ORDER BY created_at DESC LIMIT 30").fetchall()
    ]
    return {
        "sku_id": sku_id,
        "bom_versions": list(versions_map.values()),
        "work_order_version_bindings": mo_versions,
        "batch_genealogy": gen_rows,
        "customer_batch_locks": locks,
    }


def create_bom_version(
    conn: sqlite3.Connection,
    *,
    sku_id: str,
    new_version: str,
    effective_from: str,
    usage_multiplier: float = 1.0,
    notes: str = "",
    actor: str = "工艺工程师",
) -> dict[str, Any]:
    """发布新 BOM 版本与生效日：强制冻结/在制工单继续锁定旧版，生效日后的未冻结新单自动指向新版。"""
    ensure_wave4a_demo_seeded(conn)
    ver = new_version.strip().upper()
    if not ver:
        raise ValueError("新版本号不能为空")
    src = conn.execute(
        "SELECT * FROM bom_versions WHERE sku_id = ? ORDER BY bom_version DESC",
        (sku_id,),
    ).fetchall()
    if not src:
        raise ValueError(f"未找到 SKU {sku_id} 的基线 BOM")
    latest_ver = str(src[0]["bom_version"] or "V1.0")
    src_latest = [r for r in src if str(r["bom_version"] or "V1.0") == latest_ver]

    # Close previous version's effective_to = effective_from - 1 day
    eff_d = dt.date.fromisoformat(effective_from)
    prev_end = (eff_d - dt.timedelta(days=1)).isoformat()
    conn.execute(
        "UPDATE bom_versions SET effective_to = ? WHERE sku_id = ? AND bom_version = ?",
        (prev_end, sku_id, latest_ver),
    )
    mult = max(0.5, min(2.0, float(usage_multiplier)))
    for b in src_latest:
        conn.execute(
            """
            INSERT INTO bom_versions
            (sku_id, sku_name, bom_version, effective_from, effective_to, material_id, material_name,
             usage_per_unit, unit, scrap_rate, notes, created_at)
            VALUES (?, ?, ?, ?, '2099-12-31', ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                str(b["sku_id"]), str(b["sku_name"]), ver, effective_from,
                str(b["material_id"]), str(b["material_name"]),
                round(float(b["usage_per_unit"] or 0.1) * mult, 4), str(b["unit"]),
                float(b["scrap_rate"] or 0.02), notes or f"{ver} 自 {effective_from} 起生效", _now_iso(),
            ),
        )
    # In-progress / frozen work orders stay locked on old version; flexible future MOs switch to new version
    switched_mos = mfg_modeling.update_work_order_bom_version_lock(
        conn, sku_id=sku_id, bom_version=ver, effective_from=effective_from
    )
    kept_old_mos = conn.execute(
        "SELECT COUNT(*) FROM work_orders WHERE sku_id = ? AND (is_frozen = 1 OR due_date < ?)",
        (sku_id, effective_from),
    ).fetchone()[0]
    bump_write_version(conn)
    append_audit(
        conn, actor=actor, action_type="发布BOM新版本", target_obj=f"{sku_id}:{ver}",
        before_val=f"旧版 {latest_ver} 截止 {prev_end}（保留 {kept_old_mos} 张在制/冻结工单）",
        after_val=f"新版 {ver} 自 {effective_from} 生效（自动切换 {switched_mos} 张未来弹性工单）",
        approval_status="已生效", notes=notes,
    )
    return {
        "sku_id": sku_id,
        "new_version": ver,
        "effective_from": effective_from,
        "kept_old_version_mos": int(kept_old_mos),
        "switched_new_version_mos": switched_mos,
    }


def lock_customer_batch(
    conn: sqlite3.Connection,
    *,
    customer_code: str,
    order_id: str,
    sku_id: str,
    batch_no: str,
    locked_qty: float,
    reason: str = "",
    actor: str = "大客户计划员",
) -> dict[str, Any]:
    ensure_wave4a_demo_seeded(conn)
    if locked_qty <= 0:
        raise ValueError("锁批数量必须大于 0")
    cust = conn.execute("SELECT customer_name FROM customers WHERE customer_code = ?", (customer_code,)).fetchone()
    cname = str(cust["customer_name"]) if cust else customer_code
    batch = conn.execute("SELECT batch_no, sku_id, remaining_qty FROM finished_goods_batches WHERE batch_no = ?", (batch_no,)).fetchone()
    if not batch:
        raise ValueError(f"未找到成品批次 {batch_no}")
    already_locked = float(
        conn.execute("SELECT COALESCE(SUM(locked_qty), 0) FROM customer_batch_locks WHERE batch_no = ? AND status = '已锁定'", (batch_no,)).fetchone()[0]
    )
    avail = float(batch["remaining_qty"] or 0.0) - already_locked
    if locked_qty > avail + 1e-6:
        raise ValueError(f"锁批数量 {locked_qty} 超过批次未锁定余量 {round(max(0.0, avail), 1)}")

    lid = f"LCK-{dt.datetime.now().strftime('%Y%m%d')}-{uuid.uuid4().hex[:4].upper()}"
    now_iso = _now_iso()
    conn.execute(
        """
        INSERT INTO customer_batch_locks
        (lock_id, customer_code, customer_name, order_id, sku_id, batch_no, locked_qty, reason, status, created_by, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, '已锁定', ?, ?)
        """,
        (lid, customer_code, cname, order_id, str(batch["sku_id"]), batch_no, locked_qty, reason or "客户指定专批锁定", actor, now_iso),
    )
    append_audit(
        conn, actor=actor, action_type="客户指定批锁定", target_obj=lid,
        before_val=f"批次 {batch_no} 未锁余量 {round(avail, 1)}",
        after_val=f"锁定 {locked_qty} 给 {cname}（订单 {order_id}）",
        approval_status="已生效", notes=reason,
    )
    return {"lock_id": lid, "customer_name": cname, "batch_no": batch_no, "locked_qty": locked_qty, "status": "已锁定"}


def release_customer_batch_lock(conn: sqlite3.Connection, *, lock_id: str, actor: str = "大客户计划员") -> dict[str, Any]:
    ensure_wave4a_demo_seeded(conn)
    row = conn.execute("SELECT * FROM customer_batch_locks WHERE lock_id = ?", (lock_id,)).fetchone()
    if not row:
        raise ValueError(f"未找到锁批记录 {lock_id}")
    conn.execute("UPDATE customer_batch_locks SET status = '已释放' WHERE lock_id = ?", (lock_id,))
    append_audit(
        conn, actor=actor, action_type="释放客户指定批锁定", target_obj=lock_id,
        before_val=f"{row['customer_name']} 锁定 {row['batch_no']} ({row['locked_qty']})",
        after_val="已释放回通用可用批次池", approval_status="已生效", notes="M14 解锁",
    )
    return {"lock_id": lock_id, "status": "已释放"}
