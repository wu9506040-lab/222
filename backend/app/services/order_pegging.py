"""客户订单级 Pegging 追溯与违约风险雷达（只读，兼容 PRAGMA query_only=ON 与空账套）。

将 APS 工单延期/缺料/质检隔离与真实销售订单（sales_orders）逐笔挂接，回答老板/销售最关心的 3 个问题：
1. 具体是哪个客户、哪张订单、多少钱（¥）会违约、预计晚几天？
2. 真正根因是缺料拦截、质检隔离、工单排程延期还是库存/在产不足？
3. 若出现争抢缺货，按渠道优先级（shortage_allocations）Fair-Share 分配能保住多少 KA 大客户销售额？
"""

from __future__ import annotations

import logging
import sqlite3
from collections import defaultdict
from datetime import date, timedelta
from typing import Any

from backend.app.core.industry_packs import get_platform_capabilities
from backend.app.db.connection import get_as_of_date
from backend.app.services import aps

_LOG = logging.getLogger(__name__)

_CLOSED_STATUSES = ("已取消", "取消", "cancelled", "canceled", "已发货", "已完成", "已关闭")


def _safe_date(val: Any, fallback: date) -> date:
    s = str(val or "")[:10]
    try:
        return date.fromisoformat(s)
    except Exception:
        return fallback


