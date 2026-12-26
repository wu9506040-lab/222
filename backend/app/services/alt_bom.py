"""P1-4 食品替代 BOM / 包材切换成本核算与峰谷电价排程省电账单服务。

v12.4 加固：
- 审批解锁幂等防重：同一 (mo_id, primary_material_id) 重复提交不再写入重复留痕与审计日志。
- 分厂隔离：applied_approvals 严格按 work_orders.factory_code 过滤，杜绝跨厂穿透。
- 全量已批去重：approved_pairs 不受 LIMIT 截断影响。
- 北京时间：审批与审计时间戳统一按 UTC+8（Asia/Shanghai）记录。
- 可配置化：支持从 alt_bom_rules / kv_store 读取企业自定义替代料与产线功率，默认种子仅作兜底。
- 财务防呆：严禁使用 `unit_price or 45.0` 捏造单价。
"""

from __future__ import annotations

import json
import logging
import sqlite3
from typing import Any

from backend.app.services.finance_math import beijing_now_str, resolve_sku_economics

logger = logging.getLogger(__name__)

# 默认食品厂常见主料/包材替代组（可通过 alt_bom_rules 表或配置中心扩展/覆盖）
ALT_BOM_RULES: dict[str, dict[str, Any]] = {
    "M-003": {
        "alt_material_id": "M-003-ALT",
        "alt_material_name": "冬瓜凤梨复合馅料（备选合规配方）",
        "unit_cost_delta_yuan": 0.45,
        "lead_time_days": 1,
        "quality_note": "口感相似度 96%，无需改包装配料表",
    },
    "M-009": {
        "alt_material_id": "M-009-ALT",
        "alt_material_name": "核桃腰果替代混装坚果料",
        "unit_cost_delta_yuan": 1.15,
        "lead_time_days": 1,
        "quality_note": "坚果总克重不变，需QA快速留样放行",
    },
    "M-012": {
        "alt_material_id": "M-012-ALT",
        "alt_material_name": "通用节庆彩箱+腰封贴标",
        "unit_cost_delta_yuan": 0.68,
        "lead_time_days": 1,
        "quality_note": "礼盒外箱缺料时 24h 内可切通用彩箱",
    },
    "M-021": {
        "alt_material_id": "M-021-ALT",
        "alt_material_name": "环保纸塑通用礼盒内托",
        "unit_cost_delta_yuan": 0.35,
        "lead_time_days": 1,
        "quality_note": "免开模直接上机，单盒成本微增 0.35 元",
    },
    "M-030": {
        "alt_material_id": "M-030-ALT",
        "alt_material_name": "备选供应商食品级复合包装膜",
        "unit_cost_delta_yuan": 0.18,
        "lead_time_days": 2,
        "quality_note": "已过热封测试，可直接上机替代",
    },
}

# 默认工业峰谷电价（元/kWh）、24h 峰平谷时段表与产线典型功率（kW），支持通过 kv_store 配置覆盖
TOU_TARIFF = {"valley": 0.45, "flat": 0.85, "peak": 1.35}
TOU_SCHEDULE: tuple[tuple[float, float, str], ...] = (
    (0.0, 8.0, "valley"),
    (8.0, 10.0, "flat"),
    (10.0, 12.0, "peak"),
    (12.0, 18.0, "flat"),
    (18.0, 21.0, "peak"),
    (21.0, 22.0, "flat"),
    (22.0, 24.0, "valley"),
)
LINE_POWER_KW: dict[str, float] = {
    "L1": 85.0,
    "L2": 145.0,
    "L3": 120.0,
    "L4": 65.0,
    "L5": 110.0,
    "L6": 90.0,
    "L7": 135.0,
    "L8": 150.0,
    "L9": 75.0,
    "L10": 95.0,
    "L11": 115.0,
    "L12": 130.0,
}


