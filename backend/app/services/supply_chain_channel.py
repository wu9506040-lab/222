"""Wave 4B 渠道、促销、采购与协同服务（M3 经销商压货 / M4 促销全生命周期 / M11 供应商阶梯价 / M16 厂间调拨 / M17 委外代工）。"""

from __future__ import annotations

import datetime as dt
import sqlite3
import uuid
from typing import Any

from backend.app.db.cache import bump_write_version
from backend.app.db.wave4b_seed import ensure_wave4b_demo_seeded
from backend.app.db.connection import append_audit


def _now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


# ─────────────────────────────────────────────────────────────────────────────
# M3: 经销商渠道库存层、sell-in/sell-out 分离与压货预警
# ─────────────────────────────────────────────────────────────────────────────
def get_dealer_channel_board(conn: sqlite3.Connection) -> dict[str, Any]:
    ensure_wave4b_demo_seeded(conn)
    rows = [
        dict(r)
        for r in conn.execute(
            """
            SELECT id, dealer_code, dealer_name, region, channel, sku_id, sku_name,
                   channel_on_hand_qty, sell_in_30d_qty, sell_out_30d_qty,
                   channel_dos_days, stuffing_alert_level, suggested_replenish_factor, updated_at
            FROM dealer_channel_inventory
            ORDER BY channel_dos_days DESC, dealer_code ASC
            """
        ).fetchall()
    ]
    for r in rows:
        si = float(r.get("sell_in_30d_qty") or 0.0)
        so = float(r.get("sell_out_30d_qty") or 0.0)
        r["sell_in_out_ratio"] = round(si / max(1.0, so), 2)
    red_cnt = sum(1 for r in rows if r["stuffing_alert_level"] == "红灯压货")
    yellow_cnt = sum(1 for r in rows if r["stuffing_alert_level"] == "黄灯偏高")
    total_channel_inv = round(sum(float(r["channel_on_hand_qty"] or 0.0) for r in rows), 1)
    return {
        "rows": rows,
        "summary": {
            "total_records": len(rows),
            "red_alert_count": red_cnt,
            "yellow_alert_count": yellow_cnt,
            "total_channel_inventory_qty": total_channel_inv,
        },
    }


def upsert_dealer_channel_inventory(
    conn: sqlite3.Connection,
    *,
    dealer_code: str,
    dealer_name: str,
    region: str,
    channel: str,
    sku_id: str,
    channel_on_hand_qty: float,
    sell_in_30d_qty: float,
    sell_out_30d_qty: float,
    actor: str = "渠道计划员",
) -> dict[str, Any]:
    ensure_wave4b_demo_seeded(conn)
    dcode = dealer_code.strip().upper()
    if not dcode or not sku_id.strip():
        raise ValueError("经销商编码与 SKU 不能为空")
    sku_row = conn.execute("SELECT sku_name FROM skus WHERE sku_id = ?", (sku_id,)).fetchone()
    sku_name = str(sku_row["sku_name"]) if sku_row else sku_id

    daily_sell_out = max(0.1, float(sell_out_30d_qty) / 30.0)
    dos = round(float(channel_on_hand_qty) / daily_sell_out, 1)
    ratio = float(sell_in_30d_qty) / max(1.0, float(sell_out_30d_qty))
    if dos >= 50.0 or ratio >= 1.45:
        level, factor = "红灯压货", 0.55
    elif dos >= 38.0 or ratio >= 1.25:
        level, factor = "黄灯偏高", 0.78
    else:
        level, factor = "正常", 1.0

    now_iso = _now_iso()
    conn.execute(
        """
        INSERT INTO dealer_channel_inventory
        (dealer_code, dealer_name, region, channel, sku_id, sku_name,
         channel_on_hand_qty, sell_in_30d_qty, sell_out_30d_qty,
         channel_dos_days, stuffing_alert_level, suggested_replenish_factor, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(dealer_code, sku_id) DO UPDATE SET
            dealer_name = excluded.dealer_name,
            region = excluded.region,
            channel = excluded.channel,
            channel_on_hand_qty = excluded.channel_on_hand_qty,
            sell_in_30d_qty = excluded.sell_in_30d_qty,
            sell_out_30d_qty = excluded.sell_out_30d_qty,
            channel_dos_days = excluded.channel_dos_days,
            stuffing_alert_level = excluded.stuffing_alert_level,
            suggested_replenish_factor = excluded.suggested_replenish_factor,
            updated_at = excluded.updated_at
        """,
        (
            dcode, dealer_name.strip() or dcode, region.strip() or "全国", channel.strip() or "经销商",
            sku_id, sku_name, float(channel_on_hand_qty), float(sell_in_30d_qty), float(sell_out_30d_qty),
            dos, level, factor, now_iso,
        ),
    )
    bump_write_version(conn)
    append_audit(
        conn, actor=actor, action_type="更新经销商渠道库存", target_obj=f"{dcode}:{sku_id}",
        before_val="", after_val=f"渠道库存 {channel_on_hand_qty} · DOS {dos}天 · {level} · 补货系数 {factor}",
        approval_status="已生效", notes="M3 渠道压货预警重算",
    )
    return {
        "dealer_code": dcode,
        "sku_id": sku_id,
        "channel_dos_days": dos,
        "sell_in_out_ratio": round(ratio, 2),
        "stuffing_alert_level": level,
        "suggested_replenish_factor": factor,
    }


