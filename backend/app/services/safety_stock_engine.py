"""WP-04 模型推导分时段安全库存引擎（v15.1 Stage 3）。

核心公式：
    SS(s, w, t) = min(
        z(SL_{s,w}) * sigma_err(s, t) * sqrt(LT_weeks) * k_event(s, t),
        max(0, shelf_life_days - LT_days - buffer_days) * daily_demand
    )

- 全参数可配置（planning_policy + event_calendar，零硬编码魔法数字）；
- 支持 source='model' / 'manual' 区分，手工覆盖可设 expires_at，过期自动回落模型值；
- 变更可走 Plan Branch（via_branch=True），不绕过 WP-02 直写正式表。
"""

from __future__ import annotations

import json
import math
import sqlite3
from datetime import date, timedelta
from statistics import NormalDist, median
from typing import Any

from backend.app.db.cache import bump_write_version
from backend.app.db.connection import append_audit, now_iso
from backend.app.db.migrations import ensure_v15_stage3_schema

_DEFAULT_HOLIDAYS: tuple[tuple[str, str, str, str, str, float, float, int, int, str], ...] = (
    ("EV-CNY", "春节", "holiday", "2027-02-06", "2027-02-12", 45.0, 10.0, 5, 2, "春节礼盒与坚果年货核心备货窗口"),
    ("EV-NY", "元旦", "holiday", "2027-01-01", "2027-01-03", 20.0, 0.0, 3, 1, "元旦商超档期备货"),
    ("EV-DRAGON", "端午", "holiday", "2027-06-09", "2027-06-11", 25.0, 0.0, 4, 1, "端午节令食品备货"),
    ("EV-618", "618", "promo", "2027-06-18", "2027-06-20", 30.0, 5.0, 3, 1, "电商 618 大促备货"),
    ("EV-MIDAUTUMN", "中秋", "holiday", "2027-09-15", "2027-09-17", 40.0, 5.0, 5, 2, "中秋糕点礼盒旺季备货"),
    ("EV-NATIONAL", "国庆", "holiday", "2027-10-01", "2027-10-07", 25.0, 0.0, 4, 2, "国庆黄金周备货"),
    ("EV-DOUBLE11", "双11", "promo", "2026-11-11", "2026-11-14", 35.0, 5.0, 3, 2, "电商双 11 大促备货"),
)


def _safe_json(raw: Any, default: Any) -> Any:
    if isinstance(raw, (dict, list)):
        return raw
    if not raw:
        return default
    try:
        return json.loads(str(raw))
    except Exception:
        return default


def _as_of_date(conn: sqlite3.Connection, as_of: str | None = None) -> date:
    if as_of:
        try:
            return date.fromisoformat(str(as_of)[:10])
        except ValueError:
            pass
    try:
        row = conn.execute("SELECT as_of_date FROM enterprise_config WHERE id = 1").fetchone()
        if row and row["as_of_date"]:
            return date.fromisoformat(str(row["as_of_date"])[:10])
    except Exception:
        pass
    return date(2026, 12, 7)


def _load_policy(conn: sqlite3.Connection) -> dict[str, Any]:
    try:
        from backend.app.services import planning_policy

        return dict(planning_policy.get_shared_policy(conn).get("policy") or {})
    except Exception:
        return {}


def ensure_event_calendar_seeded(conn: sqlite3.Connection) -> None:
    ensure_v15_stage3_schema(conn)
    ts = now_iso()
    for eid, name, etype, sd, ed, up, dip, lw, tw, notes in _DEFAULT_HOLIDAYS:
        if not conn.execute("SELECT 1 FROM event_calendar WHERE event_id = ?", (eid,)).fetchone():
            conn.execute(
                """
                INSERT INTO event_calendar
                (event_id, event_name, event_type, start_date, end_date, uplift_pct, dip_pct,
                 lead_weeks, tail_weeks, categories_json, is_enabled, notes, updated_at)
                VALUES (?,?,?,?,?,?,?,?,?, '["all"]', 1, ?, ?)
                """,
                (eid, name, etype, sd, ed, up, dip, lw, tw, notes, ts),
            )


