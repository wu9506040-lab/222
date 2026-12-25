"""库存最短剩余保质期基线：按品类/物料属性给出真实差异化天数，替代全员 fallback 90 天。

设计原则：
1. 成品以「临期出货压力」为主：礼盒/糕点等短保品类 18~60 天，糖果/冲调等长保品类 120~180 天；
2. 原料以「可存储性」为主：鲜果馅料/发酵液 14~30 天，面粉/坚果 60~120 天，包材/内托 270~365 天；
3. 显式覆盖表用于锁定需要「临期预警样本」的少量 SKU/物料，其余按品类/类型兜底。
"""

from __future__ import annotations

import logging
from datetime import date
from typing import Any

from backend.app.db.adapter import table_exists
from backend.app.db.connection import now_iso

_LOG = logging.getLogger(__name__)

def _load_food_pack_defaults() -> dict[str, Any]:
    from backend.app.core import industry_packs

    return industry_packs.INDUSTRY_PACKS.get("fmcg_food") or {}


_FOOD_PACK = _load_food_pack_defaults()
SKU_SHELF_LIFE_BY_CATEGORY: dict[str, int] = dict(_FOOD_PACK.get("category_shelf_life_days") or {})
SKU_SHELF_LIFE_OVERRIDES: dict[str, int] = dict(_FOOD_PACK.get("sku_shelf_life_overrides") or {})
MATERIAL_SHELF_LIFE_BY_TYPE: dict[str, int] = dict(_FOOD_PACK.get("material_shelf_life_days") or {})
MATERIAL_SHELF_LIFE_OVERRIDES: dict[str, int] = dict(_FOOD_PACK.get("material_shelf_life_overrides") or {})

DEFAULT_SKU_SHELF_LIFE = int(_FOOD_PACK.get("default_shelf_life_days") or 90)
DEFAULT_MATERIAL_SHELF_LIFE = 90


def sku_min_shelf_life(sku_id: str | None, category: str | None, *, conn: Any = None) -> int | None:
    """成品最短剩余保质期（天）：优先读当前生效行业包；无保质期行业返回 None。"""
    pack: dict[str, Any]
    if conn is not None:
        from backend.app.core import industry_packs

        pack = industry_packs.get_active_pack(conn)
        if not pack.get("has_shelf_life", True):
            return None
        cat_map = pack.get("category_shelf_life_days") or {}
        ovr_map = pack.get("sku_shelf_life_overrides") or {}
        default_sl = pack.get("default_shelf_life_days")
    else:
        cat_map = SKU_SHELF_LIFE_BY_CATEGORY
        ovr_map = SKU_SHELF_LIFE_OVERRIDES
        default_sl = DEFAULT_SKU_SHELF_LIFE
    sid = str(sku_id or "").strip()
    if sid in ovr_map:
        return int(ovr_map[sid])
    cat = str(category or "").strip()
    if cat in cat_map:
        return int(cat_map[cat])
    return int(default_sl) if default_sl is not None else None


def material_min_shelf_life(material_id: str | None, material_type: str | None) -> int:
    """原料最短剩余保质期（天）：先命中显式样本，再按物料类型兜底。"""
    mid = str(material_id or "").strip()
    if mid in MATERIAL_SHELF_LIFE_OVERRIDES:
        return MATERIAL_SHELF_LIFE_OVERRIDES[mid]
    mtype = str(material_type or "").strip()
    return int(MATERIAL_SHELF_LIFE_BY_TYPE.get(mtype, DEFAULT_MATERIAL_SHELF_LIFE))


# ===== P1-3: 渠道效期准入门槛（余期占比）与临期止损核算 =====
CHANNEL_SHELF_LIFE_THRESHOLDS: dict[str, tuple[float, str]] = {
    "KA商超": (0.67, "商超要求≥2/3剩余保质期"),
    "商超": (0.67, "商超要求≥2/3剩余保质期"),
    "大润发": (0.67, "商超要求≥2/3剩余保质期"),
    "山姆": (0.67, "商超要求≥2/3剩余保质期"),
    "电商": (0.50, "电商要求≥1/2剩余保质期"),
    "抖音": (0.50, "电商要求≥1/2剩余保质期"),
    "天猫": (0.50, "电商要求≥1/2剩余保质期"),
    "直播": (0.50, "电商要求≥1/2剩余保质期"),
    "经销": (0.50, "经销渠道要求≥1/2剩余保质期"),
    "批发": (0.33, "特通/批发要求≥1/3剩余保质期"),
    "特通": (0.33, "特通/批发要求≥1/3剩余保质期"),
    "临期折扣": (0.15, "临期折扣渠道底线15%余期"),
}

