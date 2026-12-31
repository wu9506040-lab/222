"""
v12.7 FVA（Forecast Value Added，预测价值增值）与人工干预偏差审计服务
- 严守原则：绝不向前端外显原始统计基线预测曲线/数值，仅输出各环节精度改善百分点（pp）与偏差方向
- 数据来源：sku_model_selection、forecast_versions、sku_consensus_overrides
- 联动：计算结果自动回流至 accountability.py 跨部门权责记分卡
"""
from __future__ import annotations

import sqlite3
from typing import Any
import logging
_LOG = logging.getLogger(__name__)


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
    except Exception as _exc:
        _LOG.debug("ignored non-fatal error in services/fva_audit.py:51: %s", _exc)

    sku_items: list[dict[str, Any]] = []
    fva_vals: list[float] = []
    measured_wb_vals: list[float] = []
    measured_we_vals: list[float] = []
    bias_vals: list[float] = []

    for r in rows:
        wb_raw = r["wape_baseline"]
        we_raw = r["wape_with_events"]
        # 严格仅在同时具备基线与含事件实测 WAPE 的 SKU 上统计 FVA，杜绝将 NULL 补 0 拉偏均值
        if wb_raw is not None and we_raw is not None:
            wb = float(wb_raw)
            we = float(we_raw)
            fva_pp = round(wb - we, 2)
        else:
            wb = None
            we = None
            fva_pp = 0.0

        bias_raw = r["bias_with_events"] if r["bias_with_events"] is not None else r["bias_baseline"]
        bias_pct = round(float(bias_raw or 0.0), 2)
        is_outlier = bool(
            (wb is not None and wb > 200.0)
            or (we is not None and we > 200.0)
            or abs(fva_pp) > 100.0
            or abs(bias_pct) > 200.0
        )
        outlier_note = "极端偏差（小样本或口径异常，已拦截不计入均值）" if is_outlier else ""
        if wb is not None and we is not None and not is_outlier:
            measured_wb_vals.append(wb)
            measured_we_vals.append(we)
            fva_vals.append(fva_pp)
        if not is_outlier:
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
                "verdict": "离群待核查" if is_outlier else verdict,
                "is_outlier": is_outlier,
                "outlier_note": outlier_note,
            }
        )

    avg_wape_baseline = round(sum(measured_wb_vals) / len(measured_wb_vals), 1) if measured_wb_vals else 0.0
    avg_wape_with_events = round(sum(measured_we_vals) / len(measured_we_vals), 1) if measured_we_vals else 0.0
    avg_fva_pp = round(avg_wape_baseline - avg_wape_with_events, 2) if measured_wb_vals else 0.0
    measured_sku_count = len(measured_wb_vals)

    # 真实 AI 多模型基线平均回测误差 vs Naive 基准（与是否存在未来事件实绩无关，诚实量化模型自身增值）
    all_ai_wapes = [
        float(r["wape_baseline"])
        for r in rows
        if r["wape_baseline"] is not None and 0 < float(r["wape_baseline"]) <= 200.0
    ]
    avg_ai_wape = round(sum(all_ai_wapes) / len(all_ai_wapes), 1) if all_ai_wapes else 0.0
    naive_wape: float | None = None
    try:
        n_row = conn.execute("SELECT backtest_wape FROM model_pool WHERE model_name = 'Naive'").fetchone()
        if n_row and n_row["backtest_wape"] is not None and float(n_row["backtest_wape"]) > 0:
            naive_wape = round(float(n_row["backtest_wape"]), 1)
    except Exception as _exc:
        _LOG.debug("ignored non-fatal error in services/fva_audit.py:134: %s", _exc)
    model_vs_naive_gain_pp: float | None = (
        round(naive_wape - avg_ai_wape, 1) if (naive_wape is not None and avg_ai_wape > 0) else None
    )
    event_fva_realized = measured_sku_count > 0
    outlier_count = sum(1 for x in sku_items if x.get("is_outlier"))

    # 统计已采纳的商业事件数（与 /demand/overview 同源）
    adopted_event_count = 0
    try:
        if factory and factory != "all":
            ev_row = conn.execute(
                "SELECT COUNT(*) AS cnt FROM demand_events WHERE status = '已采纳' AND (sku_id = 'ALL' OR sku_id IN (SELECT sku_id FROM skus WHERE factory_code = ?))",
                (factory,),
            ).fetchone()
        else:
            ev_row = conn.execute("SELECT COUNT(*) AS cnt FROM demand_events WHERE status = '已采纳'").fetchone()
        adopted_event_count = int(ev_row["cnt"] or 0) if ev_row else 0
    except Exception:
        adopted_event_count = 0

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
    except Exception as _exc:
        _LOG.debug("ignored non-fatal error in services/fva_audit.py:181: %s", _exc)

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

    if measured_sku_count > 0:
        verb = "降至" if avg_fva_pp >= 0 else "升至"
        headline = (
            f"已采纳 {adopted_event_count} 条商业事件 + {sum(override_counts.values())} 次单品手改，"
            f"实测 {measured_sku_count} 款 SKU 模型误差由 {avg_wape_baseline:.1f}% {verb} {avg_wape_with_events:.1f}%"
            f"（净改善 {avg_fva_pp:+.2f} pp · {pos_cnt} 款正向 / {neg_cnt} 款负向）"
        )
    else:
        gain_txt = f"较 Naive 基准回测降误差 {model_vs_naive_gain_pp:+.1f} pp，" if model_vs_naive_gain_pp is not None else "暂无 Naive 基准对比，"
        headline = (
            f"已采纳 {adopted_event_count} 条商业事件 + {sum(override_counts.values())} 次单品手改；"
            f"AI 多模型{gain_txt}均误差 {avg_ai_wape:.1f}%；"
            f"未来事件 FVA 待出库实绩回流后自动核验"
        )

    return {
        "factory": factory,
        "summary": {
            "total_skus": len(sku_items),
            "measured_sku_count": measured_sku_count,
            "outlier_count": outlier_count,
            "has_real_fva_samples": measured_sku_count > 0,
            "event_fva_realized": event_fva_realized,
            "avg_ai_wape": avg_ai_wape,
            "naive_wape": naive_wape,
            "model_vs_naive_gain_pp": model_vs_naive_gain_pp,
            "avg_wape_baseline": avg_wape_baseline,
            "avg_wape_with_events": avg_wape_with_events,
            "avg_fva_pp": avg_fva_pp,
            "avg_bias_pct": avg_bias_pct,
            "bias_direction": bias_direction,
            "value_adding_count": pos_cnt,
            "value_destroying_count": neg_cnt,
            "neutral_count": neutral_cnt,
            "adopted_event_count": adopted_event_count,
            "total_manual_overrides": sum(override_counts.values()),
            "fva_score": fva_score,
            "headline": headline,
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

    from backend.app.db.connection import get_as_of_date

    as_of_day = get_as_of_date(conn)[:10]

    cleared = 0
    try:
        from backend.app.db.repositories import demand_forecast_repo
        cleared = demand_forecast_repo.delete_future_sku_consensus_overrides(conn, sid, as_of_day)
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


def _load_bias_policy(conn: sqlite3.Connection) -> tuple[float, float]:
    try:
        from backend.app.services import planning_policy

        pol = planning_policy.get_shared_policy(conn)["policy"]
        return (
            max(1.0, float(pol.get("bias_trigger_threshold_pct", 5.0))),
            max(0.1, min(1.0, float(pol.get("bias_damping_ratio", 0.5)))),
        )
    except Exception:
        return 5.0, 0.5


def get_bias_correction_preview(
    conn: sqlite3.Connection,
    *,
    factory: str = "all",
    damping_ratio: float | None = None,
) -> dict[str, Any]:
    """诊断持续性乐观/保守预测偏差，测算未来 8 周阻尼纠偏的箱数与库存资金释放。"""
    import json
    from collections import defaultdict
    from backend.app.services import consensus as _consensus_svc, forecasting as _fc_svc

    fac = (factory or "all").strip() or "all"
    threshold_pct, pol_damping = _load_bias_policy(conn)
    eff_damping = pol_damping if damping_ratio is None else max(0.1, min(1.0, float(damping_ratio)))
    _, bias_4w = _consensus_svc.recent_backtest(conn, factory=fac)
    bias_4w = round(float(bias_4w), 1)
    triggered = abs(bias_4w) >= threshold_pct
    corr_pct = round(-bias_4w * eff_damping, 2) if triggered else 0.0
    factor = max(0.5, min(1.5, 1.0 + corr_pct / 100.0))

    ver = _fc_svc._resolve_version(conn, None)
    weekly_rows = _fc_svc.get_three_layer_weekly_rows(conn, version=ver, factory=fac)
    all_ws = sorted({str(r["week_start"])[:10] for r in weekly_rows})[:8]
    w8 = set(all_ws)

    sku_meta = {
        str(r["sku_id"]): {
            "sku_name": str(r["sku_name"] or r["sku_id"]),
            "category": str(r["category"] or "其他"),
            "main_channel": str(r["main_channel"] or "默认渠道"),
            "unit_cost": float(r["unit_cost"] or 45.0),
        }
        for r in conn.execute(
            "SELECT sku_id, sku_name, category, main_channel, COALESCE(unit_cost, 45.0) AS unit_cost "
            "FROM skus WHERE (? = 'all' OR factory_code = ?)",
            (fac, fac),
        ).fetchall()
    }

    before_total = 0.0
    after_total = 0.0
    excess_cases = 0.0
    freed_capital = 0.0
    full_excess_cases = 0.0
    full_excess_capital = 0.0
    # 真实偏差对应的全量多备/少备比例：高估 +b% 时多备占比 = b/(100+b)；低估 -b% 时缺口占比 = b/100
    full_bias_ratio = (bias_4w / (100.0 + bias_4w)) if bias_4w > 0 else (bias_4w / 100.0)
    by_cat: dict[str, dict[str, float]] = defaultdict(lambda: {"before": 0.0, "delta": 0.0, "capital": 0.0})
    by_channel: dict[str, dict[str, float]] = defaultdict(lambda: {"before": 0.0, "delta": 0.0, "capital": 0.0})
    for r in weekly_rows:
        ws = str(r["week_start"])[:10]
        if ws not in w8:
            continue
        sid = str(r["sku_id"])
        qty = max(0.0, float(r.get("current_qty") or 0.0))
        new_qty = round(qty * factor, 1) if triggered else qty
        delta = qty - new_qty
        meta = sku_meta.get(sid) or {"category": "其他", "main_channel": "默认渠道", "unit_cost": 45.0}
        cap_delta = delta * float(meta["unit_cost"])
        full_delta = qty * full_bias_ratio if triggered else 0.0
        before_total += qty
        after_total += new_qty
        excess_cases += delta
        freed_capital += cap_delta
        full_excess_cases += full_delta
        full_excess_capital += full_delta * float(meta["unit_cost"])
        by_cat[meta["category"]]["before"] += qty
        by_cat[meta["category"]]["delta"] += delta
        by_cat[meta["category"]]["capital"] += cap_delta
        by_channel[meta["main_channel"]]["before"] += qty
        by_channel[meta["main_channel"]]["delta"] += delta
        by_channel[meta["main_channel"]]["capital"] += cap_delta

    active_state = None
    try:
        kv = conn.execute("SELECT val FROM system_kv WHERE k = ?", (f"bias_correction_active:{fac}",)).fetchone()
        if kv and kv["val"]:
            active_state = json.loads(str(kv["val"]))
    except Exception:
        active_state = None

    return {
        "factory": fac,
        "version": ver,
        "horizon_weeks": len(all_ws),
        "weeks": all_ws,
        "bias_4w_pct": bias_4w,
        "threshold_pct": threshold_pct,
        "damping_ratio": eff_damping,
        "triggered": triggered,
        "recommended_adjustment_pct": corr_pct,
        "before_8w_total": round(before_total, 1),
        "after_8w_total": round(after_total, 1),
        "excess_cases_8w": round(excess_cases, 1),
        "freed_capital_yuan": round(freed_capital, 0),
        "full_excess_cases_8w": round(full_excess_cases, 1),
        "full_excess_capital_yuan": round(full_excess_capital, 0),
        "cost_basis_note": "按各 SKU 单位生产成本核算（区别于销售金额）",
        "category_drivers": sorted(
            [
                {
                    "category": k,
                    "before_qty": round(v["before"], 1),
                    "adjust_qty": round(-v["delta"], 1),
                    "capital_delta_yuan": round(v["capital"], 0),
                }
                for k, v in by_cat.items()
            ],
            key=lambda x: -abs(x["capital_delta_yuan"]),
        ),
        "channel_drivers": sorted(
            [
                {
                    "channel": k,
                    "before_qty": round(v["before"], 1),
                    "adjust_qty": round(-v["delta"], 1),
                    "capital_delta_yuan": round(v["capital"], 0),
                }
                for k, v in by_channel.items()
            ],
            key=lambda x: -abs(x["capital_delta_yuan"]),
        ),
        "active_correction": active_state,
    }


def apply_bias_correction(
    conn: sqlite3.Connection,
    *,
    factory: str = "all",
    damping_ratio: float | None = None,
    actor: str = "需求计划主管",
) -> dict[str, Any]:
    """对未来 8 周共识预测执行可回滚的系统性偏差阻尼纠偏。"""
    import json
    import uuid
    from backend.app.db.cache import bump_write_version
    from backend.app.db.connection import append_audit, now_iso
    from backend.app.services import forecasting as _fc_svc

    preview = get_bias_correction_preview(conn, factory=factory, damping_ratio=damping_ratio)
    fac = preview["factory"]
    if not preview["triggered"]:
        raise ValueError(f"当前偏差 {preview['bias_4w_pct']:+.1f}% 未达到触发阈值 ±{preview['threshold_pct']:.1f}%，无需纠偏")
    ver = preview["version"]
    w8 = set(preview["weeks"])
    factor = max(0.5, min(1.5, 1.0 + float(preview["recommended_adjustment_pct"]) / 100.0))
    weekly_rows = _fc_svc.get_three_layer_weekly_rows(conn, version=ver, factory=fac)

    # 先备份既有 override，保证撤销 100% 精确还原
    kv_key = f"bias_correction_active:{fac}"
    prev_kv = conn.execute("SELECT val FROM system_kv WHERE k = ?", (kv_key,)).fetchone()
    if prev_kv and prev_kv["val"]:
        revert_bias_correction(conn, factory=fac, actor=actor)
        weekly_rows = _fc_svc.get_three_layer_weekly_rows(conn, version=ver, factory=fac)

    backup_rows: list[dict[str, Any]] = []
    ts = now_iso()
    corr_id = f"BIAS-{uuid.uuid4().hex[:8].upper()}"
    written = 0
    for r in weekly_rows:
        ws = str(r["week_start"])[:10]
        if ws not in w8:
            continue
        sid = str(r["sku_id"])
        cur_q = max(0.0, float(r.get("current_qty") or 0.0))
        new_q = round(cur_q * factor, 1)
        ex = conn.execute(
            "SELECT override_qty, note, updated_by, updated_at FROM sku_consensus_overrides WHERE version = ? AND week_start = ? AND sku_id = ?",
            (ver, ws, sid),
        ).fetchone()
        backup_rows.append(
            {
                "version": ver,
                "week_start": ws,
                "sku_id": sid,
                "existed": ex is not None,
                "prev": dict(ex) if ex is not None else None,
            }
        )
        from backend.app.db.repositories import demand_forecast_repo
        demand_forecast_repo.upsert_sku_consensus_override(
            conn,
            version=ver,
            week_start=ws,
            sku_id=sid,
            override_qty=new_q,
            note=f"系统性偏差自动纠偏 {preview['recommended_adjustment_pct']:+.2f}% ({corr_id})",
            updated_by=actor,
            updated_at=ts,
        )
        written += 1

    meta = {
        "correction_id": corr_id,
        "factory": fac,
        "version": ver,
        "applied_at": ts,
        "actor": actor,
        "bias_4w_pct": preview["bias_4w_pct"],
        "adjustment_pct": preview["recommended_adjustment_pct"],
        "damping_ratio": preview["damping_ratio"],
        "before_8w_total": preview["before_8w_total"],
        "after_8w_total": preview["after_8w_total"],
        "excess_cases_8w": preview["excess_cases_8w"],
        "freed_capital_yuan": preview["freed_capital_yuan"],
        "rows_written": written,
    }
    from backend.app.db.repositories import enterprise_config_repo
    enterprise_config_repo.set_kv(conn, kv_key, json.dumps(meta, ensure_ascii=False), updated_at=ts)
    enterprise_config_repo.set_kv(conn, f"bias_correction_backup:{fac}", json.dumps(backup_rows, ensure_ascii=False), updated_at=ts)
    append_audit(
        conn,
        actor=actor,
        action_type="需求预测偏差自动纠偏",
        target_obj=f"{corr_id} · {fac}",
        before_val=f"8周总预测 {preview['before_8w_total']:,.0f} 箱 (偏差 {preview['bias_4w_pct']:+.1f}%)",
        after_val=f"8周总预测 {preview['after_8w_total']:,.0f} 箱 (调幅 {preview['recommended_adjustment_pct']:+.2f}%，释资 ¥{preview['freed_capital_yuan']:,.0f})",
        approval_status="已生效",
        notes=f"写入 {written} 条单品周度覆盖，支持一键精确回滚",
    )
    bump_write_version(conn)
    return {**meta, "backup_count": len(backup_rows)}


def revert_bias_correction(
    conn: sqlite3.Connection,
    *,
    factory: str = "all",
    actor: str = "需求计划主管",
) -> dict[str, Any]:
    """一键精确撤销最近一次系统性偏差自动纠偏。"""
    import json
    from backend.app.db.cache import bump_write_version
    from backend.app.db.connection import append_audit

    fac = (factory or "all").strip() or "all"
    kv_key = f"bias_correction_active:{fac}"
    bk_key = f"bias_correction_backup:{fac}"
    bk_row = conn.execute("SELECT val FROM system_kv WHERE k = ?", (bk_key,)).fetchone()
    meta_row = conn.execute("SELECT val FROM system_kv WHERE k = ?", (kv_key,)).fetchone()
    if not bk_row or not bk_row["val"]:
        raise ValueError("当前没有可撤销的系统性偏差纠偏记录")
    backup_rows = json.loads(str(bk_row["val"]))
    meta = json.loads(str(meta_row["val"])) if (meta_row and meta_row["val"]) else {}

    restored = 0
    for item in backup_rows:
        ver, ws, sid = str(item["version"]), str(item["week_start"]), str(item["sku_id"])
        if item.get("existed") and item.get("prev"):
            prev = item["prev"]
            from backend.app.db.repositories import demand_forecast_repo
            demand_forecast_repo.upsert_sku_consensus_override(
                conn,
                version=ver, week_start=ws, sku_id=sid,
                override_qty=prev["override_qty"], note=prev["note"],
                updated_by=prev["updated_by"], updated_at=prev["updated_at"],
            )
        else:
            from backend.app.db.repositories import demand_forecast_repo
            demand_forecast_repo.delete_sku_consensus_override(conn, version=ver, week_start=ws, sku_id=sid)
        restored += 1

    from backend.app.db.repositories import enterprise_config_repo
    enterprise_config_repo.delete_kv_keys(conn, [kv_key, bk_key])
    append_audit(
        conn,
        actor=actor,
        action_type="撤销需求预测偏差纠偏",
        target_obj=str(meta.get("correction_id") or fac),
        before_val=f"调幅 {meta.get('adjustment_pct', 0):+.2f}%",
        after_val=f"精确还原 {restored} 条单品周度预测",
        approval_status="已撤销",
    )
    bump_write_version(conn)
    return {"reverted": True, "correction_id": meta.get("correction_id"), "restored_rows": restored}


from backend.app.core import hooks as _hooks

_hooks.register_hook("fva.get_audit_report", get_fva_audit_report)