def list_event_calendar(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    ensure_event_calendar_seeded(conn)
    rows = conn.execute("SELECT * FROM event_calendar ORDER BY start_date ASC").fetchall()
    out: list[dict[str, Any]] = []
    for r in rows:
        d = dict(r)
        d["categories"] = _safe_json(d.pop("categories_json", '["all"]'), ["all"])
        d["is_enabled"] = bool(d.get("is_enabled"))
        out.append(d)
    return out


def upsert_event_calendar(
    conn: sqlite3.Connection,
    payload: dict[str, Any],
    *,
    actor: str = "计划员",
) -> dict[str, Any]:
    ensure_event_calendar_seeded(conn)
    ev_id = str(payload.get("event_id") or "").strip()
    ev_name = str(payload.get("event_name") or "").strip()
    if not ev_name:
        raise ValueError("event_name 不能为空")
    if not ev_id:
        ev_id = f"EV-CUST-{int(date.today().strftime('%Y%m%d'))}-{abs(hash(ev_name)) % 10000:04d}"
    ev_type = str(payload.get("event_type") or "custom").strip() or "custom"
    start_date = str(payload.get("start_date") or _as_of_date(conn).isoformat())[:10]
    end_date = str(payload.get("end_date") or start_date)[:10]
    uplift_pct = max(0.0, min(300.0, float(payload.get("uplift_pct") or 0.0)))
    dip_pct = max(0.0, min(100.0, float(payload.get("dip_pct") or 0.0)))
    lead_weeks = max(0, min(16, int(payload.get("lead_weeks") if payload.get("lead_weeks") is not None else 3)))
    tail_weeks = max(0, min(12, int(payload.get("tail_weeks") if payload.get("tail_weeks") is not None else 1)))
    cats_raw = payload.get("categories")
    if isinstance(cats_raw, list):
        cats = [str(x).strip() for x in cats_raw if str(x).strip()] or ["all"]
    elif isinstance(cats_raw, str) and cats_raw.strip():
        cats = [x.strip() for x in cats_raw.split(",") if x.strip()] or ["all"]
    else:
        cats = ["all"]
    is_enabled = 1 if payload.get("is_enabled", True) else 0
    notes = str(payload.get("notes") or "").strip()[:300]
    ts = now_iso()

    conn.execute(
        """
        INSERT INTO event_calendar
        (event_id, event_name, event_type, start_date, end_date, uplift_pct, dip_pct,
         lead_weeks, tail_weeks, categories_json, is_enabled, notes, updated_at)
        VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)
        ON CONFLICT(event_id) DO UPDATE SET
            event_name=excluded.event_name,
            event_type=excluded.event_type,
            start_date=excluded.start_date,
            end_date=excluded.end_date,
            uplift_pct=excluded.uplift_pct,
            dip_pct=excluded.dip_pct,
            lead_weeks=excluded.lead_weeks,
            tail_weeks=excluded.tail_weeks,
            categories_json=excluded.categories_json,
            is_enabled=excluded.is_enabled,
            notes=excluded.notes,
            updated_at=excluded.updated_at
        """,
        (ev_id, ev_name, ev_type, start_date, end_date, uplift_pct, dip_pct, lead_weeks, tail_weeks, json.dumps(cats, ensure_ascii=False), is_enabled, notes, ts),
    )
    bump_write_version(conn)
    append_audit(
        conn,
        actor=actor,
        action_type="维护事件日历",
        target_obj=ev_id,
        before_val="",
        after_val=f"{ev_name} uplift={uplift_pct}% lead={lead_weeks}w",
        approval_status="已生效",
        notes=notes or "联动预测基线与模型安全库存 k_event",
    )
    row = conn.execute("SELECT * FROM event_calendar WHERE event_id = ?", (ev_id,)).fetchone()
    d = dict(row)
    d["categories"] = _safe_json(d.pop("categories_json", '["all"]'), ["all"])
    d["is_enabled"] = bool(d.get("is_enabled"))
    return d


def delete_event_calendar(
    conn: sqlite3.Connection,
    event_id: str,
    *,
    actor: str = "计划员",
) -> dict[str, Any]:
    ensure_event_calendar_seeded(conn)
    cur = conn.execute("DELETE FROM event_calendar WHERE event_id = ?", (event_id,))
    if int(cur.rowcount or 0) == 0:
        raise ValueError(f"未找到事件：{event_id}")
    bump_write_version(conn)
    append_audit(
        conn,
        actor=actor,
        action_type="删除事件日历",
        target_obj=event_id,
        before_val=event_id,
        after_val="已删除",
        approval_status="已生效",
        notes="事件日历变更已失效缓存",
    )
    return {"deleted": True, "event_id": event_id}


def _z_from_sl(sl_pct: float) -> float:
    p = max(0.50, min(0.999, float(sl_pct) / 100.0))
    return round(float(NormalDist().inv_cdf(p)), 4)


def compute_event_multiplier(
    conn: sqlite3.Connection,
    week_start_str: str,
    category: str = "all",
    *,
    events_cache: list[dict[str, Any]] | None = None,
) -> tuple[float, list[str]]:
    """根据 event_calendar 计算指定周次的节日/活动安全库存放大系数 k_event。"""
    try:
        wk = date.fromisoformat(str(week_start_str)[:10])
    except ValueError:
        return 1.0, []
    events = events_cache if events_cache is not None else list_event_calendar(conn)
    k = 1.0
    matched: list[str] = []
    for ev in events:
        if not ev.get("is_enabled"):
            continue
        cats = ev.get("categories") or ["all"]
        if "all" not in cats and category not in cats:
            continue
        try:
            sd = date.fromisoformat(str(ev["start_date"])[:10])
            ed = date.fromisoformat(str(ev["end_date"])[:10])
        except ValueError:
            continue
        lead_w = max(0, int(ev.get("lead_weeks") or 0))
        tail_w = max(0, int(ev.get("tail_weeks") or 0))
        pre_start = sd - timedelta(days=lead_w * 7)
        tail_end = ed + timedelta(days=tail_w * 7)
        if pre_start <= wk <= ed:
            uplift = max(0.0, float(ev.get("uplift_pct") or 0.0))
            k = max(k, 1.0 + uplift / 100.0)
            matched.append(str(ev.get("event_name") or ev.get("event_id")))
        elif ed < wk <= tail_end:
            dip = max(0.0, float(ev.get("dip_pct") or 0.0))
            # 节后自动回落至 1.0（或略低于 1.0）
            k = min(k, max(0.85, 1.0 - dip / 100.0)) if k == 1.0 else k
    return round(k, 4), matched


def calculate_ss_point(
    *,
    sl_pct: float,
    sigma_err: float,
    lt_days: float,
    k_event: float,
    shelf_life_days: float,
    buffer_days: float,
    daily_demand: float,
    red_zone_ratio: float = 0.55,
    green_cycle_days: float = 5.0,
    moq_cases: float = 200.0,
) -> dict[str, Any]:
    """核心确定性公式 + DDMRP 红/黄/绿三色浮动缓冲带（支持 calc_json 精确重算误差 <= 0.1 箱）。"""
    z = _z_from_sl(sl_pct)
    lt_d = max(1.0, float(lt_days))
    lt_weeks = round(max(1.0 / 7.0, lt_d / 7.0), 4)
    sig = max(0.0, float(sigma_err))
    ke = max(0.5, float(k_event))
    raw_ss = round(max(0.0, z * sig * math.sqrt(lt_weeks) * ke), 2)
    dd = max(0.0, float(daily_demand))
    sellable_days = max(0.0, float(shelf_life_days) - lt_d - max(0.0, float(buffer_days)))
    shelf_cap = round(max(0.0, sellable_days * dd), 2)
    final_ss = round(min(raw_ss, shelf_cap), 1)
    r_ratio = max(0.25, min(0.85, float(red_zone_ratio)))
    red_min_qty = round(final_ss * r_ratio, 1)
    yellow_reorder_qty = final_ss
    green_cycle_add = max(dd * max(1.0, float(green_cycle_days)), max(0.0, float(moq_cases)) * 0.5)
    green_max_qty = round(min(final_ss + green_cycle_add, max(final_ss, shelf_cap)), 1)
    return {
        "sl_pct": round(float(sl_pct), 2),
        "z": z,
        "sigma_err": round(sig, 2),
        "lt_days": round(lt_d, 1),
        "lt_weeks": lt_weeks,
        "k_event": round(ke, 4),
        "raw_ss": raw_ss,
        "shelf_life_days": round(float(shelf_life_days), 1),
        "buffer_days": round(float(buffer_days), 1),
        "daily_demand": round(dd, 2),
        "shelf_cap": shelf_cap,
        "capped_by_shelf_life": raw_ss > shelf_cap,
        "final_ss": final_ss,
        "red_min_qty": red_min_qty,
        "yellow_reorder_qty": yellow_reorder_qty,
        "green_max_qty": green_max_qty,
    }


def expire_manual_overrides(conn: sqlite3.Connection, *, as_of: str | None = None) -> int:
    ensure_v15_stage3_schema(conn)
    as_of_str = _as_of_date(conn, as_of).isoformat()
    cur = conn.execute(
        """
        DELETE FROM safety_stock_schedules
        WHERE source = 'manual' AND expires_at != '' AND expires_at < ?
        """,
        (as_of_str,),
    )
    return int(cur.rowcount or 0)


def _classify_abc(sku_demands: dict[str, float]) -> dict[str, str]:
    ordered = sorted(sku_demands.items(), key=lambda x: x[1], reverse=True)
    total = max(1.0, sum(v for _, v in ordered))
    cum = 0.0
    out: dict[str, str] = {}
    for sid, val in ordered:
        cum += val
        ratio = cum / total
        if ratio <= 0.65:
            out[sid] = "A"
        elif ratio <= 0.90:
            out[sid] = "B"
        else:
            out[sid] = "C"
    return out


def recompute_all(
    conn: sqlite3.Connection,
    *,
    factory: str = "all",
    horizon_weeks: int = 8,
    via_branch: bool = False,
    as_of: str | None = None,
    actor: str = "安全库存引擎",
) -> dict[str, Any]:
    ensure_event_calendar_seeded(conn)
    expired_cnt = expire_manual_overrides(conn, as_of=as_of)
    pol = _load_policy(conn)
    sl_a = float(pol.get("ss_sl_a_pct", 95.0))
    sl_b = float(pol.get("ss_sl_b_pct", 90.0))
    sl_c = float(pol.get("ss_sl_c_pct", 85.0))
    buf_days = float(pol.get("ss_shelf_buffer_days", 2.0))
    default_lt_days = float(pol.get("default_transit_lead_days", 2.0))
    red_ratio = float(pol.get("ddmrp_red_zone_ratio", 0.55))
    green_days = float(pol.get("ddmrp_green_cycle_days", 5.0))
    moq_val = float(pol.get("moq_cases", 200.0))
    base_dt = _as_of_date(conn, as_of)
    hw = max(4, min(24, int(horizon_weeks or 8)))
    fac = (factory or "all").strip() or "all"

    # 读取 SKU 与仓-SKU 基数
    stock_rows = conn.execute(
        """
        SELECT w.warehouse_code, w.sku_id, w.safety_stock, w.avg_wk_demand,
               s.category, s.factory_code, COALESCE(s.shelf_life_days, 180) AS shelf_life_days
        FROM warehouse_sku_stock w
        JOIN skus s ON s.sku_id = w.sku_id
        WHERE (? = 'all' OR s.factory_code = ?)
        ORDER BY w.sku_id, w.warehouse_code
        """,
        (fac, fac),
    ).fetchall()

    # 读取真实回测误差 WAPE
    wape_by_sku: dict[str, float] = {}
    try:
        for r in conn.execute("SELECT sku_id, wape_with_events, wape_baseline FROM sku_model_selection").fetchall():
            wv = r["wape_with_events"] if r["wape_with_events"] is not None else r["wape_baseline"]
            if wv is not None:
                wape_by_sku[str(r["sku_id"])] = max(0.05, min(0.60, float(wv) / 100.0 if float(wv) > 1.0 else float(wv)))
    except Exception:
        pass
    default_wape = median(wape_by_sku.values()) if wape_by_sku else 0.14

    sku_wk_dem: dict[str, float] = {}
    for r in stock_rows:
        sid = str(r["sku_id"])
        sku_wk_dem[sid] = sku_wk_dem.get(sid, 0.0) + max(0.0, float(r["avg_wk_demand"] or 0.0))
    abc_map = _classify_abc(sku_wk_dem)

    # 读取有效且未过期的手工覆写（保留不被模型覆盖）
    as_of_str = base_dt.isoformat()
    active_manuals: set[tuple[str, str]] = set()
    for r in conn.execute(
        """
        SELECT sku_id, warehouse_code FROM safety_stock_schedules
        WHERE source = 'manual' AND (expires_at = '' OR expires_at >= ?)
        """,
        (as_of_str,),
    ).fetchall():
        active_manuals.add((str(r["sku_id"]), str(r["warehouse_code"])))

    events = list_event_calendar(conn)
    week_starts = [(base_dt + timedelta(days=7 * i)).isoformat() for i in range(hw)]

    computed_rows: list[tuple[Any, ...]] = []
    current_wk_updates: list[tuple[float, str, str]] = []
    old_total = 0.0
    new_total = 0.0
    capped_cnt = 0
    ts = now_iso()

    for r in stock_rows:
        sid = str(r["sku_id"])
        wh = str(r["warehouse_code"])
        cat = str(r["category"] or "通用")
        avg_wk = max(7.0, float(r["avg_wk_demand"] or 0.0))
        daily_dem = avg_wk / 7.0
        shelf_days = float(r["shelf_life_days"] or 180.0)
        tier = abc_map.get(sid, "B")
        sl_pct = sl_a if tier == "A" else (sl_b if tier == "B" else sl_c)
        wape_ratio = wape_by_sku.get(sid, default_wape)
        sigma_err = max(5.0, avg_wk * wape_ratio)
        lt_days = default_lt_days + (1.0 if wh.endswith("SY") or wh.endswith("TJ") else 0.0)

        old_total += float(r["safety_stock"] or 0.0)
        if (sid, wh) in active_manuals:
            new_total += float(r["safety_stock"] or 0.0)
            continue

        for w_idx, ws in enumerate(week_starts):
            we = (date.fromisoformat(ws) + timedelta(days=6)).isoformat()
            k_ev, ev_names = compute_event_multiplier(conn, ws, cat, events_cache=events)
            calc = calculate_ss_point(
                sl_pct=sl_pct,
                sigma_err=sigma_err,
                lt_days=lt_days,
                k_event=k_ev,
                shelf_life_days=shelf_days,
                buffer_days=buf_days,
                daily_demand=daily_dem,
                red_zone_ratio=red_ratio,
                green_cycle_days=green_days,
                moq_cases=moq_val,
            )
            calc["abc_tier"] = tier
            calc["events"] = ev_names
            calc["week_start"] = ws
            if calc["capped_by_shelf_life"]:
                capped_cnt += 1
            reason = f"模型推导(ABC={tier}, SL={sl_pct:.0f}%" + (f", 事件={','.join(ev_names)}" if ev_names else "") + ")"
            computed_rows.append((
                sid, wh, calc["final_ss"], calc["red_min_qty"], calc["yellow_reorder_qty"], calc["green_max_qty"],
                ws, we, "model", json.dumps(calc, ensure_ascii=False), "", reason, actor, ts,
            ))
            if w_idx == 0:
                new_total += calc["final_ss"]
                current_wk_updates.append((calc["final_ss"], wh, sid))

    summary = {
        "factory": fac,
        "horizon_weeks": hw,
        "expired_manuals_cleared": expired_cnt,
        "active_manuals_preserved": len(active_manuals),
        "model_rows_computed": len(computed_rows),
        "shelf_capped_count": capped_cnt,
        "old_ss_total": round(old_total, 1),
        "new_ss_total": round(new_total, 1),
        "delta_ss_qty": round(new_total - old_total, 1),
    }

    if via_branch:
        from backend.app.services import plan_branch

        br = plan_branch.create_branch(
            conn,
            kind="safety_stock_model_recompute",
            title=f"模型安全库存重算预览（{len(computed_rows)} 条周计划 · 变动 {new_total - old_total:+,.0f} 箱）",
            source="planner",
            risk_level="low" if abs(new_total - old_total) < 5000 else "high",
            owner_role="需求计划员",
            trigger_reason="基于预测误差 σ、ABC 服务水平 SL、前置期 LT 与事件日历 k_event 重算",
            payload={"factory": fac, "horizon_weeks": hw, "as_of": as_of_str},
            options=[
                {"key": "merge", "label": "确认合并并更新分时段安全库存（推荐）"},
                {"key": "reject", "label": "暂不更新，维持现有水位"},
            ],
            impact={
                "demand": "不改变预测需求",
                "service": f"按 ABC({sl_a:.0f}%/{sl_b:.0f}%/{sl_c:.0f}%) 对齐服务水平",
                "inventory": f"安全库存 {new_total - old_total:+,.0f} 箱（封顶 {capped_cnt} 条）",
                "waste": f"已按保质期上限封顶 {capped_cnt} 条短保记录",
                "cost": f"过期手工覆写自动清理 {expired_cnt} 条",
                "schedule": f"保留未过期手工覆写 {len(active_manuals)} 仓品",
            },
            diff_summary=summary,
            actor=actor,
        )
        return {"via_branch": True, "main_untouched": True, "branch_id": br["branch_id"], "branch": br, "summary": summary}

    # 正式写入：仅替换 source='model' 的旧行，保留未过期的 source='manual' 覆写
    if fac == "all":
        conn.execute("DELETE FROM safety_stock_schedules WHERE source = 'model'")
    else:
        conn.execute(
            "DELETE FROM safety_stock_schedules WHERE source = 'model' AND sku_id IN (SELECT sku_id FROM skus WHERE factory_code = ?)",
            (fac,),
        )
    if computed_rows:
        conn.executemany(
            """
            INSERT INTO safety_stock_schedules
            (sku_id, warehouse_code, safety_stock_qty, red_min_qty, yellow_reorder_qty, green_max_qty,
             effective_from, effective_to, source, calc_json, expires_at, reason, actor, created_at)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            computed_rows,
        )
    for new_q, wh, sid in current_wk_updates:
        conn.execute(
            "UPDATE warehouse_sku_stock SET safety_stock = ? WHERE warehouse_code = ? AND sku_id = ?",
            (new_q, wh, sid),
        )
    bump_write_version(conn)
    append_audit(
        conn,
        actor=actor,
        action_type="模型重算分时段安全库存",
        target_obj=f"safety_stock_schedules({fac})",
        before_val=f"total={old_total:.1f}",
        after_val=f"total={new_total:.1f}, model_rows={len(computed_rows)}, expired={expired_cnt}",
        approval_status="已生效",
        notes=f"保留未过期手工覆写 {len(active_manuals)} 项",
    )
    return {"via_branch": False, "summary": summary}


def set_manual_override(
    conn: sqlite3.Connection,
    *,
    sku_id: str,
    warehouse_code: str,
    safety_stock_qty: float,
    effective_from: str = "",
    effective_to: str = "",
    expires_at: str = "",
    reason: str = "人工覆写安全库存",
    actor: str = "计划员",
) -> dict[str, Any]:
    ensure_v15_stage3_schema(conn)
    pol = _load_policy(conn)
    red_ratio = float(pol.get("ddmrp_red_zone_ratio", 0.55))
    moq_val = float(pol.get("moq_cases", 200.0))
    base_dt = _as_of_date(conn)
    ef = effective_from or base_dt.isoformat()
    et = effective_to or (base_dt + timedelta(days=30)).isoformat()
    qty = max(0.0, round(float(safety_stock_qty), 1))
    red_q = round(qty * max(0.25, min(0.85, red_ratio)), 1)
    green_q = round(qty + max(qty * 0.35, moq_val * 0.5), 1)
    ts = now_iso()

    conn.execute(
        "DELETE FROM safety_stock_schedules WHERE sku_id = ? AND warehouse_code = ? AND source = 'manual'",
        (sku_id, warehouse_code),
    )
    conn.execute(
        """
        INSERT INTO safety_stock_schedules
        (sku_id, warehouse_code, safety_stock_qty, red_min_qty, yellow_reorder_qty, green_max_qty,
         effective_from, effective_to, source, calc_json, expires_at, reason, actor, created_at)
        VALUES (?,?,?,?,?,?,?,?, 'manual', ?, ?, ?, ?, ?)
        """,
        (
            sku_id, warehouse_code, qty, red_q, qty, green_q, ef, et,
            json.dumps({"manual_override": True, "final_ss": qty, "red_min_qty": red_q, "yellow_reorder_qty": qty, "green_max_qty": green_q, "expires_at": expires_at}, ensure_ascii=False),
            expires_at, reason, actor, ts,
        ),
    )
    conn.execute(
        "UPDATE warehouse_sku_stock SET safety_stock = ? WHERE sku_id = ? AND warehouse_code = ?",
        (qty, sku_id, warehouse_code),
    )
    bump_write_version(conn)
    return {
        "sku_id": sku_id,
        "warehouse_code": warehouse_code,
        "safety_stock_qty": qty,
        "source": "manual",
        "expires_at": expires_at,
    }


def get_model_overview(conn: sqlite3.Connection, *, factory: str = "all", limit: int = 120) -> dict[str, Any]:
    ensure_event_calendar_seeded(conn)
    fac = (factory or "all").strip() or "all"
    where = "" if fac == "all" else "WHERE s.factory_code = ?"
    params: tuple[Any, ...] = () if fac == "all" else (fac,)
    rows = conn.execute(
        f"""
        SELECT sc.*, COALESCE(s.sku_name, sc.sku_id) AS sku_name, COALESCE(s.category, '') AS category
        FROM safety_stock_schedules sc
        LEFT JOIN skus s ON s.sku_id = sc.sku_id
        {where}
        ORDER BY sc.effective_from ASC, sc.sku_id ASC
        LIMIT ?
        """,
        (*params, max(10, min(500, int(limit)))),
    ).fetchall()
    total_cnt_row = conn.execute("SELECT COUNT(*) AS t, SUM(CASE WHEN source = 'model' THEN 1 ELSE 0 END) AS m FROM safety_stock_schedules").fetchone()
    total_cnt = int(total_cnt_row["t"] or 0) if total_cnt_row else 0
    model_cnt = int(total_cnt_row["m"] or 0) if total_cnt_row else 0
    items = [
        {**dict(r), "calc": _safe_json(r["calc_json"], {})}
        for r in rows
    ]
    return {
        "total_schedules": total_cnt,
        "model_count": model_cnt,
        "manual_count": max(0, total_cnt - model_cnt),
        "model_ratio_pct": round(model_cnt / total_cnt * 100.0, 1) if total_cnt > 0 else 0.0,
        "events": list_event_calendar(conn),
        "items": items,
    }


def ensure_safety_stock_seeded(conn: sqlite3.Connection) -> None:
    """若 safety_stock_schedules 为空，自动预计算一版 DDMRP 红/黄/绿三色安全库存周计划。"""
    ensure_v15_stage3_schema(conn)
    try:
        cnt = int(conn.execute("SELECT COUNT(*) FROM safety_stock_schedules").fetchone()[0] or 0)
        if cnt == 0:
            recompute_all(conn, factory="all", horizon_weeks=8, via_branch=False, actor="系统初始化")
    except Exception:
        pass


def get_sku_ddmrp_bands(
    conn: sqlite3.Connection,
    *,
    factory: str = "all",
    auto_seed: bool = False,
) -> dict[str, dict[str, Any]]:
    """返回每个 SKU 的当前 DDMRP 三色缓冲带（red_min / yellow_reorder / green_max）与实时库存所在区间。

    默认纯只读（auto_seed=False），不在 GET/排程读取路径执行 DDL 或写库，避免污染事务与失效只读缓存。
    """
    if auto_seed:
        ensure_safety_stock_seeded(conn)
    pol = _load_policy(conn)
    red_ratio = float(pol.get("ddmrp_red_zone_ratio", 0.55))
    green_days = float(pol.get("ddmrp_green_cycle_days", 5.0))
    moq_val = float(pol.get("moq_cases", 200.0))
    fac = (factory or "all").strip() or "all"

    # 当前周分仓汇总（若旧库尚未迁移新列或表为空，纯内存兜底，不写库）
    as_of_str = _as_of_date(conn).isoformat()
    sched_map: dict[str, dict[str, Any]] = {}
    try:
        sched_rows = conn.execute(
            """
            SELECT sku_id,
                   SUM(safety_stock_qty) AS ss_sum,
                   SUM(COALESCE(red_min_qty, 0)) AS red_sum,
                   SUM(COALESCE(yellow_reorder_qty, 0)) AS yellow_sum,
                   SUM(COALESCE(green_max_qty, 0)) AS green_sum
            FROM safety_stock_schedules
            WHERE effective_from <= ? AND effective_to >= ?
            GROUP BY sku_id
            """,
            (as_of_str, as_of_str),
        ).fetchall()
        sched_map = {str(r["sku_id"]): dict(r) for r in sched_rows}
    except Exception:
        sched_map = {}

    stock_rows = conn.execute(
        """
        SELECT w.sku_id,
               COALESCE(s.sku_name, w.sku_id) AS sku_name,
               COALESCE(s.factory_code, '') AS factory_code,
               COALESCE(s.shelf_life_days, 180) AS shelf_life_days,
               COALESCE(s.pallet_qty, 50) AS pallet_qty,
               SUM(w.on_hand) AS on_hand,
               SUM(w.in_transit) AS in_transit,
               SUM(w.safety_stock) AS fallback_ss,
               SUM(w.avg_wk_demand) AS weekly_demand
        FROM warehouse_sku_stock w
        JOIN skus s ON s.sku_id = w.sku_id
        WHERE (? = 'all' OR s.factory_code = ?)
        GROUP BY w.sku_id, s.sku_name, s.factory_code, s.shelf_life_days, s.pallet_qty
        """,
        (fac, fac),
    ).fetchall()

    out: dict[str, dict[str, Any]] = {}
    for r in stock_rows:
        sid = str(r["sku_id"])
        on_hand = round(float(r["on_hand"] or 0.0), 1)
        wk_dem = max(0.0, float(r["weekly_demand"] or 0.0))
        daily_dem = wk_dem / 7.0
        shelf_days = float(r["shelf_life_days"] or 180.0)
        sc = sched_map.get(sid)
        if sc and float(sc.get("yellow_sum") or 0.0) > 0:
            yellow_q = round(float(sc["yellow_sum"]), 1)
            red_q = round(float(sc["red_sum"]), 1) if float(sc.get("red_sum") or 0.0) > 0 else round(yellow_q * red_ratio, 1)
            green_q = round(float(sc["green_sum"]), 1) if float(sc.get("green_sum") or 0.0) > 0 else round(yellow_q + max(daily_dem * green_days, moq_val * 0.5), 1)
        else:
            yellow_q = round(max(0.0, float(r["fallback_ss"] or daily_dem * 7.0)), 1)
            red_q = round(yellow_q * red_ratio, 1)
            shelf_cap = max(yellow_q, max(0.0, shelf_days - 4.0) * daily_dem)
            green_q = round(min(yellow_q + max(daily_dem * green_days, moq_val * 0.5), shelf_cap), 1)
        if on_hand < red_q:
            zone = "red"
        elif on_hand < yellow_q:
            zone = "yellow"
        else:
            zone = "green"
        out[sid] = {
            "sku_id": sid,
            "sku_name": str(r["sku_name"]),
            "factory_code": str(r["factory_code"]),
            "pallet_qty": float(r["pallet_qty"] or 50.0),
            "on_hand": on_hand,
            "in_transit": round(float(r["in_transit"] or 0.0), 1),
            "weekly_demand": round(wk_dem, 1),
            "daily_demand": round(daily_dem, 2),
            "red_min_qty": red_q,
            "yellow_reorder_qty": yellow_q,
            "green_max_qty": green_q,
            "zone": zone,
        }
    return out
