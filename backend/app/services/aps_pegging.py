"""APS 工单分类口径与食品行业 Pegging / 多工序路线 / BOM 损耗装配模块（从 aps.py 拆分）。"""

from __future__ import annotations

import sqlite3
from datetime import date, timedelta
from typing import Any

# 工单交付状态唯一真值分类器：总览、APS 顶部白盒、异常池、瓶颈归因全部复用本函数，禁止各处自写一套
WORK_ORDER_BUCKET_ORDER: tuple[tuple[str, str], ...] = (
    ("on_time", "准时就绪"),
    ("late", "预计延期"),
    ("overflow", "产能溢出·排不下"),
    ("shortage", "缺料拦截"),
    ("other", "其他待排"),
)


def classify_work_order_bucket(item: dict[str, Any]) -> str:
    """单笔工单互斥归类：已排产→准时/延期；缺料→缺料拦截；排不下→产能溢出；其余→其他。"""
    status = str(item.get("status") or "")
    kitting = str(item.get("kitting_status") or "")
    if status == "已排产":
        return "on_time" if item.get("on_time") else "late"
    if status in ("缺料待排", "缺料") or (kitting == "缺料" and status != "已排产"):
        return "shortage"
    if status in ("排不下", "产能溢出"):
        return "overflow"
    return "other"


