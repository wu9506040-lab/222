"""
v12.7 FVA（Forecast Value Added，预测价值增值）与人工干预偏差审计服务
- 严守原则：绝不向前端外显原始统计基线预测曲线/数值，仅输出各环节精度改善百分点（pp）与偏差方向
- 数据来源：sku_model_selection、forecast_versions、sku_consensus_overrides
- 联动：计算结果自动回流至 accountability.py 跨部门权责记分卡
"""
from __future__ import annotations

import sqlite3
from typing import Any


def get_fva_audit_report(conn: sqlite3.Connection, *, factory: str = "all") -> dict[str, Any]:
    """统计“统计预测 -> 事件修正 -> 人工共识覆盖”各环节的预测价值增值（FVA）与偏差归因。"""
    sku_filter = ""
    params: list[Any] = []
    if factory and factory != "all":
        sku_filter = " WHERE s.factory_code = ?"
        params.append(factory)

    rows = [
        dict(r)
        for r in conn.execute(
            f"""
            SELECT
                m.sku_id,
                COALESCE(m.sku_name, s.sku_name, m.sku_id) AS sku_name,
                COALESCE(s.category, '') AS category,
                COALESCE(s.main_channel, '') AS main_channel,
                COALESCE(m.selected_model, '') AS selected_model,
                m.wape_baseline AS wape_baseline,
                m.wape_with_events AS wape_with_events,
                m.fva AS fva_raw,
                m.bias_baseline AS bias_baseline,
                m.bias_with_events AS bias_with_events
            FROM sku_model_selection m
            LEFT JOIN skus s ON s.sku_id = m.sku_id
            {sku_filter}
            """,
            params,
        ).fetchall()
    ]

    # 统计人工共识覆盖次数（不暴露基线原始值，只统计覆盖频次与方向）
    override_counts: dict[str, int] = {}
    try:
        for r in conn.execute(
            "SELECT sku_id, COUNT(*) AS cnt FROM sku_consensus_overrides GROUP BY sku_id"
        ).fetchall():
            override_counts[str(r["sku_id"])] = int(r["cnt"] or 0)
    except Exception:
        pass

    sku_items: list[dict[str, Any]] = []
    fva_vals: list[float] = []
    bias_vals: list[float] = []

    for r in rows:
        wb_raw = r["wape_baseline"]
        we_raw = r["wape_with_events"]
        # 严格由已实测 wape_baseline - wape_with_events 计算真实 FVA（百分点 pp），绝不把 NULL 当 0% 也不做错误 100 倍放大
        if wb_raw is not None and we_raw is not None:
            wb = float(wb_raw)
            we = float(we_raw)
            fva_pp = round(wb - we, 2)
        else:
            fva_pp = 0.0

        bias_raw = r["bias_with_events"] if r["bias_with_events"] is not None else r["bias_baseline"]
        bias_pct = round(float(bias_raw or 0.0), 2)
        fva_vals.append(fva_pp)
        bias_vals.append(bias_pct)

        if fva_pp >= 0.5:
            verdict = "正向增值"
        elif fva_pp <= -0.5:
            verdict = "负向噪音"
        else:
            verdict = "中性持平"

        ai_wape = round(float(wb_raw), 1) if wb_raw is not None else None
        manual_wape = round(float(we_raw), 1) if we_raw is not None else None
        ov_cnt = override_counts.get(str(r["sku_id"]), 0)
        if fva_pp <= -0.5:
            winner = "AI更准"
            adopt_advice = "建议回退采纳AI"
        elif fva_pp >= 0.5:
            winner = "人工更准"
            adopt_advice = "采纳人工共识"
        else:
            winner = "持平"
            adopt_advice = "维持现状"

        sku_items.append(
            {
                "sku_id": str(r["sku_id"]),
                "sku_name": str(r["sku_name"]),
                "category": str(r["category"]),
                "main_channel": str(r["main_channel"]),
                "selected_model": str(r["selected_model"]),
                "wape_baseline": ai_wape,
                "wape_with_events": manual_wape,
                "fva_pp": fva_pp,
                "bias_pct": bias_pct,
                "bias_label": "偏乐观(高估)" if bias_pct > 2.0 else ("偏保守(低估)" if bias_pct < -2.0 else "均衡无偏"),
                "override_count": ov_cnt,
                "winner": winner,
                "adopt_advice": adopt_advice,
                "verdict": verdict,
            }
        )

    avg_fva_pp = round(sum(fva_vals) / len(fva_vals), 2) if fva_vals else 0.0
    # 与 /demand 指标卡及经营总览统一采用同一套真实回测 Bias（SUM(pred - actual) / SUM(|actual|) * 100%）
    from backend.app.services import consensus as _consensus_svc

    _, unified_bias = _consensus_svc.recent_backtest(conn, factory=factory)
    avg_bias_pct = round(float(unified_bias), 1)
    pos_cnt = sum(1 for x in sku_items if x["fva_pp"] >= 0.5)
    neg_cnt = sum(1 for x in sku_items if x["fva_pp"] <= -0.5)
    neutral_cnt = len(sku_items) - pos_cnt - neg_cnt

    # 版本趋势（仅返回版本名、事件数与 FVA 改善幅度，单位已为百分点 pp，绝不再乘 100）
    version_trend: list[dict[str, Any]] = []
    try:
        vrows = conn.execute(
            "SELECT version, published_at, event_count, fva, status "
            "FROM forecast_versions ORDER BY published_at DESC LIMIT 6"
        ).fetchall()
        for vr in reversed(vrows):
            vf = float(vr["fva"] or 0.0)
            vf_pp = round(vf, 2)
            version_trend.append(
                {
                    "version": str(vr["version"]),
                    "published_at": str(vr["published_at"] or "")[:10],
                    "event_count": int(vr["event_count"] or 0),
                    "fva_pp": vf_pp,
                    "status": str(vr["status"] or ""),
                }
            )
    except Exception:
        pass

    # FVA 综合分（0-100，用于回流 accountability 记分卡）
    # 基准 78 分，正向 FVA 加分，负向噪音 SKU 占比过高与显著高估偏差扣分
    neg_ratio = (neg_cnt / len(sku_items)) if sku_items else 0.0
    fva_score = round(
        max(35.0, min(100.0, 78.0 + avg_fva_pp * 3.0 - neg_ratio * 25.0 - max(0.0, abs(avg_bias_pct) - 3.0) * 1.2)),
        1,
    )

    negative_top = sorted([x for x in sku_items if x["fva_pp"] < 0], key=lambda x: x["fva_pp"])[:5]
    positive_top = sorted([x for x in sku_items if x["fva_pp"] > 0], key=lambda x: -x["fva_pp"])[:5]

    if avg_bias_pct > 2.5:
        bias_direction = f"整体偏乐观（系统性高估 +{avg_bias_pct:.1f}%）"
    elif avg_bias_pct < -2.5:
        bias_direction = f"整体偏保守（系统性低估 {avg_bias_pct:.1f}%）"
    else:
        bias_direction = f"预测偏差均衡（{avg_bias_pct:+.1f}%）"

    return {
        "factory": factory,
        "summary": {
            "total_skus": len(sku_items),
            "avg_fva_pp": avg_fva_pp,
            "avg_bias_pct": avg_bias_pct,
            "bias_direction": bias_direction,
            "value_adding_count": pos_cnt,
            "value_destroying_count": neg_cnt,
            "neutral_count": neutral_cnt,
            "total_manual_overrides": sum(override_counts.values()),
            "fva_score": fva_score,
            "headline": (
                f"商业事件与共识策略平均带来 {avg_fva_pp:+.2f} pp 精度改善"
                f"（手改覆盖 {sum(override_counts.values())} 次 · {pos_cnt} 个 SKU 正向增值 / {neg_cnt} 个 SKU 产生负向噪音）"
            ),
        },
        "negative_fva_skus": negative_top,
        "positive_fva_skus": positive_top,
        "sku_items": sku_items,
        "version_trend": version_trend,
    }