# ─────────────────────────────────────────────────────────────────────────────
# M4: 促销全生命周期（弹性 / 增量分离 / 前置备货 / 促后回落 / 赠品入计划）
# ─────────────────────────────────────────────────────────────────────────────
def get_promo_lifecycle_board(conn: sqlite3.Connection) -> dict[str, Any]:
    ensure_wave4b_demo_seeded(conn)
    rows = [
        dict(r)
        for r in conn.execute(
            """
            SELECT * FROM promo_lifecycle_campaigns
            ORDER BY start_date ASC, campaign_id ASC
            """
        ).fetchall()
    ]
    for r in rows:
        base = float(r.get("baseline_qty") or 0.0)
        inc = float(r.get("incremental_uplift_qty") or 0.0)
        dip_pct = float(r.get("post_promo_dip_pct") or 0.0)
        r["total_promo_qty"] = round(base + inc, 1)
        r["post_promo_dip_qty"] = round(base * dip_pct / 100.0, 1)
        r["net_lifecycle_gain_qty"] = round(inc - r["post_promo_dip_qty"], 1)
    total_inc = round(sum(float(r["incremental_uplift_qty"] or 0.0) for r in rows), 1)
    total_gift = round(sum(float(r["gift_planned_qty"] or 0.0) for r in rows), 1)
    return {
        "campaigns": rows,
        "summary": {
            "campaign_count": len(rows),
            "total_incremental_uplift_qty": total_inc,
            "total_gift_planned_qty": total_gift,
        },
    }


