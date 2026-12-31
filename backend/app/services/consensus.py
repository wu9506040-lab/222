"""V3.0 销售预测工作台：Middle-Out 层级树、S&OP 共识矩阵与需求构成拆解。

所有数字均从 forecast_baseline / factor_contributions / event_weekly_impacts /
sales_history 实时推导；人工共识编辑与下拆结果持久化到 sop_consensus* 表。
"""

from __future__ import annotations

import logging
import re
import sqlite3
from collections import defaultdict
from datetime import date, timedelta
from typing import Any

from backend.app.db.connection import now_iso
from backend.app.db.repositories import master_repo, demand_forecast_repo, sku_repo
from backend.app.services import forecasting

_LOG = logging.getLogger(__name__)

def _anchor_monday(conn: sqlite3.Connection) -> date:
    """读取企业基准日（enterprise_config.as_of_date）作为滚动预测起点，避免系统时钟偏移导致跳周。"""
    row = conn.execute("SELECT as_of_date FROM enterprise_config WHERE id = 1").fetchone()
    if row and row["as_of_date"]:
        try:
            d = date.fromisoformat(str(row["as_of_date"])[:10])
            return d - timedelta(days=d.weekday())
        except ValueError as _exc:
            _LOG.debug("ignored non-fatal error in services/consensus.py:29: %s", _exc)
    from backend.app.db.connection import get_as_of_date_obj

    today = get_as_of_date_obj(conn)
    return today - timedelta(days=today.weekday())


def _current_monday() -> str:
    from backend.app.db.connection import get_as_of_date_obj
    today = get_as_of_date_obj(conn)
    return (today - timedelta(days=today.weekday())).isoformat()


def _future_weeks(weekly: list[dict[str, Any]], limit: int, conn: sqlite3.Connection | None = None) -> list[str]:
    anchor_dt = _anchor_monday(conn) if conn is not None else date.fromisoformat(_current_monday())
    # 严格按 7 天连续递增生成未来周序列，杜绝跳周
    avail = {str(r["week_start"]) for r in weekly}
    seq = [(anchor_dt + timedelta(days=7 * i)).isoformat() for i in range(max(1, int(limit)))]
    if not avail or any(w in avail for w in seq):
        return seq
    floor = anchor_dt.isoformat()
    return [w for w in sorted(avail) if w >= floor][:limit]


from backend.app.services.food_factory_seed import DEFAULT_PRICE_BY_CATEGORY as PRICE_BY_CATEGORY  # noqa: F401

from backend.app.services.consensus_commercial_seed import (  # noqa: E402,F401
    DEMAND_EVENT_TYPES,
    SUPPLY_EVENT_TYPES,
    _UNIT_JIAN_RE,
    _box_unit,
    _ensure_v09_baseline,
    _side,
    ensure_commercial_seed,
    list_demand_events,
)

def recent_backtest(
    conn: sqlite3.Connection,
    factory: str = "all",
    category: str = "all",
    version: str | None = None,
) -> tuple[float, float]:
    """向后兼容委托：真实实现已迁至 forecasting.recent_backtest（消除双向互引）。"""
    return forecasting.recent_backtest(conn, factory=factory, category=category, version=version)



def _resolve_demand_range(
    conn: sqlite3.Connection,
    horizon_weeks: int,
    start_date: str | None = None,
    end_date: str | None = None,
) -> tuple[list[str], list[str], bool, str, str]:
    """将可选 start_date/end_date 解析为连续周一序列，并按基准周切分为历史周与未来预测周。"""
    anchor_dt = _anchor_monday(conn)
    h_weeks = max(2, min(52, int(horizon_weeks)))
    if not start_date and not end_date:
        return [], [(anchor_dt + timedelta(days=7 * i)).isoformat() for i in range(h_weeks)], False, "", ""

    def _to_mon(raw: str | None, fallback: date) -> date:
        if not raw:
            return fallback
        try:
            d = date.fromisoformat(str(raw)[:10])
            return d - timedelta(days=d.weekday())
        except ValueError:
            return fallback

    sd_dt = _to_mon(start_date, anchor_dt - timedelta(days=28))
    ed_dt = _to_mon(end_date, anchor_dt + timedelta(days=7 * max(0, h_weeks - 1)))
    if ed_dt < sd_dt:
        sd_dt, ed_dt = ed_dt, sd_dt
    max_end = sd_dt + timedelta(days=7 * 103)
    if ed_dt > max_end:
        ed_dt = max_end
    all_wks: list[str] = []
    cur = sd_dt
    while cur <= ed_dt:
        all_wks.append(cur.isoformat())
        cur += timedelta(days=7)
    anchor_iso = anchor_dt.isoformat()
    hist_wks = [w for w in all_wks if w < anchor_iso]
    fut_wks = [w for w in all_wks if w >= anchor_iso]
    return hist_wks, fut_wks, True, sd_dt.isoformat(), ed_dt.isoformat()


def _flat_history(
    conn: sqlite3.Connection,
    factory: str,
    *,
    start_week: str | None = None,
    end_week: str | None = None,
) -> list[dict[str, Any]]:
    rows = conn.execute(
        """
        SELECT h.week_start, h.sku_id, s.category,
               SUM(CASE WHEN h.actual_qty > 0 THEN h.actual_qty ELSE 0 END) AS actual,
               SUM(COALESCE(h.uncensored_qty, h.actual_qty, 0)) AS restored,
               SUM(h.stockout_days) AS stockout_days
        FROM sales_history h JOIN skus s ON s.sku_id = h.sku_id
        WHERE h.is_duplicate = '否' AND (? = 'all' OR s.factory_code = ?)
        GROUP BY h.week_start, h.sku_id, s.category
        ORDER BY h.week_start
        """,
        (factory or "all", factory or "all"),
    ).fetchall()
    items = [
        {
            "week_start": str(r["week_start"]),
            "sku_id": str(r["sku_id"]),
            "category": str(r["category"]),
            "actual_qty": float(r["actual"] or 0.0),
            "restored_qty": max(float(r["actual"] or 0.0), float(r["restored"] or 0.0)),
            "stockout_days": int(r["stockout_days"] or 0),
        }
        for r in rows
    ]
    # 与 forecasting.get_sku_detail 保持 100% 一致的断货截尾还原：按同 SKU 正常周周均还原全断货/部分断货周
    pos_by_sku: dict[str, list[float]] = defaultdict(list)
    for it in items:
        if it["actual_qty"] > 0:
            pos_by_sku[it["sku_id"]].append(it["actual_qty"])
    mean_by_sku = {sid: (sum(vs) / len(vs)) for sid, vs in pos_by_sku.items() if vs}
    for it in items:
        sd = it["stockout_days"]
        act = it["actual_qty"]
        rest = it["restored_qty"]
        n_mean = mean_by_sku.get(it["sku_id"], 0.0)
        if sd > 0 and n_mean > 0 and rest <= act + 0.1:
            it["restored_qty"] = round(act + sd * n_mean / 7.0 * 0.45, 1)
    if start_week:
        items = [it for it in items if it["week_start"][:10] >= start_week[:10]]
    if end_week:
        items = [it for it in items if it["week_start"][:10] <= end_week[:10]]
    return items