def _ensure_alt_bom_table(conn: Any) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS alt_bom_approvals (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            mo_id TEXT NOT NULL,
            sku_id TEXT NOT NULL,
            sku_name TEXT NOT NULL,
            primary_material_id TEXT NOT NULL,
            primary_material_name TEXT NOT NULL,
            alt_material_id TEXT NOT NULL,
            alt_material_name TEXT NOT NULL,
            extra_cost_yuan REAL DEFAULT 0,
            actor TEXT DEFAULT '计划员',
            applied_at TEXT NOT NULL
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS alt_bom_rules (
            primary_material_id TEXT PRIMARY KEY,
            alt_material_id TEXT NOT NULL,
            alt_material_name TEXT NOT NULL,
            unit_cost_delta_yuan REAL DEFAULT 0,
            lead_time_days INTEGER DEFAULT 1,
            quality_note TEXT DEFAULT ''
        )
        """
    )


def load_alt_bom_rules(conn: Any) -> dict[str, dict[str, Any]]:
    """合并默认替代料规则与数据库自定义规则（企业自定义优先）。"""
    _ensure_alt_bom_table(conn)
    rules = {k: dict(v) for k, v in ALT_BOM_RULES.items()}
    try:
        rows = conn.execute(
            "SELECT primary_material_id, alt_material_id, alt_material_name, unit_cost_delta_yuan, lead_time_days, quality_note FROM alt_bom_rules"
        ).fetchall()
        for r in rows:
            rules[str(r["primary_material_id"])] = {
                "alt_material_id": str(r["alt_material_id"]),
                "alt_material_name": str(r["alt_material_name"]),
                "unit_cost_delta_yuan": float(r["unit_cost_delta_yuan"] or 0.0),
                "lead_time_days": int(r["lead_time_days"] or 1),
                "quality_note": str(r["quality_note"] or ""),
            }
    except Exception as exc:
        logger.warning("load_alt_bom_rules failed, fallback to defaults: %s", exc)
    return rules


def _load_tou_config(conn: Any | None = None) -> tuple[dict[str, float], dict[str, float], set[str]]:
    tariff = dict(TOU_TARIFF)
    power_map = dict(LINE_POWER_KW)
    high_lines = {k for k, v in power_map.items() if v >= 105.0}
    if conn is None:
        return tariff, power_map, high_lines
    try:
        for key, target in (("tou:tariff", "tariff"), ("tou:line_power_kw", "power")):
            row = conn.execute("SELECT val FROM system_kv WHERE k = ?", (key,)).fetchone()
            if row and row["val"]:
                parsed = json.loads(str(row["val"]))
                if isinstance(parsed, dict):
                    if target == "tariff":
                        for tk in ("valley", "flat", "peak"):
                            if tk in parsed:
                                tariff[tk] = float(parsed[tk])
                    else:
                        for lk, kw in parsed.items():
                            power_map[str(lk)] = float(kw)
        high_lines = {k for k, v in power_map.items() if v >= 105.0}
    except Exception as exc:
        logger.warning("_load_tou_config failed, fallback to defaults: %s", exc)
    return tariff, power_map, high_lines


def evaluate_alt_bom_options(conn: sqlite3.Connection, *, factory: str = "all") -> dict[str, Any]:
    """扫描当前缺料拦截或低库存工单，核算启用替代 BOM/包材后的成本差与可解锁工单。"""
    rules = load_alt_bom_rules(conn)
    params: list[Any] = []
    where = "WHERE 1=1"
    if factory and factory != "all":
        where += " AND wo.factory_code = ?"
        params.append(factory)

    shortage_wos = conn.execute(
        f"""
        SELECT wo.mo_id, wo.sku_id, wo.sku_name, wo.plan_qty, wo.kitting_status, wo.shortage_detail,
               s.unit_price, s.unit_cost, s.gross_margin
        FROM work_orders wo
        LEFT JOIN skus s ON s.sku_id = wo.sku_id
        {where}
        ORDER BY wo.due_date
        """,
        params,
    ).fetchall()

    bom_rows = conn.execute(
        """
        SELECT bi.sku_id, bi.material_id, COALESCE(bi.material_name, mi.material_name) AS material_name,
               bi.usage_per_unit, COALESCE(mi.on_hand, 0) AS on_hand
        FROM bom_items bi
        LEFT JOIN material_inventory mi ON mi.material_id = bi.material_id
        """
    ).fetchall()
    bom_by_sku: dict[str, list[dict[str, Any]]] = {}
    for r in bom_rows:
        bom_by_sku.setdefault(str(r["sku_id"]), []).append(dict(r))

    # 全量加载已批 (mo_id, primary_material_id) 用于去重（不受显示条数 LIMIT 限制）
    all_approved_rows = conn.execute(
        "SELECT DISTINCT mo_id, primary_material_id FROM alt_bom_approvals"
    ).fetchall()
    approved_pairs: set[tuple[str, str]] = {
        (str(r["mo_id"]), str(r["primary_material_id"])) for r in all_approved_rows
    }

    # 按分厂严格过滤审批留痕列表，防止跨厂穿透
    app_params: list[Any] = []
    app_where = "WHERE 1=1"
    if factory and factory != "all":
        app_where += " AND wo.factory_code = ?"
        app_params.append(factory)
    applied_rows = conn.execute(
        f"""
        SELECT a.mo_id, a.sku_id, a.sku_name, a.primary_material_id, a.primary_material_name,
               a.alt_material_id, a.alt_material_name, a.extra_cost_yuan, a.actor, a.applied_at
        FROM alt_bom_approvals a
        LEFT JOIN work_orders wo ON wo.mo_id = a.mo_id
        {app_where}
        ORDER BY a.applied_at DESC, a.id DESC
        LIMIT 50
        """,
        app_params,
    ).fetchall()

    options: list[dict[str, Any]] = []
    seen_pairs: set[tuple[str, str]] = set()
    for wo in shortage_wos:
        is_short = str(wo["kitting_status"] or "") in ("缺料", "缺料待排") or bool(wo["shortage_detail"])
        sid = str(wo["sku_id"])
        qty = float(wo["plan_qty"] or 0.0)
        econ = resolve_sku_economics(wo["unit_price"], wo["unit_cost"], wo["gross_margin"])
        up = float(econ["unit_price"])
        for b in bom_by_sku.get(sid, []):
            mid = str(b["material_id"])
            if mid not in rules:
                continue
            need = qty * float(b["usage_per_unit"] or 1.0)
            on_hand = float(b["on_hand"] or 0.0)
            if not is_short and on_hand >= need * 1.15:
                continue
            pair = (str(wo["mo_id"]), mid)
            if pair in seen_pairs or pair in approved_pairs:
                continue
            seen_pairs.add(pair)
            rule = rules[mid]
            unit_delta = float(rule["unit_cost_delta_yuan"])
            total_delta = round(qty * unit_delta, 0)
            rev = qty * up
            margin_pt = round(total_delta / rev * 100.0, 2) if rev > 0 else 0.0
            options.append({
                "mo_id": str(wo["mo_id"]),
                "sku_id": sid,
                "sku_name": str(wo["sku_name"] or sid),
                "plan_qty": round(qty, 0),
                "primary_material_id": mid,
                "primary_material_name": str(b["material_name"] or mid),
                "alt_material_id": rule["alt_material_id"],
                "alt_material_name": rule["alt_material_name"],
                "unit_cost_delta_yuan": unit_delta,
                "total_cost_delta_yuan": total_delta,
                "margin_impact_pt": -margin_pt,
                "price_missing": bool(econ["is_unpriced"]),
                "unlock_status": "可立即解锁缺料停线" if is_short else "提前备选防断料",
                "quality_note": rule["quality_note"],
            })
            if len(options) >= 20:
                break
        if len(options) >= 20:
            break

    return {
        "unlockable_count": sum(1 for x in options if "解锁" in x["unlock_status"]),
        "total_extra_cost_yuan": round(sum(float(x["total_cost_delta_yuan"]) for x in options), 0),
        "options": options,
        "applied_approvals": [dict(r) for r in applied_rows],
    }


def apply_alt_bom_unlock(
    conn: Any,
    *,
    mo_id: str,
    primary_material_id: str,
    alt_material_id: str = "",
    actor: str = "计划员",
) -> dict[str, Any]:
    """正式采纳替代料并持久化解锁缺料工单（幂等防重 + 北京时间落库）。"""
    from backend.app.db.connection import append_audit
    from backend.app.services import aps_closed_loop

    rules = load_alt_bom_rules(conn)
    wo = conn.execute(
        "SELECT mo_id, sku_id, sku_name, plan_qty, due_date, kitting_status, shortage_detail, notes FROM work_orders WHERE mo_id = ?",
        (mo_id,),
    ).fetchone()
    if wo is None:
        raise ValueError(f"工单 {mo_id} 不存在")
    rule = rules.get(primary_material_id)
    if rule is None:
        raise ValueError(f"物料 {primary_material_id} 暂无已核准的替代 BOM 规则")

    # 幂等防重：已批准过的 (mo_id, primary_material_id) 直接返回既有记录，不重复落库
    existing = conn.execute(
        """
        SELECT mo_id, sku_name, primary_material_id, primary_material_name,
               alt_material_id, alt_material_name, extra_cost_yuan, actor, applied_at
        FROM alt_bom_approvals
        WHERE mo_id = ? AND primary_material_id = ?
        ORDER BY id DESC LIMIT 1
        """,
        (mo_id, primary_material_id),
    ).fetchone()
    if existing is not None:
        cur_res = aps_closed_loop.evaluate_wo_kitting(
            conn,
            str(wo["sku_id"]),
            float(wo["plan_qty"] or 0.0),
            exclude_mo_id=mo_id,
            due_date=str(wo["due_date"] or "")[:10],
            applied_alt_rules={primary_material_id: str(existing["alt_material_id"])},
        )
        return {
            "unlocked": True,
            "already_applied": True,
            "mo_id": str(existing["mo_id"]),
            "sku_name": str(existing["sku_name"]),
            "kitting_status": str(cur_res["kitting_status"]),
            "shortage_detail": str(cur_res["shortage_detail"]),
            "missing_materials": cur_res["missing_materials"],
            "primary_material_id": str(existing["primary_material_id"]),
            "primary_material_name": str(existing["primary_material_name"]),
            "alt_material_id": str(existing["alt_material_id"]),
            "alt_material_name": str(existing["alt_material_name"]),
            "extra_cost_yuan": float(existing["extra_cost_yuan"] or 0.0),
            "actor": str(existing["actor"]),
            "applied_at": str(existing["applied_at"]),
        }

    alt_mid = alt_material_id or str(rule["alt_material_id"])
    alt_mname = str(rule["alt_material_name"])
    mrow = conn.execute("SELECT material_name FROM materials WHERE material_id = ?", (primary_material_id,)).fetchone()
    pm_name = str(mrow["material_name"]) if mrow is not None else primary_material_id
    sid = str(wo["sku_id"])
    qty = float(wo["plan_qty"] or 0.0)
    wo_due = str(wo["due_date"] or "")[:10]

    # 校验替代料库存充足（优先 material_alternates 已审批替代料台账，其次物料库存台账）
    alt_ratio = 1.0
    alt_avail: float | None = None
    alt_row = conn.execute(
        """
        SELECT material_id, alt_material_id, alt_material_name, available_qty, conversion_ratio
        FROM material_alternates
        WHERE material_id = ?
        ORDER BY CASE WHEN alt_material_id = ? THEN 0 ELSE 1 END
        LIMIT 1
        """,
        (primary_material_id, alt_mid),
    ).fetchone()
    if alt_row is not None:
        alt_ratio = max(0.0, float(alt_row["conversion_ratio"] or 1.0)) or 1.0
        alt_avail = max(0.0, float(alt_row["available_qty"] or 0.0)) * alt_ratio
    else:
        inv_alt = conn.execute(
            "SELECT on_hand, in_transit FROM material_inventory WHERE material_id = ?", (alt_mid,)
        ).fetchone()
        if inv_alt is not None:
            alt_avail = max(0.0, float(inv_alt["on_hand"] or 0.0) + float(inv_alt["in_transit"] or 0.0))
    if alt_avail is None:
        raise ValueError(f"替代料 {alt_mid}（{alt_mname}）缺少可用库存台账，禁止解锁缺料工单 {mo_id}")

    base_res = aps_closed_loop.evaluate_wo_kitting(conn, sid, qty, exclude_mo_id=mo_id, due_date=wo_due)
    prim_missing = next(
        (x for x in base_res["missing_materials"] if str(x["material_id"]) == primary_material_id), None
    )
    if prim_missing is None:
        if base_res["missing_materials"]:
            raise ValueError(
                f"同单仍存在其他缺料：{base_res['shortage_detail']}，无法仅通过替换 {primary_material_id} 解锁"
            )
        raise ValueError(f"工单 {mo_id} 主料 {primary_material_id} 当前并不缺料，无需替代解锁")
    prim_gap = float(prim_missing["gap"])
    if alt_avail + 1e-6 < prim_gap:
        raise ValueError(
            f"替代料 {alt_mid}（{alt_mname}）库存不足：可用 {alt_avail:.1f} < 缺口 {prim_gap:.1f}，禁止解锁工单 {mo_id}"
        )
    alt_spec = {
        "alt_material_id": alt_mid,
        "alt_material_name": alt_mname,
        "available_qty": alt_avail,
        "conversion_ratio": 1.0,
    }
    eval_res = aps_closed_loop.evaluate_wo_kitting(
        conn,
        sid,
        qty,
        exclude_mo_id=mo_id,
        due_date=wo_due,
        applied_alt_rules={primary_material_id: alt_spec},
    )
    if eval_res["kitting_status"] != "齐套":
        raise ValueError(
            f"替代 {primary_material_id} 后同单仍存在其他缺料：{eval_res['shortage_detail']}，无法解锁工单 {mo_id}"
        )

    extra_cost = round(qty * float(rule["unit_cost_delta_yuan"]), 0)
    now_s = beijing_now_str()
    old_notes = str(wo["notes"] or "").strip()
    tag = f"[替代料解锁:{pm_name}->{alt_mname},+¥{int(extra_cost)}]"
    new_notes = f"{old_notes} {tag}".strip() if tag not in old_notes else old_notes

    conn.execute(
        """
        UPDATE work_orders
        SET kitting_status = ?, shortage_detail = ?, mat_demand_total = ?, mat_gap_total = ?, max_gap_ratio = ?, notes = ?
        WHERE mo_id = ?
        """,
        (
            str(eval_res["kitting_status"]),
            str(eval_res["shortage_detail"]),
            round(float(eval_res["mat_demand_total"]), 2),
            round(float(eval_res["mat_gap_total"]), 2),
            round(float(eval_res["max_gap_ratio"]), 3),
            new_notes,
            mo_id,
        ),
    )
    # 扣减替代料可用配额（按本单主料需求量与实际替代单位换算）
    consumed_alt_units = min(alt_avail, float(prim_missing["need"]))
    if alt_row is not None and consumed_alt_units > 0:
        deduct = round(consumed_alt_units / max(alt_ratio, 1e-6), 2)
        conn.execute(
            """
            UPDATE material_alternates
            SET available_qty = CASE WHEN available_qty - ? > 0 THEN ROUND(available_qty - ?, 2) ELSE 0 END,
                updated_at = ?
            WHERE material_id = ?
            """,
            (deduct, deduct, now_s, primary_material_id),
        )
    conn.execute(
        """
        INSERT INTO alt_bom_approvals
        (mo_id, sku_id, sku_name, primary_material_id, primary_material_name, alt_material_id, alt_material_name, extra_cost_yuan, actor, applied_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            mo_id,
            sid,
            str(wo["sku_name"] or sid),
            primary_material_id,
            pm_name,
            alt_mid,
            alt_mname,
            extra_cost,
            actor or "计划员",
            now_s,
        ),
    )
    append_audit(
        conn,
        actor=actor or "计划员",
        action_type="应用替代料解锁",
        target_obj=mo_id,
        before_val=f"缺料：{base_res['shortage_detail']}",
        after_val=(
            f"采纳替代料 {pm_name} -> {alt_mname}（消耗 {consumed_alt_units:.1f}，额外成本 ¥{int(extra_cost)}）"
            f"，齐套校验 {eval_res['kitting_status']}"
        ),
        approval_status="已生效",
        notes=f"替代料审批解锁 · 主料 {primary_material_id} 缺口 {prim_gap:.1f}",
    )

    return {
        "unlocked": True,
        "already_applied": False,
        "mo_id": mo_id,
        "sku_name": str(wo["sku_name"] or sid),
        "kitting_status": str(eval_res["kitting_status"]),
        "shortage_detail": str(eval_res["shortage_detail"]),
        "missing_materials": eval_res["missing_materials"],
        "primary_material_id": primary_material_id,
        "primary_material_name": pm_name,
        "alt_material_id": alt_mid,
        "alt_material_name": alt_mname,
        "extra_cost_yuan": extra_cost,
        "actor": actor or "计划员",
        "applied_at": now_s,
    }