def create_promo_lifecycle_campaign(
    conn: sqlite3.Connection,
    *,
    campaign_name: str,
    channel: str,
    sku_id: str,
    start_date: str,
    end_date: str,
    discount_pct: float,
    price_elasticity: float,
    baseline_qty: float,
    prebuild_weeks: int = 2,
    post_promo_dip_pct: float = 20.0,
    gift_sku_id: str = "",
    gift_ratio: float = 0.0,
    notes: str = "",
    actor: str = "需求计划主管",
) -> dict[str, Any]:
    ensure_wave4b_demo_seeded(conn)
    if not campaign_name.strip() or not sku_id.strip():
        raise ValueError("促销活动名称与主推 SKU 不能为空")
    if baseline_qty <= 0:
        raise ValueError("基线需求量必须大于 0")

    sku_row = conn.execute("SELECT sku_name FROM skus WHERE sku_id = ?", (sku_id,)).fetchone()
    sku_name = str(sku_row["sku_name"]) if sku_row else sku_id
    gift_name = ""
    if gift_sku_id.strip():
        gr = conn.execute("SELECT sku_name FROM skus WHERE sku_id = ?", (gift_sku_id.strip(),)).fetchone()
        gift_name = str(gr["sku_name"]) if gr else gift_sku_id.strip()

    # Incremental uplift = baseline * (discount_pct / 100) * price_elasticity
    inc_qty = round(float(baseline_qty) * (float(discount_pct) / 100.0) * float(price_elasticity), 1)
    total_qty = round(float(baseline_qty) + inc_qty, 1)
    gift_planned_qty = round(total_qty * max(0.0, float(gift_ratio)), 1) if gift_sku_id.strip() and gift_ratio > 0 else 0.0
    cid = f"PRM-{dt.date.today().strftime('%Y%m')}-{uuid.uuid4().hex[:4].upper()}"
    now_iso = _now_iso()

    conn.execute(
        """
        INSERT INTO promo_lifecycle_campaigns
        (campaign_id, campaign_name, channel, sku_id, sku_name, start_date, end_date,
         discount_pct, price_elasticity, baseline_qty, incremental_uplift_qty,
         prebuild_weeks, post_promo_dip_pct, gift_sku_id, gift_sku_name,
         gift_ratio, gift_planned_qty, status, notes, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, '已生效', ?, ?)
        """,
        (
            cid, campaign_name.strip(), channel.strip() or "全渠道", sku_id, sku_name,
            start_date, end_date, float(discount_pct), float(price_elasticity), float(baseline_qty),
            inc_qty, int(prebuild_weeks), float(post_promo_dip_pct), gift_sku_id.strip(), gift_name,
            float(gift_ratio), gift_planned_qty, notes, now_iso,
        ),
    )
    bump_write_version(conn)
    append_audit(
        conn, actor=actor, action_type="新建促销全生命周期计划", target_obj=cid,
        before_val="", after_val=f"{campaign_name} · 增量 +{inc_qty} · 前置备货 {prebuild_weeks}周 · 赠品 {gift_planned_qty}",
        approval_status="已生效", notes="M4 促销弹性与赠品入计划",
    )
    return {
        "campaign_id": cid,
        "incremental_uplift_qty": inc_qty,
        "total_promo_qty": total_qty,
        "gift_planned_qty": gift_planned_qty,
        "post_promo_dip_qty": round(float(baseline_qty) * float(post_promo_dip_pct) / 100.0, 1),
    }


# ─────────────────────────────────────────────────────────────────────────────
# M11: 供应商分级、MOQ/阶梯价与交期波动
# ─────────────────────────────────────────────────────────────────────────────
def get_supplier_sourcing_board(conn: sqlite3.Connection) -> dict[str, Any]:
    ensure_wave4b_demo_seeded(conn)
    rows = [
        dict(r)
        for r in conn.execute(
            """
            SELECT * FROM supplier_sourcing_tiers
            ORDER BY material_id ASC, quota_split_pct DESC
            """
        ).fetchall()
    ]
    for r in rows:
        avg_lt = float(r.get("avg_lead_days") or 0.0)
        std_lt = float(r.get("lead_time_std_days") or 0.0)
        # 95% service level safety lead time = 1.65 * std
        r["recommended_safety_lead_days"] = round(1.65 * std_lt, 1)
        r["effective_lead_days_p95"] = round(avg_lt + 1.65 * std_lt, 1)
    return {"suppliers": rows, "total_count": len(rows)}