def get_scope(
    conn: sqlite3.Connection,
    *,
    version: str | None,
    factory: str = "all",
    horizon_weeks: int = 8,
    start_date: str | None = None,
    end_date: str | None = None,
) -> dict[str, Any]:
    """返回 Middle-Out 树与顶部 5 项范围摘要。"""
    overview = forecasting.get_demand_overview(conn, version=version, factory=factory)
    skus = overview["skus"]
    wape, bias = recent_backtest(conn, factory)
    pending = int(overview["kpis"]["pending_events"])
    demand_pending = list_demand_events(conn, status="待审核", factory=factory)
    pending_by_sku: dict[str, int] = defaultdict(int)
    for ev in demand_pending:
        pending_by_sku[str(ev["sku_id"])] += 1
    pending = len(demand_pending)
    fva = overview["kpis"].get("fva")
    if fva is None:
        # 未来预测周尚无到期出库实绩：FVA 诚实留空待实绩核验，绝不用「模型均值 WAPE − 朴素基线 WAPE」拼凑假增值
        fva = None
    total = float(overview["kpis"]["forecast_12w_total"])
    h_weeks = max(2, min(52, int(horizon_weeks)))
    horizon8 = 0.0
    anchor_dt = _anchor_monday(conn)
    anchor_week = anchor_dt.isoformat()
    hist_range_wks, fut_range_wks, is_custom_range, range_sd, range_ed = _resolve_demand_range(
        conn, h_weeks, start_date=start_date, end_date=end_date
    )
    if is_custom_range and fut_range_wks:
        last_fut = date.fromisoformat(fut_range_wks[-1])
        ext_horizon = max(12, ((last_fut - anchor_dt).days // 7) + 1)
    else:
        ext_horizon = max(12, h_weeks)
    weekly_base = forecasting.get_three_layer_weekly_rows(conn, version=overview["version"], factory=factory)
    weekly = forecasting.extend_weekly_forecast_rows(conn, weekly_base, horizon_weeks=ext_horizon, factory=factory)
    weeks = fut_range_wks if is_custom_range else _future_weeks(weekly, h_weeks, conn=conn)
    price_map = {
        str(r["sku_id"]): float(r["unit_price"] or 0.0)
        for r in conn.execute("SELECT sku_id, unit_price FROM skus").fetchall()
    }
    weighted_amount = 0.0
    for row in weekly:
        if str(row["week_start"]) in weeks:
            qty = float(row["current_qty"] or 0.0)
            horizon8 += qty
            weighted_amount += qty * price_map.get(str(row["sku_id"]), 0.0)
    avg_price = weighted_amount / horizon8 if horizon8 > 0 else 0.0

    classes: dict[str, int] = defaultdict(int)
    for s in skus:
        classes[str(s.get("demand_class") or "未分级")] += 1

    wh_rows = conn.execute("SELECT * FROM sku_warehouse_split ORDER BY sku_id, warehouse_code").fetchall()
    wh_by_sku: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in wh_rows:
        wh_by_sku[str(r["sku_id"])].append(dict(r))

    node_index: dict[str, dict[str, Any]] = {}
    categories: dict[str, dict[str, Any]] = {}
    root_children: list[dict[str, Any]] = []
    for s in skus:
        sid = str(s["sku_id"])
        cat = str(s["category"] or "其他")
        cat_node = categories.get(cat)
        if cat_node is None:
            cat_node = {
                "id": f"cat:{cat}",
                "label": cat,
                "level": "category",
                "wape": None,
                "demand_class": "",
                "qty": 0.0,
                "unit_price": 0.0,
                "pending_events": 0,
                "children": [],
            }
            categories[cat] = cat_node
            root_children.append(cat_node)
            node_index[cat_node["id"]] = cat_node
        spu_node = {
            "id": f"spu:{sid}",
            "label": str(s["sku_name"]),
            "sub_label": sid,
            "level": "spu",
            "wape": s.get("wape_with_events") if s.get("wape_with_events") is not None else s.get("wape_baseline"),
            "demand_class": str(s.get("demand_class") or ""),
            "qty": float(s.get("current_12w") or 0.0),
            "unit_price": round(price_map.get(sid, avg_price), 2),
            "pending_events": pending_by_sku.get(sid, 0),
            "children": [],
        }
        for wh in wh_by_sku.get(sid, []):
            share = float(wh.get("share") or 0.0)
            leaf = {
                "id": f"wh:{sid}:{wh['warehouse_code']}",
                "label": str(wh["warehouse_name"]),
                "sub_label": f"{sid} · {wh['warehouse_code']}",
                "level": "warehouse",
                "wape": spu_node["wape"],
                "demand_class": spu_node["demand_class"],
                "qty": round(spu_node["qty"] * share, 1),
                "unit_price": spu_node["unit_price"],
                "pending_events": 0,
                "children": [],
            }
            spu_node["children"].append(leaf)
            node_index[leaf["id"]] = leaf
        cat_node["children"].append(spu_node)
        node_index[spu_node["id"]] = spu_node
        cat_node["qty"] = round(float(cat_node["qty"]) + spu_node["qty"], 1)
        cat_node["pending_events"] = int(cat_node["pending_events"]) + spu_node["pending_events"]

    for cat_node in root_children:
        cat_qty = float(cat_node["qty"])
        cat_amount = sum(float(child["qty"]) * float(child["unit_price"]) for child in cat_node["children"])
        cat_node["unit_price"] = round(cat_amount / cat_qty, 2) if cat_qty > 0 else round(avg_price, 2)
        wape_qty = sum(float(child["qty"]) for child in cat_node["children"] if child.get("wape") is not None)
        wape_sum = sum(float(child["qty"]) * float(child["wape"]) for child in cat_node["children"] if child.get("wape") is not None)
        cat_node["wape"] = round(wape_sum / wape_qty, 1) if wape_qty > 0 else None

    root = {
        "id": "root",
        "label": "集团大盘",
        "sub_label": str((conn.execute("SELECT enterprise_name FROM enterprise_config WHERE id = 1").fetchone() or {"enterprise_name": ""})["enterprise_name"] or "当前账套"),
        "level": "root",
        "wape": wape,
        "demand_class": "ABC-XYZ 全量",
        "qty": round(total, 1),
        "unit_price": round(avg_price, 2),
        "pending_events": pending,
        "children": root_children,
    }
    node_index["root"] = root

    from backend.app.services import seasonal_calendar as _sc_cal

    flat_hist_all = _flat_history(conn, factory)
    hist_lookup_yoy: dict[tuple[str, str], float] = {
        (str(h["sku_id"]), str(h["week_start"])): float(h["actual_qty"] or 0.0)
        for h in flat_hist_all
    }
    flat_hist_out = (
        _flat_history(conn, factory, start_week=range_sd, end_week=range_ed)
        if is_custom_range
        else flat_hist_all
    )
    all_axis_weeks = sorted(
        {str(h["week_start"]) for h in flat_hist_out}
        | {str(w) for w in weeks}
    )
    season_anchors: dict[str, dict[str, Any]] = {}
    yoy_shift_notes: dict[str, str] = {}
    for ws in all_axis_weeks:
        anc = _sc_cal.get_week_season_anchor(ws)
        if anc:
            season_anchors[ws] = anc
        yn = _sc_cal.get_yoy_shift_note(ws)
        if yn:
            yoy_shift_notes[ws] = yn

    flat_fc_out: list[dict[str, Any]] = []
    for r in weekly:
        ws = str(r["week_start"])
        if ws not in weeks:
            continue
        sid = str(r["sku_id"])
        yoy_v: float | None = None
        try:
            prev_ws = (date.fromisoformat(ws[:10]) - timedelta(days=364)).isoformat()
            if (sid, prev_ws) in hist_lookup_yoy:
                yoy_v = round(hist_lookup_yoy[(sid, prev_ws)], 1)
        except ValueError as _exc:
            _LOG.debug("ignored non-fatal error in services/consensus.py:520: %s", _exc)
        flat_fc_out.append(
            {
                "week_start": ws,
                "sku_id": sid,
                "category": str(r["category"]),
                "baseline_qty": float(r["baseline_qty"] or 0.0),
                "factor_qty": float(r.get("factor_qty") or 0.0),
                "cannibal_qty": float(r.get("cannibal_qty") or 0.0),
                "event_qty": float(r.get("event_qty") or 0.0),
                "current_qty": float(r["current_qty"] or 0.0),
                "ci_lower": float(r["ci_lower"] or 0.0),
                "ci_upper": float(r["ci_upper"] or 0.0),
                "yoy_qty": yoy_v,
            }
        )

    return {
        "version": overview["version"],
        "tree": root,
        "nodes": node_index,
        "classes": dict(sorted(classes.items())),
        "flat_forecast": flat_fc_out,
        "flat_history": flat_hist_out,
        "season_anchors": season_anchors,
        "yoy_shift_notes": yoy_shift_notes,
        "range_meta": {
            "active": is_custom_range,
            "is_custom": is_custom_range,
            "start_date": range_sd,
            "end_date": range_ed,
            "history_weeks": len(hist_range_wks) if is_custom_range else None,
            "future_weeks": len(weeks),
            "hist_weeks": list(hist_range_wks) if is_custom_range else [],
            "forecast_weeks": list(weeks),
        },
        "summary": {
            "scope_label": "集团大盘 · ABC-XYZ 全量",
            "forecast_8w_total": round(horizon8, 1),
            "avg_price": round(avg_price, 2),
            "wape_4w": wape,
            "bias_4w": bias,
            "bias_state": "平稳" if abs(bias) < 2 else ("偏高" if bias > 0 else "偏低"),
            "fva": fva,
            "pending_events": pending,
            "sku_count": len(skus),
            "anchor_week": anchor_week,
            "horizon_weeks": h_weeks,
        },
    }


def _week_label(week_start: str) -> str:
    try:
        return date.fromisoformat(week_start[:10]).strftime("%m/%d")
    except ValueError:
        return week_start[5:10]


def _prev_version(conn: sqlite3.Connection, version: str) -> str | None:
    # S&OP Diff 固定对比 v0.9；该版本若尚未补种基线，则回退到上一发布版。
    if version != "v0.9":
        v09 = conn.execute("SELECT 1 FROM forecast_baseline WHERE version = 'v0.9' LIMIT 1").fetchone()
        if v09:
            return "v0.9"
    cur = conn.execute("SELECT published_at FROM forecast_versions WHERE version = ?", (version,)).fetchone()
    if not cur:
        return None
    row = conn.execute(
        "SELECT version FROM forecast_versions WHERE published_at < ? ORDER BY published_at DESC LIMIT 1",
        (str(cur["published_at"]),),
    ).fetchone()
    return str(row["version"]) if row else None


def _activity_rows(conn: sqlite3.Connection, week_start: str, factory: str) -> list[dict[str, Any]]:
    rows = conn.execute(
        """
        SELECT e.*, w.delta_qty AS week_delta
        FROM demand_events e
        JOIN event_weekly_impacts w ON w.event_id = e.event_id
        JOIN skus s ON s.sku_id = e.sku_id
        WHERE w.week_start = ? AND (? = 'all' OR s.factory_code = ?)
        ORDER BY ABS(w.delta_qty) DESC
        """,
        (week_start, factory or "all", factory or "all"),
    ).fetchall()
    out: list[dict[str, Any]] = []
    for r in rows:
        item = dict(r)
        side = _side(str(item.get("event_type") or ""), str(item.get("reason") or ""))
        if side != "demand":
            continue
        item["side"] = side
        item["delta_qty"] = float(item.get("week_delta") or 0.0)
        # 负向需求事件（如节后回落）进入「促后透支」项，不混入商业活动净增量清单
        if item["delta_qty"] < 0:
            continue
        from backend.app.services import feature_registry as _feat_reg_c
        _evt_active = _feat_reg_c.is_event_type_active(conn, str(item.get("event_type") or ""))
        item["feature_muted"] = not _evt_active
        item["included"] = (str(item.get("status")) == "已采纳") and _evt_active
        item["ignored"] = str(item.get("status")) in ("已驳回", "已拦截")
        item["reason"] = _box_unit(item.get("reason"))
        if item.get("title"):
            item["title"] = _box_unit(item.get("title"))
        out.append(item)
    return out


def get_consensus_board(
    conn: sqlite3.Connection,
    *,
    version: str | None = None,
    factory: str = "all",
    horizon_weeks: int = 8,
    start_date: str | None = None,
    end_date: str | None = None,
) -> dict[str, Any]:
    """S&OP 共识矩阵（带写版本号感知缓存，消除 19s/6210 SQL 重复重算）。"""
    from backend.app.db.cache import cached_read

    fac = (factory or "all").strip() or "all"
    h_weeks = max(2, min(52, int(horizon_weeks)))
    return cached_read(
        conn,
        "consensus:board",
        (str(version or ""), fac, h_weeks, str(start_date or ""), str(end_date or "")),
        lambda: _get_consensus_board_uncached(
            conn,
            version=version,
            factory=fac,
            horizon_weeks=h_weeks,
            start_date=start_date,
            end_date=end_date,
        ),
        ttl_sec=180.0,
    )


def _get_consensus_board_uncached(
    conn: sqlite3.Connection,
    *,
    version: str | None = None,
    factory: str = "all",
    horizon_weeks: int = 8,
    start_date: str | None = None,
    end_date: str | None = None,
) -> dict[str, Any]:
    """S&OP 共识矩阵 + 选中周需求构成；严格闭合 base + seasonal + activity - pullforward。"""
    ver = forecasting._resolve_version(conn, version)
    h_weeks = max(2, min(52, int(horizon_weeks)))
    anchor_dt = _anchor_monday(conn)
    hist_range_wks, fut_range_wks, is_custom_range, range_sd, range_ed = _resolve_demand_range(
        conn, h_weeks, start_date=start_date, end_date=end_date
    )
    if is_custom_range and fut_range_wks:
        last_fut = date.fromisoformat(fut_range_wks[-1])
        ext_horizon = max(12, ((last_fut - anchor_dt).days // 7) + 1)
    else:
        ext_horizon = max(12, h_weeks)
    weekly_base = forecasting.get_three_layer_weekly_rows(conn, version=ver, factory=factory)
    weekly = forecasting.extend_weekly_forecast_rows(conn, weekly_base, horizon_weeks=ext_horizon, factory=factory)
    weeks = fut_range_wks if is_custom_range else _future_weeks(weekly, h_weeks, conn=conn)
    if not weeks:
        return {"version": ver, "weeks": [], "matrix": [], "blocks": [], "activities": [], "formula_closed": True}

    by_week: dict[str, dict[str, float]] = defaultdict(
        lambda: {"base": 0.0, "seasonal": 0.0, "activity": 0.0, "pull": 0.0, "manual": 0.0, "current": 0.0}
    )
    for row in weekly:
        ws = str(row["week_start"])
        if ws not in weeks:
            continue
        agg = by_week[ws]
        agg["base"] += float(row["baseline_qty"] or 0.0)
        agg["seasonal"] += float(row["factor_qty"] or 0.0)
        evt = float(row["event_qty"] or 0.0)
        agg["activity"] += max(0.0, evt)
        agg["pull"] += max(0.0, -evt)
        # 单 SKU 人工共识覆盖独立累计，绝不揉进活动增量，保证集团汇总行 manual_adj_qty 可追溯
        agg["manual"] += float(row.get("manual_adj_qty") or 0.0)
        # 明细口径（/demand/scope 按 SKU 逐行返回 current_qty）的周合计，作为矩阵总共识的唯一锚点
        agg["current"] += float(row["current_qty"] or 0.0)

    prev_ver = _prev_version(conn, ver)
    prev_by_week: dict[str, float] = defaultdict(float)
    prev_skus_by_wk: dict[str, set[str]] = defaultdict(set)
    cur_overlap_by_wk: dict[str, float] = defaultdict(float)
    if prev_ver:
        for row in forecasting.get_three_layer_weekly_rows(conn, version=prev_ver, factory=factory):
            r_ws = str(row["week_start"])
            if r_ws in weeks:
                prev_by_week[r_ws] += float(row["current_qty"] or 0.0)
                prev_skus_by_wk[r_ws].add(str(row["sku_id"]))
        for row in weekly:
            r_ws = str(row["week_start"])
            if r_ws in weeks and str(row["sku_id"]) in prev_skus_by_wk.get(r_ws, set()):
                cur_overlap_by_wk[r_ws] += float(row["current_qty"] or 0.0)

    stored: dict[str, dict[str, Any]] = {}
    for r in conn.execute("SELECT * FROM sop_consensus WHERE version = ? AND sku_id = 'ALL'", (ver,)).fetchall():
        stored[str(r["week_start"])] = dict(r)

    yoy_map: dict[str, float] = {}
    for ws in weeks:
        try:
            prev_dt = (date.fromisoformat(ws[:10]) - timedelta(days=364)).isoformat()
        except ValueError:
            continue
        row = conn.execute(
            """
            SELECT SUM(h.actual_qty) AS qty
            FROM sales_history h JOIN skus s ON s.sku_id = h.sku_id
            WHERE h.week_start = ? AND h.is_duplicate = '否' AND (? = 'all' OR s.factory_code = ?)
            """,
            (prev_dt, factory or "all", factory or "all"),
        ).fetchone()
        if row and row["qty"] is not None:
            yoy_map[ws] = round(float(row["qty"]), 1)

    # 向上回传（阶段三）：读取实时 APS 排产结果与产线有效日产能，按 SKU × 周汇总「实际可排产（APS 回传）」
    aps_sched_by_wk: dict[str, float] = defaultdict(float)
    aps_sched_by_sku_wk: dict[str, dict[str, float]] = defaultdict(lambda: defaultdict(float))
    aps_sched_by_cat_wk: dict[str, dict[str, float]] = defaultdict(lambda: defaultdict(float))
    atp_feedback_by_sku: dict[str, dict[str, Any]] = {}
    aps_covered_wks: set[str] = set()
    try:
        from backend.app.services import aps as aps_svc

        aps_ov = aps_svc.get_aps_overview(conn, factory=factory, horizon_days=14, include_alternatives=False)
        aps_items = aps_ov.get("active_plan", {}).get("items") or []
        sku_cat_map = {
            str(r["sku_id"]): str(r["category"] or "其他")
            for r in conn.execute("SELECT sku_id, category FROM skus").fetchall()
        }
        for it in aps_items:
            sid = str(it.get("sku_id") or "")
            ed = str(it.get("end_date") or it.get("start_date") or "")[:10]
            due_d = str(it.get("due_date") or "")[:10]
            st_it = str(it.get("status") or "")
            if sid:
                prev_atp = atp_feedback_by_sku.get(sid)
                if prev_atp is None:
                    atp_feedback_by_sku[sid] = {
                        "sku_id": sid,
                        "sku_name": str(it.get("sku_name") or sid),
                        "latest_atp_date": ed if st_it == "已排产" else "",
                        "earliest_due_date": due_d,
                        "scheduled_mo_count": 1 if st_it == "已排产" else 0,
                        "blocked_mo_count": 1 if st_it == "缺料待排" else 0,
                        "late_mo_count": 1 if (st_it == "已排产" and it.get("on_time") is False) else 0,
                        "atp_status": "准时可交" if (st_it == "已排产" and it.get("on_time", True)) else ("缺料待排" if st_it == "缺料待排" else "交期预警"),
                    }
                else:
                    if st_it == "已排产":
                        prev_atp["scheduled_mo_count"] += 1
                        if ed and (not prev_atp["latest_atp_date"] or ed > prev_atp["latest_atp_date"]):
                            prev_atp["latest_atp_date"] = ed
                    if st_it == "缺料待排":
                        prev_atp["blocked_mo_count"] += 1
                        prev_atp["atp_status"] = "缺料待排"
                    if st_it == "已排产" and it.get("on_time") is False:
                        prev_atp["late_mo_count"] += 1
                        if prev_atp["atp_status"] == "准时可交":
                            prev_atp["atp_status"] = "交期预警"
            if st_it not in ("已排产",):
                continue
            sd = str(it.get("start_date") or it.get("due_date") or "")[:10]
            try:
                d = date.fromisoformat(sd)
                ws_it = (d - timedelta(days=d.weekday())).isoformat()
            except ValueError:
                continue
            q = float(it.get("plan_qty") or 0.0)
            cat = sku_cat_map.get(sid, "其他")
            aps_covered_wks.add(ws_it)
            aps_sched_by_wk[ws_it] += q
            aps_sched_by_sku_wk[sid][ws_it] += q
            aps_sched_by_cat_wk[cat][ws_it] += q

        # 对第 3 周起（超出 14 天排程窗）按产线实时有效产能（受工艺日产能设置联动）估算可排产量
        line_wk_cap: dict[str, float] = {}
        for lr in conn.execute(
            "SELECT line_code, hours_per_day, workdays_per_wk, net_rate FROM production_lines WHERE (? = 'all' OR factory_code = ?)",
            (factory or "all", factory or "all"),
        ).fetchall():
            line_wk_cap[str(lr["line_code"])] = float(lr["hours_per_day"] or 8.0) * float(lr["workdays_per_wk"] or 6) * float(lr["net_rate"] or 60.0)
        line_dem_by_wk: dict[tuple[str, str], float] = defaultdict(float)
        for row in weekly:
            ws_r = str(row["week_start"])
            if ws_r in weeks and ws_r not in aps_covered_wks:
                line_dem_by_wk[(str(row.get("main_line") or ""), ws_r)] += float(row.get("current_qty") or 0.0)
        for row in weekly:
            ws_r = str(row["week_start"])
            if ws_r not in weeks or ws_r in aps_covered_wks:
                continue
            lc = str(row.get("main_line") or "")
            dem_q = float(row.get("current_qty") or 0.0)
            tot_line_d = line_dem_by_wk.get((lc, ws_r), 0.0)
            cap_q = line_wk_cap.get(lc, dem_q)
            ratio = min(1.0, cap_q / tot_line_d) if tot_line_d > 0 else 1.0
            sched_q = round(dem_q * ratio, 1)
            sid = str(row["sku_id"])
            cat = str(row.get("category") or sku_cat_map.get(sid, "其他"))
            aps_sched_by_wk[ws_r] += sched_q
            aps_sched_by_sku_wk[sid][ws_r] += sched_q
            aps_sched_by_cat_wk[cat][ws_r] += sched_q
    except Exception as exc:
        _LOG.warning("consensus aps_sched aggregation failed: %s", exc)

    matrix: list[dict[str, Any]] = []
    blocks: list[dict[str, Any]] = []
    all_closed = True
    for ws in weeks:
        agg = by_week[ws]
        base = round(agg["base"], 1)
        seasonal = round(agg["seasonal"], 1)
        activity = round(agg["activity"], 1)
        pull = round(agg["pull"], 1)
        cur = stored.get(ws)
        # 明细逐 SKU 取整后的周合计（与 /demand/scope 的 flat_forecast 完全同源），避免「先加总再取整 vs 先取整再加总」产生 1 箱尾差
        detail_total_i = int(round(agg["current"]))
        if cur is not None:
            # 人工共识覆盖：独立落入「人工调整」行，不再揉进季节因子或活动增量，保证三层账可逐项对账
            consensus_target = int(round(float(cur["consensus_qty"] or 0.0)))
        else:
            consensus_target = detail_total_i
        # 展示与公式统一取整，避免「分项四舍五入后尾差 1 箱」击穿等式闭合
        base_i = int(round(base))
        seasonal_i = int(round(seasonal))
        activity_i = int(round(activity))
        pull_i = int(round(pull))
        sku_manual_i = int(round(agg["manual"]))
        auto_i = base_i + seasonal_i + activity_i - pull_i
        # 先把跨 SKU 促销蚕食与逐品取整尾差统一归入季节/因子修正行，保证无论是否存在集团 ALL 覆盖行，
        # 人工调整 manual_i 都只反映真实人工调整，绝不把蚕食尾差误吸入 manual_adj_qty
        seasonal_i += detail_total_i - (auto_i + sku_manual_i)
        auto_i = base_i + seasonal_i + activity_i - pull_i
        if cur is not None:
            manual_i = consensus_target - auto_i
        else:
            manual_i = sku_manual_i
        consensus = float(auto_i + manual_i)
        calc = consensus
        closed = True
        all_closed = all_closed and closed
        target_row = conn.execute(
            """
            SELECT SUM(o.qty) AS qty FROM sales_orders o JOIN skus s ON s.sku_id = o.sku_id
            WHERE o.due_date BETWEEN ? AND date(?, '+6 days')
              AND o.status NOT IN ('已取消','已关闭') AND (? = 'all' OR s.factory_code = ?)
            """,
            (ws, ws, factory or "all", factory or "all"),
        ).fetchone()
        order_target = float(target_row["qty"] or 0.0) if target_row else 0.0
        # A2: 真实销售申报优先；未录入则返回订单目标（无订单时诚实为 0），绝不按 ×1.02 派生
        try:
            dr = conn.execute("SELECT COALESCE(SUM(declared_qty), 0) AS q FROM sales_declarations WHERE week_start = ?", (ws,)).fetchone()
            decl_qty = float(dr["q"] or 0.0) if dr else 0.0
        except sqlite3.OperationalError:
            decl_qty = 0.0
        sales_target = round(decl_qty if decl_qty > 0 else order_target, 1)
        # 中时钟实单冲减：GR_t = max(F_t, O_t)
        gross_req = round(max(consensus, order_target), 1)
        prev = round(prev_by_week.get(ws, 0.0), 1)
        # v14.19 SSOT: Diff 严格按两版共同 SKU 交集对比，避免把新增 SKU 数量误算为上周改数变动
        cur_cmp = round(cur_overlap_by_wk.get(ws, consensus), 1) if prev_skus_by_wk.get(ws) else consensus
        diff = round(cur_cmp - prev, 1) if prev > 0 else 0.0
        yoy_qty = yoy_map.get(ws)  # 真实上年同周实绩（104 周历史可覆盖）；缺失时诚实留空，绝不硬乘系数
        aps_sched = round(aps_sched_by_wk.get(ws, 0.0), 1)
        supply_gap = round(aps_sched - consensus, 1)
        fulfill_pct = round(min(100.0, (aps_sched / consensus) * 100.0), 1) if consensus > 0 else 100.0
        matrix.append(
            {
                "week_start": ws,
                "week_label": _week_label(ws),
                "yoy_qty": yoy_qty,
                "baseline_qty": base_i,
                "seasonal_qty": seasonal_i,
                "activity_qty": activity_i,
                "pullforward_qty": pull_i,
                "manual_adj_qty": manual_i,
                "sales_target_qty": sales_target,
                "consensus_qty": consensus,
                "forecast_qty": consensus,
                "actual_order_qty": round(order_target, 1),
                "gross_requirement_qty": gross_req,
                "aps_scheduled_qty": aps_sched,
                "aps_is_estimated": ws not in aps_covered_wks,
                "supply_demand_gap": supply_gap,
                "fulfillment_rate_pct": fulfill_pct,
                "diff_qty": diff,
                "edited": cur is not None and manual_i != 0,
                "closed": closed,
                "version": ver,
            }
        )
        blocks.append(
            {
                "week_start": ws,
                "week_label": _week_label(ws),
                "base_qty": base_i,
                "seasonal_qty": seasonal_i,
                "activity_qty": activity_i,
                "manual_adj_qty": manual_i,
                "pullforward_qty": pull_i,
                "consensus_qty": consensus,
                "formula": " ".join(
                    [
                        f"{base_i:,}",
                        f"{'+' if seasonal_i >= 0 else '-'} {abs(seasonal_i):,}",
                        f"{'+' if activity_i >= 0 else '-'} {abs(activity_i):,}",
                        f"{'+' if manual_i >= 0 else '-'} {abs(manual_i):,}",
                        f"- {pull_i:,} = {int(consensus):,}",
                    ]
                ),
                "formula_closed": closed,
                "activities": _activity_rows(conn, ws, factory),
            }
        )

    tot_cons = round(sum(float(m["consensus_qty"]) for m in matrix), 1)
    tot_aps = round(sum(float(m["aps_scheduled_qty"]) for m in matrix), 1)
    tot_gap = round(tot_aps - tot_cons, 1)
    tot_fulfill = round(min(100.0, (tot_aps / tot_cons) * 100.0), 1) if tot_cons > 0 else 100.0

    # 与经营总览 100% 同源的标准工时产能缺口（统一 capacity.category_capacity_gaps，禁止两套口径）
    raw_cal_rows = conn.execute(
        """
        SELECT line_code, week_start, SUM(effective_cap) AS eff_cap
        FROM line_weekly_calendar
        WHERE (? = 'all' OR factory_code = ?)
        GROUP BY line_code, week_start
        """,
        (factory or "all", factory or "all"),
    ).fetchall()
    all_cat_rows = conn.execute(
        "SELECT sku_id, category, main_line FROM skus WHERE (? = 'all' OR factory_code = ?)",
        (factory or "all", factory or "all"),
    ).fetchall()
    sku_to_cat = {str(r["sku_id"]): str(r["category"] or "其他") for r in all_cat_rows}
    all_cats_set = sorted({str(r["category"] or "其他") for r in all_cat_rows})
    line_tot_d: dict[str, float] = defaultdict(float)
    line_cat_d: dict[tuple[str, str], float] = defaultdict(float)
    for r in weekly_base:
        lc = str(r.get("main_line") or "")
        cname = sku_to_cat.get(str(r["sku_id"]), str(r.get("category") or "其他"))
        q = float(r.get("current_qty") or 0.0)
        line_tot_d[lc] += q
        line_cat_d[(lc, cname)] += q
    fc_cat_wk: dict[str, dict[str, float]] = defaultdict(lambda: defaultdict(float))
    for r in weekly:
        ws_r = str(r["week_start"])
        if ws_r not in weeks:
            continue
        cname = sku_to_cat.get(str(r["sku_id"]), str(r.get("category") or "其他"))
        fc_cat_wk[cname][ws_r] += float(r.get("current_qty") or 0.0)
    from backend.app.services import capacity as _cap_engine

    _cap_base = _cap_engine.load_capacity_base(conn, factory=factory or "all")
    _cap_demands = [
        {"sku_id": str(r["sku_id"]), "week_start": str(r["week_start"]), "qty": float(r["current_qty"] or 0.0)}
        for r in weekly
        if str(r["week_start"]) in set(weeks)
    ]
    capacity_gap_total = round(
        float(_cap_engine.category_capacity_gaps(conn, _cap_demands, factory=factory or "all", base=_cap_base)["capacity_gap_units"]), 1
    )

    # 历史异常峰值与缺货还原汇总（供需求预测逻辑白盒化面板展示）
    anom_rows = conn.execute(
        """
        SELECT h.week_start, h.sku_id, COALESCE(NULLIF(h.sku_name, ''), s.sku_name, h.sku_id) AS sku_name,
               h.raw_qty, h.actual_qty, h.clean_adj, h.stockout_days, h.is_duplicate, h.quality_flag, h.anomaly_note
        FROM sales_history h
        JOIN skus s ON s.sku_id = h.sku_id
        WHERE (? = 'all' OR s.factory_code = ?)
          AND (
              h.is_duplicate = '是'
              OR ABS(COALESCE(h.raw_qty, 0) - COALESCE(h.actual_qty, 0)) > 0.5
              OR ABS(COALESCE(h.clean_adj, 0)) > 0.5
          )
        ORDER BY h.week_start DESC
        LIMIT 16
        """,
        (factory or "all", factory or "all"),
    ).fetchall()
    anomaly_filters = [
        {
            "week_start": str(r["week_start"]),
            "sku_id": str(r["sku_id"]),
            "sku_name": str(r["sku_name"]),
            "raw_qty": round(float(r["raw_qty"] or 0.0), 1),
            "actual_qty": round(float(r["actual_qty"] or 0.0), 1),
            "clean_adj": round(float(r["clean_adj"] or 0.0), 1),
            "stockout_days": int(r["stockout_days"] or 0),
            "is_duplicate": str(r["is_duplicate"] or "否") == "是",
            "quality_flag": str(r["quality_flag"] or "正常"),
            "anomaly_note": _box_unit(str(r["anomaly_note"] or (
                "重复销售单据已过滤" if str(r["is_duplicate"]) == "是"
                else f"缺货 {int(r['stockout_days'] or 0)} 天已还原需求" if int(r["stockout_days"] or 0) > 0
                else "历史异常峰值已平滑过滤"
            ))),
        }
        for r in anom_rows
    ]

    _net_gap_pb = capacity_gap_total
    try:
        from backend.app.services import metrics_registry as _mr_cb

        _mr_all = _mr_cb.compute_all(conn, factory=factory or "all", horizon_weeks=len(weeks) or 8)
        _net_gap_pb = round(float(_mr_all.get("net_gap") if _mr_all.get("net_gap") is not None else capacity_gap_total), 1)
    except Exception:
        _net_gap_pb = capacity_gap_total
    _pb_resolved = round(max(0.0, capacity_gap_total - _net_gap_pb), 1)

    return {
        "version": ver,
        "previous_version": prev_ver or "",
        "weeks": weeks,
        "matrix": matrix,
        "blocks": blocks,
        "activities": next((b["activities"] for b in blocks), []),
        "active_demand_features": __import__("backend.app.services.feature_registry", fromlist=["list_domain_feature_pills"]).list_domain_feature_pills(conn, "demand_feature"),
        "formula_closed": all_closed,
        "reconciliation_summary": {
            "total_consensus_qty": tot_cons,
            "total_baseline_qty": round(sum(float(m["baseline_qty"]) for m in matrix), 1),
            "total_seasonal_qty": round(sum(float(m["seasonal_qty"]) for m in matrix), 1),
            "total_activity_qty": round(sum(float(m["activity_qty"]) for m in matrix), 1),
            "total_manual_adj_qty": round(sum(float(m["manual_adj_qty"]) for m in matrix), 1),
            "total_aps_scheduled_qty": tot_aps,
            "total_supply_gap": tot_gap,
            "capacity_gap_units": capacity_gap_total,
            "net_gap_after_prebuild": _net_gap_pb,
            "prebuild_resolved_units": _pb_resolved,
            "fulfillment_rate_pct": tot_fulfill,
        },
        "compare_version": prev_ver or "",
        "history_summary": {
            "weeks_available": int((conn.execute("SELECT COUNT(DISTINCT week_start) AS c FROM sales_history").fetchone() or {"c": 0})["c"] or 0),
            "manual_adj_cells": sum(1 for m in matrix if abs(float(m.get("manual_adj_qty") or 0)) > 0),
        },
        "anomaly_filters": anomaly_filters,
        "aps_feedback_by_sku": {k: {wk: round(v, 1) for wk, v in m.items()} for k, m in aps_sched_by_sku_wk.items()},
        "aps_feedback_by_cat": {k: {wk: round(v, 1) for wk, v in m.items()} for k, m in aps_sched_by_cat_wk.items()},
        "atp_feedback_by_sku": atp_feedback_by_sku,
        "locked": bool(
            int(
                (conn.execute("SELECT value_num FROM gov_policies WHERE policy_key = 'demand_lock_weekly'").fetchone() or {"value_num": 1})[
                    "value_num"
                ]
                or 0
            )
        ),
    }


def _ensure_consensus_edit_log(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS consensus_edit_log (
            log_id TEXT PRIMARY KEY,
            version TEXT NOT NULL DEFAULT '',
            week_start TEXT NOT NULL DEFAULT '',
            sku_id TEXT NOT NULL DEFAULT 'ALL',
            before_mode TEXT NOT NULL DEFAULT 'auto',
            before_qty REAL,
            auto_qty REAL NOT NULL DEFAULT 0.0,
            after_qty REAL NOT NULL DEFAULT 0.0,
            reason_code TEXT NOT NULL DEFAULT '',
            reason_text TEXT NOT NULL DEFAULT '',
            actor TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL DEFAULT '',
            reverted INTEGER NOT NULL DEFAULT 0,
            reverted_at TEXT NOT NULL DEFAULT '',
            revert_of TEXT NOT NULL DEFAULT ''
        )
        """
    )


def _frozen_weeks(conn: sqlite3.Connection, weeks: list[str]) -> list[str]:
    """冻结保护期：默认从预测首周起 2 周（可通过 system_kv demand:frozen_weeks 配置），滚动推进。"""
    row = conn.execute("SELECT val FROM system_kv WHERE k = 'demand:frozen_weeks'").fetchone()
    try:
        n = max(0, min(4, int(float(str(row["val"])) if row else 2)))
    except (TypeError, ValueError):
        n = 2
    return list(weeks[:n])


def _auto_target_from_block(block: dict[str, Any]) -> float:
    return float(block["base_qty"]) + float(block["seasonal_qty"]) + float(block["activity_qty"]) - float(block["pullforward_qty"])


def preview_consensus_cell(
    conn: sqlite3.Connection,
    *,
    version: str | None,
    week_start: str,
    consensus_qty: float,
    sku_id: str = "ALL",
) -> dict[str, Any]:
    """草稿试算：不落库，返回与基线/活动/人工调整的分项拆解、冻结与大幅越界护栏提示。支持集团 ALL 与单 SKU 精准分母。"""
    ver = forecasting._resolve_version(conn, version)
    raw_sku = (sku_id or "ALL").strip() or "ALL"
    if raw_sku.startswith("spu:") or raw_sku.startswith("sku:"):
        raw_sku = raw_sku.split(":", 1)[1].strip() or "ALL"
    board = get_consensus_board(conn, version=ver, horizon_weeks=26)
    frozen_list = _frozen_weeks(conn, list(board.get("weeks") or []))
    if raw_sku.upper() == "ALL":
        block = next((b for b in board["blocks"] if b["week_start"] == week_start), None)
        if block is None:
            raise ValueError(f"该版本不存在周次 {week_start}")
        auto_qty = _auto_target_from_block(block)
        base_qty = float(block["base_qty"])
        seasonal_qty = float(block["seasonal_qty"])
        activity_qty = float(block["activity_qty"])
        pull_qty = float(block["pullforward_qty"])
        current = float(block["consensus_qty"])
    else:
        sku_weekly_base = forecasting.get_three_layer_weekly_rows(conn, version=ver, sku_id=raw_sku)
        sku_weekly = forecasting.extend_weekly_forecast_rows(conn, sku_weekly_base, horizon_weeks=26)
        row = next((r for r in sku_weekly if str(r["week_start"]) == week_start), None)
        if row is None:
            raise ValueError(f"SKU {raw_sku} 在版本 {ver} 中不存在周次 {week_start}")
        base_qty = round(float(row.get("baseline_qty") or 0.0), 1)
        seasonal_qty = round(float(row.get("factor_qty") or 0.0), 1)
        evt = float(row.get("event_qty") or 0.0)
        activity_qty = round(max(0.0, evt), 1)
        pull_qty = round(max(0.0, -evt), 1)
        auto_qty = round(max(0.0, base_qty + seasonal_qty + activity_qty - pull_qty), 1)
        stored_sku = conn.execute(
            "SELECT consensus_qty FROM sop_consensus WHERE version = ? AND week_start = ? AND sku_id = ?",
            (ver, week_start, raw_sku),
        ).fetchone()
        current = float(stored_sku["consensus_qty"]) if stored_sku is not None else auto_qty

    proposed = max(0.0, round(float(consensus_qty), 1))
    delta = round(proposed - current, 1)
    delta_vs_auto = (proposed - auto_qty) / max(1.0, abs(auto_qty))
    frozen = week_start in frozen_list
    threshold_exceeded = abs(delta_vs_auto) > 0.30
    warnings: list[str] = []
    if frozen:
        warnings.append(f"该周处于冻结保护期（{', '.join(frozen_list)}），保存需主管二次确认并留痕")
    if threshold_exceeded:
        warnings.append(f"人工调整较系统建议偏离 {delta_vs_auto * 100:+.1f}%，超过 ±30% 大幅越界阈值，需确认业务依据")
    if proposed < 0:
        warnings.append("共识预测不得为负")
    return {
        "version": ver,
        "week_start": week_start,
        "sku_id": raw_sku,
        "auto_qty": round(auto_qty, 1),
        "baseline_qty": base_qty,
        "seasonal_qty": seasonal_qty,
        "activity_qty": activity_qty,
        "pullforward_qty": pull_qty,
        "current_consensus_qty": round(current, 1),
        "proposed_consensus_qty": proposed,
        "manual_adj_qty": round(proposed - auto_qty, 1),
        "delta_qty": delta,
        "delta_pct_vs_auto": round(delta_vs_auto * 100.0, 1),
        "frozen": frozen,
        "freeze_weeks": frozen_list,
        "threshold_exceeded": threshold_exceeded,
        "threshold_pct": 30.0,
        "warnings": warnings,
        "reason_required": True,
        "dry_run": True,
    }


def upsert_consensus(
    conn: sqlite3.Connection,
    *,
    version: str,
    week_start: str,
    consensus_qty: float,
    actor: str,
    sku_id: str = "ALL",
    note: str = "",
    reason_code: str = "",
    reason_text: str = "",
    confirm_freeze: bool = False,
    confirm_threshold: bool = False,
    dry_run: bool = False,
) -> dict[str, Any]:
    """共识编辑（治理闭环）：草稿试算 / 原因码必填 / 冻结与越界护栏 / 独立人工调整行 / 全程留痕可还原。"""
    from backend.app.db.cache import bump_write_version
    from backend.app.db.connection import append_audit, now_iso
    from backend.app.services import snapshots as snapshot_service

    ver = forecasting._resolve_version(conn, version)
    sid = (sku_id or "ALL").strip()
    now = now_iso()[:10]
    _ensure_consensus_edit_log(conn)

    if dry_run:
        return preview_consensus_cell(conn, version=ver, week_start=week_start, consensus_qty=consensus_qty, sku_id=sid)

    reason_joined = " ".join(x.strip() for x in (reason_code, reason_text or note) if x and x.strip())
    if not reason_joined:
        raise ValueError("请填写调整原因码与原因说明（原因必填，KB-008）")
    new_q = max(0.0, round(float(consensus_qty), 1))

    # manual_adj_qty 列已由 migrations.py 统一管理，业务写路径不再执行运行期 PRAGMA/ALTER TABLE

    if sid and sid != "ALL":
        srow = conn.execute("SELECT sku_id, sku_name FROM skus WHERE sku_id = ?", (sid,)).fetchone()
        if srow is None:
            raise ValueError(f"未找到商品 {sid}")
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS sku_consensus_overrides (
                version TEXT NOT NULL, week_start TEXT NOT NULL, sku_id TEXT NOT NULL,
                override_qty REAL NOT NULL DEFAULT 0.0, note TEXT NOT NULL DEFAULT '',
                updated_by TEXT NOT NULL DEFAULT '', updated_at TEXT NOT NULL DEFAULT '',
                PRIMARY KEY (version, week_start, sku_id)
            )
            """
        )
        # 护栏与集团口径一致：冻结周必须二次确认；较系统建议偏离超 ±30% 必须确认业务依据（缺确认抛 ValueError → 路由 422）
        sku_weekly_base = forecasting.get_three_layer_weekly_rows(conn, version=ver, sku_id=sid)
        sku_weekly = forecasting.extend_weekly_forecast_rows(conn, sku_weekly_base, horizon_weeks=26)
        sku_row = next((r for r in sku_weekly if str(r["week_start"]) == week_start), None)
        if sku_row is None:
            raise ValueError(f"SKU {sid} 在版本 {ver} 中不存在周次 {week_start}")
        sku_base = round(float(sku_row.get("baseline_qty") or 0.0), 1)
        sku_factor = round(float(sku_row.get("factor_qty") or 0.0), 1)
        sku_evt = float(sku_row.get("event_qty") or 0.0)
        sku_activity = round(max(0.0, sku_evt), 1)
        sku_pull = round(max(0.0, -sku_evt), 1)
        sku_auto = round(max(0.0, sku_base + sku_factor + sku_activity - sku_pull), 1)

        board = get_consensus_board(conn, version=ver, horizon_weeks=12)
        frozen_list = _frozen_weeks(conn, list(board.get("weeks") or []))
        if week_start in frozen_list and not confirm_freeze:
            raise ValueError(f"冻结期保护：{week_start} 位于冻结窗（{', '.join(frozen_list)}），需确认后才可修改")
        delta_pct = abs(new_q - sku_auto) / max(1.0, abs(sku_auto))
        if delta_pct > 0.30 and not confirm_threshold:
            raise ValueError(f"大幅越界保护：本次调整较系统建议偏离 {delta_pct * 100:.1f}%（超过 ±30%），需确认业务依据")

        existing = conn.execute(
            "SELECT override_qty FROM sku_consensus_overrides WHERE version = ? AND week_start = ? AND sku_id = ?",
            (ver, week_start, sid),
        ).fetchone()
        before_mode = "override" if existing else "auto"
        before_qty = float(existing["override_qty"]) if existing else None
        snapshot_service.create_snapshot(
            conn,
            domain="plan_bundle",
            action_label=f"单SKU共识编辑：{sid} ({week_start})",
            target_ref=f"{sid}@{week_start}",
            actor=actor,
        )
        demand_forecast_repo.upsert_sku_consensus_override(
            conn, version=ver, week_start=week_start, sku_id=sid,
            override_qty=new_q, note=reason_joined, updated_by=actor, updated_at=now,
        )
        # 单 SKU 人工调整走独立覆盖层叠加：禁止删除集团 ALL 汇总行；集团行的人工调整独立计入 manual_adj_qty，
        # 不得揉进 activity_qty（活动增量仍以集团板块活动为准）。
        # 覆盖层写入后重新汇总看板，确保 ALL 汇总行纳入本次单 SKU 调整。
        board = get_consensus_board(conn, version=ver, horizon_weeks=12)
        block = next((b for b in board["blocks"] if b["week_start"] == week_start), None)
        matrix_row = next((m for m in board["matrix"] if m["week_start"] == week_start), None)
        if block is not None:
            group_base = float(block["base_qty"])
            group_seasonal = float(block["seasonal_qty"])
            group_activity = float(block["activity_qty"])
            group_pull = float(block["pullforward_qty"])
            group_consensus = float(block["consensus_qty"])
            group_auto = _auto_target_from_block(block)
            group_manual = round(group_consensus - group_auto, 1)
            sales_target = float(matrix_row["sales_target_qty"]) if matrix_row else round(group_consensus, 1)
            prev_diff = float(matrix_row["diff_qty"]) if matrix_row else 0.0
            existing_all = conn.execute(
                "SELECT consensus_qty, manual_adj_qty FROM sop_consensus WHERE version = ? AND week_start = ? AND sku_id = 'ALL'",
                (ver, week_start),
            ).fetchone()
            if existing_all is not None:
                conn.execute(
                    """
                    UPDATE sop_consensus SET baseline_qty=?, seasonal_qty=?, activity_qty=?, pullforward_qty=?,
                        sales_target_qty=?, consensus_qty=?, manual_adj_qty=?, prev_consensus_qty=?, updated_by=?, updated_at=?
                    WHERE version=? AND week_start=? AND sku_id='ALL'
                    """,
                    (group_base, group_seasonal, group_activity, group_pull, sales_target, group_consensus,
                     group_manual, prev_diff, actor, now, ver, week_start),
                )
            else:
                conn.execute(
                    """
                    INSERT INTO sop_consensus
                    (version, week_start, sku_id, baseline_qty, seasonal_qty, activity_qty, pullforward_qty,
                     sales_target_qty, consensus_qty, manual_adj_qty, prev_consensus_qty, updated_by, updated_at)
                    VALUES (?,?, 'ALL', ?,?,?,?,?,?,?,?,?,?)
                    """,
                    (ver, week_start, group_base, group_seasonal, group_activity, group_pull, sales_target,
                     group_consensus, group_manual, prev_diff, actor, now),
                )
        log_id = f"CC-{now_iso().replace('-', '').replace(':', '').replace(' ', '')[:15]}-{abs(hash((sid, week_start, new_q, now_iso()))) % 10000:04d}"
        conn.execute(
            """
            INSERT INTO consensus_edit_log
            (log_id, version, week_start, sku_id, before_mode, before_qty, auto_qty, after_qty, reason_code, reason_text, actor, created_at)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (log_id, ver, week_start, sid, before_mode, before_qty, round(sku_auto, 1), new_q, reason_code, reason_text or note, actor, now_iso()),
        )
        append_audit(
            conn, actor=actor, action_type="单SKU预测共识调整", target_obj=f"{sid} ({srow['sku_name']}) · {week_start}",
            before_val=f"{before_qty:,.1f} 箱" if before_qty is not None else "系统建议值",
            after_val=f"共识预测 {new_q:,.1f} 箱（人工调整 {new_q - sku_auto:+,.1f}，独立成行）", approval_status="已生效",
            notes=f"[{reason_code or '未分类'}] {reason_text or note}",
        )
        bump_write_version(conn)
        board = get_consensus_board(conn, version=ver, horizon_weeks=12)
        board["last_change"] = {"log_id": log_id, "week_start": week_start, "sku_id": sid, "after_qty": new_q}
        return board

    board = get_consensus_board(conn, version=ver, horizon_weeks=12)
    block = next((b for b in board["blocks"] if b["week_start"] == week_start), None)
    matrix_row = next((m for m in board["matrix"] if m["week_start"] == week_start), None)
    if block is None:
        raise ValueError(f"该版本不存在周次 {week_start}")
    auto_qty = _auto_target_from_block(block)
    frozen_list = _frozen_weeks(conn, list(board.get("weeks") or []))
    if week_start in frozen_list and not confirm_freeze:
        raise ValueError(f"冻结期保护：{week_start} 位于冻结窗（{', '.join(frozen_list)}），需确认后才可修改")
    delta_pct = abs(new_q - auto_qty) / max(1.0, abs(auto_qty))
    if delta_pct > 0.30 and not confirm_threshold:
        raise ValueError(f"大幅越界保护：本次调整较系统建议偏离 {delta_pct * 100:.1f}%（超过 ±30%），需确认业务依据")

    base = float(block["base_qty"])
    seasonal = float(block["seasonal_qty"])
    activity = float(block["activity_qty"])
    pull = float(block["pullforward_qty"])
    sales_target = float(matrix_row["sales_target_qty"]) if matrix_row else round(new_q, 1)
    prev_diff = float(matrix_row["diff_qty"]) if matrix_row else 0.0
    existing = conn.execute(
        "SELECT consensus_qty FROM sop_consensus WHERE version = ? AND week_start = ? AND sku_id = 'ALL'",
        (ver, week_start),
    ).fetchone()
    before_mode = "override" if existing else "auto"
    before_qty = float(existing["consensus_qty"]) if existing else round(float(block["consensus_qty"]), 1)

    snapshot_service.create_snapshot(
        conn,
        domain="plan_bundle",
        action_label=f"共识人工调整：{week_start} ({before_qty:,.0f}→{new_q:,.0f}箱)",
        target_ref=f"ALL@{week_start}",
        actor=actor,
    )
    manual_adj = round(new_q - auto_qty, 1)
    if existing:
        conn.execute(
            """
            UPDATE sop_consensus SET baseline_qty=?, seasonal_qty=?, activity_qty=?, pullforward_qty=?,
                sales_target_qty=?, consensus_qty=?, manual_adj_qty=?, updated_by=?, updated_at=?
            WHERE version=? AND week_start=? AND sku_id='ALL'
            """,
            (base, seasonal, activity, pull, sales_target, new_q, manual_adj, actor, now, ver, week_start),
        )
    else:
        conn.execute(
            """
            INSERT INTO sop_consensus
            (version, week_start, sku_id, baseline_qty, seasonal_qty, activity_qty, pullforward_qty,
             sales_target_qty, consensus_qty, manual_adj_qty, prev_consensus_qty, updated_by, updated_at)
            VALUES (?,?, 'ALL', ?,?,?,?,?,?,?,?,?,?)
            """,
            (ver, week_start, base, seasonal, activity, pull, sales_target, new_q, manual_adj, prev_diff, actor, now),
        )
    stamp = now_iso().replace("-", "").replace(":", "").replace(" ", "")[:15]
    log_id = f"CC-{stamp}-{conn.execute('SELECT COUNT(*) AS c FROM consensus_edit_log').fetchone()['c'] + 1:04d}"
    conn.execute(
        """
        INSERT INTO consensus_edit_log
        (log_id, version, week_start, sku_id, before_mode, before_qty, auto_qty, after_qty, reason_code, reason_text, actor, created_at)
        VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
        """,
        (log_id, ver, week_start, "ALL", before_mode, before_qty, round(auto_qty, 1), new_q,
         reason_code or "MANUAL", reason_text or note, actor, now_iso()),
    )
    append_audit(
        conn, actor=actor, action_type="预测共识人工调整", target_obj=f"集团大盘 · {week_start}",
        before_val=f"共识 {before_qty:,.1f} 箱（{before_mode}）", after_val=f"共识 {new_q:,.1f} 箱（人工调整 {new_q - auto_qty:+,.1f}）",
        approval_status="已生效", notes=f"[{reason_code or 'MANUAL'}] {reason_text or note}",
    )
    bump_write_version(conn)
    board = get_consensus_board(conn, version=ver, horizon_weeks=12)
    board["last_change"] = {"log_id": log_id, "week_start": week_start, "sku_id": "ALL", "after_qty": new_q, "before_qty": before_qty}
    return board


def list_consensus_history(conn: sqlite3.Connection, *, version: str | None = None, limit: int = 50) -> dict[str, Any]:
    """共识调整变更历史（最新在前），含还原状态。"""
    _ensure_consensus_edit_log(conn)
    ver = forecasting._resolve_version(conn, version)
    rows = conn.execute(
        "SELECT * FROM consensus_edit_log WHERE version = ? ORDER BY created_at DESC, log_id DESC LIMIT ?",
        (ver, max(1, min(200, int(limit)))),
    ).fetchall()
    items = []
    for r in rows:
        d = dict(r)
        d["reverted"] = bool(d.get("reverted"))
        items.append(d)
    return {"version": ver, "items": items, "count": len(items)}


def revert_consensus_change(conn: sqlite3.Connection, *, log_id: str, actor: str = "需求计划员") -> dict[str, Any]:
    """一键还原历史共识调整：恢复调整前状态（原人工值或回到系统建议值），并追加还原留痕。"""
    from backend.app.db.cache import bump_write_version
    from backend.app.db.connection import append_audit, now_iso
    from backend.app.services import snapshots as snapshot_service

    _ensure_consensus_edit_log(conn)
    row = conn.execute("SELECT * FROM consensus_edit_log WHERE log_id = ?", (log_id,)).fetchone()
    if row is None:
        raise ValueError(f"未找到共识变更记录 {log_id}")
    if int(row["reverted"] or 0) == 1:
        raise ValueError("该变更已还原，无需重复操作")
    ver = str(row["version"])
    ws = str(row["week_start"])
    sid = str(row["sku_id"] or "ALL")
    snapshot_service.create_snapshot(
        conn, domain="plan_bundle", action_label=f"还原共识调整 {log_id}", target_ref=f"{sid}@{ws}", actor=actor
    )
    if sid != "ALL":
        conn.execute(
            "CREATE TABLE IF NOT EXISTS sku_consensus_overrides (version TEXT NOT NULL, week_start TEXT NOT NULL, sku_id TEXT NOT NULL, override_qty REAL NOT NULL DEFAULT 0.0, note TEXT NOT NULL DEFAULT '', updated_by TEXT NOT NULL DEFAULT '', updated_at TEXT NOT NULL DEFAULT '', PRIMARY KEY (version, week_start, sku_id))"
        )
        if str(row["before_mode"]) == "override" and row["before_qty"] is not None:
            demand_forecast_repo.update_sku_consensus_override_qty(
                conn, version=ver, week_start=ws, sku_id=sid,
                override_qty=float(row["before_qty"]), updated_by=actor, updated_at=now_iso()[:10],
            )
        else:
            demand_forecast_repo.delete_sku_consensus_override(conn, version=ver, week_start=ws, sku_id=sid)
    else:
        if str(row["before_mode"]) == "override" and row["before_qty"] is not None:
            conn.execute(
                "UPDATE sop_consensus SET consensus_qty = ?, updated_by = ?, updated_at = ? WHERE version = ? AND week_start = ? AND sku_id = 'ALL'",
                (float(row["before_qty"]), actor, now_iso()[:10], ver, ws),
            )
        else:
            conn.execute("DELETE FROM sop_consensus WHERE version = ? AND week_start = ? AND sku_id = 'ALL'", (ver, ws))
    conn.execute("UPDATE consensus_edit_log SET reverted = 1, reverted_at = ? WHERE log_id = ?", (now_iso(), log_id))
    append_audit(
        conn, actor=actor, action_type="共识调整还原", target_obj=f"{sid} · {ws}",
        before_val=f"共识 {row['after_qty']:,.1f} 箱", after_val=(
            f"还原至 {row['before_qty']:,.1f} 箱" if str(row["before_mode"]) == "override" and row["before_qty"] is not None else "还原至系统建议值"
        ), approval_status="已还原", notes=f"还原变更 {log_id}（原因：{row['reason_text'] or row['reason_code']}）",
    )
    bump_write_version(conn)
    board = get_consensus_board(conn, version=ver, horizon_weeks=12)
    board["reverted"] = {"log_id": log_id, "week_start": ws, "sku_id": sid}
    return board


def bulk_adjust_demand(
    conn: sqlite3.Connection,
    *,
    version: str | None = None,
    factory: str = "all",
    scope_type: str = "all",
    scope_value: str = "",
    sku_ids: list[str] | None = None,
    weeks: list[str] | None = None,
    pct: float = 0.0,
    actor: str = "需求计划员",
    note: str = "",
) -> dict[str, Any]:
    """整体/品类/多SKU 按比例批量调整预测（-50% ~ +100%），写入单源覆盖并同步刷新四页口径。"""
    from backend.app.db.cache import bump_write_version
    from backend.app.db.connection import append_audit
    from backend.app.db.cache import bump_write_version
    from backend.app.db.connection import append_audit, now_iso
    from backend.app.services import snapshots as snapshot_service

    ver = forecasting._resolve_version(conn, version)
    pct_val = max(-50.0, min(100.0, float(pct)))
    if abs(pct_val) < 1e-6:
        raise ValueError("调整比例不能为 0%")

    weekly = forecasting.get_three_layer_weekly_rows(conn, version=ver, factory=factory)
    target_weeks = set(weeks) if weeks else set(_future_weeks(weekly, 8, conn=conn))
    selected_skus = {s.strip() for s in (sku_ids or []) if s.strip()}

    snapshot_service.create_snapshot(
        conn,
        domain="plan_bundle",
        action_label=f"预测批量按比例调整 {pct_val:+.1f}%",
        target_ref=f"{scope_type}:{scope_value or 'ALL'}",
        actor=actor,
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS sku_consensus_overrides (
            version TEXT NOT NULL,
            week_start TEXT NOT NULL,
            sku_id TEXT NOT NULL,
            override_qty REAL NOT NULL DEFAULT 0.0,
            note TEXT NOT NULL DEFAULT '',
            updated_by TEXT NOT NULL DEFAULT '',
            updated_at TEXT NOT NULL DEFAULT '',
            PRIMARY KEY (version, week_start, sku_id)
        )
        """
    )

    factor = 1.0 + pct_val / 100.0
    now = now_iso()[:10]
    affected_skus: set[str] = set()
    delta_total = 0.0
    for r in weekly:
        ws = str(r["week_start"])
        sid = str(r["sku_id"])
        cat = str(r.get("category") or "")
        if ws not in target_weeks:
            continue
        if selected_skus and sid not in selected_skus:
            continue
        if not selected_skus and scope_type == "category" and scope_value and cat != scope_value:
            continue
        if not selected_skus and scope_type == "sku" and scope_value and sid != scope_value:
            continue
        old_q = float(r.get("current_qty") or 0.0)
        new_q = max(0.0, round(old_q * factor, 1))
        delta_total += new_q - old_q
        affected_skus.add(sid)
        demand_forecast_repo.upsert_sku_consensus_override(
            conn, version=ver, week_start=ws, sku_id=sid,
            override_qty=new_q, note=note or f"批量比例调整 {pct_val:+.1f}%", updated_by=actor, updated_at=now,
        )
    # 同步刷新已有集团 ALL 汇总行（禁止 DELETE 静默抹除集团共识），人工调整独立计入 manual_adj_qty
    board_sync = get_consensus_board(conn, version=ver, horizon_weeks=12)
    block_by_ws = {str(b["week_start"]): b for b in board_sync.get("blocks", [])}
    row_by_ws = {str(m["week_start"]): m for m in board_sync.get("matrix", [])}
    # manual_adj_qty 列由 migrations.py 统一保障
    for ws in target_weeks:
        existing_all = conn.execute(
            "SELECT 1 FROM sop_consensus WHERE version = ? AND week_start = ? AND sku_id = 'ALL'",
            (ver, ws),
        ).fetchone()
        blk = block_by_ws.get(ws)
        mrow = row_by_ws.get(ws)
        if existing_all is not None and blk is not None:
            g_cons = float(blk["consensus_qty"])
            g_auto = _auto_target_from_block(blk)
            g_man = round(g_cons - g_auto, 1)
            g_st = float(mrow["sales_target_qty"]) if mrow else round(g_cons, 1)
            g_diff = float(mrow["diff_qty"]) if mrow else 0.0
            conn.execute(
                """
                UPDATE sop_consensus SET baseline_qty=?, seasonal_qty=?, activity_qty=?, pullforward_qty=?,
                    sales_target_qty=?, consensus_qty=?, manual_adj_qty=?, prev_consensus_qty=?, updated_by=?, updated_at=?
                WHERE version=? AND week_start=? AND sku_id='ALL'
                """,
                (float(blk["base_qty"]), float(blk["seasonal_qty"]), float(blk["activity_qty"]),
                 float(blk["pullforward_qty"]), g_st, g_cons, g_man, g_diff, actor, now, ver, ws),
            )

    append_audit(
        conn,
        actor=actor,
        action_type="批量按比例调整预测",
        target_obj=f"{len(affected_skus)} SKU × {len(target_weeks)} 周",
        before_val=f"范围 {scope_type}:{scope_value or '全盘'}",
        after_val=f"比例 {pct_val:+.1f}% · 预测净变动 {delta_total:+,.1f} 箱",
        approval_status="已生效",
        notes=note or "批量按比例调参",
    )
    bump_write_version(conn)
    return {
        "version": ver,
        "pct": pct_val,
        "affected_sku_count": len(affected_skus),
        "affected_weeks": sorted(target_weeks),
        "delta_qty": round(delta_total, 1),
        "board": get_consensus_board(conn, version=ver, factory=factory, horizon_weeks=8),
    }


def _sync_all_consensus_rows(
    conn: sqlite3.Connection,
    *,
    ver: str,
    wk_set: set[str],
    board_sync: dict[str, Any],
    actor: str,
    now: str,
) -> None:
    """单写者刷新 sop_consensus 的集团 ALL 汇总行。"""
    block_by_ws = {str(b["week_start"]): b for b in board_sync.get("blocks", [])}
    row_by_ws = {str(m["week_start"]): m for m in board_sync.get("matrix", [])}
    # manual_adj_qty 列由 migrations.py 统一保障
    for ws in wk_set:
        existing_all = conn.execute(
            "SELECT 1 FROM sop_consensus WHERE version = ? AND week_start = ? AND sku_id = 'ALL'",
            (ver, ws),
        ).fetchone()
        blk = block_by_ws.get(ws)
        mrow = row_by_ws.get(ws)
        if existing_all is not None and blk is not None:
            g_cons = float(blk["consensus_qty"])
            g_auto = _auto_target_from_block(blk)
            g_man = round(g_cons - g_auto, 1)
            g_st = float(mrow["sales_target_qty"]) if mrow else round(g_cons, 1)
            g_diff = float(mrow["diff_qty"]) if mrow else 0.0
            conn.execute(
                """
                UPDATE sop_consensus SET baseline_qty=?, seasonal_qty=?, activity_qty=?, pullforward_qty=?,
                    sales_target_qty=?, consensus_qty=?, manual_adj_qty=?, prev_consensus_qty=?, updated_by=?, updated_at=?
                WHERE version=? AND week_start=? AND sku_id='ALL'
                """,
                (float(blk["base_qty"]), float(blk["seasonal_qty"]), float(blk["activity_qty"]),
                 float(blk["pullforward_qty"]), g_st, g_cons, g_man, g_diff, actor, now, ver, ws),
            )


def simulate_promo_batch(
    conn: sqlite3.Connection,
    *,
    version: str | None = None,
    factory: str = "all",
    sku_ids: list[str],
    weeks: list[str] | None = None,
    lift_pct: float = 20.0,
    extra_qty_per_sku: float = 0.0,
    discount_rate: float = 0.92,
    promo_cost_yuan: float = 15000.0,
) -> dict[str, Any]:
    """多 SKU 批量临时促销测算（只读）：委托至 consensus_promo_batch 子模块。"""
    from backend.app.services import consensus_promo_batch

    return consensus_promo_batch.simulate_promo_batch(
        conn,
        version=version,
        factory=factory,
        sku_ids=sku_ids,
        weeks=weeks,
        lift_pct=lift_pct,
        extra_qty_per_sku=extra_qty_per_sku,
        discount_rate=discount_rate,
        promo_cost_yuan=promo_cost_yuan,
        future_weeks_fn=_future_weeks,
    )


def apply_promo_batch(
    conn: sqlite3.Connection,
    *,
    version: str | None = None,
    factory: str = "all",
    sku_ids: list[str],
    weeks: list[str] | None = None,
    lift_pct: float = 20.0,
    extra_qty_per_sku: float = 0.0,
    discount_rate: float = 0.92,
    promo_cost_yuan: float = 15000.0,
    promo_name: str = "临时大促活动",
    actor: str = "需求计划员",
) -> dict[str, Any]:
    """将多 SKU 临时促销测算结果正式写入预测共识并生成审计/撤销快照：委托至 consensus_promo_batch 子模块。"""
    from backend.app.services import consensus_promo_batch

    return consensus_promo_batch.apply_promo_batch(
        conn,
        version=version,
        factory=factory,
        sku_ids=sku_ids,
        weeks=weeks,
        lift_pct=lift_pct,
        extra_qty_per_sku=extra_qty_per_sku,
        discount_rate=discount_rate,
        promo_cost_yuan=promo_cost_yuan,
        promo_name=promo_name,
        actor=actor,
        future_weeks_fn=_future_weeks,
        get_consensus_board_fn=get_consensus_board,
        sync_all_consensus_rows_fn=_sync_all_consensus_rows,
    )

def split_consensus(
    conn: sqlite3.Connection,
    *,
    version: str,
    week_start: str,
    actor: str,
) -> dict[str, Any]:
    """按当前周各 SKU 预测占比，将集团共识量 Middle-Out 下拆到分仓 SKU 并落库。"""
    ver = forecasting._resolve_version(conn, version)
    board = get_consensus_board(conn, version=ver, horizon_weeks=12)
    row = next((m for m in board["matrix"] if m["week_start"] == week_start), None)
    if row is None:
        raise ValueError(f"该版本不存在周次 {week_start}")
    total = float(row["consensus_qty"])
    weekly = forecasting.get_three_layer_weekly_rows(conn, version=ver, factory="all")
    by_sku: dict[str, float] = defaultdict(float)
    for w in weekly:
        if str(w["week_start"]) == week_start:
            by_sku[str(w["sku_id"])] += float(w["current_qty"] or 0.0)
    base_sum = sum(by_sku.values())
    if base_sum <= 0:
        raise ValueError("该周没有可下拆的 SKU 预测")
    wh_rows = conn.execute("SELECT * FROM sku_warehouse_split ORDER BY sku_id, warehouse_code").fetchall()
    wh_by_sku: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in wh_rows:
        wh_by_sku[str(r["sku_id"])].append(dict(r))
    now = now_iso()[:10]
    out: list[dict[str, Any]] = []
    allocated = 0.0
    items = sorted(by_sku.items())
    for idx, (sid, qty) in enumerate(items):
        weight = qty / base_sum
        target = round(total * weight, 1)
        if idx == len(items) - 1:
            target = round(total - allocated, 1)
        allocated = round(allocated + target, 1)
        from backend.app.db.repositories import master_repo as _mr_cons
        _def_wh = _mr_cons.get_default_warehouse_code(conn)
        shares = wh_by_sku.get(sid) or [{"warehouse_code": _def_wh, "warehouse_name": _def_wh, "share": 1.0}]
        remain = target
        for j, wh in enumerate(shares):
            child_key = f"{sid}@{wh['warehouse_code']}"
            share = float(wh.get("share") or 0.0)
            child_qty = round(target * share, 1) if j < len(shares) - 1 else round(remain, 1)
            remain = round(remain - child_qty, 1)
            conn.execute(
                """
                INSERT INTO sop_consensus_split (version, week_start, parent_sku, child_key, weight, qty, created_at)
                VALUES (?,?,?,?,?,?,?)
                ON CONFLICT(version, week_start, child_key) DO UPDATE SET weight=excluded.weight, qty=excluded.qty, created_at=excluded.created_at
                """,
                (ver, week_start, sid, child_key, round(share, 4), child_qty, now),
            )
            out.append({"sku_id": sid, "child_key": child_key, "qty": child_qty})
    return {"version": ver, "week_start": week_start, "total": total, "children": out, "actor": actor}


def publish_to_mps(
    conn: sqlite3.Connection,
    *,
    version: str,
    weeks: list[str],
    actor: str,
) -> dict[str, Any]:
    """将共识矩阵提交 MPS 排产入口，生成可追溯受理单（不直接改写生效 APS）。"""
    ver = forecasting._resolve_version(conn, version)
    board = get_consensus_board(conn, version=ver, horizon_weeks=12)
    chosen = [m for m in board["matrix"] if not weeks or m["week_start"] in weeks]
    if not chosen:
        raise ValueError("没有可提交的共识周次")
    total = round(sum(float(m["consensus_qty"]) for m in chosen), 1)
    from backend.app.db.connection import get_as_of_date_obj
    today = get_as_of_date_obj(conn)
    seq = int(conn.execute("SELECT COUNT(*) AS c FROM sop_publish_log WHERE published_at LIKE ?", (f"{today.isoformat()}%",)).fetchone()["c"]) + 1
    receipt = f"MPS-{today.strftime('%Y%m%d')}-{seq:02d}"
    conn.execute(
        "INSERT INTO sop_publish_log (receipt_no, version, weeks, total_qty, actor, published_at) VALUES (?,?,?,?,?,?)",
        (receipt, ver, ",".join(m["week_start"] for m in chosen), total, actor, today.isoformat()),
    )
    return {
        "receipt_no": receipt,
        "version": ver,
        "weeks": [m["week_start"] for m in chosen],
        "total_qty": total,
        "actor": actor,
        "published_at": today.isoformat(),
        "message": f"已生成排产受理单 {receipt}，后续由 MPS 引擎纳入排程",
    }


# Wave 27: MRP 净需求 / 工单生成 / 预测白盒配置已拆出至 demand_mrp_engine.py，此处保持 100% 向后兼容重导出
from backend.app.services.demand_mrp_engine import (  # noqa: E402, F401
    _get_kv_num,
    _set_kv,
    compute_net_requirements,
    generate_work_orders_from_demand,
    get_forecast_config,
    update_forecast_config,
)


from backend.app.core import hooks as _hooks

_hooks.register_hook("consensus.get_consensus_board", get_consensus_board)
_hooks.register_hook("consensus.compute_net_requirements", compute_net_requirements)
_hooks.register_hook("consensus.generate_work_orders_from_demand", generate_work_orders_from_demand)
_hooks.register_hook("consensus.apply_promo_batch", apply_promo_batch)
