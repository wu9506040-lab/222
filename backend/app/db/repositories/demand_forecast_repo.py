"""需求与预测三表（sales_history / forecast_baseline / factor_pool）唯一写入仓储。

Wave 6 限界上下文收口：
消除全部业务服务对历史销量、预测基线、外部因子池三表的散落直写，
提供带列名白名单校验、幂等合并、快照逐行恢复与语义化清洗/基线缩放的统一仓储入口。
"""

from __future__ import annotations

import sqlite3
from typing import Any, Mapping, Sequence


def _table_columns(conn: sqlite3.Connection, table: str) -> set[str]:
    from backend.app.db.adapter import table_columns

    return set(table_columns(conn, table))


# ── 1. sales_history ─────────────────────────────────────────────────────────


def insert_sales_history_row(
    conn: sqlite3.Connection,
    *,
    week_start: str,
    week_end: str,
    sku_id: str,
    sku_name: str,
    category: str,
    channel: str,
    order_qty: float | None,
    raw_qty: float | None,
    clean_adj: float = 0.0,
    actual_qty: float | None = None,
    stockout_days: int = 0,
    is_duplicate: str = "否",
    quality_flag: str = "正常",
    anomaly_note: str = "",
    uncensored_qty: float | None = None,
    clean_batch_id: str | None = None,
) -> int:
    if clean_batch_id is None and uncensored_qty is None:
        cur = conn.execute(
            """
            INSERT INTO sales_history
            (week_start, week_end, sku_id, sku_name, category, channel, order_qty,
             raw_qty, clean_adj, actual_qty, stockout_days, is_duplicate, quality_flag, anomaly_note)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                str(week_start),
                str(week_end),
                str(sku_id),
                str(sku_name),
                str(category),
                str(channel),
                order_qty,
                raw_qty,
                float(clean_adj),
                actual_qty,
                int(stockout_days),
                str(is_duplicate),
                str(quality_flag),
                str(anomaly_note),
            ),
        )
    else:
        cur = conn.execute(
            """
            INSERT INTO sales_history
            (week_start, week_end, sku_id, sku_name, category, channel, order_qty,
             raw_qty, clean_adj, actual_qty, stockout_days, is_duplicate, quality_flag,
             anomaly_note, uncensored_qty, clean_batch_id)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                str(week_start),
                str(week_end),
                str(sku_id),
                str(sku_name),
                str(category),
                str(channel),
                order_qty,
                raw_qty,
                float(clean_adj),
                actual_qty,
                int(stockout_days),
                str(is_duplicate),
                str(quality_flag),
                str(anomaly_note),
                uncensored_qty,
                clean_batch_id,
            ),
        )
    return int(cur.lastrowid)


def update_sales_history_by_id(
    conn: sqlite3.Connection,
    row_id: int,
    fields: Mapping[str, Any],
) -> None:
    if not fields:
        return
    valid_cols = _table_columns(conn, "sales_history") - {"id"}
    bad = [k for k in fields if k not in valid_cols]
    if bad:
        raise ValueError(f"sales_history 非法更新列: {bad}")
    set_sql = ", ".join(f"{col} = ?" for col in fields)
    vals = [fields[col] for col in fields]
    vals.append(int(row_id))
    conn.execute(f"UPDATE sales_history SET {set_sql} WHERE id = ?", tuple(vals))


def zero_out_negative_sales_row(
    conn: sqlite3.Connection,
    row_id: int,
    *,
    clean_adj: float,
    anomaly_note: str,
) -> None:
    """KB-005 负值销量归零清洗：保留 raw_qty 原值留痕，归零 actual_qty 并钳制负 order_qty。"""
    conn.execute(
        """
        UPDATE sales_history
        SET actual_qty = 0,
            order_qty = CASE WHEN COALESCE(order_qty, 0) < 0 THEN 0 ELSE COALESCE(order_qty, 0) END,
            clean_adj = ?,
            quality_flag = '负值已清洗归零',
            anomaly_note = ?
        WHERE id = ?
        """,
        (float(clean_adj), str(anomaly_note), int(row_id)),
    )


def deduct_sales_history_redflush(
    conn: sqlite3.Connection,
    row_id: int,
    *,
    new_actual_qty: float,
    deduct_qty: float,
    batch_id: str,
) -> None:
    """cop_08 跨周红冲抵消：原子扣减目标行 actual_qty 并累减 clean_adj。"""
    conn.execute(
        """
        UPDATE sales_history
        SET actual_qty = ?,
            clean_adj = clean_adj - ?,
            quality_flag = '跨周红冲净额',
            clean_batch_id = ?
        WHERE id = ?
        """,
        (float(new_actual_qty), float(deduct_qty), str(batch_id), int(row_id)),
    )