def quote_supplier_tier_price(
    conn: sqlite3.Connection, *, material_id: str, order_qty: float
) -> dict[str, Any]:
    ensure_wave4b_demo_seeded(conn)
    if order_qty <= 0:
        raise ValueError("采购数量必须大于 0")
    sups = [
        dict(r)
        for r in conn.execute(
            "SELECT * FROM supplier_sourcing_tiers WHERE material_id = ? ORDER BY quota_split_pct DESC",
            (material_id,),
        ).fetchall()
    ]
    if not sups:
        raise ValueError(f"未找到物料 {material_id} 的供应商分级记录")
    quotes = []
    for s in sups:
        alloc_qty = round(float(order_qty) * float(s["quota_split_pct"]) / 100.0, 1)
        moq = float(s["moq_qty"] or 0.0)
        eff_qty = max(alloc_qty, moq) if alloc_qty > 0 else 0.0
        if eff_qty <= float(s["tier1_max_qty"]):
            unit_price, tier_label = float(s["tier1_price"]), "一档价"
        elif eff_qty <= float(s["tier2_max_qty"]):
            unit_price, tier_label = float(s["tier2_price"]), "二档阶梯价"
        else:
            unit_price, tier_label = float(s["tier3_price"]), "三档大宗价"
        quotes.append({
            "supplier_code": s["supplier_code"],
            "supplier_name": s["supplier_name"],
            "tier_role": s["tier_role"],
            "quota_split_pct": s["quota_split_pct"],
            "allocated_qty": alloc_qty,
            "effective_qty_after_moq": eff_qty,
            "moq_triggered": eff_qty > alloc_qty,
            "tier_label": tier_label,
            "unit_price": unit_price,
            "total_cost_yuan": round(eff_qty * unit_price, 2),
            "effective_lead_days_p95": round(float(s["avg_lead_days"]) + 1.65 * float(s["lead_time_std_days"]), 1),
        })
    return {
        "material_id": material_id,
        "requested_qty": order_qty,
        "quotes": quotes,
        "total_spend_yuan": round(sum(q["total_cost_yuan"] for q in quotes), 2),
    }


def upsert_supplier_sourcing_tier(
    conn: sqlite3.Connection,
    *,
    material_id: str,
    material_name: str,
    supplier_code: str,
    supplier_name: str,
    tier_role: str,
    quota_split_pct: float,
    moq_qty: float,
    tier1_price: float,
    tier2_price: float,
    tier3_price: float,
    avg_lead_days: float,
    lead_time_std_days: float,
    actor: str = "采购经理",
) -> dict[str, Any]:
    ensure_wave4b_demo_seeded(conn)
    now_iso = _now_iso()
    conn.execute(
        """
        INSERT INTO supplier_sourcing_tiers
        (material_id, material_name, supplier_code, supplier_name, tier_role, quota_split_pct,
         moq_qty, tier1_price, tier2_price, tier3_price, avg_lead_days, lead_time_std_days, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(material_id, supplier_code) DO UPDATE SET
            supplier_name = excluded.supplier_name,
            tier_role = excluded.tier_role,
            quota_split_pct = excluded.quota_split_pct,
            moq_qty = excluded.moq_qty,
            tier1_price = excluded.tier1_price,
            tier2_price = excluded.tier2_price,
            tier3_price = excluded.tier3_price,
            avg_lead_days = excluded.avg_lead_days,
            lead_time_std_days = excluded.lead_time_std_days,
            updated_at = excluded.updated_at
        """,
        (
            material_id.strip(), material_name.strip() or material_id.strip(),
            supplier_code.strip().upper(), supplier_name.strip(), tier_role,
            float(quota_split_pct), float(moq_qty), float(tier1_price), float(tier2_price),
            float(tier3_price), float(avg_lead_days), float(lead_time_std_days), now_iso,
        ),
    )
    bump_write_version(conn)
    append_audit(
        conn, actor=actor, action_type="维护供应商阶梯价与配额", target_obj=f"{material_id}:{supplier_code}",
        before_val="", after_val=f"{tier_role} {quota_split_pct}% · MOQ {moq_qty} · 交期 {avg_lead_days}±{lead_time_std_days}天",
        approval_status="已生效", notes="M11 供应商分级与波动维护",
    )
    return {"material_id": material_id, "supplier_code": supplier_code.strip().upper(), "status": "已生效"}