def get_at_risk_order_pegging(
    conn: sqlite3.Connection,
    *,
    factory: str = "all",
) -> dict[str, Any]:
    """只读计算客户订单级 Pegging 违约风险与 Fair-Share 保供机会。"""
    fac = (factory or "all").strip() or "all"
    caps = get_platform_capabilities(conn)
    uom = str((caps.get("uom") or {}).get("base_uom") or "箱")
    as_of_dt = _safe_date(get_as_of_date(conn), date.today())

    # 1) 读取 SKU 价格与工厂归属
    skus: dict[str, dict[str, Any]] = {}
    try:
        for r in conn.execute(
            "SELECT sku_id, sku_name, factory_code, COALESCE(unit_price, 0.0) AS unit_price, COALESCE(unit_cost, 0.0) AS unit_cost FROM skus"
        ).fetchall():
            skus[str(r["sku_id"])] = dict(r)
    except sqlite3.OperationalError as exc:
        _LOG.warning("order_pegging skus read skipped: %s", exc)

    # 2) 读取未关闭销售订单
    orders: list[dict[str, Any]] = []
    try:
        placeholders = ",".join("?" for _ in _CLOSED_STATUSES)
        rows = conn.execute(
            f"""
            SELECT order_id, customer, channel, sku_id, sku_name, qty,
                   COALESCE(shipped_qty, 0.0) AS shipped_qty,
                   due_date, priority, status, COALESCE(linked_mo, '') AS linked_mo
            FROM sales_orders
            WHERE COALESCE(status, '') NOT IN ({placeholders})
            ORDER BY due_date ASC, order_id ASC
            """,
            _CLOSED_STATUSES,
        ).fetchall()
        for r in rows:
            d = dict(r)
            s_info = skus.get(str(d["sku_id"])) or {}
            if fac != "all" and s_info.get("factory_code") and str(s_info["factory_code"]) != fac:
                continue
            orders.append(d)
    except sqlite3.OperationalError as exc:
        _LOG.warning("order_pegging sales_orders read skipped: %s", exc)

    if not orders:
        return {
            "is_blank": True,
            "factory": fac,
            "uom": uom,
            "summary": {
                "total_open_orders": 0,
                "at_risk_count": 0,
                "on_track_count": 0,
                "at_risk_sales_yuan": 0.0,
                "protected_ka_sales_yuan": 0.0,
                "top_risk_customers": [],
            },
            "at_risk_orders": [],
            "reallocation_opportunities": [],
        }

    # 3) 读取可用成品库存（#041: 剔除 qc_hold / 软预留）与 APS 排程快照
    stock_by_sku: dict[str, float] = {}
    try:
        for r in conn.execute(
            "SELECT sku_id, SUM(COALESCE(on_hand, 0.0) - COALESCE(qc_hold, 0.0)) AS oh FROM warehouse_sku_stock GROUP BY sku_id"
        ).fetchall():
            stock_by_sku[str(r["sku_id"])] = max(0.0, float(r["oh"] or 0.0))
    except sqlite3.OperationalError:
        for r in conn.execute(
            "SELECT sku_id, SUM(COALESCE(on_hand, 0.0)) AS oh FROM warehouse_sku_stock GROUP BY sku_id"
        ).fetchall():
            stock_by_sku[str(r["sku_id"])] = max(0.0, float(r["oh"] or 0.0))
    try:
        for r in conn.execute(
            "SELECT sku_id, SUM(COALESCE(qty, 0.0)) AS pq FROM atp_soft_pegs WHERE status = 'active' GROUP BY sku_id"
        ).fetchall():
            sid_p = str(r["sku_id"])
            if sid_p in stock_by_sku:
                stock_by_sku[sid_p] = max(0.0, stock_by_sku[sid_p] - float(r["pq"] or 0.0))
    except sqlite3.OperationalError as exc:
        _LOG.debug("order_pegging atp_soft_pegs read skipped: %s", exc)
    # #041: 预加载原料最晚在途 PO ETA 用于缺料工单真实延期天数穿透
    mat_eta_by_sku: dict[str, str] = {}
    try:
        for r in conn.execute(
            """
            SELECT b.sku_id, MAX(COALESCE(NULLIF(po.eta_date, ''), m.eta_date, '')) AS max_eta
            FROM bom_items b
            JOIN material_inventory m ON m.material_id = b.material_id
            LEFT JOIN mrp_purchase_orders po ON po.material_id = b.material_id AND po.status IN ('已下达', '部分到货')
            WHERE COALESCE(m.on_hand, 0) < COALESCE(m.safety_stock, 0) OR po.eta_date IS NOT NULL
            GROUP BY b.sku_id
            """
        ).fetchall():
            if r["max_eta"]:
                mat_eta_by_sku[str(r["sku_id"])] = str(r["max_eta"])[:10]
    except sqlite3.OperationalError as exc:
        _LOG.debug("order_pegging material PO ETA read skipped: %s", exc)

    aps_by_mo: dict[str, dict[str, Any]] = {}
    aps_by_sku: dict[str, list[dict[str, Any]]] = defaultdict(list)
    try:
        ov = aps.get_aps_overview(conn, factory=fac, horizon_days=14, include_alternatives=False)
        for it in (ov.get("active_plan") or {}).get("items") or []:
            mo_id = str(it.get("mo_id") or "")
            if mo_id:
                aps_by_mo[mo_id] = it
            aps_by_sku[str(it.get("sku_id") or "")].append(it)
    except Exception as exc:
        _LOG.warning("order_pegging aps read skipped: %s", exc)

    # 4) 读取渠道优先级规则（只读查询 shortage_allocations）
    ch_rank: dict[str, int] = {}
    try:
        for r in conn.execute(
            "SELECT channel_name, priority_rank FROM shortage_allocations WHERE sku_id = '*' ORDER BY priority_rank ASC"
        ).fetchall():
            ch_rank[str(r["channel_name"])] = int(r["priority_rank"] or 99)
    except sqlite3.OperationalError as _exc:
        _LOG.debug("ignored non-fatal error in services/order_pegging.py:125: %s", _exc)

    def _channel_priority(ch: str) -> int:
        c = (ch or "").strip()
        if c in ch_rank:
            return ch_rank[c]
        for k, v in ch_rank.items():
            if k and (k in c or c in k):
                return v
        if any(t in c for t in ("KA", "商超", "直供", "重点", "战略")):
            return 1
        if any(t in c for t in ("电商", "自营", "直营")):
            return 2
        return 3

    # 5) 逐笔订单挂接判定违约风险（#041: 在手与在制工单池双扣减，杜绝重复认领）
    remaining_stock = dict(stock_by_sku)
    remaining_mo_qty: dict[str, float] = {
        mid: max(0.0, float(it.get("plan_qty") or 0.0))
        for mid, it in aps_by_mo.items()
    }
    demand_by_sku: dict[str, list[dict[str, Any]]] = defaultdict(list)
    at_risk_orders: list[dict[str, Any]] = []
    cust_risk_map: dict[str, float] = defaultdict(float)

    for od in orders:
        oid = str(od["order_id"])
        sid = str(od["sku_id"])
        ch = str(od.get("channel") or "常规渠道")
        cust = str(od.get("customer") or ch)
        s_info = skus.get(sid) or {}
        u_price = float(s_info.get("unit_price") or 0.0)
        unpriced = u_price <= 0.0
        rem_qty = max(0.0, float(od.get("qty") or 0.0) - float(od.get("shipped_qty") or 0.0))
        if rem_qty <= 0.0:
            continue
        order_val = round(rem_qty * u_price, 0)
        due_dt = _safe_date(od.get("due_date"), as_of_dt)
        st_str = str(od.get("status") or "")
        linked_mo = str(od.get("linked_mo") or "")
        mo_item = aps_by_mo.get(linked_mo) if linked_mo else None
        if mo_item is None and aps_by_sku.get(sid):
            cands = sorted(aps_by_sku[sid], key=lambda x: str(x.get("end_date") or x.get("due_date") or "9999"))
            mo_item = next((c for c in cands if remaining_mo_qty.get(str(c.get("mo_id") or ""), 0.0) > 1e-6), cands[0])
            linked_mo = str(mo_item.get("mo_id") or "")

        demand_by_sku[sid].append(
            {
                "order_id": oid,
                "customer": cust,
                "channel": ch,
                "rank": _channel_priority(ch),
                "rem_qty": rem_qty,
                "unit_price": u_price,
                "order_val": order_val,
            }
        )

        # 扣减可用现货与在制工单余量池（#041）
        on_hand_avail = remaining_stock.get(sid, 0.0)
        stock_covered = min(on_hand_avail, rem_qty)
        remaining_stock[sid] = max(0.0, on_hand_avail - stock_covered)
        need_after_stock = max(0.0, rem_qty - stock_covered)
        mo_avail = remaining_mo_qty.get(linked_mo, 0.0) if linked_mo else 0.0
        mo_qty = min(mo_avail, need_after_stock)
        if linked_mo and mo_qty > 0:
            remaining_mo_qty[linked_mo] = max(0.0, mo_avail - mo_qty)
        mo_end_str = str((mo_item or {}).get("end_date") or (mo_item or {}).get("due_date") or "")[:10]
        mo_kit = str((mo_item or {}).get("kitting_status") or "待校验")
        mo_qms = float((mo_item or {}).get("qms_quarantined_qty") or 0.0)
        mo_status = str((mo_item or {}).get("status") or "")
        mo_on_time = (mo_item or {}).get("on_time", True)

        reasons: list[str] = []
        base_ready_dt = max(as_of_dt, _safe_date(mo_end_str, due_dt))
        proj_dt = base_ready_dt

        if st_str == "已逾期":
            reasons.append("订单已逾期")
            proj_dt = max(proj_dt, as_of_dt + timedelta(days=1))
        if st_str == "缺料待排" or mo_kit == "缺料" or mo_status in ("缺料待排", "缺料"):
            reasons.append("缺料拦截")
            po_eta_s = mat_eta_by_sku.get(sid, "")
            if po_eta_s:
                po_dt = _safe_date(po_eta_s, due_dt)
                proj_dt = max(proj_dt, po_dt + timedelta(days=1))
            else:
                proj_dt = max(proj_dt, base_ready_dt + timedelta(days=3))
        elif mo_kit == "部分齐套":
            reasons.append("部分齐套风险")
            proj_dt = max(proj_dt, base_ready_dt + timedelta(days=1))
        if mo_qms > 0:
            reasons.append("质检隔离")
            proj_dt = max(proj_dt, base_ready_dt + timedelta(days=2))
        if mo_item is not None and (mo_on_time is False or mo_status in ("排不下", "产能溢出")):
            reasons.append("工单排程延期")
            if mo_end_str:
                proj_dt = max(proj_dt, _safe_date(mo_end_str, due_dt))
            else:
                proj_dt = max(proj_dt, due_dt + timedelta(days=2))
        if not reasons and stock_covered + mo_qty < rem_qty:
            reasons.append("库存与在产不足")
            proj_dt = max(proj_dt, due_dt + timedelta(days=2))

        proj_ready = proj_dt.isoformat()
        delay_days = max(0, (proj_dt - due_dt).days)

        if reasons:
            cust_risk_map[cust] += order_val
            at_risk_orders.append(
                {
                    "order_id": oid,
                    "customer": cust,
                    "channel": ch,
                    "priority_rank": _channel_priority(ch),
                    "sku_id": sid,
                    "sku_name": str(od.get("sku_name") or s_info.get("sku_name") or sid),
                    "qty": round(rem_qty, 0),
                    "order_value_yuan": order_val,
                    "due_date": due_dt.isoformat(),
                    "projected_ready_date": proj_ready,
                    "delay_days": delay_days,
                    "delay_label": f"预计晚 {delay_days} 天" if delay_days > 0 else "交期未延（存在前置风险）",
                    "unpriced": unpriced,
                    "risk_reason": " / ".join(reasons),
                    "linked_mo": linked_mo,
                    "line_code": str((mo_item or {}).get("line_code") or ""),
                    "status": st_str,
                }
            )

    at_risk_orders.sort(key=lambda x: (x["priority_rank"], -float(x["order_value_yuan"]), -int(x["delay_days"])))

    # 6) 计算 Fair-Share 渠道优先级保供机会
    realloc_opps: list[dict[str, Any]] = []
    protected_ka_yuan = 0.0
    for sid, dlist in demand_by_sku.items():
        tot_dem = sum(x["rem_qty"] for x in dlist)
        mo_sup = sum(float(m.get("plan_qty") or 0.0) for m in aps_by_sku.get(sid, []))
        tot_sup = stock_by_sku.get(sid, 0.0) + mo_sup
        if tot_dem <= tot_sup or len(dlist) < 2:
            continue
        shortfall = round(tot_dem - tot_sup, 0)
        sorted_d = sorted(dlist, key=lambda x: (x["rank"], -x["order_val"]))
        rem_sup = tot_sup
        ka_saved = 0.0
        breakdown: list[dict[str, Any]] = []
        for item in sorted_d:
            alloc = min(rem_sup, item["rem_qty"])
            rem_sup = max(0.0, rem_sup - alloc)
            if item["rank"] == 1:
                ka_saved += alloc * item["unit_price"]
            breakdown.append(
                {
                    "order_id": item["order_id"],
                    "channel": item["channel"],
                    "priority_rank": item["rank"],
                    "demand_qty": round(item["rem_qty"], 0),
                    "allocated_qty": round(alloc, 0),
                }
            )
        protected_ka_yuan += ka_saved
        realloc_opps.append(
            {
                "sku_id": sid,
                "sku_name": str((skus.get(sid) or {}).get("sku_name") or sid),
                "total_demand_qty": round(tot_dem, 0),
                "total_supply_qty": round(tot_sup, 0),
                "shortfall_qty": shortfall,
                "protected_ka_sales_yuan": round(ka_saved, 0),
                "channel_breakdown": breakdown[:6],
            }
        )

    top_custs = [
        {"customer": k, "at_risk_sales_yuan": round(v, 0)}
        for k, v in sorted(cust_risk_map.items(), key=lambda kv: -kv[1])[:5]
    ]

    return {
        "is_blank": False,
        "factory": fac,
        "uom": uom,
        "summary": {
            "total_open_orders": len(orders),
            "at_risk_count": len(at_risk_orders),
            "on_track_count": max(0, len(orders) - len(at_risk_orders)),
            "at_risk_sales_yuan": round(sum(float(x["order_value_yuan"]) for x in at_risk_orders), 0),
            "protected_ka_sales_yuan": round(protected_ka_yuan, 0),
            "top_risk_customers": top_custs,
        },
        "at_risk_orders": at_risk_orders[:100],
        "reallocation_opportunities": realloc_opps[:12],
    }