def _split_interval_tou_hours(
    start_hour: float,
    duration_hours: float,
    schedule: tuple[tuple[float, float, str], ...] = TOU_SCHEDULE,
) -> dict[str, float]:
    """将单段排程区间 [start_hour, start_hour + duration_hours) 严格按峰/平/谷 24h 时段表逐段切割。"""
    out = {"valley": 0.0, "flat": 0.0, "peak": 0.0}
    rem = max(0.0, float(duration_hours))
    cur = float(start_hour)
    while rem > 1e-9:
        hod = cur % 24.0
        matched = False
        for seg_s, seg_e, tier in schedule:
            if seg_s - 1e-9 <= hod < seg_e - 1e-9:
                take = min(rem, seg_e - hod)
                out[tier] = out.get(tier, 0.0) + take
                cur += take
                rem -= take
                matched = True
                break
        if not matched:
            take = min(rem, 0.1)
            out["flat"] += take
            cur += take
            rem -= take
    return out


def compute_tou_energy_bill(aps_overview: dict[str, Any], conn: Any | None = None) -> dict[str, Any]:
    """按每张已排程工单的真实起止时刻（start_hour / end_hour / daily slices）对照峰/平/谷分时电价表精确核算电费。"""
    from datetime import date as _date

    tariff, power_map, high_energy_lines = _load_tou_config(conn)
    schedule = TOU_SCHEDULE
    ap = aps_overview.get("active_plan") or {}
    items = ap.get("items") or []
    daily_matrix = ap.get("daily_calendar_matrix") or aps_overview.get("daily_calendar_matrix") or {}

    # 建立 mo_id -> 逐日真实加工切片列表 [(start_hour, hours)]
    slices_by_mo: dict[str, list[tuple[float, float]]] = {}
    for _lc, day_rows in (daily_matrix.items() if isinstance(daily_matrix, dict) else []):
        for drow in day_rows or []:
            for sl in drow.get("slices") or []:
                if str(sl.get("kind") or "run") != "run":
                    continue
                mid = str(sl.get("mo_id") or "")
                sh = float(sl.get("start_hour") or 0.0)
                hrs_sl = float(sl.get("hours") or max(0.0, float(sl.get("end_hour") or 0.0) - sh))
                if mid and hrs_sl > 1e-6:
                    slices_by_mo.setdefault(mid, []).append((sh, hrs_sl))

    total_valley_kwh = 0.0
    total_flat_kwh = 0.0
    total_peak_kwh = 0.0
    total_kwh_high = 0.0
    shifted_jobs = 0
    job_breakdown: list[dict[str, Any]] = []

    for it in items:
        st = str(it.get("status") or it.get("schedule_status") or "")
        if st in ("产能溢出", "排不下", "缺料待排", "已取消", "unscheduled"):
            continue
        lc = str(it.get("line_code") or "")
        mid = str(it.get("mo_id") or "")
        kw = float(it.get("power_kw") or power_map.get(lc, 80.0))

        raw_sh = it.get("start_hour")
        raw_eh = it.get("end_hour")
        plan_h = float(
            it.get("plan_hours")
            or it.get("run_hours")
            or it.get("hours_needed")
            or it.get("duration_hours")
            or it.get("hours")
            or 0.0
        )
        sd_s = str(it.get("start_date") or "")[:10]
        ed_s = str(it.get("end_date") or "")[:10]

        segments: list[tuple[float, float]] = []
        if mid and mid in slices_by_mo:
            segments = slices_by_mo[mid]
        elif raw_sh is not None:
            sh = float(raw_sh)
            eh = float(raw_eh) if raw_eh is not None else (sh + plan_h)
            if not sd_s or not ed_s or sd_s == ed_s:
                dur = plan_h if plan_h > 1e-6 else max(0.0, eh - sh)
                if dur > 1e-6:
                    segments = [(sh, dur)]
            else:
                # 多日工单：优先 day_usage_map，否则按首日/中段/末日切分且总时长严格等于 plan_h
                usage_map = it.get("day_usage_map") or {}
                if isinstance(usage_map, dict) and usage_map:
                    for idx_d, (_d_k, h_v) in enumerate(sorted(usage_map.items())):
                        h_f = float(h_v or 0.0)
                        if h_f > 1e-6:
                            segments.append((sh if idx_d == 0 else 8.0, h_f))
                else:
                    try:
                        n_days = max(1, (_date.fromisoformat(ed_s) - _date.fromisoformat(sd_s)).days + 1)
                    except ValueError:
                        n_days = 1
                    rem_h = plan_h if plan_h > 1e-6 else max(0.0, eh - sh)
                    if n_days == 1:
                        segments = [(sh, rem_h)]
                    else:
                        first_day_cap = max(0.0, min(rem_h, max(16.0 - sh, 8.0)))
                        segments.append((sh, first_day_cap))
                        rem_h -= first_day_cap
                        mid_days = max(0, n_days - 2)
                        for _ in range(mid_days):
                            if rem_h <= 1e-6:
                                break
                            take = min(rem_h, max(8.0, rem_h / max(1, mid_days + 1)))
                            segments.append((8.0, take))
                            rem_h -= take
                        if rem_h > 1e-6:
                            last_sh = max(0.0, eh - rem_h) if raw_eh is not None else 8.0
                            segments.append((last_sh, rem_h))
        elif plan_h > 1e-6:
            # 兜底：仅有工时无起止时刻时默认自 08:00 起算
            segments = [(8.0, plan_h)]

        if not segments:
            continue

        job_v_h = 0.0
        job_f_h = 0.0
        job_p_h = 0.0
        for seg_sh, seg_dur in segments:
            split = _split_interval_tou_hours(seg_sh, seg_dur, schedule=schedule)
            job_v_h += split["valley"]
            job_f_h += split["flat"]
            job_p_h += split["peak"]

        job_v_kwh = job_v_h * kw
        job_f_kwh = job_f_h * kw
        job_p_kwh = job_p_h * kw
        job_tot_kwh = job_v_kwh + job_f_kwh + job_p_kwh
        job_cost = (
            job_v_kwh * tariff["valley"]
            + job_f_kwh * tariff["flat"]
            + job_p_kwh * tariff["peak"]
        )

        total_valley_kwh += job_v_kwh
        total_flat_kwh += job_f_kwh
        total_peak_kwh += job_p_kwh
        if lc in high_energy_lines:
            total_kwh_high += job_tot_kwh
        if job_v_kwh > 1e-6 or (job_f_kwh > 1e-6 and job_p_kwh <= 1e-6):
            shifted_jobs += 1

        if len(job_breakdown) < 200:
            job_breakdown.append({
                "mo_id": mid,
                "line_code": lc,
                "power_kw": kw,
                "valley_hours": round(job_v_h, 2),
                "flat_hours": round(job_f_h, 2),
                "peak_hours": round(job_p_h, 2),
                "valley_kwh": round(job_v_kwh, 2),
                "flat_kwh": round(job_f_kwh, 2),
                "peak_kwh": round(job_p_kwh, 2),
                "cost_yuan": round(job_cost, 2),
            })

    total_kwh = total_valley_kwh + total_flat_kwh + total_peak_kwh
    valley_cost = total_valley_kwh * tariff["valley"]
    flat_cost = total_flat_kwh * tariff["flat"]
    peak_cost = total_peak_kwh * tariff["peak"]
    actual_total_cost = valley_cost + flat_cost + peak_cost
    all_peak_cost = total_kwh * tariff["peak"]
    saved_vs_peak_yuan = max(0.0, all_peak_cost - actual_total_cost)

    return {
        "tariff_yuan_per_kwh": tariff,
        "tou_schedule": [
            {"start_hour": s, "end_hour": e, "tier": t, "rate": float(tariff[t])}
            for s, e, t in schedule
        ],
        "high_energy_lines": sorted(high_energy_lines),
        "total_kwh": round(total_kwh, 2),
        "valley_kwh": round(total_valley_kwh, 2),
        "flat_kwh": round(total_flat_kwh, 2),
        "peak_kwh": round(total_peak_kwh, 2),
        "valley_cost_yuan": round(valley_cost, 2),
        "flat_cost_yuan": round(flat_cost, 2),
        "peak_cost_yuan": round(peak_cost, 2),
        "total_energy_cost_yuan": round(actual_total_cost, 2),
        "all_peak_baseline_cost_yuan": round(all_peak_cost, 2),
        "valley_shifted_jobs": shifted_jobs,
        "high_energy_total_kwh": round(total_kwh_high, 2),
        "valley_shifted_kwh": round(total_valley_kwh, 2),
        "estimated_weekly_saving_yuan": round(saved_vs_peak_yuan, 2),
        "job_breakdown": job_breakdown,
        "summary_note": (
            f"按真实排程起止时刻分段核算：总耗电 {total_kwh:,.1f} kWh（谷段 {total_valley_kwh:,.1f} / 平段 {total_flat_kwh:,.1f} / 峰段 {total_peak_kwh:,.1f} kWh），"
            f"实际电费 ¥{actual_total_cost:,.2f}，较全峰电基线节省 ¥{saved_vs_peak_yuan:,.2f}"
        ),
    }