SKU_TOTAL_SHELF_LIFE_DAYS: dict[str, int] = {
    "礼盒": 90,
    "糕点": 90,
    "饮料": 120,
    "糖果": 270,
    "零食": 180,
    "冲调": 360,
}


DEFAULT_CHANNEL_SHELF_LIFE_RULES: tuple[tuple[str, str, float, float, str], ...] = (
    ("CSL-CH-KA", "KA商超", 0.67, 67.0, "KA商超要求≥2/3剩余保质期"),
    ("CSL-CH-SM", "商超", 0.67, 67.0, "商超要求≥2/3剩余保质期"),
    ("CSL-CH-EC", "电商", 0.50, 50.0, "电商要求≥1/2剩余保质期"),
    ("CSL-CH-DL", "经销商", 0.50, 50.0, "经销渠道要求≥1/2剩余保质期"),
    ("CSL-CH-CVS", "便利店", 0.50, 50.0, "便利店要求≥1/2剩余保质期"),
    ("CSL-CH-GP", "团购", 0.33, 33.0, "团购渠道要求≥1/3剩余保质期"),
    ("CSL-CH-TT", "特通", 0.33, 33.0, "特通/批发要求≥1/3剩余保质期"),
    ("CSL-CH-DEF", "默认", 0.33, 33.0, "默认渠道要求≥1/3剩余保质期"),
)


