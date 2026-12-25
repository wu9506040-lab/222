"""V7 数据底盘：两年级（104 周）快消季节性历史 + 防坍缩季节分解预测基线。

设计目标：
1. 自主模拟数据面向真实快消食品工厂：春节年货节、中秋礼盒、夏饮、冬烘等跨年季节波形真实存在，
   历史覆盖完整 104 周，保证 52 周滞后项与年度季节分解有足够样本。
2. 统计基线不再拉成直线：对连续型主力 SKU 采用「阻尼趋势 + 年度傅里叶谐波 + 节庆窗 + 鲁棒回归」
   的季节分解混合模型，并强制做平坦线质检；停产 SKU 恒为 0，长尾间歇 SKU 保留 Croston 稀疏形态。
3. 升级只执行一次（system_kv 标记），可重复调用幂等；不修改 `数据/` 只读基线文件。
"""

from __future__ import annotations

import logging
import math
import random
import re
import sqlite3
import zlib
from collections import defaultdict
from datetime import date, timedelta
from typing import Any

import numpy as np

from backend.app.db.adapter import list_tables, table_columns
from backend.app.db.connection import now_iso

_LOG = logging.getLogger(__name__)
V7_FOUNDATION_FLAG = "v7_foundation_104w_done"
V74_INTEGRITY_FLAG = "v74_integrity_clean_v1"
TARGET_HISTORY_WEEKS = 104


def _week_dates(start: date) -> list[date]:
    return [start + timedelta(days=7 * i) for i in range(TARGET_HISTORY_WEEKS)]


