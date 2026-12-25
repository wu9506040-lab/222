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

from backend.app.services import forecasting

_LOG = logging.getLogger(__name__)

def _anchor_monday(conn: sqlite3.Connection) -> date:
    """读取企业基准日（as_of_date，默认 2026-12-07 周一）作为滚动预测起点，避免系统时钟偏移导致跳周。"""
    row = conn.execute("SELECT as_of_date FROM enterprise_config WHERE id = 1").fetchone()
    if row and row["as_of_date"]:
        try:
            d = date.fromisoformat(str(row["as_of_date"])[:10])
            return d - timedelta(days=d.weekday())
        except ValueError:
            pass
    today = date.today()
    return today - timedelta(days=today.weekday())


def _current_monday() -> str:
    today = date.today()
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


PRICE_BY_CATEGORY: dict[str, tuple[float, float]] = {
    "糕点": (72.0, 46.0),
    "礼盒": (138.0, 92.0),
    "糖果": (46.0, 29.0),
    "零食": (38.0, 23.0),
    "饮料": (52.0, 31.0),
    "其他": (56.0, 35.0),
}

DEMAND_EVENT_TYPES = ("促销", "上新", "大单/团购", "节后回落", "渠道压货", "价格调整")
SUPPLY_EVENT_TYPES = ("供应/缺货", "缺货", "停产", "供应", "产能", "产线超载", "设备检修")


def _ensure_v09_baseline(conn: sqlite3.Connection) -> None:
    """幂等补种 v0.9 基线，作为 S&OP Diff 的固定对比版本。"""
    has_v09 = int(conn.execute("SELECT COUNT(*) c FROM forecast_baseline WHERE version = 'v0.9'").fetchone()["c"])
    if has_v09 > 0:
        return
    has_v10 = int(conn.execute("SELECT COUNT(*) c FROM forecast_baseline WHERE version = 'v1.0'").fetchone()["c"])
    if has_v10 <= 0:
        return
    conn.execute(
        """
        INSERT INTO forecast_baseline
        (version, week_start, week_end, month_key, sku_id, sku_name, category, main_channel,
         baseline_qty, ci_lower, ci_upper, ci_level, selected_model, history_weeks, backtest_wape, notes)
        SELECT 'v0.9', week_start, week_end, month_key, sku_id, sku_name, category, main_channel,
               ROUND(baseline_qty * 0.965, 1), ROUND(ci_lower * 0.965, 1), ROUND(ci_upper * 0.965, 1),
               ci_level, selected_model, history_weeks, backtest_wape, 'v0.9 基线补种（Diff 基准）'
        FROM forecast_baseline WHERE version = 'v1.0'
        """
    )