# ─────────────────────────────────────────────────────────────────────────────
# M16: 多工厂/多仓调拨网络与在途库存
# ─────────────────────────────────────────────────────────────────────────────
def get_inter_plant_transfers_board(conn: sqlite3.Connection) -> dict[str, Any]:
    ensure_wave4b_demo_seeded(conn)
    rows = [
        dict(r)
        for r in conn.execute(
            "SELECT * FROM inter_plant_transfers ORDER BY created_at DESC, transfer_id DESC"
        ).fetchall()
    ]
    for r in rows:
        r["total_freight_yuan"] = round(float(r["transfer_qty"] or 0.0) * float(r["freight_per_unit_yuan"] or 0.0), 2)
    in_transit_total = round(sum(float(r["in_transit_qty"] or 0.0) for r in rows if r["status"] == "在途"), 1)
    return {
        "transfers": rows,
        "summary": {
            "total_orders": len(rows),
            "in_transit_total_qty": in_transit_total,
        },
    }


def create_inter_plant_transfer(
    conn: sqlite3.Connection,
    *,
    from_factory: str,
    to_factory: str,
    sku_id: str,
    transfer_qty: float,
    lead_time_days: int = 2,
    freight_per_unit_yuan: float = 1.8,
    min_shipment_qty: float = 200.0,
    notes: str = "",
    actor: str = "多厂计划经理",
) -> dict[str, Any]:
    ensure_wave4b_demo_seeded(conn)
    ff = from_factory.strip().upper()
    tf = to_factory.strip().upper()
    if not ff or not tf or ff == tf:
        raise ValueError("调出工厂与调入工厂必须有效且不可相同")
    if float(transfer_qty) < float(min_shipment_qty):
        raise ValueError(f"调拨数量 {transfer_qty} 低于最小起运量 {min_shipment_qty}")
    sku_row = conn.execute("SELECT sku_name FROM skus WHERE sku_id = ?", (sku_id,)).fetchone()
    sku_name = str(sku_row["sku_name"]) if sku_row else sku_id

    base_row = conn.execute("SELECT as_of_date FROM enterprise_config WHERE id = 1").fetchone()
    base_d = dt.date.fromisoformat(str(base_row["as_of_date"])[:10]) if (base_row and base_row["as_of_date"]) else dt.date.today()
    eta_date = (base_d + dt.timedelta(days=max(1, int(lead_time_days)))).isoformat()
    tid = f"TRF-{base_d.strftime('%Y%m')}-{uuid.uuid4().hex[:4].upper()}"
    now_iso = _now_iso()

    conn.execute(
        """
        INSERT INTO inter_plant_transfers
        (transfer_id, from_factory, to_factory, sku_id, sku_name, transfer_qty, in_transit_qty,
         lead_time_days, freight_per_unit_yuan, min_shipment_qty, eta_date, status, notes, created_by, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, '在途', ?, ?, ?)
        """,
        (
            tid, ff, tf, sku_id, sku_name, float(transfer_qty), float(transfer_qty),
            int(lead_time_days), float(freight_per_unit_yuan), float(min_shipment_qty),
            eta_date, notes or f"{ff}->{tf} 厂间调拨", actor, now_iso,
        ),
    )
    bump_write_version(conn)
    append_audit(
        conn, actor=actor, action_type="下达厂间调拨单", target_obj=tid,
        before_val="", after_val=f"{ff}->{tf} · {sku_id} × {transfer_qty} · ETA {eta_date}",
        approval_status="已生效", notes="M16 多厂调拨与在途落账",
    )
    return {
        "transfer_id": tid,
        "eta_date": eta_date,
        "total_freight_yuan": round(float(transfer_qty) * float(freight_per_unit_yuan), 2),
        "status": "在途",
    }


def receive_inter_plant_transfer(
    conn: sqlite3.Connection, *, transfer_id: str, actor: str = "收货仓管"
) -> dict[str, Any]:
    ensure_wave4b_demo_seeded(conn)
    row = conn.execute("SELECT * FROM inter_plant_transfers WHERE transfer_id = ?", (transfer_id,)).fetchone()
    if not row:
        raise ValueError(f"未找到调拨单 {transfer_id}")
    conn.execute(
        "UPDATE inter_plant_transfers SET in_transit_qty = 0, status = '已签收' WHERE transfer_id = ?",
        (transfer_id,),
    )
    bump_write_version(conn)
    append_audit(
        conn, actor=actor, action_type="签收厂间调拨单", target_obj=transfer_id,
        before_val="在途", after_val="已签收（在途清零）", approval_status="已生效", notes="M16 调拨入库",
    )
    return {"transfer_id": transfer_id, "status": "已签收"}