def adopt_ai_for_sku(
    conn: sqlite3.Connection,
    *,
    sku_id: str,
    actor: str = "需求计划主管",
) -> dict[str, Any]:
    """对 FVA 为负（人工调整产生负向噪音）的 SKU 一键清除人工共识覆盖，恢复采纳 AI 系统建议值。"""
    from backend.app.db.connection import append_audit
    from backend.app.db.cache import bump_write_version

    sid = str(sku_id or "").strip()
    if not sid:
        raise ValueError("sku_id 不能为空")
    sku_row = conn.execute("SELECT sku_id, sku_name FROM skus WHERE sku_id = ?", (sid,)).fetchone()
    if not sku_row:
        raise ValueError(f"未找到商品 {sid}")
    sname = str(sku_row["sku_name"] or sid)

    as_of_row = conn.execute("SELECT as_of_date FROM enterprise_config WHERE id = 1").fetchone()
    as_of_day = str(as_of_row["as_of_date"])[:10] if as_of_row and as_of_row["as_of_date"] else "2026-12-07"

    cleared = 0
    try:
        cur = conn.execute(
            "DELETE FROM sku_consensus_overrides WHERE sku_id = ? AND week_start >= ?",
            (sid, as_of_day),
        )
        cleared = int(cur.rowcount or 0)
    except Exception:
        cleared = 0

    append_audit(
        conn,
        actor=actor,
        action_type="FVA历史复盘切换未来用AI",
        target_obj=f"{sid} / {sname}",
        before_val=f"未来周（≥{as_of_day}）存在 {cleared} 条人工共识覆盖",
        after_val=f"未来周（≥{as_of_day}）切换为采用 AI 系统预测（历史实绩与复盘记录保持不变）",
        approval_status="已生效",
        notes="依据历史 FVA 负向噪音复盘结论，对未来周清除人工覆盖、改用 AI 预测",
    )
    conn.commit()
    bump_write_version(conn)
    return {
        "sku_id": sid,
        "sku_name": sname,
        "as_of_date": as_of_day,
        "cleared_overrides": cleared,
        "message": (
            f"已将「{sname}」未来周（≥{as_of_day}）切换为采用 AI 预测（清除未来 {cleared} 条人工覆盖，历史数据不变）"
            if cleared > 0
            else f"「{sname}」未来周（≥{as_of_day}）当前已采用 AI 预测，历史复盘数据保持不变"
        ),
    }


from backend.app.core import hooks as _hooks

_hooks.register_hook("fva.get_audit_report", get_fva_audit_report)