def ensure_channel_shelf_life_rules_table(conn: Any) -> None:
    """WP-13 统一渠道效期红线真值表 channel_shelf_life_rules（幂等建表与初始化）。"""
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS channel_shelf_life_rules (
            rule_id TEXT PRIMARY KEY,
            channel_name TEXT NOT NULL UNIQUE,
            min_remaining_ratio REAL NOT NULL DEFAULT 0.5,
            min_accept_pct REAL NOT NULL DEFAULT 50.0,
            description TEXT NOT NULL DEFAULT '',
            updated_at TEXT NOT NULL DEFAULT ''
        )
        """
    )
    cnt = int(conn.execute("SELECT COUNT(*) FROM channel_shelf_life_rules").fetchone()[0] or 0)
    if cnt == 0:
        ts = now_iso()
        for rule_id, ch_name, min_ratio, min_pct, desc in DEFAULT_CHANNEL_SHELF_LIFE_RULES:
            conn.execute(
                """
                INSERT INTO channel_shelf_life_rules
                (rule_id, channel_name, min_remaining_ratio, min_accept_pct, description, updated_at)
                VALUES (?,?,?,?,?,?)
                ON CONFLICT(rule_id) DO NOTHING
                """,
                (rule_id, ch_name, min_ratio, min_pct, desc, ts),
            )


def resolve_channel_threshold(main_channel: str | None) -> tuple[float, str]:
    ch = str(main_channel or "").strip()
    for k, v in CHANNEL_SHELF_LIFE_THRESHOLDS.items():
        if k in ch:
            return v
    return (0.50, "默认渠道要求≥1/2剩余保质期")


def resolve_channel_threshold_from_db(conn: Any, channel_name: str | None) -> tuple[float, str]:
    """统一从 channel_shelf_life_rules 读取渠道剩余效期门槛（精确匹配 > 包含匹配 > 默认行 > 内存兜底）。"""
    ensure_channel_shelf_life_rules_table(conn)
    ch = str(channel_name or "").strip()
    ch_low = ch.lower()
    rows = conn.execute(
        "SELECT channel_name, min_remaining_ratio, min_accept_pct, description FROM channel_shelf_life_rules ORDER BY LENGTH(channel_name) DESC"
    ).fetchall()
    # 1. 精确匹配
    for r in rows:
        rn = str(r["channel_name"] or "").strip()
        if ch and rn.lower() == ch_low:
            ratio = float(r["min_remaining_ratio"] or (float(r["min_accept_pct"] or 50.0) / 100.0))
            return (round(max(0.0, min(1.0, ratio)), 4), str(r["description"] or f"{rn} 效期红线"))
    # 2. 包含匹配（排除兜底“默认”）
    if ch:
        for r in rows:
            rn = str(r["channel_name"] or "").strip()
            if rn == "默认":
                continue
            rnl = rn.lower()
            if rnl in ch_low or ch_low in rnl:
                ratio = float(r["min_remaining_ratio"] or (float(r["min_accept_pct"] or 50.0) / 100.0))
                return (round(max(0.0, min(1.0, ratio)), 4), str(r["description"] or f"{rn} 效期红线"))
    # 3. 数据库默认行
    for r in rows:
        if str(r["channel_name"] or "").strip() == "默认":
            ratio = float(r["min_remaining_ratio"] or (float(r["min_accept_pct"] or 33.3) / 100.0))
            return (round(max(0.0, min(1.0, ratio)), 4), str(r["description"] or "默认渠道效期红线"))
    return resolve_channel_threshold(ch)


def list_finished_goods_lots_ssot(
    conn: Any,
    *,
    sku_id: str | None = None,
    warehouse_code: str | None = None,
    released_only: bool = False,
) -> list[dict[str, Any]]:
    """以 inventory_lots 为唯一成品批次真值源，返回带 finished_goods_batches 向后兼容字段的批次清单。"""
    has_lots = table_exists(conn, "inventory_lots")
    if not has_lots:
        return []
    clauses = ["l.qty > 0"]
    params: list[Any] = []
    if sku_id:
        clauses.append("l.sku_id = ?")
        params.append(sku_id.strip().upper())
    if warehouse_code:
        clauses.append("l.warehouse_code = ?")
        params.append(warehouse_code.strip().upper())
    if released_only:
        clauses.append("l.qc_status IN ('released', '放行', '已放行')")
    where_sql = " AND ".join(clauses)
    rows = conn.execute(
        f"""
        SELECT l.*, COALESCE(s.sku_name, l.sku_id) AS sku_name,
               COALESCE(s.shelf_life_days, 180) AS total_shelf_life_days
        FROM inventory_lots l
        LEFT JOIN skus s ON s.sku_id = l.sku_id
        WHERE {where_sql}
        ORDER BY l.expire_date ASC, l.mfg_date ASC, l.lot_id ASC
        """,
        params,
    ).fetchall()
    out: list[dict[str, Any]] = []
    for r in rows:
        qst_raw = str(r["qc_status"] or "released").strip().lower()
        is_hold = qst_raw in ("qc_hold", "待检", "待放行", "hold")
        qty = float(r["qty"] or 0.0)
        out.append(
            {
                "lot_id": str(r["lot_id"]),
                "lot_no": str(r["lot_no"]),
                "batch_no": str(r["lot_no"] or r["lot_id"]),
                "sku_id": str(r["sku_id"]),
                "sku_name": str(r["sku_name"]),
                "warehouse_code": str(r["warehouse_code"]),
                "mfg_date": str(r["mfg_date"]),
                "production_date": str(r["mfg_date"]),
                "expire_date": str(r["expire_date"]),
                "expiry_date": str(r["expire_date"]),
                "total_shelf_life_days": max(1, int(r["total_shelf_life_days"] or 180)),
                "qty": qty,
                "remaining_qty": qty,
                "qc_status": "qc_hold" if is_hold else "released",
                "status": "待检" if is_hold else "已放行",
                "source_mo": str(r["source_mo"] or ""),
                "mo_id": str(r["source_mo"] or ""),
                "release_available_at": str(r["release_available_at"] or ""),
            }
        )
    return out


def evaluate_channel_shelf_life(
    *,
    sku_id: str,
    sku_name: str,
    category: str,
    main_channel: str,
    remaining_days: int,
    on_hand_qty: float,
    unit_price: float,
    unit_cost: float | None = None,
    gross_margin: float | None = None,
) -> dict[str, object]:
    from backend.app.services.finance_math import resolve_sku_economics

    total_days = max(int(SKU_TOTAL_SHELF_LIFE_DAYS.get(category, 180)), int(remaining_days), 1)
    rem_ratio = round(min(1.0, max(0.0, float(remaining_days) / float(total_days))), 3)
    min_ratio, gate_desc = resolve_channel_threshold(main_channel)
    econ = resolve_sku_economics(unit_price, unit_cost, gross_margin)
    real_price = float(econ["unit_price"])
    real_cost = float(econ["unit_cost"])
    price_missing = bool(econ["is_unpriced"])

    # 若最短批次剩余效期跌破主渠道红线，按批次结构拆分老批次拦截量（未建独立批次台账时为模型估算）
    if rem_ratio < min_ratio and on_hand_qty > 0:
        shortfall = min_ratio - rem_ratio
        risk_share = min(0.65, max(0.22, 0.25 + shortfall * 1.1))
        at_risk_qty = round(on_hand_qty * risk_share, 0)
        effective_qty = max(0.0, round(on_hand_qty - at_risk_qty, 0))
        if rem_ratio >= 0.33:
            clearance_ch = "转特通/团购渠道（82折消化）"
            discount = 0.82
        else:
            clearance_ch = "转临期折扣/社区团购（65折清库）"
            discount = 0.65
        clearance_recovery = 0.0 if price_missing else round(at_risk_qty * real_price * discount, 0)
        scrap_loss = 0.0 if price_missing else round(at_risk_qty * real_cost, 0)
        handling_fee = 0.0 if price_missing else round(at_risk_qty * real_cost * 0.12, 0)
        # 较直接报废挽回的现金（非净利润！）与相对成本的真实清仓盈亏（可为负）
        net_saved = 0.0 if price_missing else round(max(0.0, clearance_recovery - handling_fee), 0)
        net_vs_cost = 0.0 if price_missing else round(clearance_recovery - scrap_loss - handling_fee, 0)
        status = "临期拦截"
    elif rem_ratio < min_ratio + 0.12 and on_hand_qty > 0:
        at_risk_qty = round(on_hand_qty * 0.15, 0)
        effective_qty = max(0.0, round(on_hand_qty - at_risk_qty, 0))
        clearance_ch = "优先先发老批次（FEFO）"
        clearance_recovery = 0.0 if price_missing else round(at_risk_qty * real_price * 0.90, 0)
        scrap_loss = 0.0 if price_missing else round(at_risk_qty * real_cost, 0)
        handling_fee = 0.0 if price_missing else round(at_risk_qty * real_price * 0.05, 0)
        net_saved = 0.0 if price_missing else round(max(0.0, clearance_recovery - handling_fee), 0)
        net_vs_cost = 0.0 if price_missing else round(clearance_recovery - scrap_loss - handling_fee, 0)
        status = "临近红线"
    else:
        at_risk_qty = 0.0
        effective_qty = round(on_hand_qty, 0)
        clearance_ch = "正常主渠道发运"
        clearance_recovery = 0.0
        scrap_loss = 0.0
        net_saved = 0.0
        net_vs_cost = 0.0
        status = "效期健康"

    return {
        "sku_id": sku_id,
        "sku_name": sku_name,
        "category": category,
        "main_channel": main_channel or "通用渠道",
        "total_shelf_life_days": total_days,
        "remaining_days": int(remaining_days),
        "remaining_ratio_pct": round(rem_ratio * 100.0, 1),
        "channel_min_ratio_pct": round(min_ratio * 100.0, 1),
        "gate_desc": gate_desc,
        "on_hand_qty": round(on_hand_qty, 0),
        "effective_available_qty": effective_qty,
        "at_risk_expiry_qty": at_risk_qty,
        "status": status,
        "clearance_channel": clearance_ch,
        "clearance_recovery_yuan": clearance_recovery,
        "scrap_loss_yuan": scrap_loss,
        "net_saved_yuan": net_saved,
        "clearance_net_vs_cost_yuan": net_vs_cost,
        "price_missing": price_missing,
    }


def build_expiry_clearance_board(conn: object, *, factory: str = "all") -> dict[str, object]:
    """汇总全厂或指定工厂的渠道效期红线有效库存与临期止损账单（以 inventory_lots 为成品批次单一真值源逐批核算）。"""
    from backend.app.services.finance_math import resolve_sku_economics

    ensure_channel_shelf_life_rules_table(conn)
    as_of_dt = date.today()
    try:
        ec = conn.execute("SELECT as_of_date FROM enterprise_config WHERE id = 1").fetchone()
        if ec and ec["as_of_date"]:
            as_of_dt = date.fromisoformat(str(ec["as_of_date"])[:10])
    except Exception as exc:
        _LOG.warning("build_expiry_clearance_board as_of_date fallback: %s", exc)

    lots_by_sku: dict[str, list[dict[str, Any]]] = {}
    for lot in list_finished_goods_lots_ssot(conn, released_only=True):
        lots_by_sku.setdefault(str(lot["sku_id"]), []).append(lot)

    params: list[object] = []
    where = "WHERE s.status != '停产'"
    if factory and factory != "all":
        where += " AND s.factory_code = ?"
        params.append(factory)
    rows = conn.execute(
        f"""
        SELECT s.sku_id, s.sku_name, s.category, s.main_channel, s.shelf_life_days,
               s.unit_price, s.unit_cost, s.gross_margin,
               COALESCE(SUM(fi.on_hand), 0) AS on_hand_qty,
               MIN(COALESCE(fi.min_shelf_life_days, 0)) AS min_sl
        FROM skus s
        LEFT JOIN finished_goods_inventory fi ON fi.sku_id = s.sku_id
        {where}
        GROUP BY s.sku_id
        ORDER BY s.sku_id
        """,
        params,
    ).fetchall()
    items = []
    for r in rows:
        sid = str(r["sku_id"])
        cat = str(r["category"] or "")
        main_ch = str(r["main_channel"] or "商超")
        min_ratio, gate_desc = resolve_channel_threshold_from_db(conn, main_ch)
        sku_lots = lots_by_sku.get(sid)
        if sku_lots:
            total_days = max(int(r["shelf_life_days"] or SKU_TOTAL_SHELF_LIFE_DAYS.get(cat, 180)), 1)
            lot_total_oh = 0.0
            effective_qty = 0.0
            at_risk_qty = 0.0
            min_rem_days = total_days
            for lt in sku_lots:
                l_qty = float(lt["qty"] or 0.0)
                if l_qty <= 0:
                    continue
                lot_total_oh += l_qty
                try:
                    exp_d = date.fromisoformat(str(lt["expire_date"])[:10])
                    l_rem = (exp_d - as_of_dt).days
                except ValueError:
                    l_rem = total_days
                min_rem_days = min(min_rem_days, l_rem)
                l_ratio = max(0.0, min(1.0, l_rem / float(total_days)))
                if l_rem <= 0 or l_ratio < min_ratio:
                    at_risk_qty += l_qty
                else:
                    effective_qty += l_qty
            rem_ratio = round(max(0.0, min(1.0, min_rem_days / float(total_days))), 3)
            econ = resolve_sku_economics(
                float(r["unit_price"] or 0.0),
                float(r["unit_cost"] or 0.0),
                float(r["gross_margin"]) if r["gross_margin"] is not None else None,
            )
            real_price = float(econ["unit_price"])
            real_cost = float(econ["unit_cost"])
            price_missing = bool(econ["is_unpriced"])
            if at_risk_qty > 0:
                if rem_ratio >= 0.33:
                    clearance_ch = "转特通/团购渠道（82折消化）"
                    discount = 0.82
                else:
                    clearance_ch = "转临期折扣/社区团购（65折清库）"
                    discount = 0.65
                clearance_recovery = 0.0 if price_missing else round(at_risk_qty * real_price * discount, 0)
                scrap_loss = 0.0 if price_missing else round(at_risk_qty * real_cost, 0)
                handling_fee = 0.0 if price_missing else round(at_risk_qty * real_cost * 0.12, 0)
                net_saved = 0.0 if price_missing else round(max(0.0, clearance_recovery - handling_fee), 0)
                net_vs_cost = 0.0 if price_missing else round(clearance_recovery - scrap_loss - handling_fee, 0)
                status = "临期拦截"
            else:
                clearance_ch = "正常主渠道发运"
                clearance_recovery = 0.0
                scrap_loss = 0.0
                net_saved = 0.0
                net_vs_cost = 0.0
                status = "效期健康"
            rec: dict[str, object] = {
                "sku_id": sid,
                "sku_name": str(r["sku_name"] or sid),
                "category": cat,
                "main_channel": main_ch or "通用渠道",
                "total_shelf_life_days": total_days,
                "remaining_days": int(min_rem_days),
                "remaining_ratio_pct": round(rem_ratio * 100.0, 1),
                "channel_min_ratio_pct": round(min_ratio * 100.0, 1),
                "gate_desc": gate_desc,
                "on_hand_qty": round(lot_total_oh, 0),
                "effective_available_qty": round(effective_qty, 0),
                "at_risk_expiry_qty": round(at_risk_qty, 0),
                "status": status,
                "clearance_channel": clearance_ch,
                "clearance_recovery_yuan": clearance_recovery,
                "scrap_loss_yuan": scrap_loss,
                "net_saved_yuan": net_saved,
                "clearance_net_vs_cost_yuan": net_vs_cost,
                "price_missing": price_missing,
                "lot_source": "inventory_lots",
            }
        else:
            rem = int(r["min_sl"] or 0)
            if rem <= 0:
                rem = sku_min_shelf_life(sid, cat)
            rec = evaluate_channel_shelf_life(
                sku_id=sid,
                sku_name=str(r["sku_name"] or sid),
                category=cat,
                main_channel=main_ch,
                remaining_days=rem,
                on_hand_qty=float(r["on_hand_qty"] or 0.0),
                unit_price=float(r["unit_price"] or 0.0),
                unit_cost=float(r["unit_cost"] or 0.0),
                gross_margin=float(r["gross_margin"]) if r["gross_margin"] is not None else None,
            )
        items.append(rec)
    items.sort(key=lambda x: (-float(x["at_risk_expiry_qty"]), float(x["remaining_ratio_pct"])))
    total_on_hand = sum(float(x["on_hand_qty"]) for x in items)
    total_effective = sum(float(x["effective_available_qty"]) for x in items)
    total_at_risk = sum(float(x["at_risk_expiry_qty"]) for x in items)
    total_scrap_loss = sum(float(x["scrap_loss_yuan"]) for x in items)
    total_recovery = sum(float(x["clearance_recovery_yuan"]) for x in items)
    total_net_vs_cost = sum(float(x["clearance_net_vs_cost_yuan"]) for x in items)
    unpriced_cnt = sum(1 for x in items if x["price_missing"] and float(x["at_risk_expiry_qty"]) > 0)
    at_risk_all = [x for x in items if float(x["at_risk_expiry_qty"]) > 0]
    blocked_skus = [x for x in items if x["status"] == "临期拦截"]
    return {
        "summary": {
            "total_on_hand_qty": round(total_on_hand, 0),
            "effective_available_qty": round(total_effective, 0),
            "at_risk_expiry_qty": round(total_at_risk, 0),
            "effective_ratio_pct": round((total_effective / total_on_hand * 100.0) if total_on_hand > 0 else 100.0, 1),
            "blocked_sku_count": len(blocked_skus),
            "at_risk_sku_count": len(at_risk_all),
            "potential_scrap_loss_wan": round(total_scrap_loss / 10000.0, 2),
            "clearance_recovery_wan": round(total_recovery / 10000.0, 2),
            "clearance_net_vs_cost_wan": round(total_net_vs_cost / 10000.0, 2),
            "unpriced_at_risk_count": unpriced_cnt,
            "formula_note": "较报废少亏 = 清仓回笼现金 − 清货费用（现金止损口径，非净利润；相对成本盈亏单独列示）",
        },
        # 全量返回所有存在效期拦截/风险的 SKU，确保页面明细与 CSV 导出加总 100% 等于顶部汇总
        "items": at_risk_all if at_risk_all else items,
        "at_risk_items": at_risk_all,
    }