def build_work_order_breakdown(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """生成 5 类互斥拆解（计数 / 箱数 / 明细单号），子项合计严格等于全量工单。"""
    labels = dict(WORK_ORDER_BUCKET_ORDER)
    acc: dict[str, dict[str, Any]] = {
        k: {"count": 0, "qty": 0.0, "mo_ids": []} for k, _ in WORK_ORDER_BUCKET_ORDER
    }
    for it in items:
        k = classify_work_order_bucket(it)
        acc[k]["count"] += 1
        acc[k]["qty"] += float(it.get("plan_qty") or 0.0)
        acc[k]["mo_ids"].append(str(it.get("mo_id") or ""))
    return [
        {
            "key": k,
            "label": labels[k],
            "count": int(acc[k]["count"]),
            "qty": round(float(acc[k]["qty"]), 1),
            "mo_ids": list(acc[k]["mo_ids"]),
        }
        for k, _ in WORK_ORDER_BUCKET_ORDER
    ]



_DEFAULT_GENERIC_ROUTE: list[tuple[str, float, float, str]] = [
    ("前道加工", 0.35, 0.0, "主加工工位"),
    ("检验静置", 0.0, 0.5, "质检工位"),
    ("装配 / 成型", 0.35, 0.0, "作业产线"),
    ("终检包装入库", 0.30, 0.0, "包装线"),
]


def _load_active_route_templates(conn: sqlite3.Connection) -> dict[str, list[tuple[str, float, float, str]]]:
    from backend.app.core import industry_packs

    pack = industry_packs.get_active_pack(conn)
    raw_map = pack.get("default_routing_templates") or {}
    out: dict[str, list[tuple[str, float, float, str]]] = {}
    for k, steps in raw_map.items():
        if isinstance(steps, list):
            parsed: list[tuple[str, float, float, str]] = []
            for st in steps:
                if isinstance(st, (list, tuple)) and len(st) >= 4:
                    parsed.append((str(st[0]), float(st[1]), float(st[2]), str(st[3])))
                elif isinstance(st, dict):
                    parsed.append((
                        str(st.get("op_name") or "标准工序"),
                        1.0,
                        float(st.get("wait_after_hours") or 0.0),
                        str(st.get("notes") or "通用工位"),
                    ))
            if parsed:
                out[str(k)] = parsed
    if "_default" not in out:
        out["_default"] = out.get("default") or _DEFAULT_GENERIC_ROUTE
    return out




def _enrich_food_pegging(conn: sqlite3.Connection, plan: dict[str, Any]) -> None:
    """为每张排产工单补齐：需求追溯 Pegging、食品真实多工序路线（含冷却/QA 硬等待）、
    班组/模具/设备二级约束、BOM 标准损耗率与原料到货 ETA。"""
    items = plan.get("items") or []
    if not items:
        return
    skus = {str(r["sku_id"]): dict(r) for r in conn.execute("SELECT * FROM skus").fetchall()}
    bom_rows = conn.execute(
        """
        SELECT bi.sku_id, bi.material_id, COALESCE(bi.material_name, mi.material_name) AS material_name,
               bi.unit, bi.usage_per_unit, COALESCE(bi.scrap_rate, 0) AS scrap_rate,
               mi.on_hand, mi.in_transit, mi.eta_date, mi.supplier
        FROM bom_items bi LEFT JOIN material_inventory mi ON mi.material_id = bi.material_id
        ORDER BY bi.sku_id, bi.id
        """
    ).fetchall()
    bom_by_sku: dict[str, list[dict[str, Any]]] = {}
    for r in bom_rows:
        bom_by_sku.setdefault(str(r["sku_id"]), []).append(dict(r))
    ops_rows = conn.execute("SELECT * FROM routing_operations ORDER BY sku_id, op_seq").fetchall()
    route_by_sku: dict[str, list[dict[str, Any]]] = {}
    for r in ops_rows:
        route_by_sku.setdefault(str(r["sku_id"]), []).append(dict(r))
    order_rows = conn.execute(
        "SELECT order_id, customer, channel, sku_id, qty, due_date, priority, status, linked_mo FROM sales_orders WHERE status NOT IN ('已取消','已关闭') ORDER BY due_date"
    ).fetchall()
    orders_by_sku: dict[str, list[dict[str, Any]]] = {}
    for r in order_rows:
        orders_by_sku.setdefault(str(r["sku_id"]), []).append(dict(r))
    lines = {str(r["line_code"]): dict(r) for r in conn.execute("SELECT * FROM production_lines").fetchall()}

    route_templates = _load_active_route_templates(conn)
    for it in items:
        sid = str(it.get("sku_id") or "")
        cat = str(it.get("category") or skus.get(sid, {}).get("category") or "通用")
        qty = float(it.get("plan_qty") or 0.0)
        plan_h = float(it.get("plan_hours") or 1.0)
        start_d = str(it.get("start_date") or "")[:10]
        end_d = str(it.get("end_date") or "")[:10]
        line = lines.get(str(it.get("line_code") or ""), {})

        # 1) 严格优先渲染 routing_operations 真实配置工序；无配置时读取生效行业包工艺路线模板
        db_ops = route_by_sku.get(sid, [])
        if len(db_ops) == 1 and ("标准工序" in str(db_ops[0].get("op_name") or "") or "默认工艺路线" in str(db_ops[0].get("notes") or "")):
            db_ops = []
        tpl = route_templates.get(cat, route_templates["_default"])
        proc_total = sum(x[1] for x in tpl) or 1.0
        route_ops: list[dict[str, Any]] = []
        cursor_h = 0.0
        if db_ops:
            for idx, op in enumerate(db_ops, start=1):
                op_rate = max(1.0, float(op.get("std_rate") or 60.0))
                dur = round(qty / op_rate, 2) if qty > 0 else round(plan_h, 2)
                wait_h = round(float(op.get("wait_after_hours") or 0.0), 2)
                max_wait = round(float(op.get("max_wait_hours") or 0.0), 2)
                route_ops.append(
                    {
                        "op_seq": int(op.get("op_seq") or idx),
                        "op_name": str(op.get("op_name") or f"工序{idx}"),
                        "line_code": str(op.get("line_code") or ""),
                        "std_rate": round(op_rate, 2),
                        "duration_hours": dur,
                        "wait_after_hours": wait_h,
                        "max_wait_hours": max_wait,
                        "is_hard_wait": wait_h > 0,
                        "resource": str(op.get("aux_resource") or ""),
                        "station_count": int(op.get("station_count") or 1),
                        "crew_count": int(op.get("crew_count") or 0),
                        "mold_count": int(op.get("mold_count") or 0),
                        "start_offset_h": round(cursor_h, 2),
                        "is_current_line": str(op.get("line_code") or "") == str(it.get("line_code") or ""),
                    }
                )
                cursor_h += dur + wait_h
        else:
            for idx, (op_name, ratio, wait_h, resource) in enumerate(tpl, start=1):
                dur = round(plan_h * ratio / proc_total, 2) if ratio > 0 else 0.0
                route_ops.append(
                    {
                        "op_seq": idx,
                        "op_name": op_name,
                        "duration_hours": dur,
                        "wait_after_hours": wait_h,
                        "max_wait_hours": 0.0,
                        "is_hard_wait": wait_h > 0,
                        "resource": resource,
                        "start_offset_h": round(cursor_h, 2),
                    }
                )
                cursor_h += dur + wait_h
        db_route_names = [str(r["op_name"]) for r in db_ops]
        it["route_operations"] = route_ops
        it["route_source"] = " / ".join(db_route_names) if db_route_names else "食品通用工艺模板"
        it["cooling_hold_hours"] = sum(x["wait_after_hours"] for x in route_ops if "冷却" in x["op_name"])
        it["qa_hold_hours"] = sum(x["wait_after_hours"] for x in route_ops if "QA" in x["op_name"] or "静置" in x["op_name"])
        it["hard_wait_hours"] = round(it["cooling_hold_hours"] + it["qa_hold_hours"], 2)
        it["route_max_wait_hours"] = round(sum(float(x.get("max_wait_hours") or 0.0) for x in route_ops), 2)
        it["route_lines"] = [str(x.get("line_code") or "") for x in route_ops if x.get("line_code")]

        # 2) 班组人数 / 模具 / 主机设备 二级约束（优先取企业工艺路线配置的 crew/mold，缺省按产线节拍推算）
        net_rate = max(1.0, float(it.get("net_rate") or line.get("net_rate") or 60.0))
        stations = max(1, int(line.get("parallel_stations") or 1))
        db_staff = max([int(x.get("crew_count") or 0) for x in route_ops] + [0])
        db_molds = max([int(x.get("mold_count") or 0) for x in route_ops] + [0])
        it["staff_count"] = db_staff if db_staff > 0 else int(max(4, round(net_rate / 28.0) + 3 * stations))
        it["mold_count"] = db_molds if db_molds > 0 else int(max(1, round(qty / 900.0) + (1 if cat in ("糕点", "糖果", "礼盒") else 0)))
        equip_by_cat = {"糕点": "隧道烤炉 + 枕式包装机 + 金检机", "糖果": "熬糖锅 + 浇注成型线 + 金检机", "礼盒": "自动装盒机 + 封箱线 + 金检机", "饮料": "UHT 杀菌机 + 无菌灌装机 + 金检机", "冲调": "混合制粒机 + 粉剂包装机 + 金检机", "零食": "烘烤线 + 内袋封装机 + 金检机"}
        it["equipment"] = equip_by_cat.get(cat, "通用食品加工线 + 金检机")
        hold_label = str((it.get("route_operations") or [{}])[0].get("op_name") or "冷却/质检静置") if False else "冷却/质检静置"
        it["shift_plan"] = "标准班 08:00–20:00（12h）" + (" + 加班延伸" if plan_h > 12.0 else "") + " · 夜间不排产"

        # 3) BOM 标准损耗率与就地缺料处置所需缺口
        losses: list[dict[str, Any]] = []
        for b in bom_by_sku.get(sid, []):
            usage = float(b["usage_per_unit"] or 0.0)
            loss = float(b["scrap_rate"] or 0.0)
            if loss <= 0:
                # 食品工厂标准损耗兜底（原料/包材），避免全部 0% 失真；数据库显式配置优先
                loss = 0.012 if str(b.get("unit") or "") in ("个", "张", "袋", "盒") else 0.028
            need = round(usage * qty * (1.0 + loss), 2)
            stock = float(b["on_hand"] or 0.0)
            transit = float(b["in_transit"] or 0.0)
            gap = round(max(0.0, need - stock), 2)
            losses.append(
                {
                    "material_id": str(b["material_id"]),
                    "material_name": str(b["material_name"] or b["material_id"]),
                    "unit": str(b["unit"] or "kg"),
                    "usage_per_unit": usage,
                    "scrap_rate_pct": round(loss * 100.0, 2),
                    "standard_need": need,
                    "need_with_loss": round(usage * qty, 2),
                    "on_hand": round(stock, 2),
                    "in_transit": round(transit, 2),
                    "gap_qty": gap,
                    "eta_date": str(b["eta_date"] or ""),
                    "supplier": str(b["supplier"] or ""),
                }
            )
        it["bom_losses"] = losses
        it["bom_loss_total_qty"] = round(sum(l["standard_need"] - l["need_with_loss"] for l in losses), 2)

        # 4) 需求追溯 Pegging 占位（下方按工单交期顺序逐箱切分绑定，杜绝同一 SKU 实单重复挂单）
        it["pegging"] = None

    # V10 A-01: 按工单交期顺序逐箱切分绑定客户实单（先绑定 linked_mo 匹配单，再按订单交期 FIFO 逐箱扣减）
    order_pool_by_sku: dict[str, list[dict[str, Any]]] = {}
    for sid_k, olist in orders_by_sku.items():
        order_pool_by_sku[sid_k] = [
            {
                "order_id": str(o["order_id"]),
                "customer": str(o["customer"] or ""),
                "channel": str(o["channel"] or ""),
                "total_qty": float(o["qty"] or 0.0),
                "remaining_qty": float(o["qty"] or 0.0),
                "due_date": str(o.get("due_date") or "")[:10],
                "priority": str(o["priority"] or ""),
                "linked_mo": str(o.get("linked_mo") or ""),
            }
            for o in olist
            if float(o.get("qty") or 0.0) > 0
        ]

    ordered_for_pegging = sorted(
        items,
        key=lambda x: (str(x.get("due_date") or "2099-12-31"), str(x.get("start_date") or "2099-12-31"), str(x.get("mo_id") or "")),
    )
    for it in ordered_for_pegging:
        sid = str(it.get("sku_id") or "")
        mo_id = str(it.get("mo_id") or "")
        qty = float(it.get("plan_qty") or 0.0)
        pool = order_pool_by_sku.get(sid, [])
        wo_rem = qty
        related_orders: list[dict[str, Any]] = []
        # 优先分配已显式关联到本工单的订单，其次按交期顺序逐箱切分
        candidates = [o for o in pool if o["remaining_qty"] > 1e-6 and o["linked_mo"] == mo_id] + [
            o for o in pool if o["remaining_qty"] > 1e-6 and o["linked_mo"] != mo_id
        ]
        for o in candidates:
            if wo_rem <= 1e-6:
                break
            alloc = round(min(wo_rem, o["remaining_qty"]), 1)
            if alloc <= 1e-6:
                continue
            o["remaining_qty"] = round(max(0.0, o["remaining_qty"] - alloc), 1)
            wo_rem = round(max(0.0, wo_rem - alloc), 1)
            related_orders.append(
                {
                    "order_id": o["order_id"],
                    "customer": o["customer"],
                    "channel": o["channel"],
                    "qty": alloc,
                    "order_total_qty": round(o["total_qty"], 1),
                    "due_date": o["due_date"],
                    "priority": o["priority"],
                    "order_type": "客户实单",
                }
            )
        order_qty_sum = round(sum(o["qty"] for o in related_orders), 1)
        forecast_fill = max(0.0, round(qty - order_qty_sum, 1))
        real_ratio = round(min(100.0, order_qty_sum / max(1.0, qty) * 100.0), 1)
        forecast_ratio = round(max(0.0, 100.0 - real_ratio), 1)
        if order_qty_sum > 0 and forecast_fill > 0:
            demand_src = "客户实单 + 预测净需求"
        elif order_qty_sum > 0:
            demand_src = "100% 客户实单覆盖"
        else:
            demand_src = "预测净需求补产（无对应客户实单）"
        it["pegging"] = {
            "demand_source": demand_src,
            "orders": related_orders,
            "order_qty_sum": order_qty_sum,
            "forecast_fill_qty": forecast_fill,
            "real_order_ratio_pct": real_ratio,
            "forecast_ratio_pct": forecast_ratio,
            "downstream": "成品入库 → 分仓配发 → 客户交付" if str(it.get("status")) == "已排产" else "待排入产能后才能承诺 ATP",
            "semi_finished": None,
        }
    # 半成品上下游关联：同品类中，后道产线（L4 礼盒/包装）依赖前道半成品工单
    item_by_sku_line = {(str(i.get("sku_id")), str(i.get("line_code"))): i for i in items}
    for it in items:
        peg = it.get("pegging") or {}
        lc = str(it.get("line_code") or "")
        if lc in ("L4",):
            for other in items:
                if other is it or str(other.get("line_code")) == lc:
                    continue
                if str(other.get("category") or "") == str(it.get("category") or "") and str(other.get("status")) == "已排产":
                    peg["semi_finished"] = {
                        "upstream_mo_id": str(other.get("mo_id")),
                        "upstream_sku": str(other.get("sku_name") or ""),
                        "upstream_line": str(other.get("line_code") or ""),
                        "upstream_end": str(other.get("end_date") or ""),
                        "link_type": "半成品前道 → 后道礼盒包装（冷却熟化后转序）",
                    }
                    break
        it["pegging"] = peg