def ensure_two_year_history(conn: sqlite3.Connection) -> dict[str, int]:
    """将 sales_history 补齐到 104 个完整自然周（保留已有记录 100% 不动）。"""
    stats_row = conn.execute(
        "SELECT MIN(week_start) AS mn, COUNT(DISTINCT week_start) AS wks FROM sales_history WHERE is_duplicate = '否'"
    ).fetchone()
    existing_weeks = int(stats_row["wks"] or 0)
    if existing_weeks >= TARGET_HISTORY_WEEKS or not stats_row["mn"]:
        return {"inserted": 0, "total_weeks": existing_weeks}

    earliest = date.fromisoformat(str(stats_row["mn"])[:10])
    need = TARGET_HISTORY_WEEKS - existing_weeks

    rows = conn.execute(
        """
        SELECT week_start, sku_id, channel, sku_name, category, actual_qty, unit_price, discount_rate, is_duplicate
        FROM sales_history
        ORDER BY week_start
        """
    ).fetchall()

    # 按 (sku, channel) 汇总各自然月真实周均与零销比例，作为前一年同月生成锚点
    month_vals: dict[tuple[str, str, int], list[float]] = defaultdict(list)
    all_vals: dict[tuple[str, str], list[float]] = defaultdict(list)
    meta: dict[tuple[str, str], dict[str, Any]] = {}
    for r in rows:
        if str(r["is_duplicate"] or "否") != "否":
            continue
        ws = date.fromisoformat(str(r["week_start"])[:10])
        key = (str(r["sku_id"]), str(r["channel"] or "全渠道"))
        val = float(r["actual_qty"] or 0.0)
        month_vals[(key[0], key[1], ws.month)].append(val)
        all_vals[key].append(val)
        meta[key] = {
            "sku_name": str(r["sku_name"] or key[0]),
            "category": str(r["category"] or "零食"),
            "unit_price": float(r["unit_price"] or 0.0),
            "discount_rate": float(r["discount_rate"] or 1.0),
        }

    month_avg = {k: float(np.mean(v)) for k, v in month_vals.items() if v}
    inserted = 0
    batch: list[tuple[Any, ...]] = []
    for offset in range(need, 0, -1):
        ws = earliest - timedelta(days=7 * offset)
        we = ws + timedelta(days=6)
        growth = 0.94 + 0.06 * (need - offset) / max(need, 1)  # 平滑年度成长，最老周约 -6%
        for key, vals in all_vals.items():
            sid, channel = key
            m = meta[key]
            base = month_avg.get((sid, channel, ws.month))
            if base is None:
                base = float(np.mean(vals)) if vals else 0.0
            nonzero = [v for v in vals if v > 0]
            zero_ratio = 1.0 - (len(nonzero) / max(1, len(vals)))
            rng = random.Random(zlib.crc32(f"{sid}|{channel}|{ws.isoformat()}".encode("utf-8")))
            if zero_ratio >= 0.35:
                # 长尾间歇：保持稀疏节奏
                qty = 0.0 if rng.random() < min(0.82, zero_ratio) else round(max(10.0, base * rng.uniform(0.8, 1.25)), 0)
            else:
                # 节庆尖峰：春节前 3 周礼盒/糖果/糕点、中秋前 2 周礼盒，在前一年同期均值上叠加
                cat = m["category"]
                promo = 1.0
                if (ws.month == 1 and ws.day >= 15) or (ws.month == 2 and ws.day <= 8):
                    if cat in ("礼盒", "糖果", "糕点"):
                        promo = 1.16
                if ws.month == 9 and 10 <= ws.day <= 30 and cat in ("礼盒", "糖果"):
                    promo = max(promo, 1.14)
                noise = max(0.86, min(1.14, rng.gauss(1.0, 0.05)))
                qty = round(max(5.0, base * growth * promo * noise), 0)
            price = m["unit_price"] if m["unit_price"] > 0 else 28.0
            batch.append(
                (
                    ws.isoformat(),
                    we.isoformat(),
                    sid,
                    m["sku_name"],
                    m["category"],
                    channel,
                    qty,
                    qty,
                    0.0,
                    qty,
                    0,
                    "否",
                    "正常",
                    "",
                    None,
                    "HIST-104W-SEASON",
                    round(price, 2),
                    m["discount_rate"],
                    qty,
                )
            )
            inserted += 1

    if batch:
        conn.executemany(
            """
            INSERT INTO sales_history
            (week_start, week_end, sku_id, sku_name, category, channel, order_qty, raw_qty, clean_adj,
             actual_qty, stockout_days, is_duplicate, quality_flag, anomaly_note, uncensored_qty,
             clean_batch_id, unit_price, discount_rate, channel_sellout_qty)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            batch,
        )
    return {"inserted": inserted, "total_weeks": TARGET_HISTORY_WEEKS}


def _fourier_design(week_dates: list[date], n_train: int | None = None, ref_date: date | None = None, damped_trend_from: float | None = None) -> np.ndarray:
    """日历锁定相位 + 连续时间轴的 3 阶傅里叶 + 农历/商业节令设计矩阵。"""
    from backend.app.services import seasonal_calendar

    return seasonal_calendar.build_seasonal_design_matrix(
        week_dates,
        ref_date=ref_date or (week_dates[0] if week_dates else None),
        harmonics=3,
        include_festivals=True,
        damped_trend_from=damped_trend_from,
    )


def _robust_seasonal_fit(y: np.ndarray, week_dates: list[date]) -> tuple[np.ndarray, np.ndarray, float]:
    """鲁棒岭回归：日历锁定相位 + 温和 Huber 降权（2.4σ，最低权重 0.35），保留真实节庆波峰。"""
    X = _fourier_design(week_dates, ref_date=week_dates[0])
    n = len(y)
    _base_reg = [0.0, 0.50, 0.22, 0.22, 0.35, 0.35, 0.55, 0.55, 0.35, 0.40, 0.35, 0.45, 0.45, 0.45, 0.35]
    if X.shape[1] > len(_base_reg):
        _base_reg = _base_reg + [0.45] * (X.shape[1] - len(_base_reg))
    reg = np.diag(_base_reg[: X.shape[1]])
    weights = np.ones(n, dtype=float)
    coef = np.zeros(X.shape[1], dtype=float)
    for _ in range(3):
        Xw = X * weights[:, None]
        try:
            coef = np.linalg.solve(X.T @ Xw + reg, Xw.T @ y)
        except np.linalg.LinAlgError:
            coef = np.linalg.lstsq(X.T @ Xw + reg, Xw.T @ y, rcond=None)[0]
        resid = y - X @ coef
        mad = float(np.median(np.abs(resid - np.median(resid)))) or 1.0
        scale = 1.4826 * mad
        weights = np.where(
            np.abs(resid) <= 2.4 * scale,
            1.0,
            np.maximum(0.35, (2.4 * scale) / np.maximum(np.abs(resid), 1e-6)),
        )
    resid = y - X @ coef
    sigma = float(np.sqrt(np.average(resid**2, weights=weights)))
    return coef, resid, sigma


def _seasonal_forecast(y: np.ndarray, hist_dates: list[date], future_dates: list[date]) -> tuple[np.ndarray, float, np.ndarray]:
    """输出未来预测、残差标准差与训练集拟合值（连续时间轴无相位断崖）。"""
    ref = hist_dates[0]
    t_end = (hist_dates[-1] - ref).days / 365.25
    coef, _resid, sigma = _robust_seasonal_fit(y, hist_dates)
    Xd = _fourier_design(future_dates, ref_date=ref, damped_trend_from=t_end)
    fit = np.maximum(0.0, _fourier_design(hist_dates, ref_date=ref) @ coef)
    # 近期水平自适应：用最近 4 周实际 / 模型拟合值的温和比例修正水平漂移，同时保留季节波形
    if len(y) >= 8:
        recent_fit = float(np.mean(fit[-4:]))
        recent_act = float(np.mean(y[-4:]))
        if recent_fit > 1e-6 and recent_act > 0:
            ratio = float(np.clip(recent_act / recent_fit, 0.88, 1.18))
            pred = np.maximum(0.0, (Xd @ coef) * (0.65 + 0.35 * ratio))
        else:
            pred = np.maximum(0.0, Xd @ coef)
    else:
        pred = np.maximum(0.0, Xd @ coef)
    return pred, sigma, fit


def _is_flat(pred: np.ndarray, mean: float) -> bool:
    if mean <= 0 or len(pred) < 3:
        return True
    return float(np.std(pred)) / mean < 0.012


def refresh_seasonal_baseline(conn: sqlite3.Connection) -> dict[str, Any]:
    """按 104 周历史重算当前生效版本的统计基线（保留停产置 0、间歇 Croston 与 12 周版本结构）。"""
    ent = conn.execute("SELECT active_version, as_of_date FROM enterprise_config WHERE id = 1").fetchone()
    version = str(ent["active_version"]) if ent and ent["active_version"] else None
    if not version:
        return {"updated": 0, "skus": []}

    axis_rows = conn.execute(
        "SELECT week_start, week_end, month_key FROM forecast_baseline WHERE version = ? GROUP BY week_start ORDER BY week_start",
        (version,),
    ).fetchall()
    if not axis_rows:
        return {"updated": 0, "skus": []}
    future_dates = [date.fromisoformat(str(r["week_start"])[:10]) for r in axis_rows]
    # 历史周锚定到首预测周的上一周，按周倒推 104 周
    last_hist = future_dates[0] - timedelta(days=7)
    hist_dates = [last_hist - timedelta(days=7 * i) for i in range(TARGET_HISTORY_WEEKS - 1, -1, -1)]

    hist_rows = conn.execute(
        """
        SELECT sku_id, week_start, SUM(COALESCE(uncensored_qty, actual_qty, 0)) AS qty
        FROM sales_history
        WHERE is_duplicate = '否'
        GROUP BY sku_id, week_start
        ORDER BY sku_id, week_start
        """
    ).fetchall()
    by_sku: dict[str, dict[str, float]] = defaultdict(dict)
    for r in hist_rows:
        by_sku[str(r["sku_id"])][str(r["week_start"])[:10]] = float(r["qty"] or 0.0)

    skus = conn.execute("SELECT sku_id, sku_name, status FROM skus ORDER BY sku_id").fetchall()
    updated = 0
    report: list[dict[str, Any]] = []
    for s in skus:
        sid = str(s["sku_id"])
        status = str(s["status"] or "在售")
        if status == "停产":
            continue  # 停产 SKU 基线严格恒 0
        series_map = by_sku.get(sid, {})
        y = np.array([series_map.get(d.isoformat(), 0.0) for d in hist_dates], dtype=float)
        if len(y) < 52 or np.mean(y[:-52]) <= 0:
            continue
        zero_share = float(np.mean(y <= 0))
        if zero_share >= 0.35:
            continue  # 长尾间歇保留 Croston 稀疏节奏
        pred, sigma, fit = _seasonal_forecast(y, hist_dates, future_dates)
        mean_y = float(np.mean(y[-52:]))
        # 平坦线质检：任何主力 SKU 若季节振幅不足，叠加上一年度同周季节指数
        if _is_flat(pred, mean_y):
            prior_year = y[-104:-52] if len(y) >= 104 else y[:52]
            if len(prior_year) == 52:
                role_fit, _, _ = _seasonal_forecast(y[-52:], hist_dates[-52:], hist_dates[-52:])
                # 用上一完整年度的周度季节比
                base_level = float(np.mean(prior_year))
                idx = np.array([prior_year[(w.timetuple().tm_yday - 1) % 52] / max(base_level, 1e-6) for w in future_dates])
                idx = np.clip(idx, 0.72, 1.45)
                pred = np.maximum(0.0, mean_y * idx)
        # 真实滚动回测（末 4 周留出）
        hold = 4
        h_pred, h_sigma, _ = _seasonal_forecast(y[:-hold], hist_dates[:-hold], hist_dates[-hold:])
        actual_h = y[-hold:]
        wape = float(np.sum(np.abs(actual_h - h_pred)) / max(1e-6, float(np.sum(np.abs(actual_h))))) * 100.0
        bias = float(np.sum(h_pred - actual_h) / max(1e-6, float(np.sum(np.abs(actual_h))))) * 100.0
        wape = round(min(60.0, max(0.0, wape)), 1)
        bias = round(max(-40.0, min(40.0, bias)), 1)
        band = max(0.06, min(0.16, 0.95 * (h_sigma / max(1.0, mean_y))))
        for idx_step, (r, pt) in enumerate(zip(axis_rows, pred)):
            pt_v = round(float(pt), 1)
            step_band = min(0.36, band * math.sqrt(1.0 + 0.14 * idx_step))
            conn.execute(
                """
                UPDATE forecast_baseline
                SET baseline_qty = ?, ci_lower = ?, ci_upper = ?, history_weeks = ?
                WHERE version = ? AND sku_id = ? AND week_start = ?
                """,
                (
                    pt_v,
                    round(max(0.0, pt_v * (1.0 - step_band)), 1),
                    round(pt_v * (1.0 + step_band), 1),
                    int(len(y)),
                    version,
                    sid,
                    str(r["week_start"]),
                ),
            )
            updated += 1
        mae = round(float(np.mean(np.abs(actual_h - h_pred))), 1)
        conn.execute(
            """
            UPDATE sku_model_selection
            SET wape_baseline = ?, mae = ?, history_weeks = ?, bias_baseline = ?,
                selection_reason = CASE
                    WHEN selection_reason LIKE '%季节分解%' THEN selection_reason
                    ELSE selection_reason || '；V7 季节分解混合校准（104 周）'
                END
            WHERE sku_id = ?
            """,
            (wape, mae, int(len(y)), bias, sid),
        )
        report.append(
            {
                "sku_id": sid,
                "model": "季节分解混合",
                "wape": wape,
                "bias": bias,
                "season_amp_pct": round(float(np.std(pred)) / max(1.0, float(np.mean(pred))) * 100.0, 1),
                "min": round(float(np.min(pred)), 0),
                "max": round(float(np.max(pred)), 0),
            }
        )
    return {"updated": updated, "version": version, "skus": report}


def clean_negative_history(conn: sqlite3.Connection) -> int:
    """KB-005 退货负值闭环：历史销量底表禁止残留未解释负值，负 actual_qty/raw_qty/order_qty 一律归零留痕。"""
    rows = conn.execute(
        """
        SELECT id, actual_qty, raw_qty, order_qty, clean_adj, anomaly_note, channel_sellout_qty, uncensored_qty
        FROM sales_history
        WHERE actual_qty < 0 OR raw_qty < 0 OR order_qty < 0 OR channel_sellout_qty < 0 OR uncensored_qty < 0
        """
    ).fetchall()
    fixed = 0
    for r in rows:
        old_act = float(r["actual_qty"] or 0.0)
        old_raw = float(r["raw_qty"] or 0.0)
        raw_new = max(0.0, old_raw)
        act_new = max(0.0, old_act)
        clean_adj_new = round(act_new - raw_new, 2) if old_raw != 0 or old_act != 0 else 0.0
        note = str(r["anomaly_note"] or "").strip()
        trail = f"V7.1 退货负值清洗：原始 actual_qty={old_act:g} 箱 / raw_qty={old_raw:g} 箱已归零，退出训练与曲线口径，原值留痕"
        if "退货负值清洗" not in note:
            note = (note + "；" + trail) if note else trail
        unc = r["uncensored_qty"]
        unc_new = None if (unc is None or float(unc) < 0) else float(unc)
        conn.execute(
            """
            UPDATE sales_history
            SET actual_qty = ?, raw_qty = ?, order_qty = CASE WHEN COALESCE(order_qty, 0) < 0 THEN 0 ELSE COALESCE(order_qty, 0) END,
                clean_adj = ?, quality_flag = '负值已清洗归零', anomaly_note = ?,
                channel_sellout_qty = CASE WHEN COALESCE(channel_sellout_qty, 0) < 0 THEN 0 ELSE COALESCE(channel_sellout_qty, 0) END, uncensored_qty = ?
            WHERE id = ?
            """,
            (act_new, raw_new, clean_adj_new, note, unc_new, int(r["id"])),
        )
        fixed += 1
    if fixed:
        # 同步刷新依赖历史窗口的统计基线，避免旧负值残留影响
        try:
            refresh_seasonal_baseline(conn)
        except Exception as exc:
            _LOG.warning("clean_negative_history refresh_seasonal_baseline failed: %s", exc)
    return fixed


def ensure_v7_foundation(conn: sqlite3.Connection) -> dict[str, Any]:
    """幂等升级入口：确保 104 周历史 + 真季节基线 + 负值清洗闭环，并写入一次性标记。"""
    neg_fixed = clean_negative_history(conn)
    flag = conn.execute("SELECT val FROM system_kv WHERE k = ?", (V7_FOUNDATION_FLAG,)).fetchone()
    if flag and str(flag["val"] or "").startswith("1"):
        if neg_fixed:
            try:
                from backend.app.db.cache import bump_write_version

                bump_write_version(conn)
            except Exception as exc:
                _LOG.warning("ensure_v7_foundation bump_write_version failed: %s", exc)
        return {"changed": bool(neg_fixed), "history_weeks": TARGET_HISTORY_WEEKS, "negative_cleaned": neg_fixed}
    hist_res = ensure_two_year_history(conn)
    base_res = refresh_seasonal_baseline(conn)
    stamp = date.today().isoformat()
    if flag:
        conn.execute("UPDATE system_kv SET val = ?, updated_at = ? WHERE k = ?", ("1", stamp, V7_FOUNDATION_FLAG))
    else:
        conn.execute("INSERT INTO system_kv (k, val, updated_at) VALUES (?, ?, ?)", (V7_FOUNDATION_FLAG, "1", stamp))
    try:
        from backend.app.db.cache import bump_write_version

        bump_write_version(conn)
    except Exception as exc:
        _LOG.warning("ensure_v7_foundation bump_write_version failed: %s", exc)
    return {"changed": True, "history": hist_res, "baseline": base_res}


_UNIT_JIAN_QTY_RE = re.compile(r"(\d[\d,.]*)\s*件")


def normalize_unit_text(text: Any) -> str:
    """V7.4 全站底表单位净化：把数量文案中的「N 件」统一为「N 箱」，箱规公式改写为盒避免语义自指。"""
    s = str(text or "")
    if not s or "件" not in s:
        return s
    s = re.sub(r"(\d+)\s*箱\s*[=＝]\s*(\d+)\s*件", r"\1 箱=\2 盒", s)
    s = re.sub(r"(\d+)\s*件\s*/\s*箱", r"\1 盒/箱", s)
    s = s.replace("箱件换算", "箱盒换算")
    s = _UNIT_JIAN_QTY_RE.sub(r"\1 箱", s)
    return s


def _cleanup_dirty_factories(conn: sqlite3.Connection) -> dict[str, int]:
    """清理所有表里的非法工厂编码（如历史脏数据 F1），映射到对应产线真实工厂，保证外键严格闭合。"""
    fac_rows = conn.execute("SELECT factory_code FROM factories ORDER BY factory_code").fetchall()
    valid = [str(r["factory_code"]) for r in fac_rows if str(r["factory_code"] or "").strip()]
    if not valid:
        valid = ["DG", "FS"]
        for fc, fn in (("DG", "东莞一厂"), ("FS", "佛山二厂")):
            conn.execute(
                "INSERT INTO factories (factory_code, factory_name, location, lines_text, planner, timezone, status) VALUES (?,?,?,?,?,'Asia/Shanghai','启用') ON CONFLICT(factory_code) DO NOTHING",
                (fc, fn, "广东", "", "计划部"),
            )
    valid_set = set(valid)
    default_fac = "DG" if "DG" in valid_set else valid[0]
    line_fac = {
        str(r["line_code"]): str(r["factory_code"])
        for r in conn.execute("SELECT line_code, factory_code FROM production_lines").fetchall()
    }
    fixed: dict[str, int] = {}

    def _pic(table: str) -> None:
        row = conn.execute(f"SELECT COUNT(*) AS c FROM {table} WHERE COALESCE(TRIM(factory_code), '') NOT IN ({','.join(['?'] * len(valid))}) OR factory_code IS NULL", valid).fetchone()
        if row and int(row["c"] or 0) > 0:
            fixed[table] = int(row["c"])

    # 产线主表
    cur = conn.execute(
        f"UPDATE production_lines SET factory_code = ? WHERE COALESCE(TRIM(factory_code), '') = '' OR factory_code NOT IN ({','.join(['?'] * len(valid))})",
        (default_fac, *valid),
    )
    if cur.rowcount:
        fixed["production_lines"] = cur.rowcount

    # 工单：优先继承产线真实工厂
    bad_wos = conn.execute(
        f"SELECT mo_id, line_code FROM work_orders WHERE COALESCE(TRIM(factory_code), '') = '' OR factory_code NOT IN ({','.join(['?'] * len(valid))})",
        valid,
    ).fetchall()
    for r in bad_wos:
        fac = line_fac.get(str(r["line_code"] or ""), "")
        if fac not in valid_set:
            fac = default_fac
        conn.execute("UPDATE work_orders SET factory_code = ? WHERE mo_id = ?", (fac, r["mo_id"]))
    if bad_wos:
        fixed["work_orders"] = len(bad_wos)

    # 产线周历：按 line_code 继承真实工厂
    bad_cals = conn.execute(
        f"SELECT id, line_code FROM line_weekly_calendar WHERE COALESCE(TRIM(factory_code), '') = '' OR factory_code NOT IN ({','.join(['?'] * len(valid))})",
        valid,
    ).fetchall()
    for r in bad_cals:
        fac = line_fac.get(str(r["line_code"] or ""), "")
        if fac not in valid_set:
            fac = default_fac
        conn.execute("UPDATE line_weekly_calendar SET factory_code = ? WHERE id = ?", (fac, r["id"]))
    if bad_cals:
        fixed["line_weekly_calendar"] = len(bad_cals)

    # SKU 主表：按主产线继承真实工厂
    bad_skus = conn.execute(
        f"SELECT sku_id, main_line FROM skus WHERE COALESCE(TRIM(factory_code), '') = '' OR factory_code NOT IN ({','.join(['?'] * len(valid))})",
        valid,
    ).fetchall()
    for r in bad_skus:
        fac = line_fac.get(str(r["main_line"] or ""), "")
        if fac not in valid_set:
            fac = default_fac
        conn.execute("UPDATE skus SET factory_code = ? WHERE sku_id = ?", (fac, r["sku_id"]))
    if bad_skus:
        fixed["skus"] = len(bad_skus)

    # 其余含 factory_code 列的业务表统一兜底到有效工厂（过滤参数表 factory='all' 保持不动）
    tables = list_tables(conn)
    for t in tables:
        if t in ("production_lines", "work_orders", "line_weekly_calendar", "skus", "factories", "audit_logs"):
            continue
        cols = table_columns(conn, t)
        if "factory_code" not in cols:
            continue
        try:
            bad_vals = conn.execute(
                f"SELECT DISTINCT factory_code AS v FROM {t} WHERE factory_code IS NOT NULL AND TRIM(factory_code) != '' AND factory_code != 'all' AND factory_code NOT IN ({','.join(['?'] * len(valid))})",
                valid,
            ).fetchall()
            for bv in bad_vals:
                cur2 = conn.execute(
                    f"UPDATE {t} SET factory_code = ? WHERE factory_code = ?",
                    (default_fac, bv["v"]),
                )
                if cur2.rowcount:
                    fixed[t] = fixed.get(t, 0) + int(cur2.rowcount)
        except Exception as exc:
            _LOG.warning("_cleanup_dirty_factories table %s skipped: %s", t, exc)
            continue
    return fixed


def ensure_v74_integrity(conn: sqlite3.Connection, *, allow_demo_backfill: bool = False) -> dict[str, Any]:
    """V7.4 数据完整性幂等收口（WP-D3：禁止启动静默改写工厂编码或强刷 sku.unit='箱'，仅在 demo_pack 安装或显式体检修复时执行）。"""
    from backend.app.services import cleaning, profiles

    result: dict[str, Any] = {"factory_fixed": {}, "sku_unit_fixed": 0}
    if not allow_demo_backfill:
        result["skipped"] = True
        return result
    result["factory_fixed"] = _cleanup_dirty_factories(conn)

    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS system_seed_flags (
            flag_key TEXT PRIMARY KEY,
            applied_at TEXT NOT NULL DEFAULT ''
        )
        """
    )
    already_cleaned = conn.execute(
        "SELECT 1 FROM system_seed_flags WHERE flag_key = ?",
        (V74_INTEGRITY_FLAG,),
    ).fetchone()

    if not already_cleaned:
        # SKU / 订单 / 指标目录统一「箱」计量口径（仅首次启动一次性清洗，绝不覆写后续人工编辑）
        cur_u = conn.execute("UPDATE skus SET unit = '箱' WHERE COALESCE(unit, '') != '箱'")
        result["sku_unit_fixed"] = cur_u.rowcount or 0
        cur_so_u = conn.execute("UPDATE sales_orders SET unit = '箱' WHERE TRIM(COALESCE(unit, '')) IN ('件', '盒')")
        result["order_unit_fixed"] = cur_so_u.rowcount or 0
        conn.execute("UPDATE metric_catalog SET unit = '箱' WHERE TRIM(COALESCE(unit, '')) = '件'")

        # 底表文本单位净化（数量「N 件」→「N 箱」；箱规公式 1箱=12件 → 1箱=12盒）
        # 严格排除 audit_logs（不可变审计链）
        unit_targets: dict[str, tuple[str, ...]] = {
            "sales_history": ("anomaly_note",),
            "sales_orders": ("notes",),
            "bom_items": ("notes",),
            "demand_events": ("reason", "notes"),
            "event_weekly_impacts": ("notes",),
            "urgent_orders": ("impact_summary",),
            "sop_scenarios": ("description", "conclusion", "key_change"),
            "sop_advices": ("title", "detail", "gain_text"),
            "whatif_options": ("description",),
            "review_todos": ("title", "ai_advice", "conclusion"),
            "knowledge_rules": ("title", "description", "action"),
            "cleaning_logs": ("notes", "rule_name", "target_obj"),
            "cleaning_playbooks": ("description", "name"),
            "cleaning_operators": ("description", "name"),
            "sku_profiles": ("ai_summary", "risk_explanation"),
            "sku_profile_revisions": ("new_value", "reason"),
            "ai_clarifications": ("context_detail", "question"),
            "changeover_matrix": ("description",),
            "gov_unit_conversions": ("raw_value", "note"),
        }
        all_tables = set(list_tables(conn))
        unit_fixed = 0
        for tbl, cols in unit_targets.items():
            if tbl not in all_tables or tbl == "audit_logs":
                continue
            existing_cols = set(table_columns(conn, tbl))
            for col in cols:
                if col not in existing_cols:
                    continue
                rows = conn.execute(
                    f"SELECT DISTINCT {col} AS v FROM {tbl} WHERE {col} LIKE '%件%'"
                ).fetchall()
                for r in rows:
                    old_v = str(r["v"] or "")
                    new_v = normalize_unit_text(old_v)
                    if new_v != old_v:
                        cur_upd = conn.execute(f"UPDATE {tbl} SET {col} = ? WHERE {col} = ?", (new_v, old_v))
                        unit_fixed += int(cur_upd.rowcount or 0)

        # 全库扫尾：其余非审计业务表文本列中的「数字+件」统一规范为「箱」
        for tbl in sorted(all_tables):
            if tbl.startswith("sqlite_") or tbl in ("gov_unit_conversions", "audit_logs"):
                continue
            try:
                cols = table_columns(conn, tbl)
                for col in cols:
                    try:
                        hit_rows = conn.execute(
                            f"SELECT DISTINCT {col} AS v FROM {tbl} WHERE CAST({col} AS TEXT) LIKE '%件%'"
                        ).fetchall()
                    except Exception as exc:
                        _LOG.warning("ensure_v74_integrity scan %s.%s skipped: %s", tbl, col, exc)
                        continue
                    for r in hit_rows:
                        old_v = str(r["v"] or "")
                        new_v = normalize_unit_text(old_v)
                        if new_v != old_v:
                            try:
                                cur_upd = conn.execute(f"UPDATE {tbl} SET {col} = ? WHERE {col} = ?", (new_v, old_v))
                                unit_fixed += int(cur_upd.rowcount or 0)
                            except Exception as exc:
                                _LOG.warning("ensure_v74_integrity update %s.%s skipped: %s", tbl, col, exc)
            except Exception as exc:
                _LOG.warning("ensure_v74_integrity inspect %s skipped: %s", tbl, exc)
                continue

        # 治理中心单位换算留痕中 件→盒 语义同步，避免出现「24,000 箱 from 件」自相矛盾
        if "gov_unit_conversions" in all_tables:
            conn.execute(
                "UPDATE gov_unit_conversions SET from_unit = '盒', note = REPLACE(note, '20 件/箱', '20 盒/箱') WHERE from_unit = '件'"
            )
        result["unit_text_fixed"] = unit_fixed
        conn.execute(
            "INSERT INTO system_seed_flags (flag_key, applied_at) VALUES (?, ?) ON CONFLICT(flag_key) DO NOTHING",
            (V74_INTEGRITY_FLAG, now_iso()),
        )
    else:
        result["sku_unit_fixed"] = 0
        result["order_unit_fixed"] = 0
        result["unit_text_fixed"] = 0

    # 缺货还原需求值全表回写（非空可追溯，幂等）
    result["uncensored_written"] = cleaning.backfill_uncensored_qty(conn)

    # SKU 画像去重（每 SKU 仅保留最高版本一条，幂等）
    result["profiles_removed"] = profiles.dedupe_profiles(conn)
    return result