# ─────────────────────────────────────────────────────────────────────────────
# M17: 委外加工 / OEM 代工与外协产能
# ─────────────────────────────────────────────────────────────────────────────
def get_subcontract_board(conn: sqlite3.Connection) -> dict[str, Any]:
    ensure_wave4b_demo_seeded(conn)
    rows = [
        dict(r)
        for r in conn.execute(
            "SELECT * FROM oem_subcontract_orders ORDER BY due_date ASC, sub_order_id ASC"
        ).fetchall()
    ]
    for r in rows:
        plan = float(r["plan_qty"] or 0.0)
        comp = float(r["completed_qty"] or 0.0)
        cap = max(1.0, float(r["monthly_cap_qty"] or 1.0))
        r["progress_pct"] = round(min(100.0, comp / max(1.0, plan) * 100.0), 1)
        r["cap_util_pct"] = round(plan / cap * 100.0, 1)
        r["total_fee_yuan"] = round(plan * float(r["unit_process_fee_yuan"] or 0.0), 2)
    return {
        "orders": rows,
        "summary": {
            "order_count": len(rows),
            "total_plan_qty": round(sum(float(r["plan_qty"] or 0.0) for r in rows), 1),
            "total_fee_yuan": round(sum(float(r["total_fee_yuan"] or 0.0) for r in rows), 2),
        },
    }


def create_subcontract_order(
    conn: sqlite3.Connection,
    *,
    vendor_code: str,
    vendor_name: str,
    sku_id: str,
    supply_mode: str,
    plan_qty: float,
    unit_process_fee_yuan: float,
    monthly_cap_qty: float,
    due_date: str,
    notes: str = "",
    actor: str = "外协主管",
) -> dict[str, Any]:
    ensure_wave4b_demo_seeded(conn)
    if float(plan_qty) <= 0:
        raise ValueError("委外计划量必须大于 0")
    if float(plan_qty) > float(monthly_cap_qty):
        raise ValueError(f"委外计划量 {plan_qty} 超出外协商月产能上限 {monthly_cap_qty}")
    sku_row = conn.execute("SELECT sku_name FROM skus WHERE sku_id = ?", (sku_id,)).fetchone()
    sku_name = str(sku_row["sku_name"]) if sku_row else sku_id
    sid = f"SUB-{dt.date.today().strftime('%Y%m')}-{uuid.uuid4().hex[:4].upper()}"
    now_iso = _now_iso()

    conn.execute(
        """
        INSERT INTO oem_subcontract_orders
        (sub_order_id, vendor_code, vendor_name, sku_id, sku_name, supply_mode,
         plan_qty, completed_qty, unit_process_fee_yuan, monthly_cap_qty,
         due_date, status, notes, created_by, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, 0, ?, ?, ?, '已下达', ?, ?, ?)
        """,
        (
            sid, vendor_code.strip().upper(), vendor_name.strip(), sku_id, sku_name,
            supply_mode or "客供主料", float(plan_qty), float(unit_process_fee_yuan),
            float(monthly_cap_qty), due_date, notes, actor, now_iso,
        ),
    )
    bump_write_version(conn)
    append_audit(
        conn, actor=actor, action_type="下达委外代工单", target_obj=sid,
        before_val="", after_val=f"{vendor_name} · {sku_id} × {plan_qty} · {supply_mode}",
        approval_status="已生效", notes="M17 委外代工产能落账",
    )
    return {
        "sub_order_id": sid,
        "total_fee_yuan": round(float(plan_qty) * float(unit_process_fee_yuan), 2),
        "status": "已下达",
    }