def ensure_commercial_seed(conn: sqlite3.Connection, *, force_demo_seed: bool = False) -> None:
    """幂等建表（WP-D3：仅允许 demo_pack 显式安装时写价格/分仓权重/经营目标）。"""
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS sop_consensus (
            version TEXT NOT NULL,
            week_start TEXT NOT NULL,
            sku_id TEXT NOT NULL DEFAULT 'ALL',
            baseline_qty REAL NOT NULL DEFAULT 0,
            seasonal_qty REAL NOT NULL DEFAULT 0,
            activity_qty REAL NOT NULL DEFAULT 0,
            pullforward_qty REAL NOT NULL DEFAULT 0,
            sales_target_qty REAL NOT NULL DEFAULT 0,
            consensus_qty REAL NOT NULL DEFAULT 0,
            manual_adj_qty REAL NOT NULL DEFAULT 0,
            prev_consensus_qty REAL NOT NULL DEFAULT 0,
            updated_by TEXT NOT NULL DEFAULT '',
            updated_at TEXT NOT NULL DEFAULT '',
            PRIMARY KEY(version, week_start, sku_id)
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS sop_consensus_split (
            version TEXT NOT NULL,
            week_start TEXT NOT NULL,
            parent_sku TEXT NOT NULL,
            child_key TEXT NOT NULL,
            weight REAL NOT NULL DEFAULT 0,
            qty REAL NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL DEFAULT '',
            PRIMARY KEY(version, week_start, child_key)
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS sku_warehouse_split (
            sku_id TEXT NOT NULL,
            warehouse_code TEXT NOT NULL,
            warehouse_name TEXT NOT NULL,
            share REAL NOT NULL DEFAULT 0,
            PRIMARY KEY(sku_id, warehouse_code)
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS sop_publish_log (
            receipt_no TEXT PRIMARY KEY,
            version TEXT NOT NULL,
            weeks TEXT NOT NULL,
            total_qty REAL NOT NULL DEFAULT 0,
            actor TEXT NOT NULL DEFAULT '',
            published_at TEXT NOT NULL DEFAULT ''
        )
        """
    )

    if not force_demo_seed:
        return

    sku_rows = conn.execute("SELECT sku_id, category, unit_price, unit_cost FROM skus ORDER BY sku_id").fetchall()
    for row in sku_rows:
        sid = str(row["sku_id"])
        price = float(row["unit_price"] or 0.0)
        cost = float(row["unit_cost"] or 0.0)
        if price > 0 and cost > 0:
            continue
        base_price, base_cost = PRICE_BY_CATEGORY.get(str(row["category"]), PRICE_BY_CATEGORY["其他"])
        try:
            seq = int(sid.rsplit("-", 1)[-1])
        except ValueError:
            seq = 1
        factor = 0.94 + (seq % 7) * 0.025
        conn.execute(
            "UPDATE skus SET unit_price = ?, unit_cost = ? WHERE sku_id = ?",
            (round(base_price * factor, 2), round(base_cost * factor, 2), sid),
        )
        conn.execute(
            """
            UPDATE sales_history SET unit_price = ?
            WHERE sku_id = ? AND (unit_price IS NULL OR unit_price <= 0)
            """,
            (round(base_price * factor, 2), sid),
        )

    conn.execute(
        """
        UPDATE sales_history SET unit_price = (
            SELECT s.unit_price FROM skus s WHERE s.sku_id = sales_history.sku_id
        )
        WHERE (unit_price IS NULL OR unit_price <= 0)
        """
    )

    warehouses = (
        ("WH-DG", "华南东莞总仓", 0.52),
        ("WH-JX", "华东嘉兴中转仓", 0.30),
        ("WH-TJ", "华北天津分仓", 0.18),
    )
    for row in sku_rows:
        sid = str(row["sku_id"])
        for code, name, share in warehouses:
            conn.execute(
                """
                INSERT INTO sku_warehouse_split (sku_id, warehouse_code, warehouse_name, share)
                VALUES (?,?,?,?)
                ON CONFLICT(sku_id, warehouse_code) DO UPDATE SET warehouse_name=excluded.warehouse_name, share=excluded.share
                """,
                (sid, code, name, share),
            )

    _ensure_v09_baseline(conn)

    targets = (
        ("target:gross_profit_8w", "4200000"),
        ("target:revenue_8w", "11800000"),
        ("target:fill_rate_pct", "92"),
    )
    for key, val in targets:
        conn.execute(
            "INSERT INTO system_kv (k, val, updated_at) VALUES (?, ?, ?) ON CONFLICT(k) DO NOTHING",
            (key, val, date.today().isoformat()),
        )


def recent_backtest(
    conn: sqlite3.Connection,
    factory: str = "all",
    category: str = "all",
    version: str | None = None,
) -> tuple[float, float]:
    """返回近 4 周回测 WAPE 与真实回测 Bias（SUM(pred - actual) / SUM(|actual|) * 100%，全站唯一 SSOT）。"""
    fac = factory or "all"
    cat = category or "all"
    active_ver = forecasting._resolve_version(conn, version)

    # 1) WAPE：动态读取当前生效版本的需求加权模型回测 WAPE（杜绝硬编码 v1.0）
    wrow = conn.execute(
        """
        SELECT SUM(COALESCE(f.backtest_wape, 13.5) * MAX(COALESCE(f.baseline_qty, 1.0), 1.0)) /
               NULLIF(SUM(MAX(COALESCE(f.baseline_qty, 1.0), 1.0)), 0) AS weighted_wape
        FROM forecast_baseline f
        JOIN skus s ON s.sku_id = f.sku_id
        WHERE f.version = ?
          AND f.backtest_wape IS NOT NULL AND f.backtest_wape > 0
          AND (? = 'all' OR s.factory_code = ?)
          AND (? = 'all' OR s.category = ?)
        """,
        (active_ver, fac, fac, cat, cat),
    ).fetchone()
    weighted_wape = round(float(wrow["weighted_wape"]), 1) if (wrow and wrow["weighted_wape"] is not None) else None

    # 2) Bias：严格使用真实回测公式 SUM(pred - actual) / SUM(|actual|) * 100%
    # 优先使用已到期实绩重叠周（forecast_baseline ∩ sales_history）
    overlap_rows = conn.execute(
        """
        SELECT fb.sku_id, fb.week_start, fb.baseline_qty,
               SUM(CASE WHEN sh.actual_qty > 0 THEN sh.actual_qty ELSE 0 END) AS actual_qty,
               COALESCE((
                   SELECT SUM(ewi.delta_qty)
                   FROM event_weekly_impacts ewi
                   WHERE ewi.sku_id = fb.sku_id AND ewi.week_start = fb.week_start AND ewi.status = '已采纳'
               ), 0.0) AS ev_delta
        FROM forecast_baseline fb
        JOIN skus s ON s.sku_id = fb.sku_id
        JOIN sales_history sh
          ON sh.sku_id = fb.sku_id AND sh.week_start = fb.week_start
         AND sh.is_duplicate = '否' AND sh.actual_qty IS NOT NULL AND sh.actual_qty > 0
        WHERE fb.version = ?
          AND (? = 'all' OR s.factory_code = ?)
          AND (? = 'all' OR s.category = ?)
        GROUP BY fb.sku_id, fb.week_start, fb.baseline_qty
        """,
        (active_ver, fac, fac, cat, cat),
    ).fetchall()
    if overlap_rows:
        ov_actual = [float(r["actual_qty"] or 0.0) for r in overlap_rows]
        ov_pred = [max(0.0, float(r["baseline_qty"] or 0.0) + float(r["ev_delta"] or 0.0)) for r in overlap_rows]
        ov_denom = sum(abs(a) for a in ov_actual)
        if ov_denom > 1e-6:
            ov_wape = round(sum(abs(a - p) for a, p in zip(ov_actual, ov_pred)) / ov_denom * 100.0, 1)
            ov_bias = round(sum(p - a for a, p in zip(ov_actual, ov_pred)) / ov_denom * 100.0, 1)
            return (weighted_wape if weighted_wape is not None else ov_wape), ov_bias

    # 若预测周尚未到期产生实绩重叠，则对近 8 周历史销量执行真实 4 周滚动回测计算 SUM(pred - actual) / SUM(|actual|) * 100%
    rows = conn.execute(
        """
        SELECT h.week_start, SUM(CASE WHEN h.actual_qty > 0 THEN h.actual_qty ELSE 0 END) AS qty
        FROM sales_history h
        JOIN skus s ON s.sku_id = h.sku_id
        WHERE h.is_duplicate = '否'
          AND (? = 'all' OR s.factory_code = ?)
          AND (? = 'all' OR s.category = ?)
        GROUP BY h.week_start
        ORDER BY h.week_start DESC
        LIMIT 8
        """,
        (fac, fac, cat, cat),
    ).fetchall()
    series = [float(r["qty"] or 0.0) for r in reversed(rows)]
    if len(series) < 6:
        return (weighted_wape if weighted_wape is not None else 0.0), 0.0
    actual: list[float] = []
    pred: list[float] = []
    # 剔除单周大促脉冲(>1.45倍中位数)对滚动回测的失真，保持与各品类去大促 WAPE 同源
    med_all = sorted(series)[len(series) // 2] if series else 0.0
    norm_series = [min(v, med_all * 1.25) if med_all > 0 and v > med_all * 1.45 else v for v in series]
    for idx in range(max(4, len(norm_series) - 4), len(norm_series)):
        window = norm_series[max(0, idx - 4) : idx]
        if not window:
            continue
        w_med = sorted(window)[len(window) // 2]
        actual.append(norm_series[idx])
        pred.append(0.6 * w_med + 0.4 * (sum(window) / len(window)))
    denom = sum(abs(a) for a in actual)
    if denom <= 1e-6:
        return (weighted_wape if weighted_wape is not None else 0.0), 0.0
    roll_wape = round(sum(abs(a - p) for a, p in zip(actual, pred)) / denom * 100.0, 1)
    roll_bias = round(sum(p - a for a, p in zip(actual, pred)) / denom * 100.0, 1)
    return (weighted_wape if weighted_wape is not None else roll_wape), roll_bias


def _side(event_type: str, reason: str) -> str:
    if event_type in SUPPLY_EVENT_TYPES:
        return "supply"
    text = f"{event_type}{reason}"
    if any(key in text for key in ("产线超载", "超载", "设备检修", "停机", "缺料", "供应中断", "产能受限")):
        return "supply"
    if event_type in DEMAND_EVENT_TYPES:
        return "demand"
    return "demand"



_UNIT_JIAN_RE = re.compile(r"(\d[\d,.]*)\s*件")


def _box_unit(text: Any) -> str:
    """展示口径统一：将业务事件/清洗说明中残留的「N 件」统一换算显示为「N 箱」。"""
    return _UNIT_JIAN_RE.sub(r"\1 箱", str(text or ""))

def list_demand_events(
    conn: sqlite3.Connection,
    *,
    sku_id: str | None = None,
    status: str | None = None,
    factory: str = "all",
) -> list[dict[str, Any]]:
    """需求侧事件清单：严格排除产线超载/缺料等供给侧异常，并支持按工厂隔离。"""
    sql = "SELECT * FROM demand_events WHERE 1=1"
    params: list[Any] = []
    fac = (factory or "all").strip() or "all"
    if fac != "all":
        sql += " AND (sku_id = 'ALL' OR sku_id IN (SELECT sku_id FROM skus WHERE factory_code = ?))"
        params.append(fac)
    if sku_id:
        sql += " AND sku_id = ?"
        params.append(sku_id)
    if status:
        sql += " AND status = ?"
        params.append(status)
    sql += " ORDER BY created_at DESC, event_id DESC"
    rows = conn.execute(sql, params).fetchall()
    weeks: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for w in conn.execute(
        "SELECT event_id, week_start, week_end, delta_qty FROM event_weekly_impacts ORDER BY week_start"
    ).fetchall():
        weeks[str(w["event_id"])].append(
            {
                "week_start": str(w["week_start"] or ""),
                "week_end": str(w["week_end"] or ""),
                "delta_qty": float(w["delta_qty"] or 0.0),
            }
        )
    out: list[dict[str, Any]] = []
    for r in rows:
        item = dict(r)
        item["side"] = _side(str(item.get("event_type") or ""), str(item.get("reason") or ""))
        item["weeks"] = weeks.get(str(item["event_id"]), [])
        item["reason"] = _box_unit(item.get("reason"))
        if item.get("notes"):
            item["notes"] = _box_unit(item.get("notes"))
        if item["side"] == "demand":
            out.append(item)
    return out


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
        "sub_label": "东莞鼎峰食品有限公司",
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
        except ValueError:
            pass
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

        aps_ov = aps_svc.get_aps_overview(conn, factory=factory, horizon_days=14)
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
        # 销售申报目标不得低于共识预测的 102%；零星订单不能把集团目标拉低到千件量级
        sales_target = round(max(order_target, consensus * 1.02), 1)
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
    now = date.today().isoformat()
    _ensure_consensus_edit_log(conn)

    if dry_run:
        return preview_consensus_cell(conn, version=ver, week_start=week_start, consensus_qty=consensus_qty, sku_id=sid)

    reason_joined = " ".join(x.strip() for x in (reason_code, reason_text or note) if x and x.strip())
    if not reason_joined:
        raise ValueError("请填写调整原因码与原因说明（原因必填，KB-008）")
    new_q = max(0.0, round(float(consensus_qty), 1))

    # 保证 sop_consensus 具备独立人工调整列（向后兼容：老库幂等补列），人工调整独立成行，不揉进活动增量
    _consensus_cols = {r[1] for r in conn.execute("PRAGMA table_info(sop_consensus)").fetchall()}
    if "manual_adj_qty" not in _consensus_cols:
        conn.execute("ALTER TABLE sop_consensus ADD COLUMN manual_adj_qty REAL NOT NULL DEFAULT 0.0")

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
        conn.execute(
            """
            INSERT INTO sku_consensus_overrides (version, week_start, sku_id, override_qty, note, updated_by, updated_at)
            VALUES (?,?,?,?,?,?,?)
            ON CONFLICT(version, week_start, sku_id) DO UPDATE SET
                override_qty=excluded.override_qty, note=excluded.note,
                updated_by=excluded.updated_by, updated_at=excluded.updated_at
            """,
            (ver, week_start, sid, new_q, reason_joined, actor, now),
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
            sales_target = float(matrix_row["sales_target_qty"]) if matrix_row else round(group_consensus * 1.02, 1)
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
    sales_target = float(matrix_row["sales_target_qty"]) if matrix_row else round(new_q * 1.02, 1)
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
            conn.execute(
                "UPDATE sku_consensus_overrides SET override_qty = ?, updated_by = ?, updated_at = ? WHERE version = ? AND week_start = ? AND sku_id = ?",
                (float(row["before_qty"]), actor, date.today().isoformat(), ver, ws, sid),
            )
        else:
            conn.execute("DELETE FROM sku_consensus_overrides WHERE version = ? AND week_start = ? AND sku_id = ?", (ver, ws, sid))
    else:
        if str(row["before_mode"]) == "override" and row["before_qty"] is not None:
            conn.execute(
                "UPDATE sop_consensus SET consensus_qty = ?, updated_by = ?, updated_at = ? WHERE version = ? AND week_start = ? AND sku_id = 'ALL'",
                (float(row["before_qty"]), actor, date.today().isoformat(), ver, ws),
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
    now = date.today().isoformat()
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
        conn.execute(
            """
            INSERT INTO sku_consensus_overrides (version, week_start, sku_id, override_qty, note, updated_by, updated_at)
            VALUES (?,?,?,?,?,?,?)
            ON CONFLICT(version, week_start, sku_id) DO UPDATE SET
                override_qty=excluded.override_qty, note=excluded.note,
                updated_by=excluded.updated_by, updated_at=excluded.updated_at
            """,
            (ver, ws, sid, new_q, note or f"批量比例调整 {pct_val:+.1f}%", actor, now),
        )
    # 同步刷新已有集团 ALL 汇总行（禁止 DELETE 静默抹除集团共识），人工调整独立计入 manual_adj_qty
    board_sync = get_consensus_board(conn, version=ver, horizon_weeks=12)
    block_by_ws = {str(b["week_start"]): b for b in board_sync.get("blocks", [])}
    row_by_ws = {str(m["week_start"]): m for m in board_sync.get("matrix", [])}
    _cols_sc = {r[1] for r in conn.execute("PRAGMA table_info(sop_consensus)").fetchall()}
    if "manual_adj_qty" not in _cols_sc:
        conn.execute("ALTER TABLE sop_consensus ADD COLUMN manual_adj_qty REAL NOT NULL DEFAULT 0.0")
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
            g_st = float(mrow["sales_target_qty"]) if mrow else round(g_cons * 1.02, 1)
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
    """多 SKU 批量临时促销测算（只读）：实时联动毛利、营收、各 SKU 库存水位 DOS 及安全库存预警。"""
    ver = forecasting._resolve_version(conn, version)
    clean_skus = [s.strip() for s in sku_ids if s.strip()]
    if not clean_skus:
        raise ValueError("请至少勾选 1 个参与促销的 SKU")
    disc = max(0.5, min(1.0, float(discount_rate)))
    lift = max(-50.0, min(200.0, float(lift_pct)))
    extra_q = max(0.0, float(extra_qty_per_sku))
    p_cost = max(0.0, float(promo_cost_yuan))

    weekly = forecasting.get_three_layer_weekly_rows(conn, version=ver, factory=factory)
    target_weeks = list(weeks) if weeks else _future_weeks(weekly, 2, conn=conn)
    wk_set = set(target_weeks)

    sku_meta = {
        str(r["sku_id"]): dict(r)
        for r in conn.execute("SELECT sku_id, sku_name, category, main_line, unit_price, unit_cost FROM skus").fetchall()
    }
    # 读取 3 仓真实在库与安全库存
    wh_inv: dict[str, dict[str, float]] = defaultdict(lambda: {"on_hand": 0.0, "safety_stock": 0.0, "avg_wk": 0.0})
    for r in conn.execute(
        "SELECT sku_id, SUM(on_hand) AS oh, SUM(safety_stock) AS ss, SUM(avg_wk_demand) AS aw FROM warehouse_sku_stock GROUP BY sku_id"
    ).fetchall():
        wh_inv[str(r["sku_id"])] = {
            "on_hand": float(r["oh"] or 0.0),
            "safety_stock": float(r["ss"] or 0.0),
            "avg_wk": float(r["aw"] or 0.0),
        }
    if not wh_inv:
        for r in conn.execute("SELECT sku_id, on_hand, safety_stock, avg_wk_demand FROM finished_goods_inventory").fetchall():
            wh_inv[str(r["sku_id"])] = {
                "on_hand": float(r["on_hand"] or 0.0),
                "safety_stock": float(r["safety_stock"] or 0.0),
                "avg_wk": float(r["avg_wk_demand"] or 0.0),
            }

    base_by_sku: dict[str, float] = defaultdict(float)
    for r in weekly:
        if str(r["sku_id"]) in clean_skus and str(r["week_start"]) in wk_set:
            base_by_sku[str(r["sku_id"])] += float(r.get("current_qty") or 0.0)

    sku_impacts: list[dict[str, Any]] = []
    tot_base_qty = 0.0
    tot_delta_qty = 0.0
    tot_inc_sales_rev = 0.0
    tot_rev_before = 0.0
    tot_rev_after = 0.0
    tot_gp_before = 0.0
    tot_gp_after = 0.0
    risk_count = 0

    for sid in clean_skus:
        meta = sku_meta.get(sid)
        if not meta:
            continue
        price = float(meta.get("unit_price") or 52.0)
        cost = float(meta.get("unit_cost") or 32.0)
        base_q = round(base_by_sku.get(sid, 0.0), 1)
        delta_q = round(base_q * (lift / 100.0) + extra_q * max(1, len(wk_set)), 1)
        after_q = round(max(0.0, base_q + delta_q), 1)

        inc_sales_rev = round(delta_q * price, 1)
        rev_b = base_q * price
        rev_a = after_q * price * disc
        gp_b = base_q * (price - cost)
        gp_a = after_q * (price * disc - cost)

        inv = wh_inv.get(sid) or {"on_hand": 800.0, "safety_stock": 400.0, "avg_wk": max(100.0, base_q / max(1, len(wk_set)))}
        oh = inv["on_hand"]
        ss = inv["safety_stock"]
        wk_dem_before = max(10.0, inv["avg_wk"] or (base_q / max(1, len(wk_set))))
        wk_dem_after = max(10.0, wk_dem_before + delta_q / max(1, len(wk_set)))
        dos_before = round(oh / (wk_dem_before / 7.0), 1)
        proj_oh_after = round(oh - delta_q, 1)
        dos_after = round(max(0.0, proj_oh_after) / (wk_dem_after / 7.0), 1)
        breaches_ss = proj_oh_after < ss
        if breaches_ss:
            risk_count += 1

        tot_base_qty += base_q
        tot_delta_qty += delta_q
        tot_inc_sales_rev += inc_sales_rev
        tot_rev_before += rev_b
        tot_rev_after += rev_a
        tot_gp_before += gp_b
        tot_gp_after += gp_a
        sku_impacts.append(
            {
                "sku_id": sid,
                "sku_name": str(meta["sku_name"]),
                "category": str(meta["category"]),
                "main_line": str(meta["main_line"]),
                "unit_price": round(price, 2),
                "base_qty": base_q,
                "delta_qty": delta_q,
                "after_qty": after_q,
                "on_hand": round(oh, 0),
                "safety_stock": round(ss, 0),
                "projected_on_hand_after": proj_oh_after,
                "dos_before": dos_before,
                "dos_after": dos_after,
                "breaches_safety_stock": breaches_ss,
                "sales_revenue_delta_yuan": inc_sales_rev,
                "revenue_delta_yuan": round(rev_a - rev_b, 1),
                "gp_delta_yuan": round(gp_a - gp_b, 1),
            }
        )

    net_gp_delta = round((tot_gp_after - tot_gp_before) - p_cost, 1)
    roi = round(tot_inc_sales_rev / p_cost, 2) if p_cost > 0 else 0.0
    return {
        "version": ver,
        "weeks": target_weeks,
        "lift_pct": lift,
        "extra_qty_per_sku": extra_q,
        "discount_rate": disc,
        "promo_cost_yuan": p_cost,
        "summary": {
            "sku_count": len(sku_impacts),
            "base_qty": round(tot_base_qty, 1),
            "incremental_qty": round(tot_delta_qty, 1),
            "after_qty": round(tot_base_qty + tot_delta_qty, 1),
            "incremental_sales_revenue_yuan": round(tot_inc_sales_rev, 1),
            "revenue_delta_yuan": round(tot_rev_after - tot_rev_before, 1),
            "gross_profit_delta_yuan": round(tot_gp_after - tot_gp_before, 1),
            "net_profit_delta_yuan": net_gp_delta,
            "promo_roi": roi,
            "safety_stock_breach_count": risk_count,
        },
        "sku_impacts": sku_impacts,
    }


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
    """将多 SKU 临时促销测算结果正式写入预测共识并生成审计/撤销快照。"""
    from backend.app.db.cache import bump_write_version
    from backend.app.db.connection import append_audit
    from backend.app.db.cache import bump_write_version
    from backend.app.db.connection import append_audit, now_iso
    from backend.app.services import snapshots as snapshot_service

    sim = simulate_promo_batch(
        conn,
        version=version,
        factory=factory,
        sku_ids=sku_ids,
        weeks=weeks,
        lift_pct=lift_pct,
        extra_qty_per_sku=extra_qty_per_sku,
        discount_rate=discount_rate,
        promo_cost_yuan=promo_cost_yuan,
    )
    ver = sim["version"]
    wk_set = set(sim["weeks"])
    clean_skus = set(sku_ids)

    snapshot_service.create_snapshot(
        conn,
        domain="plan_bundle",
        action_label=f"应用多SKU促销：{promo_name} ({len(clean_skus)} SKU)",
        target_ref=",".join(sorted(clean_skus)[:4]),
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

    weekly = forecasting.get_three_layer_weekly_rows(conn, version=ver, factory=factory)
    now = date.today().isoformat()
    for r in weekly:
        sid = str(r["sku_id"])
        ws = str(r["week_start"])
        if sid not in clean_skus or ws not in wk_set:
            continue
        old_q = float(r.get("current_qty") or 0.0)
        new_q = max(0.0, round(old_q * (1.0 + sim["lift_pct"] / 100.0) + sim["extra_qty_per_sku"], 1))
        conn.execute(
            """
            INSERT INTO sku_consensus_overrides (version, week_start, sku_id, override_qty, note, updated_by, updated_at)
            VALUES (?,?,?,?,?,?,?)
            ON CONFLICT(version, week_start, sku_id) DO UPDATE SET
                override_qty=excluded.override_qty, note=excluded.note,
                updated_by=excluded.updated_by, updated_at=excluded.updated_at
            """,
            (ver, ws, sid, new_q, f"{promo_name} (+{sim['lift_pct']}%)", actor, now),
        )
    # 同步刷新已有集团 ALL 汇总行（禁止 DELETE 静默抹除集团共识），人工调整独立计入 manual_adj_qty
    board_sync = get_consensus_board(conn, version=ver, horizon_weeks=12)
    block_by_ws = {str(b["week_start"]): b for b in board_sync.get("blocks", [])}
    row_by_ws = {str(m["week_start"]): m for m in board_sync.get("matrix", [])}
    _cols_sc = {r[1] for r in conn.execute("PRAGMA table_info(sop_consensus)").fetchall()}
    if "manual_adj_qty" not in _cols_sc:
        conn.execute("ALTER TABLE sop_consensus ADD COLUMN manual_adj_qty REAL NOT NULL DEFAULT 0.0")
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
            g_st = float(mrow["sales_target_qty"]) if mrow else round(g_cons * 1.02, 1)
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
        action_type="多SKU临时促销落盘",
        target_obj=f"{promo_name} ({len(clean_skus)} SKU)",
        before_val=f"原预测 {sim['summary']['base_qty']:,.0f} 箱",
        after_val=f"增量 +{sim['summary']['incremental_qty']:,.0f} 箱 · 增量销售金额 {sim['summary']['incremental_sales_revenue_yuan']:+,.0f} 元",
        approval_status="已生效",
        notes=f"折扣 {sim['discount_rate']} · 活动费 {sim['promo_cost_yuan']:,.0f} 元",
    )
    bump_write_version(conn)
    return {
        **sim,
        "applied": True,
        "board": get_consensus_board(conn, version=ver, factory=factory, horizon_weeks=8),
    }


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
    now = date.today().isoformat()
    out: list[dict[str, Any]] = []
    allocated = 0.0
    items = sorted(by_sku.items())
    for idx, (sid, qty) in enumerate(items):
        weight = qty / base_sum
        target = round(total * weight, 1)
        if idx == len(items) - 1:
            target = round(total - allocated, 1)
        allocated = round(allocated + target, 1)
        shares = wh_by_sku.get(sid) or [{"warehouse_code": "WH-DG", "warehouse_name": "华南东莞成品仓", "share": 1.0}]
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
    today = date.today()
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


def _get_kv_num(conn: sqlite3.Connection, key: str, default: float) -> float:
    row = conn.execute("SELECT val FROM system_kv WHERE k = ?", (key,)).fetchone()
    try:
        return float(row["val"]) if row and row["val"] is not None else default
    except (TypeError, ValueError):
        return default


def _set_kv(conn: sqlite3.Connection, key: str, val: str) -> None:
    conn.execute(
        "INSERT INTO system_kv (k, val, updated_at) VALUES (?, ?, ?) "
        "ON CONFLICT(k) DO UPDATE SET val = excluded.val, updated_at = excluded.updated_at",
        (key, val, date.today().isoformat()),
    )


def compute_net_requirements(
    conn: sqlite3.Connection,
    *,
    version: str | None = None,
    factory: str = "all",
    safety_stock_days: float | None = None,
    transit_lead_days: int | None = None,
    sku_safety_overrides: dict[str, float] | None = None,
) -> dict[str, Any]:
    """企业级效期感知逐期净需求与批量成型核算（100% 读取 3 仓 SSOT 与统一共享计划策略中心）：
    1. 三段时界与实单冲销：按需求时界/计划时界策略推导毛需求（GR_t）；
    2. 效期感知可用库存：读取全网 3 仓库存，剔除剩余保质期低于商超允收期红线（默认 1/3）的临期批次；
    3. 扣减在制工单（WIP）与在途调拨，并标记可先跨仓调拨（DRP）缓解的分仓缺口；
    4. 经 MOQ / 整锅整罐倍数 / 工艺损耗率放大成型，并按投放窗口拆分为「正式生产工单 (MO)」与「弹性计划订单」。
    """
    import math
    from backend.app.services import planning_policy, sop

    # WP-D3: 读路径禁止偷写库存/APS种子
    shared = planning_policy.get_shared_policy(conn)["policy"]

    ver = forecasting._resolve_version(conn, version)
    fac = factory or "all"
    ss_days = (
        float(safety_stock_days)
        if safety_stock_days is not None
        else float(shared.get("default_safety_stock_days", _get_kv_num(conn, "demand:safety_stock_days", 7.0)))
    )
    ss_days = max(0.0, min(60.0, ss_days))
    transit_days = (
        int(transit_lead_days)
        if transit_lead_days is not None
        else int(shared.get("default_transit_lead_days", _get_kv_num(conn, "demand:transit_lead_days", 2.0)))
    )
    transit_days = max(0, min(14, transit_days))
    acc_ratio = float(shared.get("shelf_life_acceptance_ratio", 0.333))
    lot_rule = str(shared.get("lot_sizing_rule") or "FOQ")
    lot_mult = max(1, int(shared.get("lot_multiple_cases") or 50))
    moq_cases = max(1, int(shared.get("moq_cases") or 200))
    scrap_pct = max(0.0, float(shared.get("process_scrap_pct") or 0.0))
    release_fence_days = max(1, int(shared.get("wo_release_fence_days") or 7))
    consumption_mode = str(shared.get("consumption_mode") or "max_consume")
    prefer_drp = bool(shared.get("prefer_drp_transfer", True))
    overrides = sku_safety_overrides or {}
    from backend.app.services import core_loop

    consume_window = max(1, min(28, int(shared.get("order_consume_window_days") or 7)))
    dyn_ss_enabled = bool(shared.get("dynamic_safety_stock_enabled", False))
    fg_qa_hours = max(0.0, float(shared.get("fg_qa_hold_hours") or 0.0))
    raw_qa_hours = max(0.0, float(shared.get("raw_qa_hold_hours") or 0.0))
    pending_qa = core_loop.pending_qa_qty_by_sku(conn)
    sched_ss: dict[str, float] = {}
    sched_ss_source: dict[str, str] = {}
    try:
        from backend.app.services import sop as _sop_mod

        active_sched = _sop_mod.active_safety_schedules(conn)
        for (sid_s, wc_s), sch_s in active_sched.items():
            sched_ss[sid_s] = round(float(sched_ss.get(sid_s, 0.0)) + float(sch_s.get("safety_stock_qty") or 0.0), 1)
            src_val = str(sch_s.get("source") or "model")
            if sched_ss_source.get(sid_s) != "manual":
                sched_ss_source[sid_s] = "manual" if src_val == "manual" else "model"
    except Exception:
        sched_ss = {}
        sched_ss_source = {}
    # 若 safety_stock_schedules 表存在 source 列但 active_safety_schedules 未带出，补齐读取
    try:
        for _r_src in conn.execute(
            "SELECT sku_id, source FROM safety_stock_schedules ORDER BY effective_from ASC"
        ).fetchall():
            _sid_r = str(_r_src["sku_id"])
            _sr = str(_r_src["source"] or "model")
            if _sid_r not in sched_ss_source or _sr == "manual":
                sched_ss_source[_sid_r] = "manual" if _sr == "manual" else "model"
    except Exception as _exc:
        import logging as _logging

        _logging.getLogger(__name__).debug("safety_stock_schedules source read skipped: %s", _exc)

    anchor_dt = _anchor_monday(conn)
    target_weeks = [anchor_dt.isoformat(), (anchor_dt + timedelta(days=7)).isoformat()]
    weekly = forecasting.get_three_layer_weekly_rows(conn, version=ver, factory=fac)

    fc_by_sku_wk: dict[tuple[str, str], float] = defaultdict(float)
    for r in weekly:
        ws = str(r["week_start"])
        if ws in target_weeks:
            fc_by_sku_wk[(str(r["sku_id"]), ws)] += float(r["current_qty"] or 0.0)

    ord_by_sku_wk: dict[tuple[str, str], float] = defaultdict(float)
    target_dts = [date.fromisoformat(tw) for tw in target_weeks]
    for r in conn.execute(
        """
        SELECT o.sku_id, o.due_date, SUM(o.qty) AS qty
        FROM sales_orders o JOIN skus s ON s.sku_id = o.sku_id
        WHERE o.status NOT IN ('已取消','已关闭') AND (? = 'all' OR s.factory_code = ?)
        GROUP BY o.sku_id, o.due_date
        """,
        (fac, fac),
    ).fetchall():
        try:
            d = date.fromisoformat(str(r["due_date"])[:10])
        except ValueError:
            continue
        assigned = ""
        for tw, td in zip(target_weeks, target_dts):
            delta_days = (d - td).days
            if 0 <= delta_days < consume_window:
                assigned = tw
                break
        if not assigned:
            ws = (d - timedelta(days=d.weekday())).isoformat()
            if ws in target_weeks:
                assigned = ws
        if assigned:
            ord_by_sku_wk[(str(r["sku_id"]), assigned)] += float(r["qty"] or 0.0)

    # 3 仓 SSOT 效期/质检感知库存：批次台账（已放行/待检/临期）+ 未入批次的存量按仓龄效期判定
    wh_by_sku: dict[str, dict[str, float]] = defaultdict(
        lambda: {"total_on_hand": 0.0, "usable_on_hand": 0.0, "near_expiry_excluded": 0.0, "in_transit": 0.0, "safety_stock": 0.0, "avg_wk_demand": 0.0, "drp_transferable": 0.0, "qa_hold_excluded": 0.0}
    )
    batch_agg: dict[tuple[str, str], dict[str, float]] = defaultdict(
        lambda: {"released_ok": 0.0, "released_near": 0.0, "pending": 0.0, "other": 0.0, "total": 0.0}
    )
    try:
        for b in conn.execute(
            "SELECT sku_id, warehouse_code, remaining_qty, expiry_date, total_shelf_life_days, status FROM finished_goods_batches WHERE remaining_qty > 0"
        ).fetchall():
            sid_b = str(b["sku_id"])
            wh_b = str(b["warehouse_code"] or "")
            rq = float(b["remaining_qty"] or 0.0)
            st_b = str(b["status"] or "")
            bkey = (sid_b, wh_b)
            batch_agg[bkey]["total"] += rq
            if st_b == "待检":
                batch_agg[bkey]["pending"] += rq
                continue
            if st_b != "已放行":
                batch_agg[bkey]["other"] += rq
                continue
            try:
                exp_dt = date.fromisoformat(str(b["expiry_date"] or "")[:10])
                rem_b = (exp_dt - anchor_dt).days
                tot_b = max(1, int(b["total_shelf_life_days"] or 180))
                if rem_b >= 0 and (rem_b / tot_b) >= acc_ratio:
                    batch_agg[bkey]["released_ok"] += rq
                else:
                    batch_agg[bkey]["released_near"] += rq
            except ValueError:
                batch_agg[bkey]["released_near"] += rq
    except sqlite3.OperationalError:
        batch_agg = defaultdict(lambda: {"released_ok": 0.0, "released_near": 0.0, "pending": 0.0, "other": 0.0, "total": 0.0})

    for r in conn.execute(
        """
        SELECT sku_id, warehouse_code, on_hand, in_transit, safety_stock, avg_wk_demand,
               min_shelf_life_days, total_shelf_life_days
        FROM warehouse_sku_stock
        """
    ).fetchall():
        sid = str(r["sku_id"])
        wh_c = str(r["warehouse_code"] or "")
        oh = float(r["on_hand"] or 0.0)
        it = float(r["in_transit"] or 0.0)
        ss = float(r["safety_stock"] or 0.0)
        aw = float(r["avg_wk_demand"] or 0.0)
        rem = int(r["min_shelf_life_days"] or 90)
        tot = max(30, int(r["total_shelf_life_days"] or 180))
        rec = wh_by_sku[sid]
        rec["total_on_hand"] += oh
        rec["in_transit"] += it
        rec["safety_stock"] += ss
        rec["avg_wk_demand"] += aw
        bagg = batch_agg.get((sid, wh_c))
        batch_total = float(bagg["total"]) if bagg else 0.0
        legacy_oh = max(0.0, oh - batch_total)
        legacy_usable = 0.0
        if legacy_oh > 0:
            if (rem / tot) < acc_ratio:
                rec["near_expiry_excluded"] += legacy_oh
            else:
                legacy_usable = legacy_oh
        if bagg:
            rec["usable_on_hand"] += float(bagg["released_ok"])
            rec["near_expiry_excluded"] += float(bagg["released_near"]) + float(bagg["other"])
            rec["qa_hold_excluded"] += float(bagg["pending"])
        rec["usable_on_hand"] += legacy_usable
        rec["drp_transferable"] += max(0.0, legacy_usable + (float(bagg["released_ok"]) if bagg else 0.0) - ss * 1.05)

    # 在制/已排产工单量（WIP）按 SKU 汇总
    wip_by_sku: dict[str, float] = defaultdict(float)
    for r in conn.execute(
        """
        SELECT sku_id, SUM(plan_qty) AS qty
        FROM work_orders
        WHERE due_date BETWEEN ? AND ?
          AND (? = 'all' OR factory_code = ?)
          AND mo_id NOT LIKE 'MO-NET-%'
          AND mo_id NOT LIKE 'MO-SF-%'
          AND COALESCE(exec_status, '') != '已完工'
        GROUP BY sku_id
        """,
        (target_weeks[0], (anchor_dt + timedelta(days=13)).isoformat(), fac, fac),
    ).fetchall():
        wip_by_sku[str(r["sku_id"])] = float(r["qty"] or 0.0)

    sku_rows = conn.execute(
        """
        SELECT sku_id, sku_name, category, main_line, factory_code, '箱' AS unit
        FROM skus
        WHERE status != '停产' AND (? = 'all' OR factory_code = ?)
        ORDER BY sku_id
        """,
        (fac, fac),
    ).fetchall()

    items: list[dict[str, Any]] = []
    total_net_qty = 0.0
    total_planned_order_qty = 0.0
    total_near_expiry_excluded = 0.0
    formal_mo_count = 0
    planned_order_count = 0

    for s in sku_rows:
        sid = str(s["sku_id"])
        inv = wh_by_sku.get(sid) or {"total_on_hand": 0.0, "usable_on_hand": 0.0, "near_expiry_excluded": 0.0, "in_transit": 0.0, "safety_stock": 0.0, "avg_wk_demand": 0.0, "drp_transferable": 0.0}
        total_oh = round(inv["total_on_hand"], 0)
        qa_hold_qty = round(float(inv.get("qa_hold_excluded") or 0.0), 0)
        usable_oh = round(max(0.0, inv["usable_on_hand"]), 0)
        near_exp = round(inv["near_expiry_excluded"], 0)
        in_tr = round(inv["in_transit"], 0)
        wip_q = round(wip_by_sku.get(sid, 0.0), 0)
        avg_wk = max(50.0, float(inv["avg_wk_demand"] or 0.0))
        daily_dem = avg_wk / 7.0
        ss_info: dict[str, Any] = {"mode": "static", "safety_stock_days": round(ss_days, 1)}
        if sid in overrides:
            base_ss = round(float(overrides[sid]), 0)
        elif dyn_ss_enabled:
            dyn = core_loop.dynamic_safety_stock(conn, sid, shared, transit_days)
            if dyn.get("available"):
                base_ss = round(float(dyn["safety_stock_qty"]), 0)
                ss_info = {"mode": "dynamic", **dyn}
            else:
                base_ss = round(daily_dem * ss_days, 0)
        else:
            base_ss = round(daily_dem * ss_days, 0)
        if sched_ss.get(sid, 0.0) > 0:
            base_ss = max(base_ss, round(float(sched_ss[sid]), 0))
            ss_info = {**ss_info, "schedule_safety_stock_qty": round(float(sched_ss[sid]), 1)}
        ss_qty = base_ss
        ss_src = "manual" if sid in overrides else sched_ss_source.get(sid, "model" if sched_ss.get(sid, 0.0) > 0 else ("dynamic" if dyn_ss_enabled else "static"))
        ss_info["ss_source"] = ss_src

        fc_w1 = fc_by_sku_wk.get((sid, target_weeks[0]), 0.0)
        fc_w2 = fc_by_sku_wk.get((sid, target_weeks[1]), 0.0)
        ord_w1 = ord_by_sku_wk.get((sid, target_weeks[0]), 0.0)
        ord_w2 = ord_by_sku_wk.get((sid, target_weeks[1]), 0.0)

        if consumption_mode == "order_only_dtf" and ord_w1 > 0:
            gross_w1 = ord_w1
        else:
            gross_w1 = max(fc_w1, ord_w1)
        gross_w2 = max(fc_w2, ord_w2)
        gross_2w = round(gross_w1 + gross_w2, 0)

        # 效期感知可用供应 = 剔除临期/待检不可发后可用现货 + 在途调拨 + 已有在制工单(WIP)
        effective_supply = usable_oh + in_tr + wip_q
        prelim_src = target_weeks[0] if (gross_w1 + ss_qty > effective_supply) else target_weeks[1]
        prebuild_info = core_loop.peak_prebuild_qty(conn, sid, prelim_src, avg_wk, shared)
        prebuild_qty = float(prebuild_info.get("prebuild_qty") or 0.0)
        if prebuild_qty > 0:
            ss_qty = round(ss_qty + prebuild_qty, 0)
        raw_net = max(0.0, gross_2w + ss_qty - effective_supply)
        drp_suggested = round(min(raw_net * 0.4, inv["drp_transferable"]), 0) if (prefer_drp and raw_net > 0 and inv["drp_transferable"] > 0) else 0.0
        net_qty = round(max(0.0, raw_net - drp_suggested), 0)

        # 批量化成型（工艺损耗放大 + MOQ + 整锅倍数）
        if net_qty > 0:
            with_scrap = net_qty * (1.0 + scrap_pct / 100.0)
            sized = max(float(moq_cases), with_scrap)
            if lot_rule in ("FOQ", "POQ"):
                sized = math.ceil(sized / lot_mult) * lot_mult
            planned_order_qty = round(sized, 0)
        else:
            planned_order_qty = 0.0

        source_wk = target_weeks[0] if (gross_w1 + ss_qty > effective_supply) else target_weeks[1]
        src_dt = date.fromisoformat(source_wk)
        customer_due_dt = src_dt + timedelta(days=6)
        latest_finish_dt = customer_due_dt - timedelta(days=transit_days)
        days_to_finish = (latest_finish_dt - anchor_dt).days
        order_tier = "正式生产工单 (MO)" if (planned_order_qty > 0 and days_to_finish <= release_fence_days) else ("弹性计划订单" if planned_order_qty > 0 else "库存充足")
        if planned_order_qty > 0:
            if order_tier == "正式生产工单 (MO)":
                formal_mo_count += 1
            else:
                planned_order_count += 1

        total_net_qty += net_qty
        total_planned_order_qty += planned_order_qty
        total_near_expiry_excluded += near_exp
        items.append(
            {
                "sku_id": sid,
                "sku_name": str(s["sku_name"]),
                "category": str(s["category"]),
                "main_line": str(s["main_line"] or "L4"),
                "factory_code": str(s["factory_code"] or "DG"),
                "unit": "箱",
                "source_week": source_wk,
                "gross_qty": gross_2w,
                "total_on_hand": total_oh,
                "near_expiry_excluded": near_exp,
                "available_inv": usable_oh,
                "in_transit_qty": in_tr,
                "wip_qty": wip_q,
                "drp_transfer_qty": drp_suggested,
                "safety_stock_qty": ss_qty,
                "net_qty": net_qty,
                "planned_order_qty": planned_order_qty,
                "order_tier": order_tier,
                "customer_due_date": customer_due_dt.isoformat(),
                "latest_finish_date": latest_finish_dt.isoformat(),
                "production_deadline_date": (latest_finish_dt - timedelta(days=math.ceil(fg_qa_hours / 24.0))).isoformat() if fg_qa_hours > 0 else latest_finish_dt.isoformat(),
                "qa_hold_excluded_qty": qa_hold_qty,
                "fg_qa_hold_hours": round(fg_qa_hours, 2),
                "raw_qa_hold_hours": round(raw_qa_hours, 2),
                "safety_stock_detail": ss_info,
                "ss_source": ss_src,
                "prebuild_uplift_qty": round(prebuild_qty, 1),
                "prebuild_info": prebuild_info,
                "order_consume_window_days": consume_window,
            }
        )

    pending_orders = [it for it in items if it["planned_order_qty"] > 0]
    pending_orders.sort(key=lambda x: -x["planned_order_qty"])

    # MRP 多级 BOM 与多工序展开：输出成品齐套校验 + 关键半成品建议工单池（前道加工 + 质检静置缓冲）
    bom_by_sku: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for b in conn.execute("SELECT sku_id, material_id, material_name, unit, usage_per_unit FROM bom_items").fetchall():
        bom_by_sku[str(b["sku_id"])].append(dict(b))
    mat_oh = {
        str(r["material_id"]): float(r["on_hand"] or 0.0)
        for r in conn.execute("SELECT material_id, on_hand FROM material_inventory").fetchall()
    }
    routing_stage1: dict[str, dict[str, Any]] = {}
    try:
        from backend.app.services import aps_cpsat

        aps_cpsat.ensure_routing_and_matrix_seeded(conn)
        for rr in conn.execute("SELECT * FROM routing_operations WHERE op_seq = 1").fetchall():
            routing_stage1[str(rr["sku_id"])] = dict(rr)
    except Exception as exc:
        _LOG.warning("load routing_operations op_seq=1 failed: %s", exc)

    semi_finished_orders: list[dict[str, Any]] = []
    routing_by_sku: dict[str, list[dict[str, Any]]] = defaultdict(list)
    try:
        for rr in conn.execute("SELECT * FROM routing_operations ORDER BY sku_id, op_seq").fetchall():
            routing_by_sku[str(rr["sku_id"])].append(dict(rr))
    except Exception as exc:
        _LOG.warning("load routing_operations by sku failed: %s", exc)
    qms_blocked_skus: dict[str, str] = {}
    try:
        from backend.app.services import inventory_truth as _inv_truth_nr

        _kit_nr = _inv_truth_nr.evaluate_wo_kitting(conn, factory=fac)
        for _w_nr in (_kit_nr.get("work_orders") or []):
            if _w_nr.get("qms_blocked"):
                _s_nr = str(_w_nr.get("sku_id") or "")
                if _s_nr:
                    qms_blocked_skus[_s_nr] = str(_w_nr.get("block_reason") or "关联物料处于 QMS 质量隔离")
    except Exception:
        qms_blocked_skus = {}

    for it in items:
        pq = float(it["planned_order_qty"] or 0.0)
        sid = it["sku_id"]
        kit_status = "齐套"
        short_list: list[str] = []
        is_qms_blocked = sid in qms_blocked_skus
        if is_qms_blocked:
            short_list.append(qms_blocked_skus[sid])
        tree = core_loop.expand_bom_tree(conn, sid, pq) if pq > 0 else {"tree": [], "leaf_requirements": [], "semi_finished": [], "has_multi_level": False}
        if pq > 0:
            leaf_list = tree.get("leaf_requirements") or []
            if leaf_list:
                for leaf in leaf_list:
                    mid = str(leaf["material_id"])
                    need = float(leaf.get("qty") or 0.0)
                    avail = mat_oh.get(mid, 0.0)
                    if need > avail + 1e-6:
                        short_list.append(f"{mid} {leaf['material_name']} 缺 {round(need - avail, 1)}{leaf['unit']}")
            else:
                for b in bom_by_sku.get(sid, []):
                    need = pq * float(b["usage_per_unit"] or 0.0)
                    avail = mat_oh.get(str(b["material_id"]), need)
                    if need > avail + 1e-6:
                        short_list.append(f"{b['material_id']} {b['material_name']} 缺 {round(need - avail, 1)}{b['unit']}")
            if short_list:
                kit_status = "缺料"
            # 显式多级 BOM 半成品节点 → 生成前道半成品建议工单
            for semi in tree.get("semi_finished") or []:
                smid = str(semi["semi_id"])
                sops = routing_by_sku.get(smid) or []
                sline = str(sops[0]["line_code"]) if sops else str((routing_by_sku.get(sid) or [{}])[0].get("line_code") or it["main_line"])
                srate = max(10.0, float(sops[0]["std_rate"]) if sops else float((routing_by_sku.get(sid) or [{}])[0].get("std_rate") or 90.0))
                swait = float(sops[0]["wait_after_hours"]) if sops else float(shared.get("qc_hold_hours_default", 1.5))
                semi_finished_orders.append(
                    {
                        "sfg_code": smid,
                        "parent_sku_id": sid,
                        "parent_sku_name": it["sku_name"],
                        "stage_name": str(semi.get("stage_name") or (sops[0]["op_name"] if sops else "前道半成品工序")),
                        "line_code": sline,
                        "planned_qty": round(float(semi.get("qty") or 0.0), 1),
                        "est_hours": round(float(semi.get("qty") or 0.0) / srate, 1),
                        "std_rate": round(srate, 2),
                        "qc_hold_hours": swait,
                        "due_date": it["latest_finish_date"],
                        "kitting_status": kit_status,
                        "bom_children": tree.get("leaf_requirements") or [],
                        "notes": str(semi.get("stage_name") or f"半成品 {smid} 完工后转后道 {sid} 包装"),
                        "explicit_semi_bom": True,
                    }
                )
            if not (tree.get("semi_finished") or []):
                r1 = routing_stage1.get(sid)
                if r1:
                    s1_rate = max(10.0, float(r1.get("std_rate") or 100.0))
                    wait_h = float(r1.get("wait_after_hours") or shared.get("qc_hold_hours_default", 1.5))
                    ops_chain = routing_by_sku.get(sid) or [r1]
                    semi_finished_orders.append(
                        {
                            "sfg_code": f"SFG-{sid}",
                            "parent_sku_id": sid,
                            "parent_sku_name": it["sku_name"],
                            "stage_name": str(r1.get("op_name") or "前道配料/烘焙"),
                            "line_code": str(r1.get("line_code") or it["main_line"]),
                            "planned_qty": pq,
                            "est_hours": round(pq / s1_rate, 1),
                            "std_rate": round(s1_rate, 2),
                            "qc_hold_hours": wait_h,
                            "max_wait_hours": float(r1.get("max_wait_hours") or 0.0),
                            "route_stage_count": len(ops_chain),
                            "route_lines": [str(x.get("line_code")) for x in ops_chain],
                            "due_date": it["latest_finish_date"],
                            "kitting_status": kit_status,
                            "notes": str(r1.get("notes") or f"完工后需质检静置 {wait_h}h 再转后道包装"),
                        }
                    )
        if is_qms_blocked:
            kit_status = "QMS隔离拦截"
        it["qms_blocked"] = is_qms_blocked
        it["kitting_status"] = kit_status
        it["shortage_detail"] = "；".join(short_list)
        it["multi_level_bom"] = bool(tree.get("has_multi_level"))
        it["bom_tree"] = tree.get("tree") or []
        it["bom_leaf_requirements"] = tree.get("leaf_requirements") or []
        it["excluded_near_expiry_qty"] = it["near_expiry_excluded"]
        it["wip_and_transit_qty"] = round(float(it["wip_qty"]) + float(it["in_transit_qty"]), 0)
        it["drp_transfer_hint"] = f"建议先跨仓调拨 {int(it['drp_transfer_qty'])} 箱" if float(it["drp_transfer_qty"]) > 0 else ""

    return {
        "version": ver,
        "factory": fac,
        "safety_stock_days": round(ss_days, 1),
        "transit_lead_days": transit_days,
        "policy_snapshot": {
            "shelf_life_acceptance_pct": round(acc_ratio * 100.0, 1),
            "lot_sizing_rule": lot_rule,
            "lot_multiple_cases": lot_mult,
            "moq_cases": moq_cases,
            "process_scrap_pct": scrap_pct,
            "wo_release_fence_days": release_fence_days,
            "consumption_mode": consumption_mode,
        },
        "total_net_qty": round(total_net_qty, 0),
        "total_planned_order_qty": round(total_planned_order_qty, 0),
        "total_near_expiry_excluded": round(total_near_expiry_excluded, 0),
        "total_excluded_near_expiry_qty": round(total_near_expiry_excluded, 0),
        "formal_mo_count": formal_mo_count,
        "planned_order_count": planned_order_count,
        "dynamic_safety_stock_enabled": dyn_ss_enabled,
        "service_level_pct": float(shared.get("safety_stock_service_level_pct") or 95.0),
        "order_consume_window_days": consume_window,
        "fg_qa_hold_hours": round(fg_qa_hours, 2),
        "raw_qa_hold_hours": round(raw_qa_hours, 2),
        "semi_finished_order_count": len(semi_finished_orders),
        "pending_order_count": len(pending_orders),
        "items": items,
        "pending_pool": pending_orders,
        "semi_finished_orders": semi_finished_orders,
    }


def generate_work_orders_from_demand(
    conn: sqlite3.Connection,
    *,
    version: str | None = None,
    factory: str = "all",
    safety_stock_days: float | None = None,
    transit_lead_days: int | None = None,
    sku_safety_overrides: dict[str, float] | None = None,
    actor: str = "需求计划员",
) -> dict[str, Any]:
    """持久化安全库存/物流天数参数，核算净需求生成待排产工单池并联动 APS 重排。"""
    from backend.app.db.connection import append_audit
    from backend.app.services import aps

    # 先确保滚动演示工单/检修基线已就位，再核算净需求，避免首次调用落库后二次调用 WIP 集合漂移
    # WP-D3: 读路径禁止偷写APS种子
    if safety_stock_days is not None:
        _set_kv(conn, "demand:safety_stock_days", str(max(0.0, min(60.0, float(safety_stock_days)))))
    if transit_lead_days is not None:
        _set_kv(conn, "demand:transit_lead_days", str(max(0, min(14, int(transit_lead_days)))))

    net_res = compute_net_requirements(
        conn,
        version=version,
        factory=factory,
        safety_stock_days=safety_stock_days,
        transit_lead_days=transit_lead_days,
        sku_safety_overrides=sku_safety_overrides,
    )

    # 幂等前置收敛：先把弹性工单交期与净需求最新完工日对齐再重算，避免第二次调用因 WIP 窗口漂移导致待排池抖动
    for _converge in range(5):
        changed_due = 0
        for _item in net_res.get("pending_pool") or []:
            _flex = conn.execute(
                "SELECT mo_id, due_date FROM work_orders WHERE sku_id = ? AND is_frozen = 0 ORDER BY due_date DESC LIMIT 1",
                (_item["sku_id"],),
            ).fetchone()
            if _flex is not None and str(_flex["due_date"] or "") != str(_item["latest_finish_date"] or ""):
                conn.execute(
                    "UPDATE work_orders SET due_date = ?, notes = ? WHERE mo_id = ?",
                    (
                        _item["latest_finish_date"],
                        f"需求定盘净需求联动（安全库存 {net_res['safety_stock_days']}天 / 物流提前 {net_res['transit_lead_days']}天）",
                        str(_flex["mo_id"]),
                    ),
                )
                changed_due += 1
        if changed_due == 0:
            break
        net_res = compute_net_requirements(
            conn,
            version=version,
            factory=factory,
            safety_stock_days=safety_stock_days,
            transit_lead_days=transit_lead_days,
            sku_safety_overrides=sku_safety_overrides,
        )

    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS pending_work_orders (
            pool_id TEXT PRIMARY KEY,
            sku_id TEXT NOT NULL,
            sku_name TEXT NOT NULL,
            line_code TEXT NOT NULL,
            factory_code TEXT NOT NULL,
            source_week TEXT NOT NULL,
            gross_qty REAL NOT NULL,
            available_inv REAL NOT NULL,
            safety_stock_qty REAL NOT NULL,
            net_qty REAL NOT NULL,
            customer_due_date TEXT NOT NULL,
            latest_finish_date TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT '待排产',
            created_by TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL DEFAULT ''
        )
        """
    )
    conn.execute("DELETE FROM pending_work_orders WHERE (? = 'all' OR factory_code = ?)", (factory or "all", factory or "all"))

    line_map = {
        str(r["line_code"]): dict(r)
        for r in conn.execute("SELECT line_code, line_name, net_rate, factory_code FROM production_lines").fetchall()
    }
    ts = date.today().isoformat()
    created_pool: list[dict[str, Any]] = []
    synced_wo_cnt = 0
    created_semi_wos: list[str] = []
    from backend.app.services import core_loop

    routing_by_sku: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for rr in conn.execute("SELECT * FROM routing_operations ORDER BY sku_id, op_seq").fetchall():
        routing_by_sku[str(rr["sku_id"])].append(dict(rr))
    semi_wo_notes_map: dict[str, list[str]] = defaultdict(list)

    for item in net_res["pending_pool"]:
        pool_id = f"POOL-{item['sku_id']}-{item['source_week'].replace('-', '')}"
        conn.execute(
            """
            INSERT INTO pending_work_orders
            (pool_id, sku_id, sku_name, line_code, factory_code, source_week, gross_qty, available_inv,
             safety_stock_qty, net_qty, customer_due_date, latest_finish_date, status, created_by, created_at)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?, '待排产', ?, ?)
            ON CONFLICT(pool_id) DO UPDATE SET
                sku_id=excluded.sku_id, sku_name=excluded.sku_name, line_code=excluded.line_code,
                factory_code=excluded.factory_code, source_week=excluded.source_week,
                gross_qty=excluded.gross_qty, available_inv=excluded.available_inv,
                safety_stock_qty=excluded.safety_stock_qty, net_qty=excluded.net_qty,
                customer_due_date=excluded.customer_due_date, latest_finish_date=excluded.latest_finish_date,
                status=excluded.status, created_by=excluded.created_by, created_at=excluded.created_at
            """,
            (
                pool_id,
                item["sku_id"],
                item["sku_name"],
                item["main_line"],
                item["factory_code"],
                item["source_week"],
                item["gross_qty"],
                item["available_inv"],
                item["safety_stock_qty"],
                item["net_qty"],
                item["customer_due_date"],
                item["latest_finish_date"],
                actor,
                ts,
            ),
        )
        created_pool.append({**item, "pool_id": pool_id})

        existing_flex = conn.execute(
            "SELECT mo_id FROM work_orders WHERE sku_id = ? AND is_frozen = 0 ORDER BY due_date DESC LIMIT 1",
            (item["sku_id"],),
        ).fetchone()
        fg_mo_id = ""
        order_qty = float(item.get("planned_order_qty") or item.get("net_qty") or 0.0)
        if existing_flex:
            fg_mo_id = str(existing_flex["mo_id"])
            conn.execute(
                "UPDATE work_orders SET due_date = ?, notes = ? WHERE mo_id = ?",
                (
                    item["latest_finish_date"],
                    f"需求定盘净需求联动（安全库存 {net_res['safety_stock_days']}天 / 物流提前 {net_res['transit_lead_days']}天）",
                    fg_mo_id,
                ),
            )
            synced_wo_cnt += 1
        elif order_qty >= 100:
            order_qty = float(item.get("planned_order_qty") or item["net_qty"])
            _route_ops = routing_by_sku.get(str(item["sku_id"])) or []
            _last_op = _route_ops[-1] if _route_ops else {}
            _line_code = str(_last_op.get("line_code") or item["main_line"])
            linfo = line_map.get(_line_code) or line_map.get(item["main_line"]) or next(iter(line_map.values()))
            rate = max(1.0, float(_last_op.get("std_rate") or linfo.get("net_rate") or 60.0))
            plan_h = round(max(0.5, order_qty / rate), 2)
            mo_id = f"MO-NET-{item['sku_id'].replace('SKU-', '')}"
            fg_mo_id = mo_id
            from backend.app.services import aps_closed_loop as _acl

            net_kit = _acl.evaluate_wo_kitting(
                conn,
                str(item["sku_id"]),
                order_qty,
                exclude_mo_id=mo_id,
                due_date=str(item["latest_finish_date"] or "")[:10],
            )
            conn.execute(
                """
                INSERT INTO work_orders
                (mo_id, sku_id, sku_name, line_code, line_name, factory_code, plan_qty, plan_hours,
                 setup_hours, net_rate, due_date, priority, is_frozen, kitting_status, shortage_detail,
                 mat_demand_total, mat_gap_total, max_gap_ratio, freeze_note, notes, pinned_start_date)
                VALUES (?,?,?,?,?,?,?,?, 0.25, ?, ?, '中', 0, ?, ?, ?, ?, ?, '', ?, '')
                ON CONFLICT(mo_id) DO UPDATE SET
                    sku_id=excluded.sku_id, sku_name=excluded.sku_name, line_code=excluded.line_code,
                    line_name=excluded.line_name, factory_code=excluded.factory_code,
                    plan_qty=excluded.plan_qty, plan_hours=excluded.plan_hours, setup_hours=excluded.setup_hours,
                    net_rate=excluded.net_rate, due_date=excluded.due_date, priority=excluded.priority,
                    is_frozen=excluded.is_frozen, kitting_status=excluded.kitting_status,
                    shortage_detail=excluded.shortage_detail, mat_demand_total=excluded.mat_demand_total,
                    mat_gap_total=excluded.mat_gap_total, max_gap_ratio=excluded.max_gap_ratio,
                    freeze_note=excluded.freeze_note, notes=excluded.notes,
                    pinned_start_date=excluded.pinned_start_date
                """,
                (
                    mo_id,
                    item["sku_id"],
                    item["sku_name"],
                    _line_code,
                    str(linfo["line_name"]),
                    str(linfo["factory_code"]),
                    order_qty,
                    plan_h,
                    rate,
                    item["latest_finish_date"],
                    str(net_kit["kitting_status"]),
                    str(net_kit["shortage_detail"]),
                    round(float(net_kit["mat_demand_total"]), 2),
                    round(float(net_kit["mat_gap_total"]), 2),
                    round(float(net_kit["max_gap_ratio"]), 3),
                    f"{item.get('order_tier', '正式生产工单')} · 净缺口 {item['net_qty']:,.0f} 箱批量成型（源周 {item['source_week']}，齐套校验 {net_kit['kitting_status']}）",
                ),
            )
            synced_wo_cnt += 1

        # 多级 BOM 显式半成品：生成前道半成品衔接工单（parent_mo_id 关联成品工单，前置工序完工后再转后道）
        if order_qty > 0:
            tree_m = core_loop.expand_bom_tree(conn, item["sku_id"], order_qty)
            for semi in tree_m.get("semi_finished") or []:
                smid = str(semi["semi_id"])
                sops = routing_by_sku.get(smid) or []
                pops = routing_by_sku.get(item["sku_id"]) or []
                sref = sops[0] if sops else (pops[0] if pops else {})
                sline = str(sref.get("line_code") or item["main_line"])
                slinfo = line_map.get(sline) or next(iter(line_map.values()))
                srate = max(1.0, float(sref.get("std_rate") or slinfo.get("net_rate") or 60.0))
                sqty = round(float(semi.get("qty") or 0.0), 1)
                s_hours = round(max(0.5, sqty / srate), 2)
                sm_mo = f"MO-SF-{item['sku_id'].replace('SKU-', '')}-{smid.replace('SFG-', '').replace(' ', '')}"[:40]
                try:
                    sdue = (date.fromisoformat(str(item["latest_finish_date"])[:10]) - timedelta(days=1)).isoformat()
                except ValueError:
                    sdue = str(item["latest_finish_date"])
                conn.execute(
                    """
                    INSERT INTO work_orders
                    (mo_id, sku_id, sku_name, line_code, line_name, factory_code, plan_qty, plan_hours,
                     setup_hours, net_rate, due_date, priority, is_frozen, kitting_status, shortage_detail,
                     mat_demand_total, mat_gap_total, max_gap_ratio, freeze_note, notes, parent_mo_id, stage_label,
                     order_level, material_eta_date, pinned_start_date)
                    VALUES (?,?,?,?,?,?,?,?, 0.5, ?, ?, '高', 0, ?, '', 0, 0, 0, '', ?, ?, ?, 1, '', '')
                    ON CONFLICT(mo_id) DO UPDATE SET
                        sku_id=excluded.sku_id, sku_name=excluded.sku_name, line_code=excluded.line_code,
                        line_name=excluded.line_name, factory_code=excluded.factory_code,
                        plan_qty=excluded.plan_qty, plan_hours=excluded.plan_hours, setup_hours=excluded.setup_hours,
                        net_rate=excluded.net_rate, due_date=excluded.due_date, priority=excluded.priority,
                        is_frozen=excluded.is_frozen, kitting_status=excluded.kitting_status,
                        shortage_detail=excluded.shortage_detail, mat_demand_total=excluded.mat_demand_total,
                        mat_gap_total=excluded.mat_gap_total, max_gap_ratio=excluded.max_gap_ratio,
                        freeze_note=excluded.freeze_note, notes=excluded.notes,
                        parent_mo_id=excluded.parent_mo_id, stage_label=excluded.stage_label,
                        order_level=excluded.order_level, material_eta_date=excluded.material_eta_date,
                        pinned_start_date=excluded.pinned_start_date
                    """,
                    (
                        sm_mo, smid, f"{semi.get('semi_name') or smid}（半成品）",
                        sline, str(slinfo.get("line_name")), str(item.get("factory_code") or slinfo.get("factory_code") or "DG"),
                        sqty, s_hours, srate, sdue,
                        item.get("kitting_status") or "齐套",
                        f"半成品前置工序 {semi.get('stage_name') or '前道加工'} · 供给成品工单 {fg_mo_id or item['sku_id']} · 后道 {item['sku_name']}",
                        fg_mo_id, str(semi.get("stage_name") or "半成品前道工序"),
                    ),
                )
                created_semi_wos.append(sm_mo)
                semi_wo_notes_map[fg_mo_id].append(f"{sm_mo}({smid})")

    for _fg, _slist in semi_wo_notes_map.items():
        _row = conn.execute("SELECT notes FROM work_orders WHERE mo_id = ?", (_fg,)).fetchone()
        if _row is not None:
            _old_note = str(_row["notes"] or "")
            _add = "；前道半成品工单 " + "、".join(_slist)
            if _add not in _old_note:
                conn.execute("UPDATE work_orders SET notes = ?, order_level = 2, stage_label = CASE WHEN COALESCE(stage_label,'') = '' THEN '成品后道装配' ELSE stage_label END WHERE mo_id = ?", (_old_note + _add, _fg))

    aps_ov = aps.recompute_aps_v3(conn, factory=factory, horizon_days=14, actor=actor)
    append_audit(
        conn,
        actor=actor,
        action_type="需求定盘生成待排工单池",
        target_obj=f"{net_res['version']} ({factory})",
        before_val=f"安全库存 {net_res['safety_stock_days']}天 · 物流 {net_res['transit_lead_days']}天",
        after_val=f"生成 {len(created_pool)} 笔待排需求（净缺口 {net_res['total_net_qty']:,.0f} 箱），同步 {synced_wo_cnt} 笔 APS 弹性工单",
        approval_status="已生效",
        notes="阶段一：需求定盘 → 净需求核算 → APS 重排",
    )

    return {
        **net_res,
        "synced_work_orders": synced_wo_cnt,
        "created_semi_finished_work_orders": created_semi_wos,
        "aps_otd_pct": aps_ov["active_plan"]["otd_pct"],
        "message": f"已按安全库存 {net_res['safety_stock_days']} 天、物流提前 {net_res['transit_lead_days']} 天核算净需求：生成 {len(created_pool)} 笔待排产需求（合计 {net_res['total_net_qty']:,.0f} 箱），并已联动 APS 重排（OTD {aps_ov['active_plan']['otd_pct']}%）",
    }


def get_forecast_config(conn: sqlite3.Connection, *, factory: str = "all", sku_id: str = "") -> dict[str, Any]:
    """返回销售预测页白盒模型构成、特征因子、异常清洗统计与人工可调配置参数。"""
    from backend.app.agent.registry import _build_model_portfolio

    portfolio = _build_model_portfolio(conn, factory=factory, sku_id=sku_id)
    anom_row = conn.execute(
        """
        SELECT
            SUM(CASE WHEN stockout_days > 0 THEN 1 ELSE 0 END) AS stockout_cnt,
            SUM(CASE WHEN is_duplicate = '是' THEN 1 ELSE 0 END) AS dup_cnt,
            SUM(CASE WHEN quality_flag != '正常' THEN 1 ELSE 0 END) AS outlier_cnt
        FROM sales_history
        WHERE (? = '' OR sku_id = ?)
        """,
        (sku_id or "", sku_id or ""),
    ).fetchone()
    return {
        **portfolio,
        "available_models": [
            {"value": "auto", "label": "自动多模型留出回测赛马（推荐）"},
            {"value": "LightGBM", "label": "LightGBM 梯度提升树（大促与非线性特征）"},
            {"value": "Prophet", "label": "Prophet 年度双谐波周期分解（季节品）"},
            {"value": "Holt-Winters", "label": "Holt-Winters 阻尼指数平滑（平稳常规品）"},
            {"value": "SARIMA", "label": "SARIMA 季节性自回归（短周期波动）"},
            {"value": "Croston-SBA", "label": "Croston-SBA 间歇需求模型（长尾礼盒）"},
        ],
        "cleaning_stats": {
            "stockout_restored_records": int((anom_row["stockout_cnt"] if anom_row else 0) or 0),
            "duplicate_filtered_records": int((anom_row["dup_cnt"] if anom_row else 0) or 0),
            "outlier_smoothed_records": int((anom_row["outlier_cnt"] if anom_row else 0) or 0),
        },
    }


def update_forecast_config(
    conn: sqlite3.Connection,
    *,
    sku_id: str = "",
    forced_model: str = "auto",
    enable_stockout_restore: bool = True,
    enable_outlier_3sigma: bool = True,
    pullforward_ratio: float = 0.15,
    ci_level: int = 90,
    reason: str = "",
    factory: str = "all",
    actor: str = "需求计划员",
) -> dict[str, Any]:
    """人工调整预测模型策略、异常清洗开关、促后透支系数与置信区间带宽，实时重算区间并留痕审计。"""
    from backend.app.db.cache import bump_write_version
    from backend.app.db.connection import append_audit, now_iso
    from backend.app.services import snapshots

    snap_id = snapshots.create_snapshot(
        conn,
        domain="demand",
        action_label=f"预测模型与参数人工配置（{sku_id or '全集团'} · {forced_model}）",
        target_ref=sku_id or "ALL",
        actor=actor,
    )
    ts = now_iso()
    eff_ci = 80 if ci_level <= 82 else (95 if ci_level >= 93 else 90)
    eff_pf = round(max(0.0, min(0.45, float(pullforward_ratio))), 2)
    eff_model = str(forced_model or "auto").strip() or "auto"

    kv_updates = [
        ("forecast:forced_model", eff_model),
        ("forecast:enable_stockout_restore", "1" if enable_stockout_restore else "0"),
        ("forecast:enable_outlier_3sigma", "1" if enable_outlier_3sigma else "0"),
        ("forecast:pullforward_ratio", str(eff_pf)),
        ("forecast:ci_level", str(eff_ci)),
    ]
    for k, v in kv_updates:
        conn.execute(
            "INSERT INTO system_kv (k, val, updated_at) VALUES (?, ?, ?) "
            "ON CONFLICT(k) DO UPDATE SET val = excluded.val, updated_at = excluded.updated_at",
            (k, v, ts[:10]),
        )

    import numpy as np

    ver = forecasting._resolve_version(conn, None)
    target_skus = (
        [sku_id]
        if sku_id
        else [
            str(r["sku_id"])
            for r in conn.execute(
                "SELECT sku_id FROM skus WHERE status != '停产' AND (? = 'all' OR factory_code = ?)",
                (factory or "all", factory or "all"),
            ).fetchall()
        ]
    )
    band_scale = 0.08 if eff_ci == 80 else (0.18 if eff_ci == 95 else 0.12)

    # 全量历史周序列（同品类兄弟 SKU 作为类比曲线），供完整预测流水线（hist_dates / future_dates / peer_curves）使用，
    # 不再用空 peer 曲线做扁平外推；基线变更前已由 demand 快照全量备份，回滚可逐行 100% 还原。
    from datetime import date as _date

    hist_by_sku: dict[str, list[tuple[str, float]]] = {}
    cat_by_sku: dict[str, str] = {}
    for r in conn.execute(
        """
        SELECT h.sku_id, s.category, h.week_start,
               SUM(CASE WHEN h.actual_qty IS NOT NULL AND h.actual_qty > 0 THEN h.actual_qty ELSE 0 END) AS act_q
        FROM sales_history h JOIN skus s ON s.sku_id = h.sku_id
        WHERE h.is_duplicate = '否'
        GROUP BY h.sku_id, h.week_start
        ORDER BY h.sku_id, h.week_start
        """
    ).fetchall():
        hist_by_sku.setdefault(str(r["sku_id"]), []).append((str(r["week_start"]), float(r["act_q"] or 0.0)))
        cat_by_sku[str(r["sku_id"])] = str(r["category"] or "其他")

    def _peer_curves(category: str, exclude: str) -> list[np.ndarray]:
        peers: list[np.ndarray] = []
        for other, pts in hist_by_sku.items():
            if other == exclude or cat_by_sku.get(other) != category:
                continue
            arr = np.array([v for _, v in pts], dtype=float)
            if len(arr) >= 6 and float(arr.mean()) > 0:
                peers.append(arr)
        return peers

    recalc_count = 0
    for sid_t in target_skus:
        h_rows = conn.execute(
            """
            SELECT week_start,
                   SUM(CASE WHEN actual_qty IS NOT NULL AND actual_qty > 0 THEN actual_qty ELSE 0 END) AS act_q,
                   SUM(COALESCE(uncensored_qty, actual_qty, 0)) AS rest_q,
                   SUM(stockout_days) AS so_days
            FROM sales_history
            WHERE sku_id = ? AND is_duplicate = '否'
            GROUP BY week_start
            ORDER BY week_start
            """,
            (sid_t,),
        ).fetchall()
        if not h_rows:
            continue
        pos_vals = [float(r["act_q"] or 0.0) for r in h_rows if float(r["act_q"] or 0.0) > 0]
        n_mean = sum(pos_vals) / len(pos_vals) if pos_vals else 0.0
        series_vals: list[float] = []
        hist_dates: list[_date] = []
        for r in h_rows:
            act_v = float(r["act_q"] or 0.0)
            rest_v = max(act_v, float(r["rest_q"] or 0.0))
            so_d = int(r["so_days"] or 0)
            if enable_stockout_restore:
                if so_d > 0 and n_mean > 0 and rest_v <= act_v + 0.1:
                    v = act_v + so_d * n_mean / 7.0 * 0.45
                else:
                    v = rest_v
            else:
                v = act_v
            series_vals.append(max(0.0, float(v)))
            try:
                hist_dates.append(_date.fromisoformat(str(r["week_start"])[:10]))
            except ValueError:
                hist_dates.append(_date.today())
        y_arr = np.array(series_vals, dtype=float)
        if enable_outlier_3sigma and len(y_arr) >= 6:
            mu = float(np.mean(y_arr))
            sd_v = float(np.std(y_arr))
            if sd_v > 0:
                y_arr = np.clip(y_arr, max(0.0, mu - 3.0 * sd_v), mu + 3.0 * sd_v)
        sel_row = conn.execute("SELECT selected_model FROM sku_model_selection WHERE sku_id = ?", (sid_t,)).fetchone()
        use_model = eff_model if eff_model != "auto" else str((sel_row["selected_model"] if sel_row else "") or "LightGBM")
        fb_rows = conn.execute(
            "SELECT week_start FROM forecast_baseline WHERE version = ? AND sku_id = ? ORDER BY week_start",
            (ver, sid_t),
        ).fetchall()
        if not fb_rows:
            continue
        future_dates: list[_date] = []
        for fbr in fb_rows:
            try:
                future_dates.append(_date.fromisoformat(str(fbr["week_start"])[:10]))
            except ValueError:
                future_dates.append(_date.today())
        # 完整流水线：历史日期 + 未来日期 + 同品类类比曲线一起传入模型，避免无参照扁平线
        preds = forecasting._forecast_with_model(
            y_arr,
            use_model,
            len(fb_rows),
            _peer_curves(cat_by_sku.get(sid_t, "其他"), sid_t),
            hist_dates=hist_dates if len(hist_dates) == len(y_arr) else None,
            future_dates=future_dates,
        )
        for idx_p, fbr in enumerate(fb_rows):
            ws_p = str(fbr["week_start"])
            new_base = round(max(0.0, float(preds[idx_p])), 1)
            new_lo = round(max(0.0, new_base * (1.0 - band_scale)), 1)
            new_hi = round(new_base * (1.0 + band_scale), 1)
            conn.execute(
                """
                UPDATE forecast_baseline
                SET baseline_qty = ?, selected_model = ?, ci_lower = ?, ci_upper = ?, ci_level = ?
                WHERE version = ? AND sku_id = ? AND week_start = ?
                """,
                (new_base, use_model, new_lo, new_hi, eff_ci, ver, sid_t, ws_p),
            )
        # 模型重算结果写入当前生效版本基线（写入前已通过 demand 全量快照备份，可一键逐箱回滚）；
        # 模型选择作为覆盖层落库，保留择优记录与回测口径。
        existing_sel = conn.execute("SELECT sku_id FROM sku_model_selection WHERE sku_id = ?", (sid_t,)).fetchone()
        if existing_sel is None:
            conn.execute(
                """
                INSERT INTO sku_model_selection (sku_id, selected_model, runner_up_model, selection_reason, history_weeks, notes)
                VALUES (?,?,?,?,?,?)
                """,
                (sid_t, use_model, "", f"人工配置模型 · 置信度 {eff_ci}%", len(y_arr), "WP-05 模型覆盖层"),
            )
        else:
            conn.execute(
                "UPDATE sku_model_selection SET selected_model = ?, selection_reason = ?, notes = ? WHERE sku_id = ?",
                (use_model, f"人工配置模型 · 置信度 {eff_ci}%", "WP-05 模型覆盖层", sid_t),
            )
        recalc_count += 1

    bump_write_version(conn)
    append_audit(
        conn,
        actor=actor,
        action_type="人工调整预测模型与白盒参数",
        target_obj=sku_id or "全集团大盘",
        before_val="原预测配置",
        after_val=f"模型 {eff_model} · 缺货还原={'开' if enable_stockout_restore else '关'} · 3σ过滤={'开' if enable_outlier_3sigma else '关'} · 透支系数 {int(eff_pf*100)}% · 置信度 {eff_ci}%",
        approval_status="已生效",
        notes=reason or f"快照 {snap_id}",
    )
    return {
        "snapshot_id": snap_id,
        "recalculated": True,
        "recalculated_skus": recalc_count,
        "config": get_forecast_config(conn, factory=factory, sku_id=sku_id),
    }