def accumulate_shipment_writeback(
    conn: sqlite3.Connection,
    row_id: int,
    *,
    new_qty: float,
    anomaly_note: str,
) -> None:
    """V8 销售出货实绩回写：同步抬高 actual_qty / raw_qty / uncensored_qty 水位。"""
    q = float(new_qty)
    conn.execute(
        """
        UPDATE sales_history
        SET actual_qty = ?,
            raw_qty = MAX(COALESCE(raw_qty, 0), ?),
            uncensored_qty = MAX(COALESCE(uncensored_qty, 0), ?),
            quality_flag = '实销出货回写',
            anomaly_note = ?,
            clean_batch_id = COALESCE(NULLIF(clean_batch_id, ''), 'SHIP')
        WHERE id = ?
        """,
        (q, q, q, str(anomaly_note), int(row_id)),
    )


def backfill_missing_unit_price_for_sku(
    conn: sqlite3.Connection,
    sku_id: str,
    unit_price: float,
) -> None:
    conn.execute(
        """
        UPDATE sales_history SET unit_price = ?
        WHERE sku_id = ? AND (unit_price IS NULL OR unit_price <= 0)
        """,
        (float(unit_price), str(sku_id)),
    )


def backfill_missing_unit_prices_from_skus(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        UPDATE sales_history SET unit_price = (
            SELECT s.unit_price FROM skus s WHERE s.sku_id = sales_history.sku_id
        )
        WHERE (unit_price IS NULL OR unit_price <= 0)
        """
    )


def clear_sales_history(conn: sqlite3.Connection) -> None:
    conn.execute("DELETE FROM sales_history")


def restore_sales_history_rows(
    conn: sqlite3.Connection,
    old_rows: Sequence[Mapping[str, Any]],
) -> tuple[int, int]:
    """按快照全量行精确还原 sales_history（撤销新增行、补回被删行、恢复保留行字段）。"""
    valid_cols = _table_columns(conn, "sales_history")
    old_ids = {int(r["id"]) for r in old_rows}
    cur_ids = {int(r["id"]) for r in conn.execute("SELECT id FROM sales_history").fetchall()}
    extra_ids = cur_ids - old_ids
    for eid in extra_ids:
        conn.execute("DELETE FROM sales_history WHERE id = ?", (eid,))

    missing_ids = old_ids - cur_ids
    reinserted = 0
    for r in old_rows:
        rid = int(r["id"])
        cols = [c for c in r.keys() if c in valid_cols]
        if rid in missing_ids:
            conn.execute(
                f"INSERT INTO sales_history ({','.join(cols)}) VALUES ({','.join('?' for _ in cols)})",
                [r[c] for c in cols],
            )
            reinserted += 1
        else:
            update_cols = [c for c in cols if c != "id"]
            if update_cols:
                set_sql = ", ".join(f"{c} = ?" for c in update_cols)
                conn.execute(
                    f"UPDATE sales_history SET {set_sql} WHERE id = ?",
                    [r[c] for c in update_cols] + [rid],
                )
    return len(extra_ids), reinserted


# ── 2. forecast_baseline ─────────────────────────────────────────────────────


def seed_v09_from_v10(conn: sqlite3.Connection) -> None:
    """从 v1.0 预测基线按 0.965 系数补种 v0.9 基线（Diff 基准）。"""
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


def upsert_forecast_baseline_row(
    conn: sqlite3.Connection,
    *,
    version: str,
    week_start: str,
    week_end: str,
    month_key: str,
    sku_id: str,
    sku_name: str,
    category: str,
    main_channel: str,
    baseline_qty: float,
    ci_lower: float,
    ci_upper: float,
    ci_level: str,
    selected_model: str,
    history_weeks: int,
    backtest_wape: float | None,
    notes: str,
) -> None:
    conn.execute(
        """
        INSERT INTO forecast_baseline
        (version, week_start, week_end, month_key, sku_id, sku_name, category, main_channel,
         baseline_qty, ci_lower, ci_upper, ci_level, selected_model, history_weeks, backtest_wape, notes)
        VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
        ON CONFLICT(version, sku_id, week_start) DO UPDATE SET
            week_end=excluded.week_end, month_key=excluded.month_key, sku_name=excluded.sku_name,
            category=excluded.category, main_channel=excluded.main_channel,
            baseline_qty=excluded.baseline_qty, ci_lower=excluded.ci_lower, ci_upper=excluded.ci_upper,
            ci_level=excluded.ci_level, selected_model=excluded.selected_model,
            history_weeks=excluded.history_weeks, backtest_wape=excluded.backtest_wape, notes=excluded.notes
        """,
        (
            str(version),
            str(week_start),
            str(week_end),
            str(month_key),
            str(sku_id),
            str(sku_name),
            str(category),
            str(main_channel),
            float(baseline_qty),
            float(ci_lower),
            float(ci_upper),
            str(ci_level),
            str(selected_model),
            int(history_weeks),
            backtest_wape,
            str(notes),
        ),
    )


def update_forecast_baseline_point(
    conn: sqlite3.Connection,
    *,
    version: str,
    sku_id: str,
    week_start: str,
    baseline_qty: float,
    selected_model: str | None = None,
    ci_lower: float | None = None,
    ci_upper: float | None = None,
    ci_level: str | None = None,
) -> None:
    if selected_model is None and ci_lower is None and ci_upper is None and ci_level is None:
        conn.execute(
            "UPDATE forecast_baseline SET baseline_qty = ? WHERE version = ? AND sku_id = ? AND week_start = ?",
            (float(baseline_qty), str(version), str(sku_id), str(week_start)),
        )
    else:
        conn.execute(
            """
            UPDATE forecast_baseline
            SET baseline_qty = ?, selected_model = ?, ci_lower = ?, ci_upper = ?, ci_level = ?
            WHERE version = ? AND sku_id = ? AND week_start = ?
            """,
            (
                float(baseline_qty),
                str(selected_model or ""),
                ci_lower,
                ci_upper,
                ci_level,
                str(version),
                str(sku_id),
                str(week_start),
            ),
        )


def update_forecast_baseline_qty_by_id(
    conn: sqlite3.Connection,
    row_id: int,
    baseline_qty: float,
) -> None:
    conn.execute(
        "UPDATE forecast_baseline SET baseline_qty = ? WHERE id = ?",
        (float(baseline_qty), int(row_id)),
    )


def scale_forecast_baseline(
    conn: sqlite3.Connection,
    multiplier: float,
    *,
    version: str | None = None,
    factory: str = "all",
    category: str = "all",
) -> None:
    mult = float(multiplier)
    if version is not None:
        fac = str(factory or "all")
        cat = str(category or "all")
        conn.execute(
            """
            UPDATE forecast_baseline
            SET baseline_qty = ROUND(baseline_qty * ?, 1)
            WHERE version = ?
              AND sku_id IN (
                SELECT sku_id FROM skus
                WHERE (? = 'all' OR factory_code = ?) AND (? = 'all' OR category = ?)
              )
            """,
            (mult, str(version), fac, fac, cat, cat),
        )
    elif category and category != "all":
        conn.execute(
            "UPDATE forecast_baseline SET baseline_qty = ROUND(baseline_qty * ?, 1) WHERE category = ?",
            (mult, str(category)),
        )
    else:
        conn.execute("UPDATE forecast_baseline SET baseline_qty = ROUND(baseline_qty * ?, 1)", (mult,))


def zero_forecast_baseline_for_sku(conn: sqlite3.Connection, sku_id: str) -> None:
    conn.execute("UPDATE forecast_baseline SET baseline_qty = 0 WHERE sku_id = ?", (str(sku_id),))


# ── 3. factor_pool ───────────────────────────────────────────────────────────


def insert_factor_if_absent(
    conn: sqlite3.Connection,
    *,
    factor_name: str,
    factor_type: str,
    is_whitelisted: int,
    verdict: str,
    verdict_reason: str,
    verdict_date: str,
    owner: str,
    notes: str,
) -> bool:
    if conn.execute("SELECT 1 FROM factor_pool WHERE factor_name = ?", (str(factor_name),)).fetchone():
        return False
    conn.execute(
        """
        INSERT INTO factor_pool
        (factor_name, factor_type, is_whitelisted, correlation, vif, verdict, verdict_reason, verdict_date, owner, notes)
        VALUES (?,?,?,NULL,NULL,?,?,?,?,?)
        """,
        (
            str(factor_name),
            str(factor_type),
            int(is_whitelisted),
            str(verdict),
            str(verdict_reason),
            str(verdict_date),
            str(owner),
            str(notes),
        ),
    )
    return True


def upsert_factor_evaluation(
    conn: sqlite3.Connection,
    *,
    factor_name: str,
    factor_type: str,
    is_whitelisted: int,
    correlation: float | None,
    verdict: str,
    verdict_reason: str,
    verdict_date: str,
    owner: str,
    notes: str,
    default_vif: float = 1.4,
) -> None:
    if conn.execute("SELECT 1 FROM factor_pool WHERE factor_name = ?", (str(factor_name),)).fetchone():
        conn.execute(
            """
            UPDATE factor_pool
            SET is_whitelisted = ?, correlation = ?, verdict = ?, verdict_reason = ?, verdict_date = ?
            WHERE factor_name = ?
            """,
            (
                int(is_whitelisted),
                correlation,
                str(verdict),
                str(verdict_reason),
                str(verdict_date),
                str(factor_name),
            ),
        )
    else:
        conn.execute(
            """
            INSERT INTO factor_pool
            (factor_name, factor_type, is_whitelisted, correlation, vif, verdict, verdict_reason, verdict_date, owner, notes)
            VALUES (?,?,?,?,?,?,?,?,?,?)
            """,
            (
                str(factor_name),
                str(factor_type),
                int(is_whitelisted),
                correlation,
                float(default_vif),
                str(verdict),
                str(verdict_reason),
                str(verdict_date),
                str(owner),
                str(notes),
            ),
        )


def update_factor_pool_verdict(
    conn: sqlite3.Connection,
    *,
    factor_name: str,
    is_whitelisted: int,
    correlation: float | None,
    vif: float | None,
    verdict: str,
    verdict_reason: str,
    verdict_date: str,
) -> None:
    conn.execute(
        """
        UPDATE factor_pool
        SET is_whitelisted = ?, correlation = ?, vif = ?, verdict = ?, verdict_reason = ?, verdict_date = ?
        WHERE factor_name = ?
        """,
        (
            int(is_whitelisted),
            correlation,
            vif,
            str(verdict),
            str(verdict_reason),
            str(verdict_date),
            str(factor_name),
        ),
    )


def upsert_manual_factor(
    conn: sqlite3.Connection,
    *,
    factor_name: str,
    factor_type: str,
    verdict_date: str,
    owner: str,
) -> None:
    conn.execute(
        """
        INSERT INTO factor_pool
        (factor_name, factor_type, is_whitelisted, correlation, vif, verdict, verdict_reason, verdict_date, owner, affected_models, notes)
        VALUES (?, ?, 0, NULL, NULL, '待观察', '新入池待下批次相关性与 VIF 校验', ?, ?, '不参与训练', '人工新增')
        ON CONFLICT(factor_name) DO UPDATE SET
            factor_type=excluded.factor_type, is_whitelisted=excluded.is_whitelisted,
            verdict=excluded.verdict, verdict_reason=excluded.verdict_reason,
            verdict_date=excluded.verdict_date, owner=excluded.owner, notes=excluded.notes
        """,
        (str(factor_name), str(factor_type), str(verdict_date), str(owner)),
    )


def delete_factor(conn: sqlite3.Connection, factor_name: str) -> None:
    conn.execute("DELETE FROM factor_pool WHERE factor_name = ?", (str(factor_name),))


def publish_factor_to_pool(
    conn: sqlite3.Connection,
    factor_name: str,
    verdict_date: str,
) -> None:
    conn.execute(
        "UPDATE factor_pool SET is_whitelisted = 1, verdict = '已入池', verdict_date = ? WHERE factor_name = ?",
        (str(verdict_date), str(factor_name)),
    )


def upsert_weather_factor(
    conn: sqlite3.Connection,
    *,
    factor_name: str,
    factor_type: str,
    verdict_reason: str,
    verdict_date: str,
    owner: str,
    affected_models: str,
    notes: str,
    exists: bool,
) -> None:
    if not exists:
        conn.execute(
            """
            INSERT INTO factor_pool
            (factor_name, factor_type, is_whitelisted, correlation, vif, verdict, verdict_reason,
             verdict_date, owner, affected_models, notes)
            VALUES (?, ?, 1, 0.42, 1.0, '入池', ?, ?, ?, ?, ?)
            """,
            (
                str(factor_name),
                str(factor_type),
                str(verdict_reason),
                str(verdict_date),
                str(owner),
                str(affected_models),
                str(notes),
            ),
        )
    else:
        conn.execute(
            """
            UPDATE factor_pool
            SET factor_type = ?, is_whitelisted = 1, verdict = '入池', verdict_reason = ?,
                verdict_date = ?, owner = ?, affected_models = ?, notes = ?
            WHERE factor_name = ?
            """,
            (
                str(factor_type),
                str(verdict_reason),
                str(verdict_date),
                str(owner),
                str(affected_models),
                str(notes),
                str(factor_name),
            ),
        )


# ── 4. cleaning_logs ─────────────────────────────────────────────────────────


def insert_cleaning_log_row(conn: sqlite3.Connection, row: Sequence[Any]) -> None:
    """写入一条清洗审计日志（11 列标准元组）。"""
    conn.execute(
        """
        INSERT INTO cleaning_logs
        (batch_id, step_name, target_obj, rule_name, row_count, before_val, after_val, adj_val, status, logged_at, notes)
        VALUES (?,?,?,?,?,?,?,?,?,?,?)
        """,
        tuple(row),
    )


# ── 5. factor_contributions ──────────────────────────────────────────────────


def delete_factor_contributions_by_names(
    conn: sqlite3.Connection,
    factor_names: Sequence[str],
) -> None:
    names = [str(n) for n in factor_names if str(n)]
    if not names:
        return
    placeholders = ",".join("?" for _ in names)
    conn.execute(f"DELETE FROM factor_contributions WHERE factor_name IN ({placeholders})", tuple(names))


def delete_factor_contributions_for_factor_weeks(
    conn: sqlite3.Connection,
    *,
    factor_name: str,
    version: str,
    weeks: Sequence[str],
) -> None:
    wks = [str(w) for w in weeks if str(w)]
    if not wks:
        return
    marks = ",".join("?" for _ in wks)
    conn.execute(
        f"DELETE FROM factor_contributions WHERE factor_name = ? AND (COALESCE(version, '') = '' OR version = ?) AND week_start IN ({marks})",
        (str(factor_name), str(version), *wks),
    )


def insert_factor_contribution(
    conn: sqlite3.Connection,
    *,
    sku_id: str,
    week_start: str,
    factor_name: str,
    factor_type: str,
    delta_qty: float,
    notes: str,
    version: str | None = None,
    sku_name: str | None = None,
    direction: str | None = None,
) -> None:
    if version is not None:
        conn.execute(
            """
            INSERT INTO factor_contributions
            (version, week_start, sku_id, sku_name, factor_name, factor_type, delta_qty, direction, notes)
            VALUES (?,?,?,?,?,?,?,?,?)
            """,
            (
                str(version),
                str(week_start),
                str(sku_id),
                str(sku_name or ""),
                str(factor_name),
                str(factor_type),
                float(delta_qty),
                str(direction or ("正向" if float(delta_qty) > 0 else ("负向" if float(delta_qty) < 0 else "无"))),
                str(notes),
            ),
        )
    elif sku_name is not None or direction is not None:
        conn.execute(
            """
            INSERT INTO factor_contributions
            (week_start, sku_id, sku_name, factor_name, factor_type, delta_qty, direction, notes)
            VALUES (?,?,?,?,?,?,?,?)
            """,
            (
                str(week_start),
                str(sku_id),
                str(sku_name or ""),
                str(factor_name),
                str(factor_type),
                float(delta_qty),
                str(direction or ("正向" if float(delta_qty) > 0 else ("负向" if float(delta_qty) < 0 else "无"))),
                str(notes),
            ),
        )
    else:
        conn.execute(
            "INSERT INTO factor_contributions (sku_id, week_start, factor_name, factor_type, delta_qty, notes) VALUES (?,?,?,?,?,?)",
            (str(sku_id), str(week_start), str(factor_name), str(factor_type), float(delta_qty), str(notes)),
        )


# ── 6. forecast_versions ─────────────────────────────────────────────────────


def publish_forecast_version(
    conn: sqlite3.Connection,
    *,
    version: str,
    batch_id: str,
    published_at: str,
    trigger_by: str,
    scope_text: str,
    event_count: int,
    baseline_wape: float | None,
    adjusted_wape: float | None,
    fva: float | None,
    notes: str,
) -> None:
    """原子归档旧已发布版本并发布新预测版本。"""
    conn.execute("UPDATE forecast_versions SET status = '已归档' WHERE status = '已发布'")
    conn.execute(
        """
        INSERT INTO forecast_versions
        (version, batch_id, published_at, trigger_by, scope_text, event_count, baseline_wape, adjusted_wape, fva, status, notes)
        VALUES (?,?,?,?,?,?,?,?,?,'已发布',?)
        """,
        (
            str(version),
            str(batch_id),
            str(published_at),
            str(trigger_by),
            str(scope_text),
            int(event_count),
            baseline_wape,
            adjusted_wape,
            fva,
            str(notes),
        ),
    )


def rollback_published_forecast_version(conn: sqlite3.Connection, target_version: str) -> None:
    conn.execute("UPDATE forecast_versions SET status = '已归档' WHERE status = '已发布'")
    conn.execute("UPDATE forecast_versions SET status = '已发布' WHERE version = ?", (str(target_version),))


def update_active_forecast_version_event_count(conn: sqlite3.Connection, adopted_count: int) -> None:
    conn.execute(
        "UPDATE forecast_versions SET event_count = ? WHERE version = (SELECT active_version FROM enterprise_config WHERE id = 1)",
        (int(adopted_count),),
    )


# ── 8. event_weekly_impacts (Wave 11) ────────────────────────────────────────


def insert_event_weekly_impact(
    conn: sqlite3.Connection,
    *,
    event_id: str,
    week_start: str,
    week_end: str,
    sku_id: str,
    delta_qty: float,
    status: str,
    event_type: str,
    notes: str,
) -> None:
    conn.execute(
        """
        INSERT INTO event_weekly_impacts
        (event_id, week_start, week_end, sku_id, delta_qty, status, event_type, notes)
        VALUES (?,?,?,?,?,?,?,?)
        """,
        (str(event_id), str(week_start), str(week_end), str(sku_id), float(delta_qty), str(status), str(event_type), str(notes)),
    )


def update_event_weekly_impacts_notes(conn: sqlite3.Connection, event_id: str, notes: str) -> int:
    cur = conn.execute(
        "UPDATE event_weekly_impacts SET notes = ? WHERE event_id = ?",
        (str(notes), str(event_id)),
    )
    return int(cur.rowcount or 0)


def update_event_weekly_impacts_status(conn: sqlite3.Connection, event_id: str, status: str) -> int:
    cur = conn.execute(
        "UPDATE event_weekly_impacts SET status = ? WHERE event_id = ?",
        (str(status), str(event_id)),
    )
    return int(cur.rowcount or 0)


def delete_event_weekly_impacts(conn: sqlite3.Connection, event_id: str) -> int:
    cur = conn.execute("DELETE FROM event_weekly_impacts WHERE event_id = ?", (str(event_id),))
    return int(cur.rowcount or 0)


# ── 9. factor_definitions (Wave 11) ──────────────────────────────────────────


def insert_factor_definition(conn: sqlite3.Connection, row: Mapping[str, Any]) -> None:
    cols = (
        "factor_id", "factor_name", "factor_type", "source_mode", "future_availability",
        "applicable_categories_json", "lag_weeks", "corr_threshold", "vif_threshold",
        "formula_spec_json", "description", "is_enabled", "is_builtin", "owner", "updated_at",
    )
    ph = ", ".join("?" for _ in cols)
    conn.execute(
        f"INSERT INTO factor_definitions ({', '.join(cols)}) VALUES ({ph}) ON CONFLICT DO NOTHING",
        tuple(row[c] for c in cols),
    )


def update_factor_definition(conn: sqlite3.Connection, factor_id: str, row: Mapping[str, Any]) -> int:
    cols = (
        "factor_type", "source_mode", "future_availability", "applicable_categories_json",
        "lag_weeks", "corr_threshold", "vif_threshold", "formula_spec_json", "description",
        "is_enabled", "owner", "updated_at",
    )
    set_sql = ", ".join(f"{c} = ?" for c in cols)
    cur = conn.execute(
        f"UPDATE factor_definitions SET {set_sql} WHERE factor_id = ?",
        tuple(row[c] for c in cols) + (str(factor_id),),
    )
    return int(cur.rowcount or 0)


def enable_factor_definition_by_name(conn: sqlite3.Connection, factor_name: str, *, updated_at: str) -> int:
    cur = conn.execute(
        "UPDATE factor_definitions SET is_enabled = 1, updated_at = ? WHERE factor_name = ?",
        (str(updated_at), str(factor_name)),
    )
    return int(cur.rowcount or 0)


# ── 10. factor_logs (Wave 11) ────────────────────────────────────────────────


def insert_factor_log(
    conn: sqlite3.Connection,
    *,
    logged_at: str,
    factor_name: str,
    correlation: float | None,
    vif: float | None,
    verdict: str,
    reason: str,
    trigger_by: str,
    owner: str,
    batch_id: str,
) -> None:
    conn.execute(
        """
        INSERT INTO factor_logs
        (logged_at, factor_name, correlation, vif, verdict, reason, trigger_by, owner, batch_id)
        VALUES (?,?,?,?,?,?,?,?,?)
        """,
        (str(logged_at), str(factor_name), correlation, vif, str(verdict), str(reason), str(trigger_by), str(owner), str(batch_id)),
    )


# ── 11. factor_values (Wave 11) ──────────────────────────────────────────────


def delete_factor_values(
    conn: sqlite3.Connection,
    factor_name: str,
    *,
    data_source: str | None = None,
) -> int:
    if data_source is not None:
        cur = conn.execute(
            "DELETE FROM factor_values WHERE factor_name = ? AND data_source = ?",
            (str(factor_name), str(data_source)),
        )
    else:
        cur = conn.execute("DELETE FROM factor_values WHERE factor_name = ?", (str(factor_name),))
    return int(cur.rowcount or 0)


def insert_factor_value(
    conn: sqlite3.Connection,
    *,
    sku_id: str,
    week_start: str,
    factor_name: str,
    value: float | None,
    is_missing: str = "否",
    data_source: str = "",
    week_end: str | None = None,
    sku_name: str | None = None,
    unit: str | None = None,
    notes: str | None = None,
) -> None:
    if week_end is not None or sku_name is not None or unit is not None or notes is not None:
        conn.execute(
            """
            INSERT INTO factor_values
            (week_start, week_end, sku_id, sku_name, factor_name, value, unit, data_source, is_missing, notes)
            VALUES (?,?,?,?,?,?,?,?,?,?)
            """,
            (
                str(week_start), str(week_end or ""), str(sku_id), str(sku_name or ""),
                str(factor_name), value, str(unit or ""), str(data_source), str(is_missing), str(notes or ""),
            ),
        )
    else:
        conn.execute(
            "INSERT INTO factor_values (sku_id, week_start, factor_name, value, is_missing, data_source) VALUES (?,?,?,?,?,?)",
            (str(sku_id), str(week_start), str(factor_name), value, str(is_missing), str(data_source)),
        )


# ── 12. sku_consensus_overrides (Wave 11) ────────────────────────────────────


def upsert_sku_consensus_override(
    conn: sqlite3.Connection,
    *,
    version: str,
    week_start: str,
    sku_id: str,
    override_qty: float,
    note: str,
    updated_by: str,
    updated_at: str,
) -> None:
    conn.execute(
        """
        INSERT INTO sku_consensus_overrides (version, week_start, sku_id, override_qty, note, updated_by, updated_at)
        VALUES (?,?,?,?,?,?,?)
        ON CONFLICT(version, week_start, sku_id) DO UPDATE SET
            override_qty=excluded.override_qty,
            note=excluded.note,
            updated_by=excluded.updated_by,
            updated_at=excluded.updated_at
        """,
        (str(version), str(week_start), str(sku_id), float(override_qty), str(note), str(updated_by), str(updated_at)),
    )


def update_sku_consensus_override_qty(
    conn: sqlite3.Connection,
    *,
    version: str,
    week_start: str,
    sku_id: str,
    override_qty: float,
    updated_by: str,
    updated_at: str,
) -> int:
    cur = conn.execute(
        "UPDATE sku_consensus_overrides SET override_qty = ?, updated_by = ?, updated_at = ? WHERE version = ? AND week_start = ? AND sku_id = ?",
        (float(override_qty), str(updated_by), str(updated_at), str(version), str(week_start), str(sku_id)),
    )
    return int(cur.rowcount or 0)


def delete_sku_consensus_override(
    conn: sqlite3.Connection,
    *,
    version: str,
    week_start: str,
    sku_id: str,
) -> int:
    cur = conn.execute(
        "DELETE FROM sku_consensus_overrides WHERE version = ? AND week_start = ? AND sku_id = ?",
        (str(version), str(week_start), str(sku_id)),
    )
    return int(cur.rowcount or 0)


def delete_future_sku_consensus_overrides(
    conn: sqlite3.Connection,
    sku_id: str,
    from_week_start: str,
) -> int:
    cur = conn.execute(
        "DELETE FROM sku_consensus_overrides WHERE sku_id = ? AND week_start >= ?",
        (str(sku_id), str(from_week_start)),
    )
    return int(cur.rowcount or 0)


# ── 13. sku_model_selection (Wave 11) ────────────────────────────────────────


def upsert_sku_model_selection_full(conn: sqlite3.Connection, row: Mapping[str, Any]) -> None:
    cols = (
        "sku_id", "sku_name", "selected_model", "wape_baseline", "wape_with_events", "fva", "mae",
        "runner_up_model", "runner_up_wape", "selection_reason", "history_weeks",
        "bias_baseline", "bias_with_events", "degrade_note", "notes",
    )
    ph = ", ".join("?" for _ in cols)
    upd = ", ".join(f"{c}=excluded.{c}" for c in cols if c != "sku_id")
    conn.execute(
        f"INSERT INTO sku_model_selection ({', '.join(cols)}) VALUES ({ph}) ON CONFLICT(sku_id) DO UPDATE SET {upd}",
        tuple(row[c] for c in cols),
    )


def insert_sku_model_selection_override(
    conn: sqlite3.Connection,
    *,
    sku_id: str,
    selected_model: str,
    runner_up_model: str,
    selection_reason: str,
    history_weeks: int,
    notes: str,
) -> None:
    conn.execute(
        "INSERT INTO sku_model_selection (sku_id, selected_model, runner_up_model, selection_reason, history_weeks, notes) VALUES (?,?,?,?,?,?)",
        (str(sku_id), str(selected_model), str(runner_up_model), str(selection_reason), int(history_weeks), str(notes)),
    )


def update_sku_model_selection_override(
    conn: sqlite3.Connection,
    *,
    sku_id: str,
    selected_model: str,
    selection_reason: str,
    notes: str,
) -> int:
    cur = conn.execute(
        "UPDATE sku_model_selection SET selected_model = ?, selection_reason = ?, notes = ? WHERE sku_id = ?",
        (str(selected_model), str(selection_reason), str(notes), str(sku_id)),
    )
    return int(cur.rowcount or 0)


# ─────────────────────────────────────────────────────────────────────────────
# SCM v2 CQRS 只读查询（P1-2）：历史发运事实读 Doris；预测/共识写保留 PG
# ─────────────────────────────────────────────────────────────────────────────

def list_shipment_history_warehouse(
    tenant_id: str,
    *,
    factory_code: str | None = None,
    item_code: str | None = None,
    warehouse_code: str | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    limit: int | None = None,
) -> list[dict[str, Any]]:
    from backend.app.db.warehouse_client import get_warehouse_client

    filters: dict[str, Any] = {}
    if factory_code:
        filters["factory_code"] = factory_code
    if item_code:
        filters["item_code"] = item_code
    if warehouse_code:
        filters["warehouse_code"] = warehouse_code
    where_parts: list[str] = []
    params: list[Any] = []
    if date_from:
        where_parts.append("ship_date >= ?")
        params.append(date_from)
    if date_to:
        where_parts.append("ship_date <= ?")
        params.append(date_to)
    return get_warehouse_client().table(
        "dwd_scm_shipment_daily",
        tenant_id,
        filters=filters or None,
        where=" AND ".join(where_parts) if where_parts else None,
        params=tuple(params) if params else None,
        order_by="ship_date",
        limit=limit,
    )


def compute_mts_daily_forecast_warehouse(
    tenant_id: str,
    *,
    factory_code: str | None = None,
    item_code: str | None = None,
    date_from: str | None = "2026-12-05",
    date_to: str | None = "2027-01-03",
    window_days: int = 30,
) -> dict[str, float]:
    """按 DWD 历史发运计算 MTS 日均预测（Σshipped / window_days），确定性供求解器使用。"""
    rows = list_shipment_history_warehouse(
        tenant_id,
        factory_code=factory_code,
        item_code=item_code,
        date_from=date_from,
        date_to=date_to,
    )
    totals: dict[str, float] = {}
    for r in rows:
        code = str(r.get("item_code") or "")
        totals[code] = totals.get(code, 0.0) + float(r.get("shipped_qty") or 0)
    days = max(1, int(window_days))
    return {k: round(v / days, 6) for k, v in sorted(totals.items())}