def explode_multilevel_bom(
    conn: sqlite3.Connection,
    *,
    sku_id: str,
    order_qty: float,
) -> dict[str, Any]:
    """v12.7 多级 BOM 展算 + 半成品库存冲减 + 替代料自动匹配（受 cap_multilevel_bom 控制）"""
    from backend.app.core.industry_packs import is_capability_enabled

    enabled = is_capability_enabled(conn, "cap_multilevel_bom")
    qty = max(1.0, float(order_qty or 100.0))

    sku_row = conn.execute("SELECT sku_id, sku_name, unit FROM skus WHERE sku_id = ?", (sku_id,)).fetchone()
    sku_name = str(sku_row["sku_name"]) if sku_row else sku_id
    sku_unit = str(sku_row["unit"] or "箱") if sku_row else "箱"

    bom_rows = [
        dict(r)
        for r in conn.execute(
            "SELECT id, sku_id, material_id, material_name, unit, usage_per_unit, scrap_rate, "
            "COALESCE(parent_code, '') AS parent_code, COALESCE(child_type, 'raw') AS child_type, "
            "COALESCE(stage_name, '') AS stage_name FROM bom_items WHERE sku_id = ? ORDER BY id ASC",
            (sku_id,),
        ).fetchall()
    ]
    mat_inv = {
        str(r["material_id"]): dict(r)
        for r in conn.execute(
            "SELECT material_id, material_name, unit, COALESCE(on_hand, 0) AS on_hand, "
            "COALESCE(in_transit, 0) AS in_transit, COALESCE(safety_stock, 0) AS safety_stock, "
            "COALESCE(lead_time_days, 7) AS lead_time_days FROM material_inventory"
        ).fetchall()
    }
    alt_map: dict[str, list[dict[str, Any]]] = {}
    try:
        for r in conn.execute(
            "SELECT material_id, alt_material_id, alt_material_name, supplier, "
            "COALESCE(available_qty, 0) AS available_qty, unit, "
            "COALESCE(conversion_ratio, 1.0) AS conversion_ratio, "
            "COALESCE(cost_delta_pct, 0.0) AS cost_delta_pct "
            "FROM material_alternates WHERE COALESCE(is_enabled, 1) = 1"
        ).fetchall():
            alt_map.setdefault(str(r["material_id"]), []).append(dict(r))
    except Exception:
        pass

    semi_net_factor: dict[str, float] = {}
    nodes: list[dict[str, Any]] = []
    shortage_count = 0
    alt_unlockable_count = 0

    for row in bom_rows:
        mid = str(row["material_id"])
        usage = float(row.get("usage_per_unit") or 1.0)
        scrap = float(row.get("scrap_rate") or 0.0)
        parent = str(row.get("parent_code") or "").strip()
        ctype = str(row.get("child_type") or "raw").strip().lower()
        level = 2 if (parent and parent != sku_id) else 1

        effective_parent_qty = qty * semi_net_factor.get(parent, 1.0) if (enabled and level == 2 and parent in semi_net_factor) else qty
        gross_req = round(effective_parent_qty * usage * (1.0 + max(0.0, scrap)), 2)
        inv = mat_inv.get(mid, {})
        on_hand = round(float(inv.get("on_hand") or 0.0), 2)
        in_transit = round(float(inv.get("in_transit") or 0.0), 2)
        net_gap = round(max(0.0, gross_req - on_hand), 2)

        if ctype in ("semi", "wip", "subassembly") and gross_req > 0:
            semi_net_factor[mid] = round(net_gap / gross_req, 4)

        alts = []
        if enabled and net_gap > 0 and mid in alt_map:
            for a in alt_map[mid]:
                ratio = max(0.01, float(a.get("conversion_ratio") or 1.0))
                alt_need = round(net_gap * ratio, 2)
                alt_avail = round(float(a.get("available_qty") or 0.0), 2)
                can_cover = alt_avail >= alt_need
                alts.append(
                    {
                        "alt_material_id": str(a["alt_material_id"]),
                        "alt_material_name": str(a["alt_material_name"]),
                        "supplier": str(a.get("supplier") or ""),
                        "alt_required_qty": alt_need,
                        "alt_available_qty": alt_avail,
                        "conversion_ratio": ratio,
                        "cost_delta_pct": float(a.get("cost_delta_pct") or 0.0),
                        "can_full_cover": can_cover,
                    }
                )
        if net_gap > 0:
            shortage_count += 1
            if any(x["can_full_cover"] for x in alts):
                alt_unlockable_count += 1

        nodes.append(
            {
                "level": level,
                "parent_code": parent or sku_id,
                "child_type": ctype,
                "stage_name": str(row.get("stage_name") or ("半成品工序" if level == 1 and ctype == "semi" else "主料/包材")),
                "material_id": mid,
                "material_name": str(row.get("material_name") or inv.get("material_name") or mid),
                "unit": str(row.get("unit") or inv.get("unit") or "kg"),
                "usage_per_unit": usage,
                "gross_req": gross_req,
                "on_hand": on_hand,
                "in_transit": in_transit,
                "net_gap": net_gap,
                "status": "齐套" if net_gap <= 0.01 else ("可替代解锁" if any(x["can_full_cover"] for x in alts) else "缺料"),
                "alternates": alts,
            }
        )

    return {
        "enabled": enabled,
        "sku_id": sku_id,
        "sku_name": sku_name,
        "order_qty": qty,
        "sku_unit": sku_unit,
        "component_count": len(nodes),
        "shortage_count": shortage_count,
        "alt_unlockable_count": alt_unlockable_count,
        "nodes": nodes,
    }
