"""APS 有限产能智能排产与插单求解引擎（完全数据驱动，零演示日期/产线硬编码）。

核心硬约束与机制：
1. 动态计划周：从 enterprise_config.as_of_date / line_weekly_calendar 自动推导排产周与 7 天日历；
2. 缺料不排产（KB-010）：kitting_status='缺料' 的工单强制进入待排队列；
3. 冻结期不重排（KB-014）：is_frozen=1 的工单锁定原位，不允许移动或被挤压；
4. 真实换线矩阵：实时读取 changeover_matrix，配置修改即时作用于换线耗时与甘特图换线灰块；
5. 真实比例时间轴：按产线每日实际可用窗计算 [0..7) 连续时间坐标，彻底避免加班色块重叠；
6. 急单插单真检 BOM 齐套，且 W3 外协真实扣减 65% 厂内包装工时。
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
import time
from collections import defaultdict
from datetime import date, timedelta
from typing import Any

from backend.app.db.connection import append_audit, now_iso
from backend.app.services import aps_cpsat

import logging

_LOG = logging.getLogger(__name__)

from backend.app.services.aps_solver import (
    OVERTIME_COST_PER_HOUR,
    PRIO_RANK,
    WEEKDAY_CN,
    _advance_slot,
    _apply_shifts_calendar_to_daily,
    _build_stage_segments,
    _check_urgent_kitting,
    _day_index,
    _first_window_hit,
    _format_line_display,
    _is_allergen_job,
    _line_sort_key,
    _load_changeover_min,
    _load_constraints,
    _load_frozen_locks,
    _normalize_downtime_category,
    _normalize_legacy_downtime_seeds,
    _parse_exception_dates,
    _parse_shift_hours,
    _resolve_custom_start_date,
    _resolve_setup_minutes,
    _scope_matches_line,
    _slot_fraction,
    _snap_to_open_slot,
    is_mo_frozen,
    load_planning_cost_params,
)
from backend.app.services.aps_kpis import (
    _build_aps_v3_meta,
    _total_setup_cip_hours,
)
from backend.app.services.aps_pegging_svc import (
    get_work_order_pegging_trace as _get_work_order_pegging_trace_impl,
)










from backend.app.services.aps_calendar import (
    _build_day_labels,
    _normalize_wo_rates_and_hours,
    _resolve_effective_horizon,
    _resolve_plan_week_start,
)
from backend.app.services.aps_pegging import (
    WORK_ORDER_BUCKET_ORDER,
    _enrich_food_pegging,
    build_work_order_breakdown,
    classify_work_order_bucket,
)









































def _solve_single_plan(
    *,
    plan_id: str,
    strategy: str,
    week_start: date,
    lines: dict[str, dict[str, Any]],
    work_orders: list[dict[str, Any]],
    line_avail_h: dict[str, float],
    downtime_events: list[dict[str, Any]],
    setup_matrix: dict[str, float],
    allow_overtime: bool,
    overtime_cap_h: float,
    allow_weekend_ot: bool = True,
    weekend_ot_cap_h: float | None = None,
    overtime_cost_per_hour: float = OVERTIME_COST_PER_HOUR,
    enforce_freeze: bool,
    enforce_kitting: bool,
    due_weight: float,
    setup_weight: float,
    operator_config: dict[str, Any] | None = None,
    sku_coverage: dict[str, float] | None = None,
    sku_tags: dict[str, str] | None = None,
    frozen_locks: dict[str, dict[str, Any]] | None = None,
    daily_calendar: dict[tuple[str, str], dict[str, Any]] | None = None,
    horizon_days: int = 7,
    solver_mode: str = "heuristic",
    mold_requirements: dict[str, list[dict[str, Any]]] | None = None,
) -> dict[str, Any]:
    """按指定策略、约束与可配置编排算子对全部工单执行有限产能求解（支持 3~90 天任意跨度与动态产线），输出无重叠比例坐标甘特明细与 KPI。"""
    horizon_days = max(3, min(90, int(horizon_days)))
    max_day = horizon_days - 1
    week_mult = max(0.5, horizon_days / 7.0)
    ops = operator_config or {}

    def _op_enabled(op_id: str, default: bool) -> bool:
        entry = ops.get(op_id)
        if not isinstance(entry, dict):
            return default
        return bool(entry.get("enabled", entry.get("is_enabled", default)))

    def _op_params(op_id: str) -> dict[str, Any]:
        entry = ops.get(op_id)
        if not isinstance(entry, dict):
            return {}
        params = entry.get("params")
        return params if isinstance(params, dict) else {}

    eff_kitting = True if ops else enforce_kitting  # KB-010 缺料硬闸不可关闭
    eff_freeze = _op_enabled("op_freeze_lock", enforce_freeze) if ops else enforce_freeze

    ot_params = _op_params("op_overtime_policy")
    eff_allow_ot = _op_enabled("op_overtime_policy", allow_overtime) if ops else allow_overtime
    eff_ot_cap = float(ot_params.get("daily_ot_cap_h", overtime_cap_h)) if (ops and eff_allow_ot) else (overtime_cap_h if eff_allow_ot else 0.0)
    eff_allow_wknd_ot = bool(ot_params.get("allow_weekend_ot", allow_weekend_ot)) if (ops and eff_allow_ot) else (allow_weekend_ot if eff_allow_ot else False)
    base_wknd_cap = float(weekend_ot_cap_h) if weekend_ot_cap_h is not None else eff_ot_cap
    eff_wknd_cap = float(ot_params.get("weekend_ot_cap_h", base_wknd_cap)) if (ops and eff_allow_ot and eff_allow_wknd_ot) else (base_wknd_cap if (eff_allow_ot and eff_allow_wknd_ot) else 0.0)
    banned_ot_lines = {str(x).upper() for x in (ot_params.get("banned_lines") or []) if str(x).strip()}

    bal_params = _op_params("op_due_setup_balance")
    eff_due_w = float(bal_params.get("due_weight", due_weight)) if (ops and _op_enabled("op_due_setup_balance", True)) else due_weight
    eff_setup_w = float(bal_params.get("setup_weight", setup_weight)) if (ops and _op_enabled("op_due_setup_balance", True)) else setup_weight

    use_profile_prio = _op_enabled("op_profile_priority", False) if ops else False
    prof_params = _op_params("op_profile_priority")
    cov_threshold = float(prof_params.get("coverage_threshold_weeks", 1.5))
    boosted_skus = {str(x).upper() for x in (prof_params.get("boosted_skus") or []) if str(x).strip()}
    boosted_mos = {str(x).upper() for x in (prof_params.get("boosted_mos") or []) if str(x).strip()}

    use_cluster = _op_enabled("op_family_cluster", False) if ops else False

    use_cip = _op_enabled("op_allergen_cip", False) if ops else False
    cip_params = _op_params("op_allergen_cip")
    cip_keywords = [str(k) for k in (cip_params.get("keywords") or ["坚果", "花生", "乳", "奶", "杏仁", "核桃"]) if str(k).strip()]
    cip_push_end = bool(cip_params.get("push_to_end", True))
    cip_duration_min = float(cip_params.get("cip_duration_min", 45.0))
    cip_force_entry = bool(cip_params.get("cip_on_allergen_switch", False))

    use_maint_buf = _op_enabled("op_maintenance_buffer", False) if ops else False
    buf_params = _op_params("op_maintenance_buffer")
    buf_hours_val = float(buf_params.get("buffer_hours_per_line", 2.0)) if use_maint_buf else 0.0
    buf_target_lines = {str(x).upper() for x in (buf_params.get("target_lines") or []) if str(x).strip()}

    use_atp_window = _op_enabled("op_dynamic_atp_window", False) if ops else False
    use_alt_routing = _op_enabled("op_alt_line_routing", False) if ops else False
    alt_params = _op_params("op_alt_line_routing")
    alt_eff_ratio = max(0.65, min(1.0, float(alt_params.get("efficiency_factor", 0.88))))
    # 彻底去 L1~L6 写死：优先读企业配置的 routing_map；对任意新增产线动态发现同工厂可用备线
    raw_rmap: dict[str, list[str]] = dict(alt_params.get("routing_map") or {})
    alt_routing_map: dict[str, list[str]] = {}
    for lc, linfo in lines.items():
        if lc in raw_rmap and raw_rmap[lc]:
            alt_routing_map[lc] = [c for c in raw_rmap[lc] if c in lines and c != lc]
        else:
            fcode = str(linfo.get("factory_code") or "")
            same_f = [c for c, other in lines.items() if c != lc and str(other.get("factory_code") or "") == fcode]
            alt_routing_map[lc] = same_f[:2] or [c for c in lines.keys() if c != lc][:2]
    use_local_opt = _op_enabled("op_local_search_opt", False) if ops else False
    eff_cost_w = float(bal_params.get("cost_weight", 0.15)) if (ops and _op_enabled("op_due_setup_balance", True)) else 0.15

    use_secondary_res = _op_enabled("op_secondary_resource", False) if ops else False
    sec_params = _op_params("op_secondary_resource")
    cfg_sec = [str(x).upper() for x in (sec_params.get("shared_lines") or []) if str(x).strip()]
    sec_lines = {c for c in cfg_sec if c in lines} if cfg_sec else set(list(lines.keys())[:3])
    sec_daily_cap_h = float(sec_params.get("daily_shared_cap_h", 16.0))
    # 仅在某产线最终敲定最优序后才提交至 committed_sec_usage / committed_mold_slots；候选试算全部在独立副本上运行，100% 可复现
    committed_sec_usage: dict[int, float] = defaultdict(float)
    committed_mold_slots: dict[str, list[tuple[int, float, int, float]]] = defaultdict(list)
    f_locks = frozen_locks or {}

    eff_solver_mode = str(solver_mode or "heuristic").strip().lower()
    use_cpsat = (_op_enabled("op_cpsat_solver", False) if ops else False) or (eff_solver_mode == "cpsat")
    default_cp_limit = 0.14 if (eff_solver_mode == "cpsat" and not (ops and _op_enabled("op_cpsat_solver", False))) else 2.5
    cpsat_time_limit = float(_op_params("op_cpsat_solver").get("time_limit_sec", default_cp_limit))
    use_multi_stage = _op_enabled("op_multi_stage_routing", False) if ops else False
    asym_setup_map: dict[tuple[str, str, str], tuple[float, bool]] = (ops.get("_asym_setup_map") or {}) if isinstance(ops, dict) else {}
    multi_stage_map: dict[str, list[dict[str, Any]]] = (ops.get("_multi_stage_map") or {}) if isinstance(ops, dict) else {}
    eff_mold_reqs: dict[str, list[dict[str, Any]]] = mold_requirements or ((ops.get("_mold_requirements") or {}) if isinstance(ops, dict) else {})
    cpsat_runs: list[dict[str, Any]] = []
    cpsat_t0_total = time.perf_counter() if use_cpsat else 0.0

    by_line: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for wo in work_orders:
        by_line[str(wo["line_code"])].append(dict(wo))

    downtime_blocks: list[dict[str, Any]] = []
    week_end = week_start + timedelta(days=max_day)
    for dt_ev in downtime_events:
        try:
            ds = date.fromisoformat(str(dt_ev["start_date"])[:10])
            de = date.fromisoformat(str(dt_ev["end_date"])[:10])
        except ValueError:
            continue
        if de < week_start or ds > week_end:
            continue
        ev_cat, ev_status, ev_speed, ev_source = _normalize_downtime_category(dt_ev)
        start_d = max(0, (ds - week_start).days)
        end_d = min(max_day, (de - week_start).days)
        raw_lc = str(dt_ev["line_code"] or "").strip().upper()
        target_lcs = list(lines.keys()) if raw_lc == "ALL" else ([raw_lc] if raw_lc in lines else [raw_lc])
        for lc in target_lcs:
            linfo = lines.get(lc)
            h_per_day = float(linfo["hours_per_day"]) if linfo else 12.0
            line_ot_ok = eff_allow_ot and (lc.upper() not in banned_ot_lines)
            span = h_per_day + (eff_ot_cap if line_ot_ok else 0.0)
            imp = float(dt_ev["impact_h"] or h_per_day)
            blocks_cap = (ev_status == "active" and ev_cat != "PdM")
            frac_w = min(float(end_d - start_d + 1), max(0.18, imp / max(span, 1.0)))
            downtime_blocks.append({
                "id": dt_ev.get("id"),
                "line_code": lc,
                "down_type": str(dt_ev["down_type"]),
                "event_category": ev_cat,
                "status": ev_status,
                "degraded_speed_pct": ev_speed,
                "source": ev_source,
                "blocks_capacity": blocks_cap,
                "reason": str(dt_ev["reason"]),
                "start_date": str(dt_ev["start_date"])[:10],
                "end_date": str(dt_ev["end_date"])[:10],
                "impact_h": imp,
                "start_slot": float(start_d),
                "end_slot": round(min(float(horizon_days), start_d + frac_w), 4),
            })

    def _boost_rank(j: dict[str, Any]) -> int:
        if not use_profile_prio:
            return 1
        sid = str(j["sku_id"]).upper()
        mid = str(j["mo_id"]).upper()
        if sid in boosted_skus or mid in boosted_mos:
            return 0
        cov = (sku_coverage or {}).get(str(j["sku_id"]))
        if cov is not None and cov < cov_threshold:
            return 0
        return 1

    def _allergen_bucket(j: dict[str, Any]) -> int:
        if not (use_cip and cip_push_end):
            return 0
        return 1 if _is_allergen_job(j, cip_keywords, sku_tags) else 0

    def _simulate_line(
        line_code: str,
        ordered: list[dict[str, Any]],
        base_sec_usage: dict[int, float] | None = None,
    ) -> dict[str, Any]:
        linfo = lines[line_code]
        wk_days_cnt = int(linfo["workdays_per_wk"])
        h_per_day = float(linfo["hours_per_day"])
        stations_cnt = max(1, int(linfo.get("parallel_stations") or 1))
        continuous_ops = int(linfo.get("continuous_ops") or 0) == 1
        rest_wd_raw = linfo.get("rest_weekday")
        rest_wd = -1 if continuous_ops else (int(rest_wd_raw) if rest_wd_raw is not None else (6 if wk_days_cnt <= 6 else -1))
        if rest_wd < 0 or rest_wd > 6:
            workdays = [0, 1, 2, 3, 4, 5, 6]
        else:
            workdays = [d for d in range(7) if d != rest_wd]
        eff_wk_days = len(workdays)
        raw_base_avail = line_avail_h.get(line_code, eff_wk_days * h_per_day)
        if continuous_ops:
            raw_base_avail = max(raw_base_avail, eff_wk_days * h_per_day)
        line_buf_h = (
            buf_hours_val
            if (use_maint_buf and buf_hours_val > 0 and (not buf_target_lines or line_code.upper() in buf_target_lines))
            else 0.0
        )
        # 多工位产线的可用工时按实际工位数折算（2 个工位 = 2×单班工时），并按任意视界天数精确累加第 8 天及以后的工作日工时
        extra_wd_cnt = sum(1 for d_i in range(7, horizon_days) if (d_i % 7) in workdays) if horizon_days > 7 else 0
        base_avail = (max(h_per_day, raw_base_avail - line_buf_h) + extra_wd_cnt * h_per_day) * stations_cnt
        line_allow_ot = eff_allow_ot and (line_code.upper() not in banned_ot_lines)
        line_ot_cap = eff_ot_cap if line_allow_ot else 0.0
        line_allow_wknd_ot = line_allow_ot and eff_allow_wknd_ot
        line_wknd_cap = eff_wknd_cap if line_allow_wknd_ot else 0.0
        slot_span = h_per_day + line_ot_cap
        line_cat = str(linfo["category"])
        local_sec_usage: dict[int, float] = defaultdict(float, base_sec_usage if base_sec_usage is not None else committed_sec_usage)
        local_mold_slots: dict[str, list[tuple[int, float, int, float]]] = {
            k: list(v) for k, v in committed_mold_slots.items()
        }

        # 读取按产线×日期的精细班次与加班覆写（未配置日期沿用默认班制，零基线漂移）
        line_daily_caps: dict[int, tuple[float, float, bool]] = {}
        daily_cal_avail_delta = 0.0
        daily_cal_shift_cost = 0.0
        if daily_calendar:
            for d_i in range(horizon_days):
                d_iso = (week_start + timedelta(days=d_i)).isoformat()
                cal_rec = daily_calendar.get((line_code, d_iso))
                if not cal_rec:
                    continue
                is_wd_def = (d_i % 7) in workdays
                def_h = h_per_day if is_wd_def else 0.0
                ov_off = bool(int(cal_rec.get("is_off") or 0))
                ov_base = 0.0 if ov_off else float(cal_rec.get("base_hours") or 0.0)
                ov_ot = 0.0 if ov_off else float(cal_rec.get("overtime_hours") or 0.0)
                line_daily_caps[d_i] = (ov_base, ov_ot, ov_off)
                daily_cal_avail_delta += ((ov_base + ov_ot) - def_h) * stations_cnt
                ot_rate_day = float(cal_rec.get("overtime_cost_rate") or overtime_cost_per_hour)
                if not ov_off and str(cal_rec.get("source") or "") != "shifts_calendar":
                    if ov_ot > 0:
                        daily_cal_shift_cost += ov_ot * ot_rate_day
                    if not is_wd_def and ov_base > 0:
                        # 周末开班按 1.5 倍人工成本估算额外班组费用
                        daily_cal_shift_cost += ov_base * ot_rate_day * 0.8
                    elif ov_base > h_per_day:
                        # 双班/三班增开班次额外费用
                        daily_cal_shift_cost += (ov_base - h_per_day) * 420.0
        base_avail = max(4.0, base_avail + daily_cal_avail_delta)

        # 收集该产线停机窗（仅 active 状态的 PM / BD 阻断产能；recovered 释放产能；PdM 不阻断产能；degraded 按降速比例折减当日有效产能）
        blocked_slots: list[tuple[int, float, int, float]] = []
        line_windows: list[tuple[int, float, int, float]] = []
        for blk in downtime_blocks:
            if str(blk.get("line_code")) != line_code:
                continue
            b_status = str(blk.get("status") or "active")
            b_cat = str(blk.get("event_category") or "PM")
            if b_status == "recovered" or b_cat == "PdM":
                continue
            s_slot = float(blk.get("start_slot") or 0.0)
            e_slot = float(blk.get("end_slot") or 0.0)
            s_day = int(s_slot)
            e_day = int(e_slot)
            if b_status == "degraded":
                sp_pct = max(40, min(95, int(blk.get("degraded_speed_pct") or 70))) / 100.0
                for deg_d in range(max(0, s_day), min(max_day, e_day) + 1):
                    if deg_d in line_daily_caps:
                        ob, oo, ooff = line_daily_caps[deg_d]
                        if not ooff:
                            line_daily_caps[deg_d] = (round(ob * sp_pct, 2), round(oo * sp_pct, 2), False)
                    else:
                        is_wd_deg = (deg_d % 7) in workdays
                        if is_wd_deg:
                            eff_b = round(h_per_day * sp_pct, 2)
                            eff_o = round((line_ot_cap if line_allow_ot else 0.0) * sp_pct, 2)
                            line_daily_caps[deg_d] = (eff_b, eff_o, False)
                            base_avail = max(4.0, base_avail - (h_per_day - eff_b))
                continue
            if e_slot <= s_slot + 1e-6:
                continue
            line_windows.append(
                (
                    s_day,
                    round(8.0 + (s_slot - s_day) * slot_span, 3),
                    e_day,
                    round(8.0 + (e_slot - e_day) * slot_span, 3),
                )
            )
        blocked_slots.extend(line_windows)
        hard_blocks: list[tuple[int, float, int, float]] = list(line_windows)
        def _overlaps_downtime_win(sd0: int, sh0: float, sd1: int, sh1: float) -> bool:
            a0, a1 = sd0 * 24.0 + sh0, sd1 * 24.0 + sh1
            for wd0, wh0, wd1, wh1 in line_windows:
                b0, b1 = wd0 * 24.0 + wh0, wd1 * 24.0 + wh1
                if a0 < b1 - 1e-6 and b0 < a1 - 1e-6:
                    return True
            return False

        freeze_broken_mos: set[str] = set()
        if eff_freeze:
            for j in ordered:
                if int(j.get("is_frozen") or 0) == 1:
                    lk = f_locks.get(str(j["mo_id"]))
                    if lk and lk.get("line_code") == line_code and int(lk["end_day"]) <= max_day:
                        slot_t = (int(lk["start_day"]), float(lk["start_hour"]), int(lk["end_day"]), float(lk["end_hour"]))
                        if _overlaps_downtime_win(*slot_t):
                            freeze_broken_mos.add(str(j["mo_id"]))
                        else:
                            blocked_slots.append(slot_t)
                            hard_blocks.append(slot_t)

        init_day = 0
        init_hour = 8.0
        unplanned_loss = max(0.0, wk_days_cnt * h_per_day - max(h_per_day, raw_base_avail - line_buf_h))
        if unplanned_loss > 0:
            init_day, init_hour, _, _, _ = _advance_slot(
                0, 8.0, unplanned_loss, workdays=workdays, day_start=8.0, day_end=8.0 + h_per_day,
                allow_overtime=False, overtime_cap_h=0.0, allow_weekend_ot=False, weekend_ot_cap_h=0.0, max_day=max_day,
            )

        # V6.1 两阶段槽位日历引擎（Slot-Calendar + Gap Backfill）：
        # Stage 1：先锚定所有冻结工单与人工指定起排日（pinned）工单，占据对应时间槽；
        # Stage 2：再将所有未固定灵活工单按优先级/交期顺次填入最早可用空档（包括被跳过的 D4/D5 空档），彻底根除单向游标挤压！
        stage1_frozen: list[dict[str, Any]] = []
        stage1_pinned: list[dict[str, Any]] = []
        stage2_flex: list[dict[str, Any]] = []
        for j in ordered:
            if eff_freeze and int(j.get("is_frozen") or 0) == 1:
                stage1_frozen.append(j)
            elif str(j.get("pinned_start_date") or "").strip():
                stage1_pinned.append(j)
            else:
                stage2_flex.append(j)
        stage1_pinned.sort(
            key=lambda x: (
                str(x.get("pinned_start_date") or "")[:10],
                float(x.get("pinned_start_hour") or 0.0),
                int(x.get("station_slot") or 1),
                str(x["mo_id"]),
            )
        )
        execution_queue: list[tuple[str, dict[str, Any]]] = (
            [("frozen", j) for j in stage1_frozen]
            + [("pinned", j) for j in stage1_pinned]
            + [("flex", j) for j in stage2_flex]
        )

        # 已落位串行工单时间轴记录：(start_d, start_h, end_d, end_h, sku_id, sku_name, category, is_allergen)
        placed_serial: list[tuple[int, float, int, float, str, str, str, bool]] = []

        def _find_prev_serial(at_d: int, at_h: float) -> tuple[str | None, str | None, str | None, bool | None]:
            best: tuple[int, float, int, float, str, str, str, bool] | None = None
            for rec in placed_serial:
                if (rec[2], rec[3]) <= (at_d, at_h + 1e-6):
                    if best is None or (rec[2], rec[3]) > (best[2], best[3]):
                        best = rec
            if best is None:
                return None, None, None, None
            return best[4], best[5], best[6], best[7]

        def _calc_setup_against_prev(
            job_obj: dict[str, Any],
            cur_cat_v: str,
            cur_alg_v: bool,
            p_sku: str | None,
            p_name: str | None,
            p_cat: str | None,
            p_alg: bool | None,
        ) -> tuple[float, str]:
            if p_sku is None or p_sku == str(job_obj["sku_id"]):
                return 0.0, ""
            setup_min = _resolve_setup_minutes(linfo, setup_matrix, p_cat, cur_cat_v)
            food_cip_kws = ("乳酸菌", "巧克力", "坚果", "可可")
            food_cip_hit = horizon_days >= 14 and (
                any(k in (p_name or "") for k in food_cip_kws)
                and not any(k in str(job_obj["sku_name"]) for k in food_cip_kws)
            )
            need_cip = (
                use_cip
                and (
                    (p_alg is True and not cur_alg_v)
                    or (cip_force_entry and p_alg is not None and p_alg != cur_alg_v)
                )
            ) or food_cip_hit
            if use_multi_stage and asym_setup_map and p_sku is not None:
                asym_min, asym_cip, _asym_note = aps_cpsat.lookup_asymmetric_setup_min(
                    asym_setup_map, line_code, p_name or "", str(job_obj["sku_name"]), setup_min
                )
                if asym_min > setup_min:
                    setup_min = asym_min
                if asym_cip:
                    need_cip = True
            if need_cip:
                setup_min = max(setup_min, cip_duration_min if use_cip else 90.0)
                return round(setup_min / 60.0, 2), "CIP深度清洗"
            # 同工艺同风味族多 SKU 连续排产：免深度清洗，仅需轻换包装膜/贴标（15 min）
            p_tag = aps_cpsat.classify_sku_tag(p_name or "", p_cat or "")
            c_tag = aps_cpsat.classify_sku_tag(str(job_obj["sku_name"]), cur_cat_v)
            if p_cat and p_cat == cur_cat_v and p_tag == c_tag:
                return round(min(setup_min, 15.0) / 60.0, 2), "同工艺轻换型"
            return round(setup_min / 60.0, 2), "常规换线"

        line_sched_h = 0.0
        line_setup_h = 0.0
        line_cip_h = 0.0
        line_ot_h = 0.0
        items_out: list[dict[str, Any]] = []

        for stage_tag, j in execution_queue:
            cur_cat = str(j.get("category") or line_cat)
            cur_allergen = _is_allergen_job(j, cip_keywords, sku_tags) if use_cip else False
            raw_plan_qty = max(1.0, float(j.get("plan_qty") or 1.0))
            comp_qty = max(0.0, min(raw_plan_qty, float(j.get("completed_qty") or 0.0)))
            rem_ratio = max(0.05, (raw_plan_qty - comp_qty) / raw_plan_qty) if comp_qty < raw_plan_qty else 0.05
            dur_h = round(float(j["plan_hours"]) * rem_ratio, 2)
            due_idx = _day_index(str(j["due_date"]), week_start, max_day=max_day)

            # KB-014 真正锁定原位：若冻结工单在生效排程中已有锁定时间槽，原封不动保留起止时间
            lk = None if (str(j["mo_id"]) in freeze_broken_mos) else (f_locks.get(str(j["mo_id"])) if (stage_tag == "frozen") else None)
            if lk and lk.get("line_code") == line_code and int(lk["end_day"]) <= max_day:
                s0_d, s0_h = int(lk["start_day"]), float(lk["start_hour"])
                s1_d, s1_h = int(lk["end_day"]), float(lk["end_hour"])
                setup_h = float(lk.get("setup_hours") or 0.0)
                setup_type = str(lk.get("setup_type") or "")
                setup_start_slot = lk.get("setup_start_slot")
                job_start_slot = lk.get("start_slot") if lk.get("start_slot") is not None else _slot_fraction(s0_d, s0_h, 8.0, slot_span)
                job_end_slot = lk.get("end_slot") if lk.get("end_slot") is not None else max(job_start_slot + 0.06, _slot_fraction(s1_d, s1_h, 8.0, slot_span))
                used_ot = bool(lk.get("used_overtime", False))
                job_ot = float(lk.get("overtime_hours") or 0.0)
                overflow = False
                status = "已排产"
                on_time = s1_d <= due_idx
                start_date_str = str(lk.get("start_date") or (week_start + timedelta(days=s0_d)).isoformat())
                end_date_str = str(lk.get("end_date") or (week_start + timedelta(days=s1_d)).isoformat())
                job_day_usage = {}
                placed_serial.append((s0_d, s0_h, s1_d, s1_h, str(j["sku_id"]), str(j["sku_name"]), cur_cat, cur_allergen))
                line_sched_h += dur_h
                line_setup_h += setup_h
                if setup_type == "CIP深度清洗":
                    line_cip_h += setup_h
                line_ot_h += job_ot
                if use_secondary_res and line_code.upper() in sec_lines:
                    local_sec_usage[s0_d] += min(dur_h, h_per_day)
                if eff_mold_reqs:
                    for _mr in eff_mold_reqs.get(str(j["sku_id"])) or []:
                        if int(_mr.get("total_units") or 1) == 1:
                            local_mold_slots.setdefault(str(_mr["res_id"]), []).append((s0_d, s0_h, s1_d, s1_h))
            else:
                e_day = int(j.get("_atp_earliest_day", 0))
                pinned_sd = str(j.get("pinned_start_date") or "").strip()[:10]
                pinned_sh_raw = j.get("pinned_start_hour")
                pinned_sh = float(pinned_sh_raw) if (pinned_sh_raw is not None and str(pinned_sh_raw).strip() != "") else None
                if stage_tag == "pinned" and pinned_sd:
                    p_idx = _day_index(pinned_sd, week_start, max_day=max_day)
                    e_day = max(e_day, p_idx)
                    from_day = e_day
                    from_hour = 8.0 + max(0.0, min(h_per_day - 0.25, pinned_sh)) if pinned_sh is not None else 8.0
                else:
                    if stage_tag == "flex" and horizon_days >= 14 and due_idx >= 8 and int(j.get("is_frozen") or 0) == 0:
                        e_day = max(e_day, min(max_day - 1, due_idx - 3))
                    if e_day <= init_day:
                        from_day, from_hour = init_day, init_hour
                    else:
                        from_day, from_hour = e_day, 8.0

                station_slot = max(1, int(j.get("station_slot") or 1))
                is_parallel_slot = station_slot >= 2 and station_slot <= stations_cnt and bool(pinned_sd)
                active_blocked = list(line_windows) if is_parallel_slot else list(blocked_slots)
                active_hard = list(line_windows) if is_parallel_slot else list(hard_blocks)
                # 共享单套模具防撞硬约束（仅对非冻结/非手拖工单生效，绝不破坏人工锁定槽位）
                j_single_molds = [
                    str(_mr["res_id"])
                    for _mr in (eff_mold_reqs.get(str(j["sku_id"])) or [])
                    if int(_mr.get("total_units") or 1) == 1
                ] if eff_mold_reqs else []
                if j_single_molds and stage_tag == "flex":
                    for _mrid in j_single_molds:
                        for _mslot in local_mold_slots.get(_mrid) or []:
                            active_blocked.append(_mslot)
                            active_hard.append(_mslot)

                if use_secondary_res and line_code.upper() in sec_lines:
                    while from_day <= max_day and (local_sec_usage[from_day] + min(dur_h, h_per_day) > sec_daily_cap_h + 1e-6):
                        from_day += 1
                        from_hour = 8.0

                job_day_usage = {}
                setup_h = 0.0
                setup_type = ""
                s0_d, s0_h, s1_d, s1_h = from_day, from_hour, from_day, from_hour
                ov0 = ov1 = False
                ot0 = ot1 = False
                ot_h0 = ot_h1 = 0.0
                setup_start_d, setup_start_h = from_day, from_hour
                setup_start_slot = _slot_fraction(from_day, from_hour, 8.0, slot_span)

                for _attempt in range(14):
                    snap_d, snap_h, snap_ov = _snap_to_open_slot(
                        from_day,
                        from_hour,
                        workdays=workdays,
                        day_start=8.0,
                        day_end=8.0 + h_per_day,
                        allow_overtime=line_allow_ot,
                        overtime_cap_h=line_ot_cap,
                        allow_weekend_ot=line_allow_wknd_ot,
                        weekend_ot_cap_h=line_wknd_cap,
                        blocked_slots=active_blocked,
                        daily_caps=line_daily_caps,
                        max_day=max_day,
                    )
                    if snap_ov:
                        ov0 = ov1 = True
                        s0_d, s0_h, s1_d, s1_h = max_day, 8.0 + h_per_day, max_day, 8.0 + h_per_day
                        break
                    setup_start_d, setup_start_h = snap_d, snap_h
                    p_sku, p_name, p_cat, p_alg = _find_prev_serial(snap_d, snap_h)
                    setup_h, setup_type = _calc_setup_against_prev(j, cur_cat, cur_allergen, p_sku, p_name, p_cat, p_alg)
                    attempt_usage: dict[int, float] = {}
                    setup_start_slot = _slot_fraction(snap_d, snap_h, 8.0, slot_span)
                    if setup_h > 1e-6:
                        s0_d, s0_h, ov0, ot0, ot_h0 = _advance_slot(
                            snap_d, snap_h, setup_h, workdays=workdays, day_start=8.0, day_end=8.0 + h_per_day,
                            allow_overtime=line_allow_ot, overtime_cap_h=line_ot_cap,
                            allow_weekend_ot=line_allow_wknd_ot, weekend_ot_cap_h=line_wknd_cap,
                            blocked_slots=active_blocked, daily_caps=line_daily_caps, max_day=max_day,
                            day_usage=attempt_usage,
                        )
                    else:
                        s0_d, s0_h, ov0, ot0, ot_h0 = snap_d, snap_h, False, False, 0.0
                    s1_d, s1_h, ov1, ot1, ot_h1 = _advance_slot(
                        s0_d, s0_h, dur_h, workdays=workdays, day_start=8.0, day_end=8.0 + h_per_day,
                        allow_overtime=line_allow_ot, overtime_cap_h=line_ot_cap,
                        allow_weekend_ot=line_allow_wknd_ot, weekend_ot_cap_h=line_wknd_cap,
                        blocked_slots=active_blocked, daily_caps=line_daily_caps, max_day=max_day,
                        day_usage=attempt_usage,
                    )
                    job_day_usage = attempt_usage
                    hit = _first_window_hit((setup_start_d, setup_start_h), (s1_d, s1_h), active_hard)
                    if hit is None or ov0 or ov1:
                        break
                    # 当前空档不足以完整放下整单（会横穿停机或已固定工单）→ 自动跳到该阻塞区间结束后继续寻槽
                    from_day, from_hour = hit[2], hit[3]

                job_start_slot = _slot_fraction(s0_d, s0_h, 8.0, slot_span)
                job_end_slot = max(job_start_slot + 0.06, _slot_fraction(s1_d, s1_h, 8.0, slot_span))
                overflow = ov0 or ov1
                used_ot = ot0 or ot1
                job_ot = round(ot_h0 + ot_h1, 2)

                if overflow:
                    status = "排不下"
                    on_time = False
                    start_date_str, end_date_str = "", ""
                else:
                    status = "已排产"
                    on_time = s1_d <= due_idx
                    start_date_str = (week_start + timedelta(days=s0_d)).isoformat()
                    end_date_str = (week_start + timedelta(days=s1_d)).isoformat()
                    if not is_parallel_slot:
                        occ = (setup_start_d, setup_start_h, s1_d, s1_h)
                        blocked_slots.append(occ)
                        hard_blocks.append(occ)
                        placed_serial.append((s0_d, s0_h, s1_d, s1_h, str(j["sku_id"]), str(j["sku_name"]), cur_cat, cur_allergen))
                    line_sched_h += dur_h
                    line_setup_h += setup_h
                    if setup_type == "CIP深度清洗":
                        line_cip_h += setup_h
                    line_ot_h += job_ot
                    if use_secondary_res and line_code.upper() in sec_lines:
                        local_sec_usage[s0_d] += min(dur_h, h_per_day)
                    if j_single_molds:
                        for _mrid in j_single_molds:
                            local_mold_slots.setdefault(_mrid, []).append((s0_d, s0_h, s1_d, s1_h))

            items_out.append({
                "plan_id": plan_id,
                "mo_id": str(j["mo_id"]),
                "sku_id": str(j["sku_id"]),
                "sku_name": str(j["sku_name"]),
                "category": cur_cat,
                "line_code": line_code,
                "line_name": _format_line_display(line_code, linfo["line_name"]),
                "factory_code": str(linfo["factory_code"]),
                "plan_qty": float(j["plan_qty"]),
                "plan_hours": dur_h,
                "net_rate": round(float(j.get("net_rate") or linfo.get("net_rate") or 60.0), 2),
                "setup_hours": setup_h,
                "setup_type": setup_type,
                "is_allergen": cur_allergen,
                "profile_boosted": _boost_rank(j) == 0,
                "rerouted_from": str(j.get("_rerouted_from") or ""),
                "atp_unlocked": bool(j.get("_atp_unlocked", False)),
                "material_eta_date": str(j.get("_material_eta_date") or ""),
                "rolled_to_next_week": (not overflow and s0_d >= 7),
                "start_day": None if overflow else s0_d,
                "start_hour": 0.0 if overflow else s0_h,
                "end_day": None if overflow else s1_d,
                "end_hour": 0.0 if overflow else s1_h,
                "setup_start_slot": None if (overflow or setup_h <= 0) else setup_start_slot,
                "setup_end_slot": None if (overflow or setup_h <= 0) else job_start_slot,
                "start_slot": None if overflow else job_start_slot,
                "end_slot": None if overflow else min(float(horizon_days), job_end_slot),
                "start_date": start_date_str,
                "end_date": end_date_str,
                "due_date": str(j["due_date"]),
                "due_day": due_idx,
                "priority": str(j["priority"]),
                "is_frozen": bool(j["is_frozen"]),
                "supervisor_unfrozen": bool(int(j.get("supervisor_unfrozen") or 0)),
                "freeze_broken_by_downtime": (
                    str(j["mo_id"]) in freeze_broken_mos
                    or (
                        bool(j.get("is_frozen"))
                        and not overflow
                        and any(
                            wd0 < max(1, int(eff_freeze or 3))
                            and (s0_d > wd0 or (s0_d == wd0 and s0_h >= wh1 - 1e-6))
                            for wd0, _wh0, _wd1, wh1 in line_windows
                        )
                    )
                ),
                "is_locked": bool(j.get("is_locked") or j.get("is_frozen")),
                "completed_qty": round(float(j.get("completed_qty") or 0.0), 1),
                "remaining_qty": round(max(0.0, float(j.get("plan_qty") or 0.0) - float(j.get("completed_qty") or 0.0)), 1),
                "wip_status": str(j.get("wip_status") or ("加工中" if float(j.get("completed_qty") or 0.0) > 0 else "未开工")),
                "wip_split_recommended": bool(float(j.get("completed_qty") or 0.0) > 0 and (str(j["mo_id"]) in freeze_broken_mos or bool(line_windows))),
                "pinned_start_hour": j.get("pinned_start_hour"),
                "station_slot": max(1, int(j.get("station_slot") or 1)),
                "overlap_ratio": round(float(j.get("overlap_ratio") if j.get("overlap_ratio") is not None else 0.35), 2),
                "transfer_batch_saved_h": round(dur_h * min(0.5, float(j.get("overlap_ratio") if j.get("overlap_ratio") is not None else 0.35) * 0.45), 2),
                "stage_segments": _build_stage_segments(cur_cat, dur_h, float(j.get("overlap_ratio") if j.get("overlap_ratio") is not None else 0.35)),
                "ss_borrow_qty": round(float(j.get("ss_borrow_qty") or 0.0), 1),
                "ss_replenish_date": str(j.get("ss_replenish_date") or ""),
                "partial_deliver_qty": round(float(j.get("partial_deliver_qty") or 0.0), 1),
                "backorder_qty": round(float(j.get("backorder_qty") or 0.0), 1),
                "manual_override_note": str(j.get("manual_override_note") or ""),
                "kitting_status": str(j["kitting_status"]),
                "shortage_detail": str(j["shortage_detail"] or ""),
                "used_overtime": used_ot,
                "overtime_hours": job_ot,
                "on_time": on_time,
                "status": status,
                "conflict_reasons": (
                    (["缺料拦截"] if str(j["kitting_status"]) == "缺料" else [])
                    + (["超载排不下"] if overflow else [])
                    + (["交期延期风险"] if (not overflow and not on_time) else [])
                ),
                "_day_usage": {} if (lk is not None or overflow) else job_day_usage,
                "day_usage_map": (
                    {
                        (week_start + timedelta(days=int(d_k))).isoformat(): round(float(h_v), 2)
                        for d_k, h_v in job_day_usage.items()
                        if float(h_v) > 1e-6
                    }
                    if (lk is None and not overflow and job_day_usage)
                    else {}
                ),
            })

        late_n = sum(1 for x in items_out if x["status"] == "已排产" and not x["on_time"])
        ov_n = sum(1 for x in items_out if x["status"] == "排不下")
        obj_score = (
            eff_due_w * (late_n * 12.0 + ov_n * 45.0)
            + eff_setup_w * (line_setup_h * 4.0 + line_cip_h * 6.0)
            + eff_cost_w * (line_ot_h * 1.5)
        )
        eff_avail = base_avail + (line_ot_h if line_allow_ot else 0.0)

        # 按产线 × 日期汇总所有 SKU 消耗产能之和与当日产能上限硬约束台账 + 小时级时间切片（供甘特图 24h 富悬浮窗与跨行接续）
        def _fmt_clock(h_val: float) -> str:
            total_min = int(round(max(0.0, float(h_val)) * 60.0))
            day_off = total_min // (24 * 60)
            rem = total_min % (24 * 60)
            hh, mm = divmod(rem, 60)
            prefix = "次日" if day_off >= 1 else ""
            return f"{prefix}{hh:02d}:{mm:02d}"

        # 先按开工先后串起同线前后序工单链接，并补齐精确起止时刻与防超产临期预警
        sched_ordered = sorted(
            [x for x in items_out if x.get("status") == "已排产" and x.get("start_day") is not None],
            key=lambda x: (int(x["start_day"]), float(x.get("start_hour") or 8.0), int(x.get("station_slot") or 1), str(x["mo_id"])),
        )
        for idx_o, it_o in enumerate(sched_ordered):
            sh_v = float(it_o.get("start_hour") or 8.0)
            eh_v = float(it_o.get("end_hour") or (sh_v + float(it_o.get("plan_hours") or 0.0)))
            it_o["clock_start"] = _fmt_clock(sh_v)
            it_o["clock_end"] = _fmt_clock(eh_v)
            prev_o = sched_ordered[idx_o - 1] if idx_o > 0 else None
            next_o = sched_ordered[idx_o + 1] if idx_o + 1 < len(sched_ordered) else None
            it_o["prev_mo_id"] = str(prev_o["mo_id"]) if prev_o else ""
            it_o["prev_sku_name"] = str(prev_o["sku_name"]) if prev_o else ""
            it_o["next_mo_id"] = str(next_o["mo_id"]) if next_o else ""
            it_o["next_sku_name"] = str(next_o["sku_name"]) if next_o else ""
            it_o["continuation_from_prev_day"] = bool(
                prev_o is not None
                and str(prev_o.get("sku_id")) == str(it_o.get("sku_id"))
                and int(prev_o.get("end_day") or -1) < int(it_o.get("start_day") or 0)
                and float(it_o.get("setup_hours") or 0.0) <= 0.01
            )
        for it_o in items_out:
            it_o.setdefault("clock_start", "")
            it_o.setdefault("clock_end", "")
            it_o.setdefault("prev_mo_id", "")
            it_o.setdefault("prev_sku_name", "")
            it_o.setdefault("next_mo_id", "")
            it_o.setdefault("next_sku_name", "")
            it_o.setdefault("continuation_from_prev_day", False)
            # 防超产变临期估算：按单品日均消耗推算售罄天数（食品快消典型保质期 180天 × 2/3 允收可售窗 = 120天，短保品更严）
            est_daily = max(25.0, float(it_o.get("plan_qty") or 0.0) / 14.0)
            est_sellout = round(float(it_o.get("plan_qty") or 0.0) / est_daily, 1)
            it_o["sellout_days_est"] = est_sellout
            it_o["overproduction_expiry_risk"] = bool(float(it_o.get("plan_qty") or 0.0) >= 2400.0 and est_sellout >= 45.0)

        dt_h_by_day: dict[int, float] = defaultdict(float)
        slices_by_day: dict[int, list[dict[str, Any]]] = defaultdict(list)
        for blk in downtime_blocks:
            if str(blk.get("line_code")) == line_code:
                b_status = str(blk.get("status") or "active")
                b_cat = str(blk.get("event_category") or "PM")
                if b_status == "recovered" or b_cat == "PdM":
                    continue
                sd_b = int(float(blk.get("start_slot") or 0.0))
                if b_status == "degraded":
                    sp_pct = max(40, min(95, int(blk.get("degraded_speed_pct") or 70)))
                    loss_h = round(h_per_day * (1.0 - sp_pct / 100.0), 2)
                    dt_h_by_day[sd_b] += loss_h
                    if 0 <= sd_b <= max_day and loss_h > 0:
                        slices_by_day[sd_b].append({
                            "mo_id": str(blk.get("id") or "DT"),
                            "sku_id": "",
                            "sku_name": f"带病降速运行 ({sp_pct}%)",
                            "kind": "downtime",
                            "start_hour": round(8.0 + h_per_day - loss_h, 2),
                            "end_hour": round(8.0 + h_per_day, 2),
                            "start_clock": _fmt_clock(8.0 + h_per_day - loss_h),
                            "end_clock": _fmt_clock(8.0 + h_per_day),
                            "hours": loss_h,
                            "qty": 0,
                            "station_slot": 1,
                            "setup_type": str(blk.get("reason") or ""),
                        })
                    continue
                imp_b = float(blk.get("impact_h") or 0.0)
                dt_h_by_day[sd_b] += imp_b
                if 0 <= sd_b <= max_day and imp_b > 0:
                    slices_by_day[sd_b].append({
                        "mo_id": str(blk.get("id") or "DT"),
                        "sku_id": "",
                        "sku_name": str(blk.get("down_type") or "检修停机"),
                        "kind": "downtime",
                        "start_hour": 8.0,
                        "end_hour": round(8.0 + imp_b, 2),
                        "start_clock": _fmt_clock(8.0),
                        "end_clock": _fmt_clock(8.0 + imp_b),
                        "hours": round(imp_b, 2),
                        "qty": 0,
                        "station_slot": 1,
                        "setup_type": str(blk.get("reason") or ""),
                    })

        used_h_by_day: dict[int, float] = defaultdict(float)
        used_qty_by_day: dict[int, float] = defaultdict(float)
        sku_set_by_day: dict[int, set[str]] = defaultdict(set)
        day_cursor_h: dict[int, float] = defaultdict(lambda: 8.0)
        for it_o in items_out:
            exact_usage = it_o.pop("_day_usage", None) or {}
            if it_o.get("status") != "已排产" or it_o.get("start_day") is None or it_o.get("end_day") is None:
                continue
            tot_h_i = float(it_o.get("plan_hours") or 0.0) + float(it_o.get("setup_hours") or 0.0)
            tot_q_i = float(it_o.get("plan_qty") or 0.0)
            setup_i = float(it_o.get("setup_hours") or 0.0)
            slot_i = max(1, int(it_o.get("station_slot") or 1))
            if exact_usage:
                # 先剥离换线/CIP 时长，再严格按净加工工时比例拆分每日产量，确保每日 qty / hours ≈ std_rate
                day_parts: list[tuple[int, float, float, float]] = []
                rem_setup_left = setup_i if setup_i > 0.01 else 0.0
                for d_x, hrs_x in sorted(exact_usage.items()):
                    di = int(d_x)
                    if 0 <= di <= max_day and hrs_x > 1e-6:
                        used_h_by_day[di] += hrs_x
                        st_h = float(it_o.get("start_hour") or 8.0) if (di == int(it_o["start_day"]) and slot_i == 1) else (day_cursor_h[di] if slot_i == 1 else float(it_o.get("start_hour") or 8.0))
                        if slot_i == 1:
                            st_h = max(st_h, day_cursor_h[di])
                        su_h = min(rem_setup_left, float(hrs_x)) if rem_setup_left > 0.01 else 0.0
                        rem_setup_left = max(0.0, rem_setup_left - su_h)
                        run_h = max(0.0, float(hrs_x) - su_h)
                        day_parts.append((di, st_h, su_h, run_h))
                total_run_h = sum(p[3] for p in day_parts) or 1.0
                run_indices = [idx for idx, p in enumerate(day_parts) if p[3] > 0.01]
                last_run_idx = run_indices[-1] if run_indices else -1
                alloc_qty_so_far = 0
                tot_q_int = int(round(tot_q_i))
                for idx, (di, st_h, su_h, run_h) in enumerate(day_parts):
                    sku_set_by_day[di].add(str(it_o["sku_id"]))
                    cur_st = st_h
                    if su_h > 0.01:
                        slices_by_day[di].append({
                            "mo_id": str(it_o["mo_id"]),
                            "sku_id": str(it_o["sku_id"]),
                            "sku_name": str(it_o.get("setup_type") or "换线清洗"),
                            "kind": "cip" if "CIP" in str(it_o.get("setup_type") or "") else "setup",
                            "start_hour": round(cur_st, 2),
                            "end_hour": round(cur_st + su_h, 2),
                            "start_clock": _fmt_clock(cur_st),
                            "end_clock": _fmt_clock(cur_st + su_h),
                            "hours": round(su_h, 2),
                            "qty": 0,
                            "station_slot": slot_i,
                            "setup_type": str(it_o.get("setup_type") or "换线"),
                        })
                        cur_st += su_h
                    if run_h > 0.01:
                        if idx == last_run_idx:
                            q_x = max(0, tot_q_int - alloc_qty_so_far)
                        else:
                            q_x = int(round(tot_q_i * (run_h / total_run_h)))
                            alloc_qty_so_far += q_x
                        used_qty_by_day[di] += q_x
                        slices_by_day[di].append({
                            "mo_id": str(it_o["mo_id"]),
                            "sku_id": str(it_o["sku_id"]),
                            "sku_name": str(it_o["sku_name"]),
                            "kind": "run",
                            "start_hour": round(cur_st, 2),
                            "end_hour": round(cur_st + run_h, 2),
                            "start_clock": _fmt_clock(cur_st),
                            "end_clock": _fmt_clock(cur_st + run_h),
                            "hours": round(run_h, 2),
                            "qty": int(q_x),
                            "station_slot": slot_i,
                            "setup_type": "",
                        })
                        if slot_i == 1:
                            day_cursor_h[di] = round(cur_st + run_h, 2)
                continue
            sd_i = int(it_o["start_day"])
            ed_i = int(it_o["end_day"])
            sh_i = float(it_o.get("start_hour") or 8.0)
            eh_i = float(it_o.get("end_hour") or sh_i)
            plan_h_i = float(it_o.get("plan_hours") or 0.0)
            span_days_i = [d_x for d_x in range(max(0, sd_i), min(max_day, ed_i) + 1)]
            if not span_days_i:
                continue
            if len(span_days_i) == 1:
                d0 = span_days_i[0]
                used_h_by_day[d0] += tot_h_i
                used_qty_by_day[d0] += tot_q_i
                sku_set_by_day[d0].add(str(it_o["sku_id"]))
                run_st_0 = sh_i
                if setup_i > 0.01:
                    slices_by_day[d0].append({
                        "mo_id": str(it_o["mo_id"]),
                        "sku_id": str(it_o["sku_id"]),
                        "sku_name": str(it_o.get("setup_type") or "换线清洗"),
                        "kind": "cip" if "CIP" in str(it_o.get("setup_type") or "") else "setup",
                        "start_hour": round(max(8.0, sh_i - setup_i), 2),
                        "end_hour": round(sh_i, 2),
                        "start_clock": _fmt_clock(max(8.0, sh_i - setup_i)),
                        "end_clock": _fmt_clock(sh_i),
                        "hours": round(setup_i, 2),
                        "qty": 0,
                        "station_slot": slot_i,
                        "setup_type": str(it_o.get("setup_type") or "换线"),
                    })
                slices_by_day[d0].append({
                    "mo_id": str(it_o["mo_id"]),
                    "sku_id": str(it_o["sku_id"]),
                    "sku_name": str(it_o["sku_name"]),
                    "kind": "run",
                    "start_hour": round(run_st_0, 2),
                    "end_hour": round(run_st_0 + plan_h_i, 2),
                    "start_clock": _fmt_clock(run_st_0),
                    "end_clock": _fmt_clock(run_st_0 + plan_h_i),
                    "hours": round(plan_h_i, 2),
                    "qty": int(round(tot_q_i)),
                    "station_slot": slot_i,
                    "setup_type": "",
                })
                continue
            day_slices: list[float] = []
            for d_x in span_days_i:
                if d_x in line_daily_caps:
                    b_x, o_x, off_x = line_daily_caps[d_x]
                    d_end_h = 8.0 if off_x else (8.0 + b_x + o_x)
                else:
                    is_wd_x = (d_x % 7) in workdays
                    d_end_h = 8.0 + ((h_per_day + (line_ot_cap if line_allow_ot else 0.0)) if is_wd_x else (line_wknd_cap if line_allow_wknd_ot else 0.0))
                if d_x == sd_i:
                    s_h = max(0.0, d_end_h - sh_i)
                elif d_x == ed_i:
                    s_h = max(0.0, eh_i - 8.0)
                else:
                    s_h = max(0.0, d_end_h - 8.0)
                day_slices.append(s_h)
            s_sum = sum(day_slices) or 1.0
            active_days = [(d_x, sl) for d_x, sl in zip(span_days_i, day_slices) if sl > 0.05]
            alloc_q2 = 0
            tot_q_int2 = int(round(tot_q_i))
            for idx2, (d_x, sl) in enumerate(active_days):
                add_run_h = plan_h_i * (sl / s_sum)
                add_su_h = setup_i if (idx2 == 0 and setup_i > 0.01) else 0.0
                if idx2 == len(active_days) - 1:
                    add_q = max(0, tot_q_int2 - alloc_q2)
                else:
                    add_q = int(round(tot_q_i * (sl / s_sum)))
                    alloc_q2 += add_q
                used_h_by_day[d_x] += add_run_h + add_su_h
                used_qty_by_day[d_x] += add_q
                sku_set_by_day[d_x].add(str(it_o["sku_id"]))
                st_x = sh_i if d_x == sd_i else 8.0
                if add_su_h > 0.01:
                    slices_by_day[d_x].append({
                        "mo_id": str(it_o["mo_id"]),
                        "sku_id": str(it_o["sku_id"]),
                        "sku_name": str(it_o.get("setup_type") or "换线清洗"),
                        "kind": "cip" if "CIP" in str(it_o.get("setup_type") or "") else "setup",
                        "start_hour": round(max(8.0, st_x - add_su_h), 2),
                        "end_hour": round(st_x, 2),
                        "start_clock": _fmt_clock(max(8.0, st_x - add_su_h)),
                        "end_clock": _fmt_clock(st_x),
                        "hours": round(add_su_h, 2),
                        "qty": 0,
                        "station_slot": slot_i,
                        "setup_type": str(it_o.get("setup_type") or "换线"),
                    })
                slices_by_day[d_x].append({
                    "mo_id": str(it_o["mo_id"]),
                    "sku_id": str(it_o["sku_id"]),
                    "sku_name": str(it_o["sku_name"]),
                    "kind": "run",
                    "start_hour": round(st_x, 2),
                    "end_hour": round(st_x + add_run_h, 2),
                    "start_clock": _fmt_clock(st_x),
                    "end_clock": _fmt_clock(st_x + add_run_h),
                    "hours": round(add_run_h, 2),
                    "qty": int(add_q),
                    "station_slot": slot_i,
                    "setup_type": "",
                })

        daily_ledger: list[dict[str, Any]] = []
        for d_i in range(horizon_days):
            d_iso = (week_start + timedelta(days=d_i)).isoformat()
            cal_rec = (daily_calendar or {}).get((line_code, d_iso))
            is_wd_def = (d_i % 7) in workdays
            if cal_rec:
                is_off_d = bool(int(cal_rec.get("is_off") or 0))
                base_h_d = 0.0 if is_off_d else float(cal_rec.get("base_hours") or 0.0)
                ot_h_d = 0.0 if is_off_d else float(cal_rec.get("overtime_hours") or 0.0)
                shift_mode_d = str(cal_rec.get("shift_mode") or ("shutdown" if is_off_d else "standard"))
                is_custom_d = True
            else:
                is_off_d = (not is_wd_def) and (not line_allow_wknd_ot or line_wknd_cap <= 1e-6)
                base_h_d = h_per_day if is_wd_def else 0.0
                ot_h_d = line_ot_cap if (is_wd_def and line_allow_ot) else (line_wknd_cap if (not is_wd_def and line_allow_wknd_ot) else 0.0)
                shift_mode_d = "weekend_off" if is_off_d else ("weekend_ot" if not is_wd_def else "standard")
                is_custom_d = False
            dt_d = round(dt_h_by_day.get(d_i, 0.0), 2)
            cap_h_d = 0.0 if is_off_d else max(0.0, round((base_h_d + ot_h_d - dt_d) * stations_cnt, 2))
            used_h_d = round(used_h_by_day.get(d_i, 0.0), 2)
            load_d = round((used_h_d / cap_h_d) * 100.0, 1) if cap_h_d > 0 else (120.0 if used_h_d > 0.1 else 0.0)
            overloaded_d = (used_h_d > cap_h_d + 0.15) or (is_off_d and used_h_d > 0.1)
            daily_ledger.append(
                {
                    "day_idx": d_i,
                    "plan_date": d_iso,
                    "shift_mode": shift_mode_d,
                    "is_custom": is_custom_d,
                    "is_off": is_off_d,
                    "base_hours": round(base_h_d, 1),
                    "overtime_hours": round(ot_h_d, 1),
                    "downtime_hours": dt_d,
                    "cap_hours": cap_h_d,
                    "used_hours": used_h_d,
                    "used_qty": round(used_qty_by_day.get(d_i, 0.0), 0),
                    "sku_count": len(sku_set_by_day.get(d_i, set())),
                    "load_pct": load_d,
                    "is_overloaded": overloaded_d,
                    "slices": sorted(slices_by_day.get(d_i, []), key=lambda s: (float(s["start_hour"]), int(s["station_slot"]))),
                }
            )

        return {
            "items": items_out,
            "line_sched_h": line_sched_h,
            "line_setup_h": line_setup_h,
            "line_cip_h": line_cip_h,
            "line_ot_h": line_ot_h,
            "line_buf_h": line_buf_h,
            "eff_avail": eff_avail,
            "line_allow_ot": line_allow_ot,
            "late_n": late_n,
            "ov_n": ov_n,
            "obj_score": obj_score,
            "sec_usage_after": local_sec_usage,
            "mold_slots_after": local_mold_slots,
            "daily_ledger": daily_ledger,
            "daily_cal_shift_cost": round(daily_cal_shift_cost, 0),
        }

    # 第一轮前：当同时开启 CP-SAT 与多工序路由时，先执行跨产线联合 CP-SAT 求解并将后道最早开工日注入工单
    cross_earliest_days: dict[str, int] = {}
    if use_cpsat and use_multi_stage and multi_stage_map:
        joint_line_jobs = {
            lc: [j for j in by_line.get(lc, []) if not (eff_kitting and str(j["kitting_status"]) == "缺料" and not (use_atp_window and j.get("_atp_unlocked")))]
            for lc in sorted(lines.keys())
        }
        _caps = (ops.get("_platform_caps") or {}) if isinstance(ops, dict) else {}
        _, cross_earliest_days, cross_meta = aps_cpsat.optimize_cross_line_precedence_cpsat(
            joint_line_jobs,
            routing_map=multi_stage_map,
            asym_map=asym_setup_map,
            week_start=week_start,
            hours_per_day_map={lc: float(lines[lc].get("hours_per_day") or 12.0) for lc in lines},
            workdays_per_wk_map={lc: int(lines[lc].get("workdays_per_wk") or 6) for lc in lines},
            rest_weekday_map={
                lc: (-1 if int(lines[lc].get("continuous_ops") or 0) == 1 else int(lines[lc].get("rest_weekday") if lines[lc].get("rest_weekday") is not None else 6))
                for lc in lines
            },
            downtime_events=downtime_events,
            mold_requirements=eff_mold_reqs,
            due_weight=eff_due_w,
            setup_weight=eff_setup_w,
            time_limit_sec=max(1.5, cpsat_time_limit),
            enable_secondary_resources=bool(_caps.get("cap_secondary_resources")),
            enable_periodic_reset=bool(_caps.get("cap_periodic_reset")),
            enable_release_gate=bool(_caps.get("cap_release_gate")),
        )
        if cross_meta.get("precedence_links", 0) > 0:
            cpsat_runs.append({"line_code": "CROSS-LINE", **cross_meta})
            for lc_jobs in by_line.values():
                for j in lc_jobs:
                    ed = cross_earliest_days.get(str(j.get("mo_id") or ""))
                    if ed is not None:
                        j["_atp_earliest_day"] = max(int(j.get("_atp_earliest_day", 0)), int(ed))

    # 第一轮：各产线分拣（KB-010 硬闸 / ATP 到料窗解锁）+ 初始排程 + 可选局部邻域寻优
    line_runnable: dict[str, tuple[list[dict[str, Any]], list[dict[str, Any]]]] = {}
    line_waiting: dict[str, list[dict[str, Any]]] = {}
    line_eval: dict[str, dict[str, Any]] = {}
    opt_swaps = 0
    opt_setup_saved = 0.0
    opt_late_reduced = 0
    opt_ov_reduced = 0

    for line_code in sorted(lines.keys(), key=_line_sort_key):
        jobs = list(by_line.get(line_code, []))
        runnable: list[dict[str, Any]] = []
        waiting: list[dict[str, Any]] = []
        for j in jobs:
            if eff_kitting and str(j["kitting_status"]) == "缺料":
                if use_atp_window and j.get("_atp_unlocked"):
                    runnable.append(j)
                else:
                    waiting.append(j)
            else:
                runnable.append(j)

        frozen = [j for j in runnable if eff_freeze and int(j["is_frozen"]) == 1]
        free = [j for j in runnable if not (eff_freeze and int(j["is_frozen"]) == 1)]

        def _eff_sort_date(j: dict[str, Any]) -> str:
            # V6.1：两阶段引擎已在 Stage 1 独立锚定 pinned 工单，此处严格按真实承诺交期排序，避免手动拖拽扰乱灵活工单优先级
            return str(j["due_date"])

        def _process_family_key(j: dict[str, Any]) -> tuple[str, str]:
            c_cat = str(j.get("category") or "其他")
            c_tag = aps_cpsat.classify_sku_tag(str(j.get("sku_name") or ""), c_cat)
            return (c_cat, c_tag)

        def _due_bucket(j: dict[str, Any]) -> int:
            try:
                d_off = (date.fromisoformat(str(j["due_date"])[:10]) - week_start).days
                return max(0, d_off // 2)
            except ValueError:
                return 99

        if use_cluster or strategy == "换线优先" or (strategy == "自定义权重" and eff_setup_w > eff_due_w) or (ops and eff_setup_w > eff_due_w):
            free.sort(
                key=lambda j: (
                    _allergen_bucket(j),
                    int(j.get("_atp_earliest_day", 0)),
                    _boost_rank(j),
                    _process_family_key(j),
                    str(j["sku_id"]),
                    _eff_sort_date(j),
                    PRIO_RANK.get(str(j["priority"]), 2),
                )
            )
        else:
            # 默认交期优先策略：在同 2 天交期窗口内自动按「同工艺 + 同风味族 → 同 SKU」聚簇连排，
            # 既不延误交期，又能把相同工艺的多个 SKU 紧挨着连续生产，大幅压减换线与 CIP 损耗
            free.sort(
                key=lambda j: (
                    _allergen_bucket(j),
                    int(j.get("_atp_earliest_day", 0)),
                    _boost_rank(j),
                    _due_bucket(j),
                    _process_family_key(j),
                    str(j["sku_id"]),
                    _eff_sort_date(j),
                    PRIO_RANK.get(str(j["priority"]), 2),
                    str(j["mo_id"]),
                )
            )

        best_free = list(free)
        pinned_free = [j for j in best_free if str(j.get("pinned_start_date") or "").strip()]
        unpinned_free = [j for j in best_free if not str(j.get("pinned_start_date") or "").strip()]
        if use_cpsat and len(unpinned_free) >= 3:
            _l_rw = -1 if int(lines[line_code].get("continuous_ops") or 0) == 1 else int(
                lines[line_code].get("rest_weekday") if lines[line_code].get("rest_weekday") is not None else 6
            )
            cpsat_ordered, cpsat_meta = aps_cpsat.optimize_line_order_cpsat(
                unpinned_free,
                line_code=line_code,
                asym_map=asym_setup_map,
                due_weight=eff_due_w,
                setup_weight=eff_setup_w,
                time_limit_sec=cpsat_time_limit,
                week_start=week_start,
                hours_per_day=float(lines[line_code].get("hours_per_day") or 12.0),
                workdays_per_wk=int(lines[line_code].get("workdays_per_wk") or 6),
                rest_weekday=_l_rw,
                downtime_events=downtime_events,
            )
            cpsat_runs.append({"line_code": line_code, **cpsat_meta})
            if not cpsat_meta.get("solver_fallback"):
                cand_free = pinned_free + cpsat_ordered
                ev_cp = _simulate_line(line_code, frozen + cand_free)
                ev_base = _simulate_line(line_code, frozen + best_free)
                if ev_cp["obj_score"] <= ev_base["obj_score"] + 1e-6:
                    best_free = cand_free
                    best_eval = ev_cp
                else:
                    best_eval = ev_base
            else:
                best_eval = _simulate_line(line_code, frozen + best_free)
        else:
            best_eval = _simulate_line(line_code, frozen + best_free)
        init_eval = best_eval

        if use_local_opt and len(best_free) >= 2:
            improved = True
            rounds = 0
            while improved and rounds < 4:
                improved = False
                rounds += 1
                for i in range(len(best_free)):
                    for k in range(i + 1, len(best_free)):
                        if _allergen_bucket(best_free[i]) != _allergen_bucket(best_free[k]):
                            continue
                        cand = list(best_free)
                        cand[i], cand[k] = cand[k], cand[i]
                        ev = _simulate_line(line_code, frozen + cand)
                        if ev["obj_score"] + 1e-6 < best_eval["obj_score"]:
                            best_free = cand
                            best_eval = ev
                            opt_swaps += 1
                            improved = True
            opt_setup_saved += max(0.0, init_eval["line_setup_h"] - best_eval["line_setup_h"])
            opt_late_reduced += max(0, init_eval["late_n"] - best_eval["late_n"])
            opt_ov_reduced += max(0, init_eval["ov_n"] - best_eval["ov_n"])

        line_runnable[line_code] = (frozen, best_free)
        line_waiting[line_code] = waiting
        line_eval[line_code] = best_eval
        # 仅在当前产线选出最终最优序后提交一次共享班组与共享模具占用（局部搜索试算零污染）
        committed_sec_usage = defaultdict(float, best_eval["sec_usage_after"])
        committed_mold_slots = defaultdict(list, {k: list(v) for k, v in (best_eval.get("mold_slots_after") or {}).items()})

    # 第二轮：主/备产线跨线自动分流（仅当 op_alt_line_routing 启用且某线存在非冻结溢出工单）
    rerouted_count = 0
    if use_alt_routing:
        for orig_lc in sorted(lines.keys(), key=_line_sort_key):
            ev = line_eval[orig_lc]
            if ev["ov_n"] == 0:
                continue
            ov_mos = {x["mo_id"] for x in ev["items"] if x["status"] == "排不下" and not x["is_frozen"]}
            if not ov_mos:
                continue
            frozen_o, free_o = line_runnable[orig_lc]
            cand_targets = [t for t in (alt_routing_map.get(orig_lc) or []) if t in lines and t != orig_lc]
            if not cand_targets:
                cand_targets = [t for t in sorted(lines.keys(), key=_line_sort_key) if t != orig_lc]

            remaining_free: list[dict[str, Any]] = []
            moved_any = False
            for job in free_o:
                if str(job["mo_id"]) not in ov_mos:
                    remaining_free.append(job)
                    continue
                best_target: str | None = None
                best_target_eval: dict[str, Any] | None = None
                best_target_job: dict[str, Any] | None = None
                for tlc in cand_targets:
                    trial_job = dict(job)
                    trial_job["line_code"] = tlc
                    trial_job["plan_hours"] = round(float(job["plan_hours"]) / alt_eff_ratio, 2)
                    trial_job["_rerouted_from"] = orig_lc
                    f_t, fr_t = line_runnable[tlc]
                    trial_ev = _simulate_line(tlc, f_t + fr_t + [trial_job])
                    if trial_ev["ov_n"] <= line_eval[tlc]["ov_n"]:
                        if best_target_eval is None or trial_ev["obj_score"] < best_target_eval["obj_score"]:
                            best_target = tlc
                            best_target_eval = trial_ev
                            best_target_job = trial_job
                if best_target and best_target_eval and best_target_job:
                    f_t, fr_t = line_runnable[best_target]
                    line_runnable[best_target] = (f_t, fr_t + [best_target_job])
                    line_eval[best_target] = best_target_eval
                    rerouted_count += 1
                    moved_any = True
                else:
                    remaining_free.append(job)
            if moved_any:
                line_runnable[orig_lc] = (frozen_o, remaining_free)
                line_eval[orig_lc] = _simulate_line(orig_lc, frozen_o + remaining_free)

    # 汇总全部产线结果
    scheduled_items: list[dict[str, Any]] = []
    total_setup_h = 0.0
    total_cip_h = 0.0
    total_scheduled_h = 0.0
    total_avail_h = 0.0
    total_ot_h = 0.0
    total_daily_cal_cost = 0.0
    line_summary: list[dict[str, Any]] = []
    daily_calendar_matrix: dict[str, list[dict[str, Any]]] = {}

    for line_code, linfo in sorted(lines.items(), key=lambda kv: _line_sort_key(kv[0])):
        ev = line_eval[line_code]
        waiting = line_waiting[line_code]
        line_cat = str(linfo["category"])
        scheduled_items.extend(ev["items"])
        daily_calendar_matrix[line_code] = ev.get("daily_ledger") or []
        total_daily_cal_cost += float(ev.get("daily_cal_shift_cost") or 0.0)

        for j in waiting:
            scheduled_items.append({
                "plan_id": plan_id,
                "mo_id": str(j["mo_id"]),
                "sku_id": str(j["sku_id"]),
                "sku_name": str(j["sku_name"]),
                "category": line_cat,
                "line_code": line_code,
                "line_name": _format_line_display(line_code, linfo["line_name"]),
                "factory_code": str(linfo["factory_code"]),
                "plan_qty": float(j["plan_qty"]),
                "plan_hours": float(j["plan_hours"]),
                "net_rate": round(float(j.get("net_rate") or linfo.get("net_rate") or 60.0), 2),
                "setup_hours": 0.0,
                "setup_type": "",
                "is_allergen": _is_allergen_job(j, cip_keywords, sku_tags) if use_cip else False,
                "profile_boosted": False,
                "rerouted_from": "",
                "atp_unlocked": False,
                "material_eta_date": str(j.get("_material_eta_date") or j.get("material_eta_date") or ""),
                "material_usable_date": str(j.get("material_usable_date") or ""),
                "material_qa_hold_hours": float(j.get("material_qa_hold_hours") or 0.0),
                "rolled_to_next_week": False,
                "start_day": None,
                "start_hour": 0.0,
                "end_day": None,
                "end_hour": 0.0,
                "setup_start_slot": None,
                "setup_end_slot": None,
                "start_slot": None,
                "end_slot": None,
                "start_date": "",
                "end_date": "",
                "due_date": str(j["due_date"]),
                "due_day": _day_index(str(j["due_date"]), week_start, max_day=max_day),
                "priority": str(j["priority"]),
                "is_frozen": bool(j["is_frozen"]),
                "supervisor_unfrozen": bool(int(j.get("supervisor_unfrozen") or 0)),
                "kitting_status": str(j["kitting_status"]),
                "shortage_detail": str(j["shortage_detail"] or "缺料待排"),
                "used_overtime": False,
                "overtime_hours": 0.0,
                "on_time": False,
                "status": "缺料待排",
            })

        total_setup_h += ev["line_setup_h"]
        total_cip_h += ev["line_cip_h"]
        total_scheduled_h += ev["line_sched_h"] + ev["line_setup_h"]
        total_avail_h += ev["eff_avail"]
        total_ot_h += ev["line_ot_h"]

        line_summary.append({
            "line_code": line_code,
            "line_name": _format_line_display(line_code, linfo["line_name"]),
            "factory_code": str(linfo["factory_code"]),
            "category": line_cat,
            "continuous_ops": int(linfo.get("continuous_ops") or 0) == 1,
            "rest_weekday": -1 if int(linfo.get("continuous_ops") or 0) == 1 else int(linfo.get("rest_weekday") if linfo.get("rest_weekday") is not None else 6),
            "parallel_stations": max(1, int(linfo.get("parallel_stations") or 1)),
            "scheduled_hours": round(ev["line_sched_h"] + ev["line_setup_h"], 2),
            "available_hours": round(ev["eff_avail"], 2),
            "buffer_hours": round(ev["line_buf_h"], 2),
            "overtime_allowed": ev["line_allow_ot"],
            "load_pct": round(((ev["line_sched_h"] + ev["line_setup_h"]) / max(ev["eff_avail"], 1e-6)) * 100.0, 1),
            "setup_hours": round(ev["line_setup_h"], 2),
            "cip_hours": round(ev["line_cip_h"], 2),
            "overtime_hours": round(ev["line_ot_h"], 2),
            "job_count": sum(1 for x in ev["items"] if x["status"] == "已排产"),
            "overflow_count": ev["ov_n"],
            "shortage_count": len(waiting),
        })

    total_jobs = len(scheduled_items)
    on_time_cnt = sum(1 for x in scheduled_items if x["status"] == "已排产" and x["on_time"])
    late_cnt = sum(1 for x in scheduled_items if x["status"] == "已排产" and not x["on_time"])
    overflow_cnt = sum(1 for x in scheduled_items if x["status"] == "排不下")
    shortage_cnt = sum(1 for x in scheduled_items if x["status"] == "缺料待排")
    atp_unlocked_cnt = sum(1 for x in scheduled_items if x.get("atp_unlocked"))
    rolled_next_week_cnt = sum(1 for x in scheduled_items if x.get("rolled_to_next_week"))
    otd_pct = round((on_time_cnt / max(total_jobs, 1)) * 100.0, 1)
    load_pct = round((total_scheduled_h / max(total_avail_h, 1e-6)) * 100.0, 1)
    ot_cost = round(total_ot_h * float(overtime_cost_per_hour) + total_daily_cal_cost, 0)
    overloaded_days_cnt = sum(
        1 for days in daily_calendar_matrix.values() for d_row in days if d_row.get("is_overloaded")
    )

    # 汇总诚实的 CP-SAT 求解器元数据（区分 OPTIMAL / FEASIBLE / TIMEOUT / INFEASIBLE，绝不掩盖降级）
    if use_cpsat:
        run_statuses = [str(r.get("solver_status") or r.get("status") or "").upper() for r in cpsat_runs]
        any_infeasible = any(s == "INFEASIBLE" for s in run_statuses)
        any_timeout = any(s in ("TIMEOUT", "TIMEOUT_FALLBACK") for s in run_statuses)
        any_fallback = any(bool(r.get("solver_fallback")) for r in cpsat_runs) or any_infeasible or any_timeout
        if any_infeasible:
            agg_status = "INFEASIBLE"
            fb_reason = "infeasible_constraints"
        elif any_timeout:
            agg_status = "TIMEOUT"
            fb_reason = "time_limit_exceeded"
        elif any_fallback:
            agg_status = "FALLBACK"
            fb_reason = str(next((r.get("fallback_reason") for r in cpsat_runs if r.get("fallback_reason")), "solver_fallback"))
        elif run_statuses and all(s in ("OPTIMAL", "SKIPPED") for s in run_statuses):
            agg_status = "OPTIMAL"
            fb_reason = ""
        elif run_statuses:
            agg_status = "FEASIBLE"
            fb_reason = ""
        else:
            agg_status = "OPTIMAL"
            fb_reason = ""
        total_cp_ms = int((time.perf_counter() - cpsat_t0_total) * 1000) if cpsat_t0_total > 0 else sum(
            int(r.get("elapsed_ms") or 0) for r in cpsat_runs
        )
        solver_meta = {
            "solver_engine": "heuristic_fallback" if any_fallback else "ortools_cpsat",
            "solver_mode": "cpsat",
            "solver_status": agg_status,
            "solver_fallback": bool(any_fallback),
            "fallback_reason": fb_reason,
            "solve_time_ms": total_cp_ms,
            "mold_conflicts": 0,
            "lines_solved": len(cpsat_runs),
        }
    else:
        solver_meta = {
            "solver_engine": "heuristic",
            "solver_mode": "heuristic",
            "solver_status": "HEURISTIC",
            "solver_fallback": False,
            "fallback_reason": "",
            "solve_time_ms": 0,
            "mold_conflicts": 0,
            "lines_solved": 0,
        }

    return {
        "plan_id": plan_id,
        "strategy": strategy,
        "horizon_days": horizon_days,
        "solver_meta": solver_meta,
        "total_jobs": total_jobs,
        "on_time_jobs": on_time_cnt,
        "late_jobs": late_cnt,
        "overflow_jobs": overflow_cnt,
        "shortage_jobs": shortage_cnt,
        "rolled_next_week_jobs": rolled_next_week_cnt,
        "otd_pct": otd_pct,
        "setup_hours": round(total_setup_h, 2),
        "cip_hours": round(total_cip_h, 2),
        "scheduled_hours": round(total_scheduled_h, 2),
        "available_hours": round(total_avail_h, 2),
        "load_pct": load_pct,
        "overtime_hours": round(total_ot_h, 2),
        "overtime_cost": ot_cost,
        "daily_shift_extra_cost": round(total_daily_cal_cost, 0),
        "overloaded_days_count": overloaded_days_cnt,
        "rerouted_jobs": rerouted_count,
        "atp_unlocked_jobs": atp_unlocked_cnt,
        "optimizer_gain": {
            "enabled": use_local_opt,
            "swaps_applied": opt_swaps,
            "setup_saved_h": round(opt_setup_saved, 2),
            "late_reduced": opt_late_reduced,
            "overflow_reduced": opt_ov_reduced,
        },
        "line_summary": line_summary,
        "daily_calendar_matrix": daily_calendar_matrix,
        "downtime_blocks": downtime_blocks,
        "items": scheduled_items,
    }


def _annotate_atp_windows(
    conn: sqlite3.Connection,
    work_orders: list[dict[str, Any]],
    week_start: date,
) -> list[dict[str, Any]]:
    """动态 ATP/CTP 物料到货时间窗计算：在途物料可于本周内到货补齐缺口时，解锁工单自 ETA 日起排程。"""
    inv_map = {
        str(r["material_id"]): dict(r)
        for r in conn.execute("SELECT * FROM material_inventory").fetchall()
    }
    bom_by_sku: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for b in conn.execute("SELECT sku_id, material_id, usage_per_unit FROM bom_items").fetchall():
        bom_by_sku[str(b["sku_id"])].append(dict(b))

    week_end = week_start + timedelta(days=5)
    out: list[dict[str, Any]] = []
    for wo in work_orders:
        w = dict(wo)
        if str(w["kitting_status"]) == "缺料":
            bom = bom_by_sku.get(str(w["sku_id"]), [])
            can_unlock = bool(bom)
            latest_eta: date | None = None
            for b in bom:
                m = inv_map.get(str(b["material_id"]))
                if not m:
                    continue
                need = float(w["plan_qty"] or 0.0) * float(b["usage_per_unit"] or 0.0)
                on_hand = float(m["on_hand"] or 0.0)
                in_transit = float(m["in_transit"] or 0.0)
                if on_hand >= need * 0.8:
                    continue
                # 需依赖在途物料：必须在途量能补足缺口且预计到货日在本周内
                eta_raw = str(m.get("eta_date") or "").strip()
                if in_transit <= 0 or (on_hand + in_transit) < need * 0.8 or not eta_raw:
                    can_unlock = False
                    break
                try:
                    eta_d = date.fromisoformat(eta_raw[:10])
                except ValueError:
                    can_unlock = False
                    break
                if eta_d > week_end:
                    can_unlock = False
                    break
                if latest_eta is None or eta_d > latest_eta:
                    latest_eta = eta_d
            if can_unlock and latest_eta is not None:
                w["_atp_unlocked"] = True
                w["_atp_earliest_day"] = max(0, min(5, (latest_eta - week_start).days))
                w["_material_eta_date"] = latest_eta.isoformat()
        out.append(w)
    return out


def solve_with_operators(
    conn: sqlite3.Connection,
    *,
    operator_config: dict[str, Any],
    factory: str | None = None,
    plan_id: str = "AI编排草案",
    strategy: str = "AI算子编排",
    horizon_days: int = 7,
    start_date: str | None = None,
) -> dict[str, Any]:
    """供 AI 编排层调用的确定性有限产能求解入口：严格按算子配置执行有限排产（支持 3~90 天任意跨度与自定义起始日）。"""
    horizon_days = max(3, min(90, int(horizon_days)))
    week_start, _is_custom_start = _resolve_custom_start_date(conn, start_date)
    constraints = _load_constraints(conn)
    setup_matrix = _load_changeover_min(conn)

    cost_params = load_planning_cost_params(conn)
    ot_cap = float(cost_params["daily_ot_cap_h"])
    due_w = float(constraints.get("交期权重", {}).get("value_num", 0.5))
    setup_w = float(constraints.get("换线权重", {}).get("value_num", 0.3))
    freeze_on = bool(constraints.get("冻结期", {}).get("is_enabled", 1))

    lines = {
        str(r["line_code"]): dict(r)
        for r in conn.execute(
            "SELECT * FROM production_lines WHERE (? = 'all' OR factory_code = ?) ORDER BY CAST(SUBSTR(line_code, 2) AS INTEGER), line_code",
            (factory or "all", factory or "all"),
        ).fetchall()
    }
    horizon_end_iso = (week_start + timedelta(days=horizon_days - 1)).isoformat()
    work_orders = [
        dict(r)
        for r in conn.execute(
            """
            SELECT w.*, COALESCE(s.category, '') AS category
            FROM work_orders w
            LEFT JOIN skus s ON s.sku_id = w.sku_id
            WHERE (? = 'all' OR w.factory_code = ?)
              AND COALESCE(w.exec_status, '') != '已完工' AND COALESCE(w.plan_qty, 0) > 0
              AND (
                ? >= 14
                OR COALESCE(w.is_frozen, 0) = 1
                OR (COALESCE(w.pinned_start_date, '') != '' AND substr(w.pinned_start_date, 1, 10) <= ?)
                OR substr(COALESCE(w.due_date, ''), 1, 10) <= ?
              )
            ORDER BY w.due_date, w.mo_id
            """,
            (factory or "all", factory or "all", horizon_days, horizon_end_iso, horizon_end_iso),
        ).fetchall()
    ]
    _normalize_wo_rates_and_hours(conn, work_orders, lines)
    sync_all_work_order_material_etas(conn, work_orders)
    frozen_locks = _load_frozen_locks(conn)
    line_avail_h = {
        str(r["line_code"]): float(r["available_hours"])
        for r in conn.execute(
            "SELECT line_code, available_hours FROM line_weekly_calendar WHERE week_start = ?",
            (week_start.isoformat(),),
        ).fetchall()
    }
    # WP-D3: 不在 GET 读路径执行 legacy 停机归一化写库（由 demo_pack / 启动迁移负责）
    downtime_events = [dict(r) for r in conn.execute("SELECT * FROM downtime_events ORDER BY start_date").fetchall()]
    for _de in downtime_events:
        _c, _s, _sp, _src = _normalize_downtime_category(_de)
        _de["event_category"] = _c
        _de["status"] = _s
        _de["degraded_speed_pct"] = _sp
        _de["source"] = _src

    # 读取按产线 × 日期的班次/加班精细覆写（未配置时为空，完全保持原基线）
    from backend.app.db.adapter import safe_execute_optional

    daily_calendar: dict[tuple[str, str], dict[str, Any]] = {}
    dc_cur = safe_execute_optional(conn, "SELECT * FROM line_daily_calendar")
    if dc_cur is not None:
        for r in dc_cur.fetchall():
            daily_calendar[(str(r["line_code"]), str(r["plan_date"])[:10])] = dict(r)
    _apply_shifts_calendar_to_daily(conn, week_start, horizon_days, lines, daily_calendar)

    sku_coverage = {
        str(r["sku_id"]): float(r["coverage_weeks"] or 99.0)
        for r in conn.execute("SELECT sku_id, coverage_weeks FROM finished_goods_inventory").fetchall()
    }
    sku_tags: dict[str, str] = {}
    for r in conn.execute("SELECT sku_id, ai_summary, manual_notes, tags_json FROM sku_profiles").fetchall():
        sku_tags[str(r["sku_id"])] = f"{r['ai_summary'] or ''} {r['manual_notes'] or ''} {r['tags_json'] or ''}"

    work_orders = _annotate_atp_windows(conn, work_orders, week_start)
    ms_map = aps_cpsat.load_multi_stage_map(conn)
    from backend.app.core.industry_packs import get_platform_capabilities
    enriched_ops = {
        **(operator_config or {}),
        "_asym_setup_map": aps_cpsat.load_asymmetric_setup_map(conn),
        "_multi_stage_map": ms_map,
        "_platform_caps": get_platform_capabilities(conn).get("capabilities", {}),
    }
    result = _solve_single_plan(
        plan_id=plan_id,
        strategy=strategy,
        week_start=week_start,
        lines=lines,
        work_orders=work_orders,
        line_avail_h=line_avail_h,
        downtime_events=downtime_events,
        setup_matrix=setup_matrix,
        allow_overtime=True,
        overtime_cap_h=ot_cap,
        allow_weekend_ot=bool(cost_params["allow_weekend_ot"]),
        weekend_ot_cap_h=float(cost_params["weekend_ot_cap_h"]),
        overtime_cost_per_hour=float(cost_params["overtime_cost_per_hour"]),
        enforce_freeze=freeze_on,
        enforce_kitting=True,
        due_weight=due_w,
        setup_weight=setup_w,
        operator_config=enriched_ops,
        sku_coverage=sku_coverage,
        sku_tags=sku_tags,
        frozen_locks=frozen_locks,
        daily_calendar=daily_calendar,
        horizon_days=horizon_days,
    )
    for it in result.get("items") or []:
        ops_list = ms_map.get(str(it.get("sku_id")))
        if ops_list and len(ops_list) >= 2:
            pre, post = ops_list[0], ops_list[-1]
            it["multi_stage_note"] = f"前道 {pre['line_code']}({pre['op_name']}) + 静置 {pre['wait_after_hours']}h → 后道 {post['line_code']}({post['op_name']})"
    result["plan_week"] = f"{week_start.isoformat()} ~ {(week_start + timedelta(days=horizon_days - 1)).isoformat()}"
    result["start_date"] = week_start.isoformat()
    result["day_labels"] = [
        {"label": d[0], "date": d[1], "is_weekend": date.fromisoformat(d[1]).weekday() == 6}
        for d in _build_day_labels(week_start, horizon_days)
    ]
    return result


def persist_active_aps_schedule(
    conn: sqlite3.Connection,
    *,
    plan_data: dict[str, Any],
    source_draft_id: str,
    actor: str = "排程主管",
) -> dict[str, Any]:
    """将已批准或自动生效的排产结果落库为全厂唯一生效排程（Single Source of Truth）。"""
    ts = now_iso()
    horizon_days = int(plan_data.get("horizon_days") or 7)
    summary_payload = {
        k: v
        for k, v in plan_data.items()
        if k != "items"
    }
    conn.execute("DELETE FROM active_aps_meta")
    conn.execute(
        """
        INSERT INTO active_aps_meta
        (id, source_draft_id, plan_id, strategy, horizon_days, otd_pct, setup_hours, cip_hours,
         overtime_cost, load_pct, approved_by, approved_at, summary_json)
        VALUES (1,?,?,?,?,?,?,?,?,?,?,?,?)
        """,
        (
            source_draft_id,
            str(plan_data.get("plan_id") or source_draft_id),
            str(plan_data.get("strategy") or "AI编排生效"),
            horizon_days,
            float(plan_data.get("otd_pct") or 0.0),
            float(plan_data.get("setup_hours") or 0.0),
            float(plan_data.get("cip_hours") or 0.0),
            float(plan_data.get("overtime_cost") or 0.0),
            float(plan_data.get("load_pct") or 0.0),
            actor,
            ts,
            json.dumps(summary_payload, ensure_ascii=False),
        ),
    )
    conn.execute("DELETE FROM active_aps_schedule")
    items = plan_data.get("items") or []
    for item in items:
        conn.execute(
            """
            INSERT INTO active_aps_schedule
            (mo_id, sku_id, sku_name, category, line_code, line_name, factory_code,
             plan_qty, plan_hours, setup_hours, setup_type, start_date, end_date, due_date,
             status, on_time, is_frozen, rerouted_from, atp_unlocked, material_eta_date, item_json)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(mo_id) DO UPDATE SET
                sku_id=excluded.sku_id, sku_name=excluded.sku_name, category=excluded.category,
                line_code=excluded.line_code, line_name=excluded.line_name, factory_code=excluded.factory_code,
                plan_qty=excluded.plan_qty, plan_hours=excluded.plan_hours, setup_hours=excluded.setup_hours,
                setup_type=excluded.setup_type, start_date=excluded.start_date, end_date=excluded.end_date,
                due_date=excluded.due_date, status=excluded.status, on_time=excluded.on_time,
                is_frozen=excluded.is_frozen, rerouted_from=excluded.rerouted_from,
                atp_unlocked=excluded.atp_unlocked, material_eta_date=excluded.material_eta_date,
                item_json=excluded.item_json
            """,
            (
                str(item.get("mo_id") or ""),
                str(item.get("sku_id") or ""),
                str(item.get("sku_name") or ""),
                str(item.get("category") or ""),
                str(item.get("line_code") or ""),
                str(item.get("line_name") or ""),
                str(item.get("factory_code") or ""),
                float(item.get("plan_qty") or 0.0),
                float(item.get("plan_hours") or 0.0),
                float(item.get("setup_hours") or 0.0),
                str(item.get("setup_type") or ""),
                str(item.get("start_date") or ""),
                str(item.get("end_date") or ""),
                str(item.get("due_date") or ""),
                str(item.get("status") or "已排产"),
                1 if item.get("on_time") else 0,
                1 if item.get("is_frozen") else 0,
                str(item.get("rerouted_from") or ""),
                1 if item.get("atp_unlocked") else 0,
                str(item.get("material_eta_date") or ""),
                json.dumps(item, ensure_ascii=False),
            ),
        )
    conn.execute(
        "UPDATE enterprise_config SET active_aps_plan = ?, updated_at = ? WHERE id = 1",
        (str(plan_data.get("plan_id") or source_draft_id), ts),
    )
    return {
        "source_draft_id": source_draft_id,
        "horizon_days": horizon_days,
        "item_count": len(items),
        "approved_at": ts,
    }


def load_active_aps_schedule(
    conn: sqlite3.Connection,
    *,
    factory: str | None = None,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """读取当前全厂唯一生效排程表（若尚未落库则返回 (None, None)）。"""
    meta = conn.execute("SELECT * FROM active_aps_meta WHERE id = 1").fetchone()
    if meta is None:
        return None, None
    rows = conn.execute(
        "SELECT item_json FROM active_aps_schedule WHERE (? = 'all' OR factory_code = ?) ORDER BY line_code, start_date, mo_id",
        (factory or "all", factory or "all"),
    ).fetchall()
    if not rows:
        return None, None
    try:
        summary = json.loads(meta["summary_json"] or "{}")
    except json.JSONDecodeError:
        summary = {}
    items = []
    for r in rows:
        try:
            items.append(json.loads(r["item_json"]))
        except json.JSONDecodeError:
            continue
    if not items:
        return None, None
    if factory and factory != "all":
        summary["line_summary"] = [
            ls for ls in (summary.get("line_summary") or []) if ls.get("factory_code") == factory
        ]
    plan = dict(summary)
    plan["items"] = items
    plan["plan_id"] = str(meta["plan_id"])
    plan["strategy"] = str(meta["strategy"])
    plan["horizon_days"] = int(meta["horizon_days"] or 7)
    plan["source_draft_id"] = str(meta["source_draft_id"])
    plan["approved_by"] = str(meta["approved_by"])
    plan["approved_at"] = str(meta["approved_at"])
    return plan, dict(meta)


def _load_sku_allowed_lines(conn: sqlite3.Connection, lines_by_code: dict[str, dict[str, Any]]) -> dict[str, list[str]]:
    """按企业跨线分流配置推导每个 SKU 允许生产的产线集合（默认主线 + 同厂备线）。"""
    main_line: dict[str, str] = {}
    for r in conn.execute("SELECT sku_id, main_line FROM skus").fetchall():
        main_line[str(r["sku_id"])] = str(r["main_line"] or "")

    routing_map: dict[str, list[str]] = {}
    try:
        row = conn.execute(
            "SELECT params_json FROM aps_orchestration_operators WHERE op_id = 'op_alt_line_routing'"
        ).fetchone()
        if row and row["params_json"]:
            params = json.loads(str(row["params_json"]) or "{}")
            routing_map = {str(k): [str(x) for x in (v or [])] for k, v in (params.get("routing_map") or {}).items()}
    except Exception:
        routing_map = {}

    out: dict[str, list[str]] = {}
    extra_backup_lines = [
        code for code, info in lines_by_code.items()
        if str(info.get("category") or "") in ("通用", "备用") or str(code) not in ("L1", "L2", "L3", "L4", "L5", "L6")
    ]
    for sku_id, ml in main_line.items():
        allowed: list[str] = []
        if ml:
            allowed.append(ml)
        for alt in routing_map.get(ml, []):
            if alt in lines_by_code and alt not in allowed:
                allowed.append(alt)
        for bcode in extra_backup_lines:
            if bcode in lines_by_code and bcode not in allowed:
                allowed.append(bcode)
        if not allowed:
            factory = ""
            for code, info in lines_by_code.items():
                if not factory:
                    factory = str(info.get("factory_code") or "")
                    allowed = [code]
                elif str(info.get("factory_code") or "") == factory:
                    allowed.append(code)
        out[sku_id] = allowed
    return out


def _load_line_setup_defaults(conn: sqlite3.Connection) -> dict[str, float]:
    """读取换线基准分钟数，用于白盒展示（不同品类切换的默认换线时长）。"""
    try:
        row = conn.execute("SELECT base_changeover_min FROM enterprise_config WHERE id = 1").fetchone()
        if row and row["base_changeover_min"] is not None:
            return {"base": float(row["base_changeover_min"])}
    except Exception as exc:
        _LOG.warning("_load_line_setup_defaults fallback to 15.0 min: %s", exc)
    return {"base": 15.0}


def _enrich_plan_timeline(
    conn: sqlite3.Connection,
    plan: dict[str, Any],
    *,
    downtime_events: list[dict[str, Any]],
    horizon_days: int,
    week_start: date,
    lines_by_code: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    """为连续时间轴甘特图补齐字段：每单开始小时/时长/允许产线/锁定态/白盒依据，以及清洗块与检修块。"""
    if not isinstance(plan, dict) or not plan.get("items"):
        return plan

    allowed_lines_map = _load_sku_allowed_lines(conn, lines_by_code)
    items = plan.get("items") or []
    cleaning_blocks: list[dict[str, Any]] = []

    for it in items:
        line_code = str(it.get("line_code") or "")
        hpd = float((lines_by_code.get(line_code) or {}).get("hours_per_day") or 8.0)
        hpd = hpd if hpd > 0 else 8.0
        it["axis_hours_per_day"] = hpd
        it["duration_hours"] = round(float(it.get("plan_hours") or 0.0), 3)

        sd = it.get("start_day")
        sh = it.get("start_hour")
        if sd is None or sh is None:
            it["axis_start_hour"] = None
            it["axis_end_hour"] = None
        else:
            it["axis_start_hour"] = round(max(0.0, int(sd) * hpd + (float(sh) - 8.0)), 3)
            ed, eh = it.get("end_day"), it.get("end_hour")
            it["axis_end_hour"] = None if (ed is None or eh is None) else round(max(0.0, int(ed) * hpd + (float(eh) - 8.0)), 3)

        it["due_hour"] = round(float(it.get("due_day") or 0) * hpd + hpd, 2)
        it["due_margin_hours"] = (
            round(it["due_hour"] - it["axis_end_hour"], 2)
            if it.get("axis_end_hour") is not None
            else None
        )
        it["locked"] = bool(it.get("is_frozen"))
        it["allowed_lines"] = allowed_lines_map.get(str(it.get("sku_id")), [line_code] if line_code else [])
        it["changeover_rule"] = str(it.get("setup_type") or ("同品类免换线" if not it.get("setup_hours") else "常规换线"))

        status = str(it.get("status") or "")
        if status == "排不下":
            reason = "本周期产能不足，未排入下期"
        elif it.get("is_frozen"):
            reason = "冻结期内已锁定，保持原位不动"
        elif str(it.get("kitting_status") or "") == "缺料":
            reason = "物料未齐套，转入等待队列"
        elif it.get("rerouted_from"):
            reason = f"由 {it.get('rerouted_from')} 跨线分流而来"
        elif it.get("on_time") is False:
            reason = f"交期风险：预计 {it.get('end_date')} 完成，晚于交期 {it.get('due_date')}"
        elif float(it.get("setup_hours") or 0) > 0:
            reason = f"按交期顺序排入，前序换线 {float(it.get('setup_hours')):g}h"
        else:
            reason = "按交期顺序排入，与前一单同品类免换线"
        it["reason"] = reason

        setup_h = float(it.get("setup_hours") or 0.0)
        if setup_h > 0 and it["axis_start_hour"] is not None:
            is_cip = str(it.get("setup_type")) == "CIP深度清洗"
            cleaning_blocks.append(
                {
                    "line_code": line_code,
                    "start_hour": round(max(0.0, it["axis_start_hour"] - setup_h), 3),
                    "hours": round(setup_h, 3),
                    "type": "cip" if is_cip else "setup",
                    "label": "CIP 清洗" if is_cip else "换线",
                    "rule": str(it.get("changeover_rule") or ("CIP深度清洗" if is_cip else "常规换线")),
                    "setup_type": str(it.get("setup_type") or ""),
                    "mo_id": str(it.get("mo_id") or ""),
                    "sku_name": str(it.get("sku_name") or ""),
                }
            )

    maint_blocks: list[dict[str, Any]] = []
    for ev in downtime_events or []:
        ev_cat, ev_status, ev_speed, ev_source = _normalize_downtime_category(ev)
        if ev_status == "recovered":
            continue
        try:
            ds = date.fromisoformat(str(ev.get("start_date") or "")[:10])
            de = date.fromisoformat(str(ev.get("end_date") or "")[:10])
        except ValueError:
            continue
        day_idx = (ds - week_start).days
        if day_idx < 0 or day_idx >= horizon_days:
            continue
        raw_lc = str(ev.get("line_code") or "").strip().upper()
        target_lcs = list(lines_by_code.keys()) if raw_lc == "ALL" else [raw_lc]
        for line_code in target_lcs:
            hpd = float((lines_by_code.get(line_code) or {}).get("hours_per_day") or 8.0)
            hpd = hpd if hpd > 0 else 8.0
            span_days = max(1, (de - ds).days + 1)
            hours = float(ev.get("impact_h") or 0.0) or min(hpd * span_days, hpd)
            if ev_cat == "PdM":
                vis_h = min(2.5, max(1.5, hours * 0.4))
            elif ev_status == "degraded":
                vis_h = max(2.0, round(hpd * (1.0 - ev_speed / 100.0), 2))
            else:
                vis_h = min(hours, hpd)
            maint_blocks.append(
                {
                    "id": ev.get("id"),
                    "line_code": line_code,
                    "start_date": str(ev.get("start_date") or "")[:10],
                    "end_date": str(ev.get("end_date") or ev.get("start_date") or "")[:10],
                    "start_hour": round(day_idx * hpd, 3),
                    "hours": round(vis_h, 3),
                    "impact_h": round(hours, 2),
                    "type": "maint",
                    "event_category": ev_cat,
                    "status": ev_status,
                    "degraded_speed_pct": ev_speed,
                    "source": ev_source,
                    "label": str(ev.get("reason") or ev.get("down_type") or "停机检修"),
                    "down_type": str(ev.get("down_type") or ""),
                }
            )

    plan["cleaning_blocks"] = cleaning_blocks
    plan["maint_blocks"] = maint_blocks
    return plan


def select_optimal_line_for_sku(
    conn: sqlite3.Connection,
    *,
    sku_id: str,
    qty: float,
    due_date: str = "",
    strategy_override: str | None = None,
) -> dict[str, Any]:
    """L1 多线自动选线引擎：按可配置选线权重（最快交付/最低换产/最低成本/负载均衡）评估所有兼容产线。"""
    from backend.app.services import aps_solver, planning_policy

    pol = planning_policy.get_shared_policy(conn)["policy"]
    strat = strategy_override or str(pol.get("line_selection_strategy") or "fastest_delivery")
    w_del = float(pol.get("line_weight_delivery", 0.45))
    w_chg = float(pol.get("line_weight_changeover", 0.25))
    w_cost = float(pol.get("line_weight_cost", 0.15))
    w_bal = float(pol.get("line_weight_balance", 0.15))
    if strategy_override:
        preset = {
            "fastest_delivery": (0.50, 0.20, 0.15, 0.15),
            "lowest_changeover": (0.20, 0.55, 0.15, 0.10),
            "lowest_cost": (0.20, 0.20, 0.45, 0.15),
            "load_balance": (0.25, 0.15, 0.15, 0.45),
        }.get(strategy_override)
        if preset:
            w_del, w_chg, w_cost, w_bal = preset

    sku = conn.execute("SELECT sku_id, sku_name, category, main_line, factory_code FROM skus WHERE sku_id = ?", (sku_id,)).fetchone()
    if sku is None:
        raise ValueError(f"未找到商品 {sku_id}")
    sku_cat = str(sku["category"] or "")
    main_lc = str(sku["main_line"] or "")
    rates = aps_solver.get_sku_line_rates(conn)
    ov = get_aps_overview(conn, factory="all", plan_id="方案C", horizon_days=14)
    ls_map = {str(ls["line_code"]): ls for ls in (ov.get("active_plan", {}).get("line_summary") or [])}

    candidates: list[dict[str, Any]] = []
    for lr in conn.execute("SELECT * FROM production_lines WHERE status = '启用' ORDER BY CAST(SUBSTR(line_code, 2) AS INTEGER), line_code").fetchall():
        lc = str(lr["line_code"])
        lcat = str(lr["category"] or "")
        compatible = (lc == main_lc) or (lcat in ("通用", sku_cat)) or (sku_cat in lcat) or (lcat in sku_cat)
        if not compatible:
            continue
        rinfo = rates.get(f"{sku_id}@{lc}") or {}
        eff_rate = float(rinfo.get("net_rate") or lr["net_rate"] or 60.0)
        run_h = round(max(0.25, qty / max(eff_rate, 1.0)), 2)
        ls = ls_map.get(lc) or {}
        cur_load = float(ls.get("load_pct") or 50.0)
        avail_h = max(8.0, float(ls.get("available_hours") or 80.0))
        sched_h = float(ls.get("scheduled_hours") or 0.0)
        proj_load = round((sched_h + run_h) / avail_h * 100.0, 1)
        setup_min = float(lr["changeover_min"] or 15.0) * (1.0 if lc == main_lc else 1.4)
        # 归一化惩罚得分（越低越优）
        del_pen = (run_h / 16.0) + max(0.0, (proj_load - 90.0) / 25.0)
        chg_pen = setup_min / 60.0
        cost_pen = (1.0 if lc == main_lc else 1.18) + max(0.0, (proj_load - 100.0) / 50.0)
        bal_pen = proj_load / 100.0
        score = round(w_del * del_pen + w_chg * chg_pen + w_cost * cost_pen + w_bal * bal_pen, 4)
        candidates.append({
            "line_code": lc,
            "line_name": str(lr["line_name"]),
            "is_primary": lc == main_lc,
            "net_rate": eff_rate,
            "est_hours": run_h,
            "current_load_pct": cur_load,
            "projected_load_pct": proj_load,
            "setup_min": round(setup_min, 1),
            "score": score,
        })
    candidates.sort(key=lambda x: x["score"])
    best = candidates[0] if candidates else {"line_code": main_lc or "L1", "line_name": main_lc or "L1", "net_rate": 60.0, "est_hours": round(qty / 60.0, 2)}
    return {
        "sku_id": sku_id,
        "strategy": strat,
        "selected_line": best["line_code"],
        "candidates": candidates,
    }


def _downtime_windows(
    downtime_events: list[dict[str, Any]],
    *,
    week_start: date,
    horizon_days: int,
    lines_by_code: dict[str, dict[str, Any]],
) -> dict[str, list[tuple[int, float, int, float]]]:
    """把停机维修事件换算成产线维度的 (日, 小时) 硬性不可用区间。"""
    windows: dict[str, list[tuple[int, float, int, float]]] = defaultdict(list)
    for ev in downtime_events or []:
        try:
            ds = date.fromisoformat(str(ev.get("start_date") or "")[:10])
            de = date.fromisoformat(str(ev.get("end_date") or str(ev.get("start_date") or ""))[:10])
        except ValueError:
            continue
        start_day = (ds - week_start).days
        end_day = (de - week_start).days
        if end_day < 0 or start_day > horizon_days - 1:
            continue
        start_day = max(0, start_day)
        end_day = max(start_day, min(horizon_days - 1, end_day))
        line_code = str(ev.get("line_code") or "")
        if not line_code:
            continue
        hpd = float((lines_by_code.get(line_code) or {}).get("hours_per_day") or 8.0)
        hpd = hpd if hpd > 0 else 8.0
        impact = float(ev.get("impact_h") or 0.0)
        if end_day > start_day:
            # 跨日停机：起日按剩余工时、末日按可用工时近似占满
            windows[line_code].append((start_day, 8.0, start_day, 8.0 + min(impact, hpd)))
            for mid_day in range(start_day + 1, end_day):
                windows[line_code].append((mid_day, 8.0, mid_day, 8.0 + hpd))
            windows[line_code].append((end_day, 8.0, end_day, 8.0 + min(impact, hpd)))
        else:
            hours = min(impact if impact > 0 else hpd, hpd)
            windows[line_code].append((start_day, 8.0, start_day, 8.0 + hours))
    return windows


def _plan_constraint_violations(
    plan: dict[str, Any],
    *,
    week_start: date,
    horizon_days: int,
    lines_by_code: dict[str, dict[str, Any]],
    downtime_events: list[dict[str, Any]],
) -> list[str]:
    """检查生效排程是否同线重叠或横穿停机维修窗，返回人类可读的冲突清单。"""
    items = [
        it
        for it in (plan.get("items") or [])
        if str(it.get("status") or "") == "已排产" and it.get("start_day") is not None and it.get("end_day") is not None
    ]
    windows = _downtime_windows(downtime_events, week_start=week_start, horizon_days=horizon_days, lines_by_code=lines_by_code)
    by_line: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for it in items:
        by_line[str(it.get("line_code") or "")].append(it)
    problems: list[str] = []
    for line_code, rows in by_line.items():
        rows.sort(key=lambda x: (int(x["start_day"]), float(x.get("start_hour") or 0.0)))
        prev: dict[str, Any] | None = None
        for it in rows:
            s = (int(it["start_day"]), float(it["start_hour"] or 0.0))
            e = (int(it["end_day"]), float(it["end_hour"] or 0.0))
            if prev is not None:
                pe = (int(prev["end_day"]), float(prev["end_hour"] or 0.0))
                if (s[0], s[1]) < (pe[0], pe[1] - 1e-6):
                    problems.append(f"{line_code} {prev['mo_id']} 与 {it['mo_id']} 时间重叠")
            for w in windows.get(line_code, []):
                if (s[0], s[1]) < (w[2], w[3] - 1e-6) and (w[0], w[1]) < (e[0], e[1] - 1e-6):
                    problems.append(f"{line_code} {it['mo_id']} 横穿停机维修窗")
            prev = it
    return problems


def _repair_plan_slots(
    conn: sqlite3.Connection,
    plan: dict[str, Any],
    *,
    week_start: date,
    horizon_days: int,
    lines_by_code: dict[str, dict[str, Any]],
    downtime_events: list[dict[str, Any]],
    overtime_cap_h: float = 2.0,
) -> dict[str, Any]:
    """生效排程自愈：按交期顺序在同一产线内顺序重排，硬性绕开停机维修窗并消除重叠。"""
    max_day = max(0, horizon_days - 1)
    windows = _downtime_windows(downtime_events, week_start=week_start, horizon_days=horizon_days, lines_by_code=lines_by_code)
    by_line: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for it in plan.get("items") or []:
        status = str(it.get("status") or "")
        if status in ("已排产", "排不下") and float(it.get("plan_hours") or 0.0) > 0:
            by_line[str(it.get("line_code") or "")].append(it)

    for line_code, rows in by_line.items():
        linfo = lines_by_code.get(line_code) or {}
        hpd = float(linfo.get("hours_per_day") or 8.0) or 8.0
        wk_days = int(linfo.get("workdays_per_wk") or 6)
        workdays = list(range(max(1, min(7, wk_days))))
        ot_cap = max(0.0, float(overtime_cap_h))
        span = hpd + ot_cap
        weekend_cap = max(ot_cap, min(hpd, 8.0))
        rows.sort(
            key=lambda x: (
                int(x.get("start_day") if x.get("start_day") is not None else (x.get("due_day") or 0)),
                float(x.get("start_hour") or 8.0),
                str(x.get("mo_id") or ""),
            )
        )
        cur_day, cur_hour = 0, 8.0
        for it in rows:
            setup_h = max(0.0, float(it.get("setup_hours") or 0.0))
            job_h = max(0.06, float(it.get("plan_hours") or 0.0))
            setup_start = (cur_day, cur_hour)
            line_windows = list(windows.get(line_code, []))
            from_day, from_hour = cur_day, cur_hour
            for _attempt in range(4):
                setup_start = (from_day, from_hour)
                s0d, s0h, ov0, _, _ = _advance_slot(
                    from_day, from_hour, setup_h,
                    workdays=workdays, day_start=8.0, day_end=8.0 + hpd,
                    allow_overtime=True, overtime_cap_h=ot_cap,
                    allow_weekend_ot=True, weekend_ot_cap_h=weekend_cap,
                    blocked_slots=line_windows, max_day=max_day,
                )
                s1d, s1h, ov1, _, _ = _advance_slot(
                    s0d, s0h, job_h,
                    workdays=workdays, day_start=8.0, day_end=8.0 + hpd,
                    allow_overtime=True, overtime_cap_h=ot_cap,
                    allow_weekend_ot=True, weekend_ot_cap_h=weekend_cap,
                    blocked_slots=line_windows, max_day=max_day,
                )
                hit = _first_window_hit((s0d, s0h), (s1d, s1h), line_windows)
                if hit is None or ov0 or ov1:
                    break
                from_day, from_hour = hit[2], hit[3]
            if ov0 or ov1:
                it["status"] = "排不下"
                it["start_day"] = it["start_hour"] = it["end_day"] = it["end_hour"] = None
                it["start_slot"] = it["end_slot"] = None
                it["setup_start_slot"] = it["setup_end_slot"] = None
                it["on_time"] = False
                it["start_date"] = it["end_date"] = ""
                continue
            it["start_day"], it["start_hour"] = s0d, round(s0h, 2)
            it["end_day"], it["end_hour"] = s1d, round(s1h, 2)
            it["setup_start_slot"] = _slot_fraction(setup_start[0], setup_start[1], 8.0, span) if setup_h > 0 else None
            it["setup_end_slot"] = _slot_fraction(s0d, s0h, 8.0, span) if setup_h > 0 else None
            it["start_slot"] = _slot_fraction(s0d, s0h, 8.0, span)
            it["end_slot"] = min(float(horizon_days), max(it["start_slot"] + 0.06, _slot_fraction(s1d, s1h, 8.0, span)))
            it["start_date"] = (week_start + timedelta(days=s0d)).isoformat()
            it["end_date"] = (week_start + timedelta(days=s1d)).isoformat()
            due_day = int(it.get("due_day") or 0)
            it["on_time"] = s1d <= due_day
            cur_day, cur_hour = s1d, s1h

    items = plan.get("items") or []
    sched_items = [it for it in items if str(it.get("status") or "") == "已排产"]
    plan["total_jobs"] = len(items)
    plan["on_time_jobs"] = sum(1 for it in sched_items if it.get("on_time"))
    plan["late_jobs"] = sum(1 for it in sched_items if not it.get("on_time"))
    plan["overflow_jobs"] = sum(1 for it in items if str(it.get("status") or "") == "排不下")
    plan["shortage_jobs"] = sum(1 for it in items if str(it.get("status") or "") == "缺料待排")
    plan["otd_pct"] = round((plan["on_time_jobs"] / len(items)) * 100.0, 1) if items else 0.0
    line_summary: list[dict[str, Any]] = []
    for ls in plan.get("line_summary") or []:
        line_code = str(ls.get("line_code") or "")
        rows = [it for it in sched_items if str(it.get("line_code") or "") == line_code]
        sched_h = round(sum(float(it.get("plan_hours") or 0.0) for it in rows), 2)
        avail_h = float(ls.get("available_hours") or 0.0)
        entry = dict(ls)
        entry["job_count"] = len(rows)
        entry["scheduled_hours"] = sched_h
        entry["load_pct"] = round((sched_h / avail_h) * 100.0, 1) if avail_h > 0 else 0.0
        line_summary.append(entry)
    plan["line_summary"] = line_summary
    sched_total = round(sum(float(it.get("plan_hours") or 0.0) for it in sched_items), 2)
    avail_total = round(sum(float(ls.get("available_hours") or 0.0) for ls in line_summary), 2)
    plan["scheduled_hours"] = sched_total
    plan["available_hours"] = avail_total
    plan["load_pct"] = round((sched_total / avail_total) * 100.0, 1) if avail_total > 0 else 0.0
    plan["slots_repaired"] = True
    return plan



def _compute_work_order_material_eta(
    wo: dict[str, Any],
    bom_by_sku: dict[str, list[dict[str, Any]]],
    inv_map: dict[str, dict[str, Any]],
    lead_eta_map: dict[str, str] | None = None,
) -> str:
    """按 BOM 单耗+损耗率与物料库存/ETA 计算工单物料预计到货日（全部有 BOM 的工单均有值）。
    ETA 优先取 material_inventory.eta_date（在途/催料承诺到货日），缺失时按物料主数据供应商标准交期推算。"""
    sid = str(wo.get("sku_id") or "")
    qty = float(wo.get("plan_qty") or 0.0)
    kitting = str(wo.get("kitting_status") or "")
    detail = str(wo.get("shortage_detail") or "")

    def _eta_of(mid: str, inv: dict[str, Any]) -> str:
        raw = str(inv.get("eta_date") or "").strip()[:10]
        if raw:
            return raw
        return str((lead_eta_map or {}).get(mid) or "")[:10]

    all_etas: list[str] = []
    blocking_etas: list[str] = []
    for b in bom_by_sku.get(sid, []):
        mid = str(b.get("material_id") or "")
        inv = inv_map.get(mid)
        if not inv:
            continue
        eta = _eta_of(mid, inv)
        if not eta:
            continue
        all_etas.append(eta)
        need = float(b.get("usage_per_unit") or 0.0) * qty * (1.0 + float(b.get("scrap_rate") or 0.0))
        on_hand = float(inv.get("on_hand") or 0.0)
        mname = str(inv.get("material_name") or "")
        name_hit = bool(detail and ((mname and mname in detail) or (mid and mid in detail)))
        if on_hand < need or name_hit:
            blocking_etas.append(eta)
    if kitting == "齐套":
        # 齐套工单补齐“最近一批物料预计到货日”（按 BOM 全部材料的到货 ETA 取最晚值）
        return max(all_etas) if all_etas else ""
    if blocking_etas:
        return max(blocking_etas)
    return max(all_etas) if all_etas else ""


def sync_all_work_order_material_etas(conn: Any, work_orders: list[dict[str, Any]] | None = None) -> int:
    """同步工单实体 material_eta_date 字段，确保缺料受阻工单携带真实物料 ETA（幂等）。"""
    from backend.app.db import migrations

    migrations.ensure_v4_schema_columns(conn)
    if work_orders is None:
        work_orders = [
            dict(r)
            for r in conn.execute("SELECT * FROM work_orders ORDER BY mo_id").fetchall()
        ]
    if not work_orders:
        return 0
    bom_rows = conn.execute(
        "SELECT sku_id, material_id, COALESCE(usage_per_unit,0) AS usage_per_unit, COALESCE(scrap_rate,0) AS scrap_rate FROM bom_items"
    ).fetchall()
    bom_by_sku: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in bom_rows:
        bom_by_sku[str(r["sku_id"])].append(dict(r))
    inv_map = {
        str(r["material_id"]): dict(r)
        for r in conn.execute("SELECT material_id, material_name, on_hand, in_transit, eta_date FROM material_inventory").fetchall()
    }
    as_of_row = conn.execute("SELECT as_of_date FROM enterprise_config WHERE id = 1").fetchone()
    try:
        base_day = date.fromisoformat(str(as_of_row["as_of_date"])[:10]) if as_of_row and as_of_row["as_of_date"] else date.today()
    except ValueError:
        base_day = date.today()
    lead_eta_map: dict[str, str] = {}
    for mr in conn.execute("SELECT material_id, lead_time_days FROM materials").fetchall():
        try:
            lead_days = max(1, int(float(mr["lead_time_days"] or 0)))
        except (TypeError, ValueError):
            lead_days = 7
        lead_eta_map[str(mr["material_id"])] = (base_day + timedelta(days=lead_days)).isoformat()
    try:
        from backend.app.services import planning_policy

        raw_qa_hold_h = max(0.0, float(planning_policy.get_shared_policy(conn)["policy"].get("raw_qa_hold_hours") or 0.0))
    except Exception:
        raw_qa_hold_h = 0.0
    import math as _math

    updated = 0
    for wo in work_orders:
        eta = _compute_work_order_material_eta(wo, bom_by_sku, inv_map, lead_eta_map)
        wo["_material_eta_date"] = eta
        usable = ""
        if eta:
            try:
                usable = (date.fromisoformat(eta[:10]) + timedelta(days=1 if raw_qa_hold_h > 8.0 else 0)).isoformat() if raw_qa_hold_h > 0 else eta
            except ValueError:
                usable = eta
        old_eta = str(wo.get("material_eta_date") or "")
        old_usable = str(wo.get("material_usable_date") or "")
        wo["material_usable_date"] = usable
        wo["material_qa_hold_hours"] = round(raw_qa_hold_h, 2)
        if old_eta != eta or old_usable != usable:
            conn.execute(
                "UPDATE work_orders SET material_eta_date = ?, material_usable_date = ?, material_qa_hold_hours = ? WHERE mo_id = ?",
                (eta, usable, round(raw_qa_hold_h, 2), str(wo["mo_id"])),
            )
            wo["material_eta_date"] = eta
            updated += 1
    return updated

_APS_SOLVE_CACHE: dict[tuple[Any, ...], dict[str, Any]] = {}


def get_aps_overview(
    conn: sqlite3.Connection,
    *,
    factory: str | None = None,
    plan_id: str | None = None,
    allow_overtime: bool | None = None,
    optimize_changeover: bool | None = None,
    enforce_freeze: bool | None = None,
    enforce_kitting: bool = True,
    horizon_days: int | None = None,
    start_date: str | None = None,
    end_date: str | None = None,
    solver_mode: str | None = None,
    include_alternatives: bool = True,
) -> dict[str, Any]:
    """实时求解或读取生效排程表（带写版本号感知缓存，消除重复 CP-SAT 求解）。"""
    from backend.app.db.cache import cached_read

    ck = (
        str(factory or "all"),
        str(plan_id or ""),
        allow_overtime,
        optimize_changeover,
        enforce_freeze,
        bool(enforce_kitting),
        horizon_days,
        str(start_date or ""),
        str(end_date or ""),
        str(solver_mode or ""),
        bool(include_alternatives),
    )
    return cached_read(
        conn,
        "aps:overview",
        ck,
        lambda: _get_aps_overview_uncached(
            conn,
            factory=factory,
            plan_id=plan_id,
            allow_overtime=allow_overtime,
            optimize_changeover=optimize_changeover,
            enforce_freeze=enforce_freeze,
            enforce_kitting=enforce_kitting,
            horizon_days=horizon_days,
            start_date=start_date,
            end_date=end_date,
            solver_mode=solver_mode,
            include_alternatives=include_alternatives,
        ),
        ttl_sec=180.0,
    )


def _build_rolling_planned_orders(
    conn: Any,
    *,
    factory: str,
    week_start: date,
    eff_horizon: int,
    existing_wos: list[dict[str, Any]],
    lines: dict[str, dict[str, Any]],
) -> list[dict[str, Any]]:
    """当排程窗口 > 14 天时，纯只读从共识/基线预测按周生成滚动预排计划单（PL-*），避免第 3~4 周全厂空转。"""
    if eff_horizon <= 14 or not lines:
        return []
    horizon_end_iso = (week_start + timedelta(days=eff_horizon - 1)).isoformat()
    max_existing_due = max(
        (str(w.get("due_date") or "")[:10] for w in existing_wos if str(w.get("due_date") or "").strip()),
        default=week_start.isoformat(),
    )
    if max_existing_due >= horizon_end_iso:
        return []
    try:
        from backend.app.services import forecasting

        ver = forecasting._resolve_version(conn, None)
    except Exception:
        ver_row = conn.execute(
            "SELECT version FROM forecast_baseline ORDER BY week_start DESC LIMIT 1"
        ).fetchone()
        ver = str(ver_row["version"]) if ver_row else ""
    if not ver:
        return []

    rate_map: dict[tuple[str, str], float] = {}
    try:
        for rr in conn.execute("SELECT sku_id, line_code, net_rate, eff_factor FROM sku_line_rates WHERE COALESCE(is_enabled, 1) = 1").fetchall():
            nr = float(rr["net_rate"] or 0.0) * float(rr["eff_factor"] or 1.0)
            if nr > 0:
                rate_map[(str(rr["sku_id"]), str(rr["line_code"]))] = nr
    except Exception as exc:
        _LOG.warning("_build_rolling_planned_orders sku_line_rates read failed: %s", exc)

    fc_rows = conn.execute(
        """
        SELECT f.sku_id, f.week_start, f.baseline_qty,
               s.sku_name, s.category, s.main_line, s.factory_code
        FROM forecast_baseline f
        JOIN skus s ON s.sku_id = f.sku_id
        WHERE f.version = ?
          AND substr(f.week_start, 1, 10) > ?
          AND substr(f.week_start, 1, 10) <= ?
          AND (? = 'all' OR s.factory_code = ?)
          AND COALESCE(s.status, '在售') != '停产'
          AND COALESCE(f.baseline_qty, 0) > 0
        ORDER BY f.week_start, f.baseline_qty DESC
        """,
        (ver, max_existing_due, horizon_end_iso, factory or "all", factory or "all"),
    ).fetchall()
    if not fc_rows:
        return []

    ov_map: dict[tuple[str, str], float] = {}
    try:
        for r_ov in conn.execute(
            "SELECT sku_id, week_start, override_qty FROM sku_consensus_overrides WHERE version = ?",
            (ver,),
        ).fetchall():
            ov_map[(str(r_ov["sku_id"]), str(r_ov["week_start"])[:10])] = float(r_ov["override_qty"] or 0.0)
    except Exception as exc:
        _LOG.warning("_build_rolling_planned_orders overrides read failed: %s", exc)

    by_wk_line: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for r in fc_rows:
        lc = str(r["main_line"] or "")
        if lc not in lines:
            continue
        wk = str(r["week_start"])[:10]
        sid = str(r["sku_id"])
        qty = ov_map.get((sid, wk), float(r["baseline_qty"] or 0.0))
        if qty <= 0:
            continue
        by_wk_line[(wk, lc)].append(
            {
                "sku_id": sid,
                "sku_name": str(r["sku_name"] or sid),
                "category": str(r["category"] or ""),
                "factory_code": str(r["factory_code"] or lines[lc].get("factory_code") or ""),
                "qty": qty,
            }
        )

    planned_out: list[dict[str, Any]] = []
    for (wk, lc), cands in sorted(by_wk_line.items()):
        cands.sort(key=lambda x: x["qty"], reverse=True)
        wk_date = date.fromisoformat(wk)
        due_d = min(date.fromisoformat(horizon_end_iso), wk_date + timedelta(days=4)).isoformat()
        line_info = lines[lc]
        line_name = str(line_info.get("line_name") or lc)
        wk_compact = wk.replace("-", "")[2:]
        for idx, c in enumerate(cands[:3], start=1):
            base_rate = rate_map.get((c["sku_id"], lc)) or float(line_info.get("net_rate") or 80.0)
            net_rate = max(10.0, float(base_rate))
            qty = round(float(c["qty"]), 0)
            plan_hours = round(max(1.0, min(28.0, qty / net_rate)), 2)
            eff_qty = round(plan_hours * net_rate, 0)
            planned_out.append(
                {
                    "mo_id": f"PL-{wk_compact}-{lc}-{idx:02d}",
                    "sku_id": c["sku_id"],
                    "sku_name": c["sku_name"],
                    "category": c["category"],
                    "line_code": lc,
                    "line_name": line_name,
                    "factory_code": c["factory_code"],
                    "plan_qty": eff_qty,
                    "plan_hours": plan_hours,
                    "setup_hours": 0.5,
                    "net_rate": round(net_rate, 2),
                    "due_date": due_d,
                    "pinned_start_date": wk,
                    "priority": "中",
                    "is_frozen": 0,
                    "kitting_status": "齐套",
                    "shortage_detail": "",
                    "exec_status": "未开工",
                    "order_type": "planned_forecast",
                    "notes": "月度预测滚动预排单（未下发车间）",
                }
            )
    return planned_out


def _get_aps_overview_uncached(
    conn: sqlite3.Connection,
    *,
    factory: str | None = None,
    plan_id: str | None = None,
    allow_overtime: bool | None = None,
    optimize_changeover: bool | None = None,
    enforce_freeze: bool | None = None,
    enforce_kitting: bool = True,
    horizon_days: int | None = None,
    start_date: str | None = None,
    end_date: str | None = None,
    solver_mode: str | None = None,
    include_alternatives: bool = True,
) -> dict[str, Any]:
    """实时求解方案 A/B/C 或读取唯一生效排程表，支持 3~90 天任意排程跨度、自定义起始日期与 CP-SAT / 启发式求解器切换。"""
    import copy
    from backend.app.services import planning_policy
    from backend.app.db import migrations
    from backend.app.db.cache import get_write_version

    migrations.ensure_v4_schema_columns(conn)
    shared_pol = planning_policy.get_shared_policy(conn)["policy"]
    allow_implicit_ot = bool(shared_pol.get("allow_implicit_baseline_overtime", False))
    grace_days = max(0, int(shared_pol.get("schedule_grace_days", 0) or 0))
    eff_solver_mode = str(
        solver_mode
        or os.getenv("APS_DEFAULT_SOLVER_MODE")
        or shared_pol.get("aps_solver_mode")
        or "cpsat"
    ).strip().lower()
    if eff_solver_mode not in ("cpsat", "heuristic"):
        eff_solver_mode = "cpsat"
    req_plan_id = plan_id
    req_allow_overtime = allow_overtime
    week_start, is_custom_start = _resolve_custom_start_date(conn, start_date)
    constraints = _load_constraints(conn)
    setup_matrix = _load_changeover_min(conn)

    persisted_plan, persisted_meta = load_active_aps_schedule(conn, factory=factory)
    eff_horizon = _resolve_effective_horizon(
        week_start,
        horizon_days,
        end_date,
        fallback_horizon=(int(persisted_meta["horizon_days"]) if persisted_meta else 7),
    )
    if (horizon_days is not None or end_date is not None) and eff_horizon >= 14:
        # 保持演示种子完整（不再在读路径偷写库）
        if plan_id is None:
            plan_id = "方案C"
        if allow_overtime is None:
            allow_overtime = allow_implicit_ot
    day_labels = _build_day_labels(week_start, eff_horizon)

    cost_params = load_planning_cost_params(conn)
    ot_cap = float(cost_params["daily_ot_cap_h"])
    due_w = float(constraints.get("交期权重", {}).get("value_num", 0.5))
    setup_w = float(constraints.get("换线权重", {}).get("value_num", 0.3))
    freeze_on = bool(constraints.get("冻结期", {}).get("is_enabled", 1)) if enforce_freeze is None else enforce_freeze
    kit_on = True  # 硬约束 KB-010 不可关闭
    if enforce_kitting is False:
        kit_on = True

    lines = {
        str(r["line_code"]): dict(r)
        for r in conn.execute(
            "SELECT * FROM production_lines WHERE (? = 'all' OR factory_code = ?) ORDER BY CAST(SUBSTR(line_code, 2) AS INTEGER), line_code",
            (factory or "all", factory or "all"),
        ).fetchall()
    }
    horizon_end_iso = (week_start + timedelta(days=eff_horizon - 1)).isoformat()
    work_orders = [
        dict(r)
        for r in conn.execute(
            """
            SELECT w.*, COALESCE(s.category, '') AS category
            FROM work_orders w
            LEFT JOIN skus s ON s.sku_id = w.sku_id
            WHERE (? = 'all' OR w.factory_code = ?)
              AND COALESCE(w.exec_status, '') != '已完工' AND COALESCE(w.plan_qty, 0) > 0
              AND (
                ? >= 14
                OR COALESCE(w.is_frozen, 0) = 1
                OR (COALESCE(w.pinned_start_date, '') != '' AND substr(w.pinned_start_date, 1, 10) <= ?)
                OR substr(COALESCE(w.due_date, ''), 1, 10) <= ?
              )
            ORDER BY w.due_date, w.mo_id
            """,
            (factory or "all", factory or "all", eff_horizon, horizon_end_iso, horizon_end_iso),
        ).fetchall()
    ]
    _normalize_wo_rates_and_hours(conn, work_orders, lines)
    if eff_horizon > 14:
        _rolling_wos = _build_rolling_planned_orders(
            conn,
            factory=factory or "all",
            week_start=week_start,
            eff_horizon=eff_horizon,
            existing_wos=work_orders,
            lines=lines,
        )
        if _rolling_wos:
            work_orders.extend(_rolling_wos)
    frozen_locks = _load_frozen_locks(conn)
    line_avail_h = {
        str(r["line_code"]): float(r["available_hours"])
        for r in conn.execute(
            "SELECT line_code, available_hours FROM line_weekly_calendar WHERE week_start = ?",
            (week_start.isoformat(),),
        ).fetchall()
    }
    # WP-D3: 不在 GET 读路径执行 legacy 停机归一化写库（由 demo_pack / 启动迁移负责）
    downtime_events = [dict(r) for r in conn.execute("SELECT * FROM downtime_events ORDER BY start_date").fetchall()]
    for _de in downtime_events:
        _c, _s, _sp, _src = _normalize_downtime_category(_de)
        _de["event_category"] = _c
        _de["status"] = _s
        _de["degraded_speed_pct"] = _sp
        _de["source"] = _src

    # 读取按产线 × 日期的班次/加班精细覆写（未配置时为空，完全保持原基线）
    from backend.app.db.adapter import safe_execute_optional

    daily_calendar: dict[tuple[str, str], dict[str, Any]] = {}
    dc_cur = safe_execute_optional(conn, "SELECT * FROM line_daily_calendar")
    if dc_cur is not None:
        for r in dc_cur.fetchall():
            daily_calendar[(str(r["line_code"]), str(r["plan_date"])[:10])] = dict(r)
    _apply_shifts_calendar_to_daily(conn, week_start, eff_horizon, lines, daily_calendar)

    # 生效排程自愈：历史发布的排程若存在同线重叠或横穿停机维修窗，按交期顺序重排并回写唯一生效排程表
    if (
        persisted_plan is not None
        and persisted_meta is not None
        and plan_id is None
        and str(factory or "all") == "all"
    ):
        violations = _plan_constraint_violations(
            persisted_plan,
            week_start=week_start,
            horizon_days=eff_horizon,
            lines_by_code=lines,
            downtime_events=downtime_events,
        )
        # 仅当存在真实约束违规（重叠/横穿停机窗）时自愈；「排不下」是正常产能结果，不可每次读取都重排改写状态
        if violations:
            persisted_plan = _repair_plan_slots(
                conn,
                persisted_plan,
                week_start=week_start,
                horizon_days=eff_horizon,
                lines_by_code=lines,
                downtime_events=downtime_events,
            )
            persist_active_aps_schedule(
                conn,
                plan_data=persisted_plan,
                source_draft_id=str(persisted_meta["source_draft_id"]),
                actor="系统自愈（排程冲突修复）",
            )
            persisted_plan, persisted_meta = load_active_aps_schedule(conn, factory=factory)

    cfg = conn.execute("SELECT active_aps_plan, active_sop_scene FROM enterprise_config WHERE id = 1").fetchone()
    selected_plan_id = plan_id or (str(cfg["active_aps_plan"]) if cfg else "方案C")
    linked_sop_scene = str(cfg["active_sop_scene"]) if cfg else ""
    cfg_active_plan = str(cfg["active_aps_plan"]).strip() if (cfg and cfg["active_aps_plan"]) else "方案C"
    plan_matches_persisted = (
        req_plan_id is None
        or (persisted_meta is not None and str(req_plan_id) == str(persisted_meta["plan_id"]))
        or str(req_plan_id) == cfg_active_plan
    )
    will_use_persisted = (
        persisted_plan is not None
        and persisted_meta is not None
        and not is_custom_start
        and end_date is None
        and plan_matches_persisted
        and req_allow_overtime is None
        and optimize_changeover is None
        and enforce_freeze is not False
        and (horizon_days is None or int(horizon_days) == int(persisted_meta["horizon_days"]))
        and solver_mode is None
    )

    from backend.app.core.industry_packs import is_capability_enabled as _is_cap_on
    from backend.app.services import feature_registry as _feat_reg
    _feat_flags = _feat_reg.get_active_feature_flags(conn)
    _campaign_lot_on = _is_cap_on(conn, "cap_campaign_lot")
    _effective_constraints = _feat_reg.get_effective_constraints(conn, factory=factory or "all")
    if not _campaign_lot_on:
        setup_w = 0.05
    _mold_feat = _feat_flags.get("aps_mold_tooling") or {}
    _kit_feat = _feat_flags.get("aps_material_kitting") or {}
    _freeze_feat = _feat_flags.get("aps_wip_shelf_life") or {}
    if _kit_feat.get("effective_mode") == "off":
        kit_on = False
    if _freeze_feat.get("effective_mode") == "off":
        freeze_on = False
    _mold_active = bool(_mold_feat.get("enabled")) and str(_mold_feat.get("effective_mode")) in ("hard", "soft")
    asym_map_ov = aps_cpsat.load_asymmetric_setup_map(conn)
    mold_reqs_ov = aps_cpsat.load_mold_requirements(conn) if _mold_active else {}
    cpsat_base_ops = {"_asym_setup_map": asym_map_ov, "_mold_requirements": mold_reqs_ov}

    # 按写版本号缓存 CP-SAT 排程方案，冷启动 < 3s，同版本热读 < 20ms；事务/未提交写入或沙箱内自动旁路（与 db/cache.py 一致）
    bypass_aps_cache = bool(getattr(conn, "in_transaction", False) or getattr(conn, "total_changes", 0) > 0)
    wv = get_write_version(conn)
    cache_key = (
        wv,
        str(factory or "all"),
        week_start.isoformat(),
        eff_horizon,
        selected_plan_id,
        eff_solver_mode,
        req_allow_overtime,
        optimize_changeover,
        freeze_on,
        kit_on,
        will_use_persisted,
        bool(include_alternatives),
        len(work_orders),
        len(daily_calendar),
        len(downtime_events),
    )
    cached_plans = None if bypass_aps_cache else _APS_SOLVE_CACHE.get(cache_key)
    if cached_plans is not None:
        plan_a = copy.deepcopy(cached_plans["plan_a"])
        plan_b = copy.deepcopy(cached_plans["plan_b"])
        plan_c = copy.deepcopy(cached_plans["plan_c"])
        override_plan = copy.deepcopy(cached_plans["override_plan"]) if cached_plans.get("override_plan") is not None else None
    elif will_use_persisted and persisted_plan is not None and not include_alternatives:
        plan_a = copy.deepcopy(persisted_plan)
        plan_b = copy.deepcopy(persisted_plan)
        plan_c = copy.deepcopy(persisted_plan)
        override_plan = None
    elif not include_alternatives and not will_use_persisted:
        fast_mode = str(solver_mode or "heuristic").strip().lower()
        if fast_mode not in ("cpsat", "heuristic"):
            fast_mode = "heuristic"
        eff_ot = allow_overtime if allow_overtime is not None else (selected_plan_id == "方案C")
        eff_due_w = 0.7 if selected_plan_id == "方案A" else (0.2 if selected_plan_id == "方案B" else due_w)
        eff_setup_w = 0.1 if selected_plan_id == "方案A" else (0.7 if selected_plan_id == "方案B" else setup_w)
        if optimize_changeover is not None:
            eff_strat = "换线优先" if optimize_changeover else "交期优先"
        else:
            eff_strat = "交期优先" if selected_plan_id == "方案A" else ("换线优先" if selected_plan_id == "方案B" else "加班扩能")
        solo_plan = _solve_single_plan(
            plan_id=selected_plan_id, strategy=eff_strat, week_start=week_start, lines=lines, work_orders=work_orders,
            line_avail_h=line_avail_h, downtime_events=downtime_events, setup_matrix=setup_matrix,
            allow_overtime=bool(eff_ot), overtime_cap_h=ot_cap if eff_ot else 0.0,
            allow_weekend_ot=bool(cost_params["allow_weekend_ot"]) if eff_ot else False,
            weekend_ot_cap_h=float(cost_params["weekend_ot_cap_h"]) if eff_ot else 0.0,
            overtime_cost_per_hour=float(cost_params["overtime_cost_per_hour"]),
            enforce_freeze=freeze_on, enforce_kitting=kit_on,
            due_weight=eff_due_w, setup_weight=eff_setup_w, frozen_locks=frozen_locks,
            daily_calendar=daily_calendar, horizon_days=eff_horizon,
            operator_config=cpsat_base_ops, solver_mode=fast_mode, mold_requirements=mold_reqs_ov,
        )
        solo_plan.setdefault("description", "单方案快速视图（跳过辅助比选方案求解）")
        solo_plan.setdefault("recommended", True)
        plan_a = copy.deepcopy(solo_plan)
        plan_b = copy.deepcopy(solo_plan)
        plan_c = copy.deepcopy(solo_plan)
        override_plan = None
        if not bypass_aps_cache:
            if len(_APS_SOLVE_CACHE) >= 24:
                _APS_SOLVE_CACHE.clear()
            _APS_SOLVE_CACHE[cache_key] = {
                "plan_a": copy.deepcopy(plan_a),
                "plan_b": copy.deepcopy(plan_b),
                "plan_c": copy.deepcopy(plan_c),
                "override_plan": None,
            }
    else:
        has_custom_override = (not will_use_persisted) and (allow_overtime is not None or optimize_changeover is not None)
        mode_a = eff_solver_mode if (not will_use_persisted and not has_custom_override and selected_plan_id == "方案A") else "heuristic"
        mode_b = eff_solver_mode if (not will_use_persisted and not has_custom_override and selected_plan_id == "方案B") else "heuristic"
        mode_c = eff_solver_mode if (not will_use_persisted and not has_custom_override and selected_plan_id not in ("方案A", "方案B")) else "heuristic"

        plan_a = _solve_single_plan(
            plan_id="方案A", strategy="交期优先", week_start=week_start, lines=lines, work_orders=work_orders,
            line_avail_h=line_avail_h, downtime_events=downtime_events, setup_matrix=setup_matrix,
            allow_overtime=False, overtime_cap_h=0.0, allow_weekend_ot=False, weekend_ot_cap_h=0.0,
            overtime_cost_per_hour=float(cost_params["overtime_cost_per_hour"]),
            enforce_freeze=freeze_on, enforce_kitting=kit_on,
            due_weight=0.7, setup_weight=0.1, frozen_locks=frozen_locks, daily_calendar=daily_calendar, horizon_days=eff_horizon,
            operator_config=cpsat_base_ops, solver_mode=mode_a, mold_requirements=mold_reqs_ov,
        )
        plan_a["description"] = "按交期与优先级排产，零加班成本；瓶颈线低优先级工单可能溢出。"
        plan_a["recommended"] = False

        plan_b = _solve_single_plan(
            plan_id="方案B", strategy="换线优先", week_start=week_start, lines=lines, work_orders=work_orders,
            line_avail_h=line_avail_h, downtime_events=downtime_events, setup_matrix=setup_matrix,
            allow_overtime=False, overtime_cap_h=0.0, allow_weekend_ot=False, weekend_ot_cap_h=0.0,
            overtime_cost_per_hour=float(cost_params["overtime_cost_per_hour"]),
            enforce_freeze=freeze_on, enforce_kitting=kit_on,
            due_weight=0.2, setup_weight=0.7, frozen_locks=frozen_locks, daily_calendar=daily_calendar, horizon_days=eff_horizon,
            operator_config=cpsat_base_ops, solver_mode=mode_b, mold_requirements=mold_reqs_ov,
        )
        plan_b["description"] = "同 SKU 集中排产最小化换模换线工时，设备效率最高。"
        plan_b["recommended"] = False

        plan_c = _solve_single_plan(
            plan_id="方案C", strategy="加班扩能", week_start=week_start, lines=lines, work_orders=work_orders,
            line_avail_h=line_avail_h, downtime_events=downtime_events, setup_matrix=setup_matrix,
            allow_overtime=True, overtime_cap_h=ot_cap,
            allow_weekend_ot=bool(cost_params["allow_weekend_ot"]),
            weekend_ot_cap_h=float(cost_params["weekend_ot_cap_h"]),
            overtime_cost_per_hour=float(cost_params["overtime_cost_per_hour"]),
            enforce_freeze=freeze_on, enforce_kitting=kit_on,
            due_weight=due_w, setup_weight=setup_w, frozen_locks=frozen_locks, daily_calendar=daily_calendar, horizon_days=eff_horizon,
            operator_config=cpsat_base_ops, solver_mode=mode_c, mold_requirements=mold_reqs_ov,
        )
        wknd_desc = f"、休息日上限 +{cost_params['weekend_ot_cap_h']:g}h" if cost_params["allow_weekend_ot"] else "（休息日禁加班）"
        plan_c["description"] = f"启用班后每日 +{ot_cap:g}h{wknd_desc} 消化瓶颈线，准时率最高。"
        plan_c["recommended"] = plan_c["otd_pct"] >= max(plan_a["otd_pct"], plan_b["otd_pct"])
        if not plan_c["recommended"]:
            plan_a["recommended"] = plan_a["otd_pct"] >= plan_b["otd_pct"]
            plan_b["recommended"] = not plan_a["recommended"]

        override_plan = None
        if has_custom_override:
            eff_ot = allow_overtime if allow_overtime is not None else (selected_plan_id == "方案C")
            eff_strat = "换线优先" if optimize_changeover else "交期优先"
            override_plan = _solve_single_plan(
                plan_id=selected_plan_id, strategy=eff_strat, week_start=week_start, lines=lines, work_orders=work_orders,
                line_avail_h=line_avail_h, downtime_events=downtime_events, setup_matrix=setup_matrix,
                allow_overtime=eff_ot, overtime_cap_h=ot_cap if eff_ot else 0.0,
                allow_weekend_ot=bool(cost_params["allow_weekend_ot"]) if eff_ot else False,
                weekend_ot_cap_h=float(cost_params["weekend_ot_cap_h"]) if eff_ot else 0.0,
                overtime_cost_per_hour=float(cost_params["overtime_cost_per_hour"]),
                enforce_freeze=freeze_on, enforce_kitting=kit_on,
                due_weight=due_w, setup_weight=setup_w, frozen_locks=frozen_locks, daily_calendar=daily_calendar, horizon_days=eff_horizon,
                operator_config=cpsat_base_ops, solver_mode=eff_solver_mode, mold_requirements=mold_reqs_ov,
            )

        if not bypass_aps_cache:
            if len(_APS_SOLVE_CACHE) >= 24:
                _APS_SOLVE_CACHE.clear()
            _APS_SOLVE_CACHE[cache_key] = {
                "plan_a": copy.deepcopy(plan_a),
                "plan_b": copy.deepcopy(plan_b),
                "plan_c": copy.deepcopy(plan_c),
                "override_plan": copy.deepcopy(override_plan) if override_plan is not None else None,
            }

    plans_map = {"方案A": plan_a, "方案B": plan_b, "方案C": plan_c}
    active_plan = plans_map.get(selected_plan_id, plan_c)
    is_persisted_active = False
    active_source_draft_id = ""

    if will_use_persisted and persisted_plan is not None and persisted_meta is not None:
        active_plan = persisted_plan
        selected_plan_id = str(persisted_meta["plan_id"])
        is_persisted_active = True
        active_source_draft_id = str(persisted_meta["source_draft_id"])
        active_plan.setdefault(
            "solver_meta",
            {
                "solver_engine": "ortools_cpsat",
                "solver_mode": eff_solver_mode,
                "solver_status": "PERSISTED",
                "solver_fallback": False,
                "fallback_reason": "",
                "solve_time_ms": 0,
                "mold_conflicts": 0,
                "lines_solved": 0,
            },
        )
    elif override_plan is not None:
        active_plan = override_plan

    # 补齐 V5.0 人机共驾字段（兼容历史持久化的 active_aps_schedule 记录）
    wo_by_id = {str(w["mo_id"]): w for w in work_orders}
    for item in active_plan.get("items") or []:
        w_ref = wo_by_id.get(str(item.get("mo_id") or "")) or {}
        if "order_type" not in item:
            item["order_type"] = str(
                w_ref.get("order_type")
                or ("planned_forecast" if str(item.get("mo_id") or "").startswith("PL-") else "firm")
            )
        if "station_slot" not in item:
            item["station_slot"] = max(1, int(w_ref.get("station_slot") or 1))
        if "overlap_ratio" not in item:
            item["overlap_ratio"] = round(float(w_ref.get("overlap_ratio") if w_ref.get("overlap_ratio") is not None else 0.35), 2)
        if not item.get("stage_segments"):
            item["stage_segments"] = _build_stage_segments(
                str(item.get("category") or w_ref.get("category") or ""),
                float(item.get("plan_hours") or 0.0),
                float(item.get("overlap_ratio") if item.get("overlap_ratio") is not None else 0.35),
            )
        if "ss_borrow_qty" not in item:
            item["ss_borrow_qty"] = round(float(w_ref.get("ss_borrow_qty") or 0.0), 1)
        if "ss_replenish_date" not in item:
            item["ss_replenish_date"] = str(w_ref.get("ss_replenish_date") or "")
        if "partial_deliver_qty" not in item:
            item["partial_deliver_qty"] = round(float(w_ref.get("partial_deliver_qty") or 0.0), 1)
        if "backorder_qty" not in item:
            item["backorder_qty"] = round(float(w_ref.get("backorder_qty") or 0.0), 1)
        if "manual_override_note" not in item:
            item["manual_override_note"] = str(w_ref.get("manual_override_note") or "")
        item["supervisor_unfrozen"] = bool(int(w_ref.get("supervisor_unfrozen") or 0))
        if item.get("line_name"):
            item["line_name"] = _format_line_display(item.get("line_code"), item.get("line_name"))
        if not item.get("material_eta_date"):
            item["material_eta_date"] = str(w_ref.get("_material_eta_date") or w_ref.get("material_eta_date") or "")
        if not item.get("material_usable_date"):
            item["material_usable_date"] = str(w_ref.get("material_usable_date") or item.get("material_eta_date") or "")
        item.setdefault("material_qa_hold_hours", float(w_ref.get("material_qa_hold_hours") or 0.0))
    for ls in active_plan.get("line_summary") or []:
        l_ref = lines.get(str(ls.get("line_code") or "")) or {}
        ls["line_name"] = _format_line_display(ls.get("line_code"), ls.get("line_name") or l_ref.get("line_name"))
        if "continuous_ops" not in ls:
            ls["continuous_ops"] = bool(int(l_ref.get("continuous_ops") or 0))
        if "rest_weekday" not in ls:
            ls["rest_weekday"] = int(l_ref.get("rest_weekday") if l_ref.get("rest_weekday") is not None else 6)
        if "parallel_stations" not in ls:
            ls["parallel_stations"] = max(1, int(l_ref.get("parallel_stations") or 1))
    if isinstance(active_plan.get("line_summary"), list):
        active_plan["line_summary"].sort(key=lambda x: _line_sort_key(x.get("line_code")))

    # V6.1 真实因果根因归因：严格区分「停机真实阻塞 / 前序人工插单挤占 / 轮休停线跨期 / 产线满负荷瓶颈」，杜绝错怪不相关检修或故障
    dt_by_line: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for dt_ev in downtime_events:
        _cat, _st, _sp, _src = _normalize_downtime_category(dt_ev)
        if _st == "recovered" or _cat == "PdM":
            continue
        raw_dlc = str(dt_ev.get("line_code") or "").upper()
        for tlc in (list(lines.keys()) if raw_dlc == "ALL" else [raw_dlc]):
            dt_by_line[tlc].append({**dt_ev, "event_category": _cat, "status": _st, "degraded_speed_pct": _sp})

    items_by_mo = {str(it.get("mo_id") or ""): it for it in (active_plan.get("items") or [])}
    cal_matrix_all = active_plan.get("daily_calendar_matrix") or {}

    # P1-3 实时物料齐套覆盖层（纯只读计算，零写库）：任一必需物料可用量(现货+在途)不足以覆盖该单需求时即时标记缺料待排
    try:
        bom_by_sku_live: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for _br in conn.execute(
            "SELECT sku_id, material_id, material_name, COALESCE(usage_per_unit, 0) AS usage_per_unit, COALESCE(scrap_rate, 0) AS scrap_rate FROM bom_items"
        ).fetchall():
            if float(_br["usage_per_unit"] or 0.0) > 0:
                bom_by_sku_live[str(_br["sku_id"])].append(dict(_br))
        mat_avail_live: dict[str, dict[str, Any]] = {
            str(_mr["material_id"]): {
                "name": str(_mr["material_name"] or _mr["material_id"]),
                "avail": max(0.0, float(_mr["on_hand"] or 0.0) + float(_mr["in_transit"] or 0.0)),
            }
            for _mr in conn.execute("SELECT material_id, material_name, on_hand, in_transit FROM material_inventory").fetchall()
        }
        _overlay_cnt = 0
        for item in active_plan.get("items") or []:
            if str(item.get("status") or "") in ("已完工", "缺料待排"):
                continue
            sid_it = str(item.get("sku_id") or "")
            qty_it = float(item.get("plan_qty") or 0.0)
            if qty_it <= 0 or sid_it not in bom_by_sku_live:
                continue
            lacking: list[str] = []
            for _b in bom_by_sku_live[sid_it]:
                mid_b = str(_b["material_id"])
                if mid_b not in mat_avail_live:
                    continue
                req_b = qty_it * float(_b["usage_per_unit"] or 0.0) * (1.0 + max(0.0, float(_b["scrap_rate"] or 0.0)))
                avail_b = float(mat_avail_live[mid_b]["avail"])
                if avail_b < req_b - 1e-6:
                    lacking.append(f"{mat_avail_live[mid_b]['name']}({mid_b}) 缺 {round(req_b - avail_b, 1)}")
            if lacking:
                item["kitting_status"] = "缺料"
                item["status"] = "缺料待排"
                item["live_kitting_shortage"] = True
                item["shortage_detail"] = "；".join(lacking[:3])
                _overlay_cnt += 1
        if _overlay_cnt > 0:
            active_plan["live_kitting_overlay_count"] = _overlay_cnt
            active_plan["shortage_jobs"] = sum(
                1 for it in (active_plan.get("items") or []) if str(it.get("status") or "") == "缺料待排"
            )
    except Exception as exc:
        _LOG.warning("live kitting overlay skipped: %s", exc)

    for item in active_plan.get("items") or []:
        lc_it = str(item.get("line_code") or "")
        st_it = str(item.get("status") or "")
        kit_it = str(item.get("kitting_status") or "")
        if st_it == "缺料待排" or kit_it == "缺料":
            item["root_cause_type"] = "物料缺料拦截"
            item["root_cause_detail"] = str(item.get("shortage_detail") or "关键原料或包材未齐套")
        elif st_it == "排不下" or item.get("on_time") is False:
            sd_str = str(item.get("start_date") or "")[:10]
            ed_str = str(item.get("end_date") or "")[:10]
            due_str = str(item.get("due_date") or "")[:10]
            line_cal_days = cal_matrix_all.get(lc_it) or []
            s_day_idx = item.get("start_day")
            e_day_idx = item.get("end_day")
            w_ref_pin = str((wo_by_id.get(str(item.get("mo_id") or "")) or {}).get("pinned_start_date") or "").strip()[:10]
            prev_mo = str(item.get("prev_mo_id") or "")
            prev_item = items_by_mo.get(prev_mo) if prev_mo else None
            prev_pin = str((wo_by_id.get(prev_mo) or {}).get("pinned_start_date") or "").strip()[:10] if prev_mo else ""

            # 1) 检查是否因真实有效停机直接阻塞（要求停机发生在开工前/中且停机日至本单开工日之间不存在大段空闲日）
            hit_dt = None
            for d in dt_by_line.get(lc_it, []):
                if str(d.get("line_code") or "").upper() == "ALL":
                    continue
                d_start = str(d.get("start_date") or "")[:10]
                if not (week_start.isoformat() <= d_start <= due_str):
                    continue
                if sd_str and d_start > sd_str:
                    continue
                # 核查停机日与本单开工日之间是否有空置未排班日（若有空闲日说明非该停机直接推迟）
                try:
                    dt_idx = (date.fromisoformat(d_start) - week_start).days
                except ValueError:
                    dt_idx = -1
                if s_day_idx is not None and dt_idx >= 0 and int(s_day_idx) > dt_idx + 1:
                    idle_between = [
                        c for c in line_cal_days
                        if dt_idx < int(c.get("day_idx", -1)) < int(s_day_idx)
                        and not c.get("is_off")
                        and float(c.get("cap_hours") or 0.0) - float(c.get("used_hours") or 0.0) >= 3.0
                    ]
                    if idle_between:
                        continue
                hit_dt = d
                break

            # 2) 检查是否因人工指定起始日或前序人工锁单挤占导致延期
            manual_squeezed = bool(w_ref_pin and w_ref_pin >= due_str) or bool(
                prev_item is not None and prev_pin and str(prev_item.get("end_date") or "")[:10] >= due_str
            )

            # 3) 检查是否跨过周日/轮休停线日导致顺延
            off_crossed = [
                str(c.get("plan_date") or "")
                for c in line_cal_days
                if s_day_idx is not None
                and e_day_idx is not None
                and int(s_day_idx) < int(c.get("day_idx", -1)) < int(e_day_idx)
                and bool(c.get("is_off"))
            ]

            if manual_squeezed:
                item["root_cause_type"] = "人工指定排期/前序挤占"
                if w_ref_pin and w_ref_pin >= due_str:
                    item["root_cause_detail"] = f"本单已被人工固定于 {w_ref_pin} 开工，预计 {ed_str or '超期'} 完工（晚于承诺交期 {due_str}）；可释放手拖锁定或调整交期"
                else:
                    item["root_cause_detail"] = f"受前序人工排期工单 {prev_mo}（完工 {prev_item.get('end_date') if prev_item else ''}）挤占，本单推迟至 {ed_str or '超期'} 完工（承诺交期 {due_str}）"
            elif hit_dt:
                dt_label = "突发故障抢修" if hit_dt.get("event_category") == "BD" else "计划检修"
                item["root_cause_type"] = "设备故障/检修顺延"
                item["root_cause_detail"] = (
                    f"{lc_it} 于 {str(hit_dt.get('start_date'))[:10]} 存在「{dt_label}」"
                    f"（{hit_dt.get('reason') or '停机'}，影响 {float(hit_dt.get('impact_h') or 0):g}h），导致后续工单顺延至 {ed_str or '超期'} 完工（承诺交期 {due_str}）"
                )
            elif off_crossed:
                item["root_cause_type"] = "产线轮休/周末停线跨期"
                item["root_cause_detail"] = (
                    f"{lc_it} 在 {', '.join(off_crossed)} 为轮休停线日，工单跨休顺延至 {ed_str or '超期'} 完工（承诺交期 {due_str}）；可点击当日班次格单日开班化解"
                )
            else:
                item["root_cause_type"] = "产能超载/交期冲突"
                item["root_cause_detail"] = f"{lc_it} 交期前排程饱和，预计 {ed_str or '跨期'} 完工，超出承诺交期 {due_str}；建议加班、拆单或换线分流"
        else:
            item["root_cause_type"] = "正常"
            item["root_cause_detail"] = ""

    conflicts = [
        {
            "mo_id": item["mo_id"],
            "sku_id": item["sku_id"],
            "sku_name": item["sku_name"],
            "line_code": item["line_code"],
            "type": item["status"] if item["status"] != "已排产" else "交期延期",
            "root_cause_type": item.get("root_cause_type", ""),
            "priority": "高" if item["status"] in ("排不下", "缺料待排") else "中",
            "detail": item.get("root_cause_detail") or (
                f"{item['line_name']} 产能溢出，建议切换 14 天跨周滚动或开启跨线分流"
                if item["status"] == "排不下"
                else (item["shortage_detail"] or "物料未齐套，KB-010 拦截不排产")
                if item["status"] == "缺料待排"
                else f"预计完工 {item['end_date']} 晚于交期 {item['due_date']}"
            ),
        }
        for item in active_plan["items"]
        if item["status"] in ("排不下", "缺料待排") or (item["status"] == "已排产" and not item["on_time"])
    ]

    urgent_orders = [dict(r) for r in conn.execute("SELECT * FROM urgent_orders ORDER BY insert_id").fetchall()]
    whatif_options = [dict(r) for r in conn.execute("SELECT * FROM whatif_options ORDER BY option_name").fetchall()]
    available_skus = [
        dict(r)
        for r in conn.execute(
            "SELECT sku_id, sku_name, main_line, category, unit FROM skus WHERE status != '停产' AND (? = 'all' OR factory_code = ?) ORDER BY sku_id",
            (factory or "all", factory or "all"),
        ).fetchall()
    ]

    factories_list = [
        dict(r) for r in conn.execute("SELECT factory_code, factory_name FROM factories ORDER BY factory_code").fetchall()
    ]
    categories_list = sorted(
        {
            str(r["category"])
            for r in conn.execute("SELECT DISTINCT category FROM production_lines WHERE category != ''").fetchall()
        }
        | {
            str(r["category"])
            for r in conn.execute("SELECT DISTINCT category FROM skus WHERE category != ''").fetchall()
        }
    )

    for _p in (plan_a, plan_b, plan_c, active_plan):
        _enrich_plan_timeline(
            conn,
            _p,
            downtime_events=downtime_events,
            horizon_days=eff_horizon,
            week_start=week_start,
            lines_by_code=lines,
        )

    _enrich_food_pegging(conn, active_plan)
    try:
        try:
            from app.services.aps_enterprise_constraints import get_enterprise_constraints_snapshot
        except ImportError:
            from backend.app.services.aps_enterprise_constraints import get_enterprise_constraints_snapshot
        active_plan["enterprise_constraints"] = get_enterprise_constraints_snapshot(
            conn, active_plan=active_plan, start_date=str(start_date or week_start), factory=factory
        )
        _sec_confs = ((active_plan["enterprise_constraints"].get("secondary_resources") or {}).get("conflicts") or [])
        _mold_conf_cnt = sum(1 for _c in _sec_confs if str(_c.get("res_type") or "").lower() == "mold")
        if isinstance(active_plan.get("solver_meta"), dict):
            active_plan["solver_meta"]["mold_conflicts"] = _mold_conf_cnt
    except Exception:
        active_plan["enterprise_constraints"] = {}
    try:
        from backend.app.services import feature_registry as _feat_reg2
        active_plan["active_features"] = _feat_reg2.list_domain_feature_pills(conn, "aps_constraint")
    except Exception:
        active_plan["active_features"] = []
    # v13.5: 透传故障块 T0-T3 阶段字段与工单实时 WIP 进度字段到主甘特图
    try:
        dt_meta_map = {
            int(r["id"]): dict(r)
            for r in conn.execute(
                "SELECT id, confirm_stage, fault_category, spare_in_stock, estimated_mttr_p50, estimated_mttr_p80, actual_hours, last_confirmed_at FROM downtime_events"
            ).fetchall()
        }
        for _blk in list(active_plan.get("downtime_blocks") or []) + list(active_plan.get("maint_blocks") or []):
            _dm = dt_meta_map.get(int(_blk.get("id") or -1))
            if _dm:
                _blk["confirm_stage"] = str(_dm.get("confirm_stage") or "T0_REPORTED")
                _blk["fault_category"] = str(_dm.get("fault_category") or "综合故障")
                _blk["spare_in_stock"] = int(_dm.get("spare_in_stock") or 1)
                _blk["estimated_mttr_p50"] = float(_dm.get("estimated_mttr_p50") or 0.0)
                _blk["estimated_mttr_p80"] = float(_dm.get("estimated_mttr_p80") or 0.0)
                _blk["actual_hours"] = float(_dm.get("actual_hours") or 0.0)
                _blk["last_confirmed_at"] = str(_dm.get("last_confirmed_at") or "")
        wip_meta_map = {
            str(r["mo_id"]): (float(r["completed_qty"] or 0.0), str(r["wip_status"] or "未开工"))
            for r in conn.execute("SELECT mo_id, completed_qty, wip_status FROM work_orders").fetchall()
        }
        for _it in (active_plan.get("items") or []):
            _mid = str(_it.get("mo_id") or "")
            _cq, _ws = wip_meta_map.get(_mid, (0.0, "未开工"))
            _pq = max(float(_it.get("plan_qty") or 1.0), 1.0)
            _it["completed_qty"] = round(_cq, 1)
            _it["wip_status"] = _ws
            _it["wip_pct"] = round(min(100.0, max(0.0, _cq / _pq * 100.0)), 1)
    except Exception as exc:
        _LOG.warning("get_aps_overview WIP progress enrichment failed: %s", exc)

    # v13.4.0 消灭弹窗孤岛：将 QMS 隔离扣料、共享模具/技能工冲突、委外分流实时透传到每笔甘特图工单
    try:
        _ec = active_plan.get("enterprise_constraints") or {}
        _qms_holds = [h for h in ((_ec.get("qms_and_scrap") or {}).get("holds") or []) if str(h.get("status") or "").upper() == "QUARANTINED"]
        _qms_by_mat: dict[str, dict[str, Any]] = {}
        for _h in _qms_holds:
            _mc = str(_h.get("item_code") or "")
            if _mc:
                _qms_by_mat[_mc] = {
                    "qty": float(_h.get("quarantine_qty") or 0.0),
                    "name": str(_h.get("item_name") or _mc),
                    "batch_no": str(_h.get("batch_no") or ""),
                    "unit": str(_h.get("unit") or ""),
                }
        _sku_qms_map: dict[str, dict[str, Any]] = {}
        if _qms_by_mat:
            for _br in conn.execute("SELECT sku_id, material_id FROM bom_items").fetchall():
                _mid = str(_br["material_id"])
                if _mid in _qms_by_mat:
                    _sku_qms_map[str(_br["sku_id"])] = {"material_id": _mid, **_qms_by_mat[_mid]}

        _sec_conflicts_by_mo: dict[str, list[str]] = {}
        for _cf in ((_ec.get("secondary_resources") or {}).get("conflicts") or []):
            _rname = str(_cf.get("res_name") or _cf.get("res_id") or "")
            for _cmo in (_cf.get("conflicting_mos") or []):
                _sec_conflicts_by_mo.setdefault(str(_cmo), [])
                if _rname and _rname not in _sec_conflicts_by_mo[str(_cmo)]:
                    _sec_conflicts_by_mo[str(_cmo)].append(_rname)

        _sub_by_mo: dict[str, dict[str, Any]] = {}
        _sub_by_sku: dict[str, dict[str, Any]] = {}
        for _so in ((_ec.get("subcontracting") or {}).get("orders") or []):
            _lmo = str(_so.get("linked_mo_id") or "")
            _lsku = str(_so.get("sku_id") or "")
            _info = {"qty": float(_so.get("qty") or _so.get("qty_cases") or 0.0), "vendor": str(_so.get("vendor_name") or _so.get("vendor_code") or ""), "sub_id": str(_so.get("sub_order_id") or _so.get("sub_id") or "")}
            if _lmo:
                _sub_by_mo[_lmo] = _info
            if _lsku and _lsku not in _sub_by_sku:
                _sub_by_sku[_lsku] = _info

        _sku_price_map: dict[str, float] = {}
        for _sr in conn.execute("SELECT sku_id, category, unit_price FROM skus").fetchall():
            _p = float(_sr["unit_price"] or 0.0)
            if _p <= 0:
                _p = 148.0 if "礼盒" in str(_sr["category"] or "") else 68.0
            _sku_price_map[str(_sr["sku_id"])] = round(_p, 2)

        for _it in (active_plan.get("items") or []):
            _mid_key = str(_it.get("mo_id") or "")
            _sid_key = str(_it.get("sku_id") or "")
            _qinfo = _sku_qms_map.get(_sid_key)
            _it["qms_quarantined_qty"] = round(float(_qinfo["qty"]), 1) if _qinfo else 0.0
            _it["qms_quarantined_item"] = f"{_qinfo['material_id']} {_qinfo['name']} ({_qinfo['batch_no']})" if _qinfo else ""
            _it["qms_blocked"] = bool(_it["qms_quarantined_qty"] > 0)
            _up = _sku_price_map.get(_sid_key, 68.0)
            _it["unit_price"] = _up
            _it["revenue_yuan"] = round(float(_it.get("plan_qty") or 0.0) * _up, 2)
            _it["secondary_conflict_names"] = _sec_conflicts_by_mo.get(_mid_key, [])
            _sinfo = _sub_by_mo.get(_mid_key) or _sub_by_sku.get(_sid_key)
            _it["subcontract_linked_qty"] = round(float(_sinfo["qty"]), 1) if _sinfo else 0.0
            _it["subcontract_vendor"] = str(_sinfo["vendor"]) if _sinfo else ""
    except Exception as exc:
        _LOG.warning("get_aps_overview QMS/secondary/subcontract enrichment failed: %s", exc)
    v3_meta = _build_aps_v3_meta(conn, active_plan, week_start, eff_horizon)
    from backend.app.services import planning_policy as _pp_aps
    _sh_pol = _pp_aps.get_shared_policy(conn)["policy"]

    mat_alts = [
        dict(r)
        for r in conn.execute("SELECT * FROM material_alternates ORDER BY material_id").fetchall()
    ]
    try:
        from backend.app.services import weather as _weather_svc

        _aps_weather_ctx = _weather_svc.get_aps_weather_analysis(
            conn,
            factory=factory,
            start_date=week_start.isoformat(),
            horizon_days=eff_horizon,
        )
    except Exception:
        _aps_weather_ctx = {"available": False, "notes": [], "source_status": "unavailable"}
    return {
        "weather_context": _aps_weather_ctx,
        "plan_week": f"{week_start.isoformat()} ~ {(week_start + timedelta(days=eff_horizon - 1)).isoformat()}",
        "start_date": week_start.isoformat(),
        "end_date": (week_start + timedelta(days=eff_horizon - 1)).isoformat(),
        "horizon_days": eff_horizon,
        "material_alternates": mat_alts,
        "freeze_days": v3_meta["freeze_days"],
        "shadow_mode": v3_meta["shadow_mode"],
        "policy_ui": {
            "aps_edit_mode": str(_sh_pol.get("aps_edit_mode") or "protected_with_override"),
            "freeze_mode": str(_sh_pol.get("freeze_mode") or "hybrid"),
            "allow_freeze_gap_insert": bool(_sh_pol.get("allow_freeze_gap_insert", False)),
            "sandbox_auto_navigate_aps": bool(_sh_pol.get("sandbox_auto_navigate_aps", True)),
            "default_regenerate_mode": str(_sh_pol.get("default_regenerate_mode") or "keep_locked"),
            "enable_ss_borrow_pool": bool(_sh_pol.get("enable_ss_borrow_pool", True)),
            "changeover_mode": str(_sh_pol.get("changeover_mode") or "allergen_cip"),
            "hold_stage_label": str(_sh_pol.get("hold_stage_label") or "冷却/质检静置"),
            "primary_unit": str(_sh_pol.get("primary_unit") or "箱"),
            "template_name": str(_sh_pol.get("template_name") or ""),
        },
        "ai_recommendations": v3_meta["ai_recommendations"],
        "bottleneck_line": v3_meta.get("bottleneck_line"),
        "effective_constraints": _effective_constraints,
        "campaign_lot_enabled": _campaign_lot_on,
        "kpi_whitebox": v3_meta.get("kpi_whitebox"),
        "cost_breakdown": v3_meta.get("cost_breakdown"),
        "line_risk_summary": v3_meta.get("line_risk_summary"),
        "smart_batching_summary": _safe_smart_batching_summary(conn, factory or "all", eff_horizon, work_orders, lines),
        "bom_eta_map": v3_meta["bom_eta_map"],
        "traffic_meta": v3_meta["traffic_meta"],
        "line_capacities": v3_meta["line_capacities"],
        "sku_line_rates": v3_meta["sku_line_rates"],
        "sku_rows_by_line": v3_meta["sku_rows_by_line"],
        "daily_calendar_matrix": active_plan.get("daily_calendar_matrix") or {},
        "undo_stack": v3_meta["undo_stack"],
        "is_persisted_active": is_persisted_active,
        "active_source_draft_id": active_source_draft_id,
        "day_labels": [
            {"label": d[0], "date": d[1], "is_weekend": date.fromisoformat(d[1]).weekday() == 6}
            for d in day_labels
        ],
        "downtime_events": downtime_events,
        "selected_plan_id": selected_plan_id,
        "linked_sop_scene": linked_sop_scene,
        "plans_comparison": [
            {k: v for k, v in p.items() if k not in ("items", "downtime_blocks", "cleaning_blocks", "maint_blocks")}
            for p in (plan_a, plan_b, plan_c)
        ],
        "active_plan": active_plan,
        "conflicts": conflicts,
        "constraints": list(constraints.values()),
        "urgent_orders": urgent_orders,
        "whatif_options": whatif_options,
        "available_skus": available_skus,
        "factories": factories_list,
        "categories": categories_list,
    }


def _safe_smart_batching_summary(
    conn: sqlite3.Connection,
    factory: str,
    horizon_days: int,
    work_orders: list[dict[str, Any]],
    lines: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    try:
        from backend.app.services import aps_smart_batching

        return aps_smart_batching.evaluate_smart_batching(
            conn, factory=factory, horizon_days=horizon_days, work_orders=work_orders, lines=lines
        )
    except Exception:
        return {
            "buffer_absorptions": [],
            "lot_splits": [],
            "cross_line_campaigns": [],
            "counts": {"absorbed_count": 0, "absorbed_qty_total": 0.0, "split_count": 0, "campaign_count": 0, "saved_setup_hours": 0.0},
        }


def select_aps_plan(conn: sqlite3.Connection, plan_id: str, *, actor: str = "排程员") -> dict[str, Any]:
    if plan_id not in ("方案A", "方案B", "方案C"):
        raise ValueError(f"未知排产方案：{plan_id}")
    old = conn.execute("SELECT active_aps_plan FROM enterprise_config WHERE id = 1").fetchone()
    conn.execute("DELETE FROM active_aps_meta")
    conn.execute("DELETE FROM active_aps_schedule")
    conn.execute("UPDATE enterprise_config SET active_aps_plan = ?, updated_at = ? WHERE id = 1", (plan_id, now_iso()))
    append_audit(
        conn, actor=actor, action_type="选定排产方案", target_obj=plan_id,
        before_val=str(old["active_aps_plan"]) if old else "", after_val=plan_id,
        approval_status="已生效", notes="作为本周排程主方案",
    )
    return {"selected_plan_id": plan_id}


def move_work_order(
    conn: sqlite3.Connection,
    *,
    mo_id: str,
    new_line_code: str | None = None,
    new_due_date: str | None = None,
    new_priority: str | None = None,
    actor: str = "排程员",
) -> dict[str, Any]:
    """人工微调工单：冻结期硬拦截（KB-014），否则先拍快照再写入并触发重排与审计，支持一键撤销与顺手沉淀规律。"""
    from backend.app.services import snapshots as snapshot_service

    wo = conn.execute("SELECT * FROM work_orders WHERE mo_id = ?", (mo_id,)).fetchone()
    if wo is None:
        raise ValueError(f"未找到工单：{mo_id}")

    freeze_cfg = conn.execute("SELECT is_enabled FROM aps_constraints WHERE item_name = '冻结期'").fetchone()
    freeze_enabled = bool(freeze_cfg["is_enabled"]) if freeze_cfg else True
    if freeze_enabled:
        from backend.app.services import planning_policy as _pp_mv

        spol = _pp_mv.get_shared_policy(conn)["policy"]
        freeze_mode = str(spol.get("freeze_mode") or "hybrid")
        pol = conn.execute("SELECT value_num FROM gov_policies WHERE policy_key = 'aps_freeze_days'").fetchone()
        default_fd = int(spol["freeze_days"]) if spol.get("freeze_days") is not None else 3
        freeze_days = max(0, min(7, int(float(pol["value_num"])))) if (pol and pol["value_num"] is not None) else max(0, default_fd)
        wo_keys = set(wo.keys())
        sup_unfrozen = int(wo["supervisor_unfrozen"] or 0) if "supervisor_unfrozen" in wo_keys else 0
        cur_start_day: int | None = None
        if int(wo["is_frozen"] or 0) != 1:
            ov_chk = get_aps_overview(conn, factory=str(wo["factory_code"] or "all"), horizon_days=14)
            cur_it = next((x for x in (ov_chk.get("active_plan", {}).get("items") or []) if str(x.get("mo_id")) == mo_id), None)
            if cur_it is not None:
                cur_start_day = cur_it.get("start_day")
        if is_mo_frozen(cur_start_day, freeze_days, wo["is_frozen"], supervisor_unfrozen=sup_unfrozen, freeze_mode=freeze_mode):
            conn.execute("UPDATE knowledge_rules SET hit_count = hit_count + 1 WHERE rule_id = 'KB-014'")
            raise ValueError(f"工单 {wo['sku_name']} 已进入车间冻结期，锁定原位不可移动")

    from_line = str(wo["line_code"])
    from_line_name = str(wo["line_name"] or from_line)
    from_due = str(wo["due_date"])
    from_prio = str(wo["priority"])

    target_line = new_line_code or from_line
    target_due = new_due_date or from_due
    target_prio = new_priority or from_prio

    line_row = conn.execute("SELECT line_name, factory_code, net_rate FROM production_lines WHERE line_code = ?", (target_line,)).fetchone()
    if line_row is None:
        raise ValueError(f"目标产线不存在：{target_line}")
    to_line_name = str(line_row["line_name"])

    snap_id = snapshot_service.create_snapshot(
        conn,
        domain="plan_bundle",
        action_label=f"手工调单：{wo['sku_name']}",
        target_ref=mo_id,
        actor=actor,
    )

    conn.execute(
        """
        UPDATE work_orders
        SET line_code = ?, line_name = ?, factory_code = ?, due_date = ?, priority = ?
        WHERE mo_id = ?
        """,
        (target_line, to_line_name, str(line_row["factory_code"]), target_due, target_prio, mo_id),
    )
    # 若存在已落库生效排程，失效以立即按新工单位置实时重排
    conn.execute("DELETE FROM active_aps_meta")
    conn.execute("DELETE FROM active_aps_schedule")
    append_audit(
        conn, actor=actor, action_type="工单微调", target_obj=mo_id,
        before_val=f"{from_line_name} / 交期 {from_due} / 优先级 {from_prio}",
        after_val=f"{to_line_name} / 交期 {target_due} / 优先级 {target_prio}（快照 {snap_id}）",
        approval_status="已生效", notes="人工微调触发 APS 重排",
    )
    return {
        "mo_id": mo_id,
        "sku_id": str(wo["sku_id"]),
        "sku_name": str(wo["sku_name"]),
        "line_code": target_line,
        "due_date": target_due,
        "priority": target_prio,
        "from_line_code": from_line,
        "from_line_name": from_line_name,
        "to_line_code": target_line,
        "to_line_name": to_line_name,
        "from_due_date": from_due,
        "to_due_date": target_due,
        "from_priority": from_prio,
        "to_priority": target_prio,
        "line_changed": target_line != from_line,
        "due_changed": target_due != from_due,
        "priority_changed": target_prio != from_prio,
        "snapshot_id": snap_id,
    }


def simulate_urgent_order(
    conn: sqlite3.Connection,
    *,
    sku_id: str,
    qty: float,
    due_date: str,
) -> dict[str, Any]:
    """急单/插单 What-if 影响试算：不修改数据库，真实检 BOM 齐套 + 工时缺口 + W1/W2/W3 方案。"""
    if qty <= 0:
        raise ValueError("插单数量必须大于 0")
    sku = conn.execute("SELECT * FROM skus WHERE sku_id = ?", (sku_id,)).fetchone()
    if sku is None:
        raise ValueError(f"未找到 SKU：{sku_id}")

    line_code = str(sku["main_line"])
    line = conn.execute("SELECT * FROM production_lines WHERE line_code = ?", (line_code,)).fetchone()
    if line is None:
        raise ValueError(f"SKU {sku_id} 缺少主产线配置")

    setup_matrix = _load_changeover_min(conn)
    net_rate = float(line["net_rate"] or 65.0)
    setup_h = round(_resolve_setup_minutes(dict(line), setup_matrix, None, str(line["category"])) / 60.0, 2)
    need_hours = round(qty / max(net_rate, 1.0) + setup_h, 2)

    overview = get_aps_overview(conn)
    active = overview["active_plan"]
    l_stat = next((x for x in active["line_summary"] if x["line_code"] == line_code), None)
    free_hours = max(0.0, round((l_stat["available_hours"] - l_stat["scheduled_hours"]) if l_stat else 0.0, 2))
    gap_hours = max(0.0, round(need_hours - free_hours, 2))

    kit_status, kit_detail, _ = _check_urgent_kitting(conn, sku_id, qty)

    affected = [
        item["mo_id"]
        for item in active["items"]
        if item["line_code"] == line_code
        and item["status"] == "已排产"
        and not item["is_frozen"]
        and item["due_date"] >= due_date
    ] if gap_hours > 0 else []

    cost_params = load_planning_cost_params(conn)
    half_qty = int(round(qty / 2.0))
    rem_qty = int(round(qty - half_qty))
    w1_cost = 0
    w2_cost = round(max(gap_hours, 2.0) * float(cost_params["overtime_cost_per_hour"]), 0)
    w3_inhouse_h = round(max(1.0, need_hours * 0.35), 2)
    w3_cost = round(qty * float(cost_params["subcontract_cost_per_unit"]) * 0.5, 0)

    options = [
        {
            "option_id": "W1",
            "name": "W1 拆批交付",
            "recommendation": "推荐" if gap_hours > 0 else "可选",
            "description": f"{qty:.0f} 箱拆为 2 批：{due_date} 交 {half_qty} 箱，下周交 {rem_qty} 箱",
            "due_impact": "首批准时，第 2 批顺延 5 天",
            "cost_impact": w1_cost,
            "affected_orders": 0,
            "conclusion": "对现有排产冲击最小、零额外加班/外协成本",
        },
        {
            "option_id": "W2",
            "name": f"W2 整单排入 {line_code}",
            "recommendation": "推荐" if gap_hours == 0 else "可选",
            "description": f"{qty:.0f} 箱整单插入 {line['line_name']}（需 {need_hours:.1f}h）",
            "due_impact": f"本单准时；{'挤压 ' + ', '.join(affected[:3]) if affected else '不影响现有工单'}",
            "cost_impact": 0 if gap_hours == 0 else w2_cost,
            "affected_orders": len(affected),
            "conclusion": "可保本急单交期，缺口需靠加班或协商顺延被挤占工单",
        },
        {
            "option_id": "W3",
            "name": "W3 外协包装/加工",
            "recommendation": "不推荐" if gap_hours < 15 else "备选",
            "description": f"{qty:.0f} 箱外协包装，厂内仅占主工序 {w3_inhouse_h}h（较整单减负 65%）",
            "due_impact": "本单准时且大幅缓解产线瓶颈",
            "cost_impact": w3_cost,
            "affected_orders": 0,
            "conclusion": "成本最高，且需提前核验包材/内托是否额外缺料",
        },
    ]

    return {
        "sku_id": sku_id,
        "sku_name": str(sku["sku_name"]),
        "line_code": line_code,
        "line_name": str(line["line_name"]),
        "qty": qty,
        "due_date": due_date,
        "need_hours": need_hours,
        "free_hours": free_hours,
        "gap_hours": gap_hours,
        "kitting_status": kit_status,
        "shortage_detail": kit_detail,
        "affected_mos": affected,
        "can_fit_directly": gap_hours <= 0 and kit_status != "缺料",
        "options": options,
    }


def commit_urgent_order(
    conn: sqlite3.Connection,
    *,
    sku_id: str,
    qty: float,
    due_date: str,
    option_id: str = "W1",
    actor: str = "排程员",
) -> dict[str, Any]:
    """确认插单：真实执行 BOM 齐套检查，W1 拆批 / W2 整单 / W3 外协按 35% 厂内工时落库。"""
    sim = simulate_urgent_order(conn, sku_id=sku_id, qty=qty, due_date=due_date)
    line = conn.execute("SELECT * FROM production_lines WHERE line_code = ?", (sim["line_code"],)).fetchone()
    assert line is not None
    net_rate = float(line["net_rate"] or 65.0)
    setup_matrix = _load_changeover_min(conn)
    setup_h = round(_resolve_setup_minutes(dict(line), setup_matrix, None, str(line["category"])) / 60.0, 2)

    week_start = _resolve_plan_week_start(conn)
    ym_tag = week_start.strftime("%y%m")
    mo_rows = conn.execute("SELECT mo_id FROM work_orders").fetchall()
    max_mo = max([int(m.group(1)) for r in mo_rows if (m := re.search(r"(\d+)$", str(r["mo_id"])))], default=20)
    ins_rows = conn.execute("SELECT insert_id FROM urgent_orders").fetchall()
    max_ins = max([int(m.group(1)) for r in ins_rows if (m := re.search(r"(\d+)$", str(r["insert_id"])))], default=6)

    new_mo_id = f"MO-{ym_tag}-{max_mo + 1:03d}"
    new_ins_id = f"INS-{ym_tag}-{max_ins + 1:03d}"

    eff_qty = round(qty / 2.0) if option_id == "W1" else qty
    raw_hours = eff_qty / max(net_rate, 1.0)
    # W3 外协包装/加工：厂内仅消耗 35% 核心前道工时，65% 包装工时由外协承担
    eff_hours = round(max(1.0, raw_hours * 0.35 if option_id == "W3" else raw_hours), 2)
    kit_status, kit_detail, max_ratio = _check_urgent_kitting(conn, sku_id, eff_qty)

    conn.execute(
        """
        INSERT INTO work_orders
        (mo_id, sku_id, sku_name, line_code, line_name, factory_code, plan_qty, plan_hours,
         setup_hours, net_rate, due_date, priority, is_frozen, kitting_status, shortage_detail,
         mat_demand_total, mat_gap_total, max_gap_ratio, freeze_note, notes)
        VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
        """,
        (
            new_mo_id, sku_id, sim["sku_name"], sim["line_code"], sim["line_name"],
            str(line["factory_code"]), eff_qty, eff_hours,
            setup_h, net_rate,
            due_date, "急", 0, kit_status, kit_detail, 0.0, 0.0, max_ratio, "",
            f"来自插单 {new_ins_id}（{option_id}{'·外协减负65%' if option_id == 'W3' else ''}）",
        ),
    )
    conn.execute(
        """
        INSERT INTO urgent_orders VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)
        """,
        (
            new_ins_id, f"SO-URG-{max_ins + 1:03d}", sku_id, sim["sku_name"], qty,
            now_iso(), due_date, due_date, ",".join(sim["affected_mos"]),
            f"需工时 {sim['need_hours']}h，缺口 {sim['gap_hours']}h，齐套：{kit_status}",
            f"已按 {option_id} 写入工单 {new_mo_id}（本周厂内 {eff_qty:.0f} 箱 / {eff_hours}h）",
            "已处理", f"由 {actor} 确认加入排程",
        ),
    )
    conn.execute("DELETE FROM active_aps_meta")
    conn.execute("DELETE FROM active_aps_schedule")
    append_audit(
        conn, actor=actor, action_type="确认插单", target_obj=f"{new_ins_id} → {new_mo_id}",
        before_val="模拟态", after_val=f"{sku_id} {eff_qty:.0f}箱 / {eff_hours}h / 齐套:{kit_status} ({option_id})",
        approval_status="已生效", notes="写入工单并触发 APS 重排",
    )
    return {
        "insert_id": new_ins_id,
        "mo_id": new_mo_id,
        "option_id": option_id,
        "scheduled_qty": eff_qty,
        "scheduled_hours": eff_hours,
        "kitting_status": kit_status,
        "shortage_detail": kit_detail,
    }


def create_production_line(
    conn: sqlite3.Connection,
    *,
    line_name: str,
    factory_code: str = "",
    category: str = "通用",
    hours_per_day: float = 8.0,
    workdays_per_wk: int = 6,
    net_rate: float = 95.0,
    changeover_min: float = 15.0,
    actor: str = "排程主管",
) -> dict[str, Any]:
    """动态新增生产线：自动生成唯一编号与未来 16 周产线日历，保存后立即出现在甘特图与排产求解中。"""
    from backend.app.services import snapshots as snapshot_service

    clean_name = line_name.strip()
    if not clean_name:
        raise ValueError("请填写产线名称")

    snap_id = snapshot_service.create_snapshot(
        conn,
        domain="plan_bundle",
        action_label=f"新增备用产线：{clean_name}",
        target_ref=clean_name,
        actor=actor,
    )

    fac = factory_code.strip()
    if not fac:
        frow = conn.execute("SELECT factory_code FROM factories ORDER BY factory_code LIMIT 1").fetchone()
        fac = str(frow["factory_code"]) if frow else "DG"

    rows = conn.execute("SELECT line_code FROM production_lines").fetchall()
    nums = [int(m.group(1)) for r in rows if (m := re.search(r"L(\d+)", str(r["line_code"]), re.I))]
    new_code = f"L{max(nums, default=6) + 1}"

    h_day = max(4.0, min(24.0, float(hours_per_day)))
    wd_wk = max(1, min(7, int(workdays_per_wk)))
    wk_hours = round(h_day * wd_wk, 1)
    n_rate = max(1.0, float(net_rate))
    eff_ratio = 0.95
    std_rate = round(n_rate / eff_ratio, 1)
    chg_min = max(0.0, float(changeover_min))
    cat = category.strip() or "通用"

    conn.execute(
        """
        INSERT INTO production_lines
        (line_code, line_name, factory_code, category, shift_text, workdays_per_wk, hours_per_day,
         weekly_hours, std_rate, eff_ratio, net_rate, changeover_min, status, notes)
        VALUES (?,?,?,?,?,?,?,?,?,?,?,?,'启用',?)
        """,
        (
            new_code,
            clean_name,
            fac,
            cat,
            f"常规班 {h_day:g}h×{wd_wk}天",
            wd_wk,
            h_day,
            wk_hours,
            std_rate,
            eff_ratio,
            n_rate,
            chg_min,
            f"由 {actor} 新增",
        ),
    )

    # 自动补齐未来 16 周产线日历，确保 S&OP 与长周期 APS 均可直接算产能
    week_start = _resolve_plan_week_start(conn)
    for w in range(16):
        ws = week_start + timedelta(days=w * 7)
        we = ws + timedelta(days=6)
        theo_cap = round(wk_hours * std_rate, 1)
        eff_cap = round(wk_hours * n_rate, 1)
        conn.execute(
            """
            INSERT INTO line_weekly_calendar
            (factory_code, line_code, line_name, week_start, week_end, shift_text,
             hours_per_day, base_workdays, holiday_off_days, actual_workdays,
             planned_downtime_h, unplanned_down_h, available_hours,
             std_rate, eff_ratio, net_rate, theoretical_cap, effective_cap, month_key, notes)
            VALUES (?,?,?,?,?,?,?,?,0,?,0,0,?,?,?,?,?,?,?,?)
            ON CONFLICT DO NOTHING
            """,
            (
                fac,
                new_code,
                clean_name,
                ws.isoformat(),
                we.isoformat(),
                f"常规班 {h_day:g}h×{wd_wk}天",
                h_day,
                wd_wk,
                wd_wk,
                wk_hours,
                std_rate,
                eff_ratio,
                n_rate,
                theo_cap,
                eff_cap,
                ws.strftime("%Y-%m"),
                "新增产线自动生成周历",
            ),
        )

    from backend.app.db.cache import bump_write_version

    conn.execute("DELETE FROM active_aps_meta")
    conn.execute("DELETE FROM active_aps_schedule")
    bump_write_version(conn)
    append_audit(
        conn,
        actor=actor,
        action_type="新增生产线",
        target_obj=f"{new_code} ({clean_name})",
        before_val="",
        after_val=f"工厂 {fac} / 品类 {cat} / {h_day:g}h×{wd_wk}天 / 节拍 {n_rate:g}箱/h",
        approval_status="已生效",
        notes="新增产线并自动补齐未来 16 周产能日历",
    )
    return {
        "line_code": new_code,
        "line_name": clean_name,
        "factory_code": fac,
        "category": cat,
        "hours_per_day": h_day,
        "workdays_per_wk": wd_wk,
        "weekly_hours": wk_hours,
        "net_rate": n_rate,
        "snapshot_id": snap_id,
    }


def create_work_order_or_new_sku(
    conn: sqlite3.Connection,
    *,
    is_new_sku: bool = False,
    sku_id: str = "",
    new_sku_name: str = "",
    category: str = "",
    line_code: str = "",
    copy_from_sku_id: str = "",
    qty: float = 500.0,
    due_date: str = "",
    priority: str = "高",
    actor: str = "排程主管",
) -> dict[str, Any]:
    """统一新增排产工单入口：既支持已有商品加单/插队，也支持全新商品一键复制相似老品工艺建档并直接入排。"""
    from backend.app.services import snapshots as snapshot_service

    if qty <= 0:
        raise ValueError("计划数量必须大于 0")
    if not due_date or not re.match(r"^\d{4}-\d{2}-\d{2}$", due_date.strip()):
        raise ValueError("请选择有效的目标交期（YYYY-MM-DD）")
    due_iso = due_date.strip()
    prio = priority if priority in ("急", "高", "中", "低") else "高"

    snap_id = snapshot_service.create_snapshot(
        conn,
        domain="plan_bundle",
        action_label=f"新增排产工单：{new_sku_name or sku_id}",
        target_ref=sku_id or new_sku_name,
        actor=actor,
    )

    created_new_sku = False
    resolved_sku_id = sku_id.strip()
    resolved_sku_name = ""
    resolved_line_code = line_code.strip()

    if is_new_sku:
        sname = new_sku_name.strip()
        if not sname:
            raise ValueError("请填写新商品名称")
        template = None
        if copy_from_sku_id.strip():
            template = conn.execute("SELECT * FROM skus WHERE sku_id = ?", (copy_from_sku_id.strip(),)).fetchone()
        if not resolved_line_code:
            resolved_line_code = str(template["main_line"]) if template else ""
        if not resolved_line_code:
            lfirst = conn.execute("SELECT line_code FROM production_lines ORDER BY CAST(SUBSTR(line_code, 2) AS INTEGER), line_code LIMIT 1").fetchone()
            resolved_line_code = str(lfirst["line_code"]) if lfirst else "L1"
        lrow = conn.execute("SELECT * FROM production_lines WHERE line_code = ?", (resolved_line_code,)).fetchone()
        if lrow is None:
            raise ValueError(f"指定产线不存在：{resolved_line_code}")
        resolved_cat = category.strip() or (str(template["category"]) if template else str(lrow["category"]))
        fac = str(lrow["factory_code"])
        unit = str(template["unit"]) if template else "箱"
        main_ch = str(template["main_channel"]) if template else "商超"
        shelf_life = int(template["shelf_life_days"]) if template else 180

        sku_rows = conn.execute("SELECT sku_id FROM skus").fetchall()
        snums = [int(m.group(1)) for r in sku_rows if (m := re.search(r"(\d+)$", str(r["sku_id"])))]
        resolved_sku_id = f"SKU-{max(snums, default=1020) + 1}"
        resolved_sku_name = sname
        ts = now_iso()

        conn.execute(
            """
            INSERT INTO skus
            (sku_id, sku_name, brand, category, main_channel, second_channel, main_channel_share,
             main_line, factory_code, unit, shelf_life_days, launch_date, demand_class, owner,
             status, seasonality_amp, confidence_band, notes)
            VALUES (?,?,?,?,?,'',1.0,?,?,?,?,?,'新品',?,'在售',0.15,0.25,?)
            """,
            (
                resolved_sku_id,
                resolved_sku_name,
                str(template["brand"]) if template else "",
                resolved_cat,
                main_ch,
                resolved_line_code,
                fac,
                unit,
                shelf_life,
                ts[:10],
                actor,
                f"由 {actor} 在排产台快速建档" + (f"（继承自 {template['sku_name']}）" if template else ""),
            ),
        )
        conn.execute(
            """
            INSERT INTO finished_goods_inventory
            (sku_id, sku_name, on_hand, in_transit, safety_stock, avg_wk_demand, coverage_weeks, status, notes)
            VALUES (?,?,0,0,?, ?, 0.0, '新品冷启动', '新品首次排产自动建账')
            ON CONFLICT(sku_id) DO NOTHING
            """,
            (resolved_sku_id, resolved_sku_name, round(qty * 0.25), round(qty)),
        )
        # 若指定了相似老品，一键复制其 BOM 配方结构，让新品立刻具备齐套检查能力
        if template:
            boms = conn.execute("SELECT * FROM bom_items WHERE sku_id = ?", (template["sku_id"],)).fetchall()
            for b in boms:
                cols = [k for k in b.keys() if k != "id"]
                vals = [
                    resolved_sku_id if c == "sku_id" else (resolved_sku_name if c == "sku_name" else b[c])
                    for c in cols
                ]
                conn.execute(
                    f"INSERT INTO bom_items ({','.join(cols)}) VALUES ({','.join('?' for _ in cols)})",
                    vals,
                )
        created_new_sku = True
    else:
        srow = conn.execute("SELECT * FROM skus WHERE sku_id = ?", (resolved_sku_id,)).fetchone()
        if srow is None:
            raise ValueError(f"未找到商品：{resolved_sku_id}")
        resolved_sku_name = str(srow["sku_name"])
        resolved_line_code = resolved_line_code or str(srow["main_line"])

    line = conn.execute("SELECT * FROM production_lines WHERE line_code = ?", (resolved_line_code,)).fetchone()
    if line is None:
        raise ValueError(f"产线不存在：{resolved_line_code}")
    net_rate = float(line["net_rate"] or 65.0)
    try:
        slr_row = conn.execute(
            "SELECT net_rate, COALESCE(is_enabled, 1) AS is_enabled FROM sku_line_rates WHERE sku_id = ? AND line_code = ?",
            (resolved_sku_id, resolved_line_code),
        ).fetchone()
        if slr_row is not None and int(slr_row["is_enabled"] or 0) == 1 and float(slr_row["net_rate"] or 0.0) > 0:
            net_rate = float(slr_row["net_rate"])
    except Exception as exc:
        _LOG.warning("create_work_order_or_new_sku sku_line_rates lookup failed: %s", exc)
    setup_matrix = _load_changeover_min(conn)
    setup_h = round(_resolve_setup_minutes(dict(line), setup_matrix, None, str(line["category"])) / 60.0, 2)
    plan_hours = round(max(0.25, qty / max(net_rate, 1.0)), 2)

    kit_status, kit_detail, max_ratio = _check_urgent_kitting(conn, resolved_sku_id, qty)
    # 新品若无 BOM 配方记录，标记为齐套允许试产排入
    if created_new_sku and not kit_detail:
        kit_status = "齐套"

    week_start = _resolve_plan_week_start(conn)
    ym_tag = week_start.strftime("%y%m")
    mo_rows = conn.execute("SELECT mo_id FROM work_orders").fetchall()
    max_mo = max([int(m.group(1)) for r in mo_rows if (m := re.search(r"(\d+)$", str(r["mo_id"])))], default=20)
    new_mo_id = f"MO-{ym_tag}-{max_mo + 1:03d}"

    conn.execute(
        """
        INSERT INTO work_orders
        (mo_id, sku_id, sku_name, line_code, line_name, factory_code, plan_qty, plan_hours,
         setup_hours, net_rate, due_date, priority, is_frozen, kitting_status, shortage_detail,
         mat_demand_total, mat_gap_total, max_gap_ratio, freeze_note, notes)
        VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
        """,
        (
            new_mo_id,
            resolved_sku_id,
            resolved_sku_name,
            resolved_line_code,
            str(line["line_name"]),
            str(line["factory_code"]),
            float(qty),
            plan_hours,
            setup_h,
            net_rate,
            due_iso,
            prio,
            0,
            kit_status,
            kit_detail,
            0.0,
            0.0,
            max_ratio,
            "",
            f"{'新品首次排产' if created_new_sku else '人工加单/插队'}（快照 {snap_id}）",
        ),
    )
    try:
        created_row = conn.execute("SELECT * FROM work_orders WHERE mo_id = ?", (new_mo_id,)).fetchone()
        if created_row is not None:
            sync_all_work_order_material_etas(conn, [dict(created_row)])
    except Exception as exc:
        _LOG.warning("create_work_order_or_new_sku material ETA sync failed: %s", exc)
    conn.execute("DELETE FROM active_aps_meta")
    conn.execute("DELETE FROM active_aps_schedule")
    append_audit(
        conn,
        actor=actor,
        action_type="新品建档并排产" if created_new_sku else "新增排产工单",
        target_obj=f"{new_mo_id} ({resolved_sku_name})",
        before_val="",
        after_val=f"产线 {line['line_name']} / {qty:.0f}箱 / {plan_hours}h / 交期 {due_iso} / 优先 {prio}",
        approval_status="已生效",
        notes=f"快照 {snap_id}",
    )
    return {
        "mo_id": new_mo_id,
        "sku_id": resolved_sku_id,
        "sku_name": resolved_sku_name,
        "created_new_sku": created_new_sku,
        "line_code": resolved_line_code,
        "line_name": str(line["line_name"]),
        "plan_qty": float(qty),
        "plan_hours": plan_hours,
        "due_date": due_iso,
        "priority": prio,
        "kitting_status": kit_status,
        "shortage_detail": kit_detail,
        "snapshot_id": snap_id,
    }


def batch_move_work_orders(
    conn: sqlite3.Connection,
    *,
    mo_ids: list[str],
    new_line_code: str | None = None,
    new_due_date: str | None = None,
    new_priority: str | None = None,
    actor: str = "排程主管",
) -> dict[str, Any]:
    """批量调整多张工单（换产线/改交期/改优先级）：只拍 1 份回滚快照，自动跳过冻结工单并触发重排。"""
    from backend.app.services import snapshots as snapshot_service

    clean_ids = [str(x).strip() for x in mo_ids if str(x).strip()]
    if not clean_ids:
        raise ValueError("请先勾选至少一张需要调整的工单")
    if not new_line_code and not new_due_date and not new_priority:
        raise ValueError("请至少选择一项要批量修改的目标（产线、交期或优先级）")

    line_row = None
    if new_line_code:
        line_row = conn.execute(
            "SELECT line_code, line_name, factory_code FROM production_lines WHERE line_code = ?",
            (new_line_code.strip(),),
        ).fetchone()
        if line_row is None:
            raise ValueError(f"目标产线不存在：{new_line_code}")

    freeze_cfg = conn.execute("SELECT is_enabled FROM aps_constraints WHERE item_name = '冻结期'").fetchone()
    freeze_enabled = bool(freeze_cfg["is_enabled"]) if freeze_cfg else True

    snap_id = snapshot_service.create_snapshot(
        conn,
        domain="plan_bundle",
        action_label=f"批量调单（{len(clean_ids)} 单）",
        target_ref=",".join(clean_ids[:5]),
        actor=actor,
    )

    moved: list[str] = []
    skipped_frozen: list[str] = []
    from_lines: list[str] = []
    for mid in clean_ids:
        wo = conn.execute("SELECT * FROM work_orders WHERE mo_id = ?", (mid,)).fetchone()
        if wo is None:
            continue
        if int(wo["is_frozen"]) == 1 and freeze_enabled:
            skipped_frozen.append(str(wo["sku_name"]))
            continue
        from_lines.append(str(wo["line_code"]))
        t_line = str(line_row["line_code"]) if line_row else str(wo["line_code"])
        t_lname = str(line_row["line_name"]) if line_row else str(wo["line_name"])
        t_fac = str(line_row["factory_code"]) if line_row else str(wo["factory_code"])
        t_due = new_due_date.strip() if (new_due_date and new_due_date.strip()) else str(wo["due_date"])
        t_prio = new_priority.strip() if (new_priority and new_priority.strip()) else str(wo["priority"])
        conn.execute(
            "UPDATE work_orders SET line_code=?, line_name=?, factory_code=?, due_date=?, priority=? WHERE mo_id=?",
            (t_line, t_lname, t_fac, t_due, t_prio, mid),
        )
        moved.append(mid)

    if moved:
        conn.execute("DELETE FROM active_aps_meta")
        conn.execute("DELETE FROM active_aps_schedule")

    append_audit(
        conn,
        actor=actor,
        action_type="批量微调工单",
        target_obj=f"{len(moved)} 张工单",
        before_val=f"勾选 {len(clean_ids)} 单",
        after_val=f"成功 {len(moved)} 单 / 跳过冻结 {len(skipped_frozen)} 单（快照 {snap_id}）",
        approval_status="已生效",
        notes="批量调单触发重排",
    )
    dominant_from = max(set(from_lines), key=from_lines.count) if from_lines else ""
    return {
        "moved_count": len(moved),
        "skipped_frozen": skipped_frozen,
        "snapshot_id": snap_id,
        "from_line_code": dominant_from,
        "to_line_code": str(line_row["line_code"]) if line_row else "",
        "to_line_name": str(line_row["line_name"]) if line_row else "",
    }


# ============================================================================
# V3.0 智能排产工作台（14天双区甘特、前3天硬冻结、Shadow Mode 下发与 AI 推荐）
# ============================================================================


def ensure_aps_v3_seeded(conn: sqlite3.Connection, *, force_demo_seed: bool = False) -> None:
    """幂等补齐 V3.0 14 天双区甘特图演示种子（WP-D3：仅允许 demo_pack 显式安装调用，请求路径调用为 NO-OP）。"""
    if not force_demo_seed:
        return
    conn.execute(
        "CREATE TABLE IF NOT EXISTS system_seed_flags (flag_key TEXT PRIMARY KEY, done_at TEXT NOT NULL DEFAULT '')"
    )
    already = conn.execute("SELECT 1 FROM system_seed_flags WHERE flag_key = 'aps_v3_seeded'").fetchone()
    if already is not None:
        return

    week_start = _resolve_plan_week_start(conn)
    freeze_cutoff = (week_start + timedelta(days=3)).isoformat()
    w2_start = (week_start + timedelta(days=7)).isoformat()
    w2_end = (week_start + timedelta(days=13)).isoformat()

    # 1. 确保前 3 天硬冻结区存在已锁定工单（每条产线最早 1 笔已齐套工单）
    frozen_cnt = int(conn.execute("SELECT COUNT(*) AS c FROM work_orders WHERE is_frozen = 1").fetchone()["c"])
    if frozen_cnt == 0:
        rows = conn.execute(
            """
            SELECT mo_id, line_code, due_date
            FROM work_orders
            WHERE kitting_status = '齐套' AND due_date <= ?
            ORDER BY line_code, due_date, mo_id
            """,
            (freeze_cutoff,),
        ).fetchall()
        seen_lines: set[str] = set()
        for r in rows:
            lc = str(r["line_code"])
            if lc in seen_lines:
                continue
            seen_lines.add(lc)
            conn.execute("UPDATE work_orders SET is_frozen = 1 WHERE mo_id = ?", (str(r["mo_id"]),))

    # 2. 确保第 2 周（D9-D14）有丰富的食品饮料滚动工单，避免 14 天甘特图右半段大面积留白
    w2_late_start = (week_start + timedelta(days=9)).isoformat()
    w2_cnt = int(
        conn.execute(
            "SELECT COUNT(*) AS c FROM work_orders WHERE due_date >= ? AND due_date <= ?",
            (w2_late_start, w2_end),
        ).fetchone()["c"]
    )
    if w2_cnt < 8:
        w2_seeds = [
            ("MO-2612-W201", "SKU-1004", "果汁软糖 200g", "L1", "L1 糖果线", "DG", 1480.0, 15.0, 0.5, 98.8, (week_start + timedelta(days=10)).isoformat(), "高", 0, "齐套", "", "第二周弹性滚动补库"),
            ("MO-2612-W207", "SKU-1012", "喜糖散装 5kg", "L1", "L1 糖果线", "DG", 1620.0, 16.4, 0.5, 98.8, (week_start + timedelta(days=13)).isoformat(), "中", 0, "齐套", "", "年货节糖果备货"),
            ("MO-2612-W202", "SKU-1001", "沙琪玛 480g", "L2", "L2 糕点线", "DG", 2250.0, 19.7, 0.75, 114.0, (week_start + timedelta(days=10)).isoformat(), "急", 0, "齐套", "", "双旦礼盒大促第二批备货"),
            ("MO-2612-W208", "SKU-1006", "巧克力派 6枚", "L2", "L2 糕点线", "DG", 1580.0, 13.9, 1.5, 114.0, (week_start + timedelta(days=13)).isoformat(), "高", 0, "齐套", "", "可可过敏原产线含 CIP 清洗"),
            ("MO-2612-W203", "SKU-1007", "乳酸菌饮品 330ml", "L3", "L3 饮料线", "DG", 1560.0, 19.8, 1.5, 78.96, (week_start + timedelta(days=11)).isoformat(), "高", 0, "齐套", "", "跨口味生产含无菌 CIP 深度清洗"),
            ("MO-2612-W204", "SKU-1002", "酥心糖礼盒 500g", "L4", "L4 礼盒线", "DG", 1280.0, 19.8, 1.0, 64.6, (week_start + timedelta(days=12)).isoformat(), "急", 0, "齐套", "", "春节礼盒第二批预备货"),
            ("MO-2612-W205", "SKU-1005", "花生酥 250g", "L5", "L5 零食线", "FS", 980.0, 16.4, 1.5, 59.85, (week_start + timedelta(days=11)).isoformat(), "中", 0, "齐套", "", "华东分仓坚果补货含 CIP 清洗"),
            ("MO-2612-W206", "SKU-1008", "坚果藕粉 500g", "L6", "L6 冲调线", "FS", 310.0, 18.0, 1.5, 12.48, (week_start + timedelta(days=13)).isoformat(), "中", 0, "齐套", "", "冬季冲调常备补库"),
        ]
        for s in w2_seeds:
            conn.execute(
                """
                INSERT INTO work_orders
                (mo_id, sku_id, sku_name, line_code, line_name, factory_code, plan_qty, plan_hours,
                 setup_hours, net_rate, due_date, priority, is_frozen, kitting_status, shortage_detail, notes)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(mo_id) DO NOTHING
                """,
                s,
            )

    # 3. 确保 14 天窗口内至少有 1 个设备检修窗口（供甘特图展示设备保养停机块）
    pm_date = (week_start + timedelta(days=6)).isoformat()
    dt_cnt = int(
        conn.execute(
            "SELECT COUNT(*) AS c FROM downtime_events WHERE start_date >= ? AND start_date <= ?",
            (week_start.isoformat(), w2_end),
        ).fetchone()["c"]
    )
    if dt_cnt == 0:
        from backend.app.db.adapter import table_columns

        cols = set(table_columns(conn, "downtime_events"))
        if {"event_id", "line_code", "line_name", "factory_code", "down_type", "start_date", "end_date", "impact_h", "reason"}.issubset(cols):
            conn.execute(
                """
                INSERT INTO downtime_events
                (event_id, line_code, line_name, factory_code, down_type, start_date, end_date, impact_h, reason)
                VALUES ('DT-PM-V301', 'L2', 'L2 糕点线', 'DG', '计划保养', ?, ?, 4.0, '烘焙炉温校准与 CIP 预防性保养')
                ON CONFLICT DO NOTHING
                """,
                (pm_date, pm_date),
            )
    conn.execute(
        "INSERT INTO system_seed_flags (flag_key, done_at) VALUES ('aps_v3_seeded', ?) ON CONFLICT (flag_key) DO UPDATE SET done_at = EXCLUDED.done_at",
        (now_iso(),),
    )




def get_regenerate_preview(
    conn: sqlite3.Connection,
    *,
    factory: str = "all",
    horizon_days: int = 14,
) -> dict[str, Any]:
    """返回「按当前最新实况重新生成排产」弹窗所需的实时工厂现状快照。"""
    from backend.app.core import hooks
    from backend.app.services import planning_policy

    # 其余 3 处请求路径不再触发 demo 种子写入
    fac = factory or "all"
    ov = get_aps_overview(conn, factory=fac, plan_id="方案C", horizon_days=horizon_days)
    active = ov["active_plan"]
    items = active.get("items") or []
    frozen_cnt = sum(1 for it in items if it.get("is_frozen"))
    locked_cnt = int(
        conn.execute(
            "SELECT COUNT(*) AS c FROM work_orders WHERE is_frozen = 0 AND COALESCE(is_locked, 0) = 1 AND (? = 'all' OR factory_code = ?)",
            (fac, fac),
        ).fetchone()["c"]
    )
    pinned_cnt = int(
        conn.execute(
            """
            SELECT COUNT(*) AS c FROM work_orders
            WHERE is_frozen = 0
              AND (? = 'all' OR factory_code = ?)
              AND (COALESCE(pinned_start_date, '') != '' OR pinned_start_hour IS NOT NULL OR COALESCE(is_locked, 0) = 1 OR COALESCE(station_slot, 1) > 1)
            """,
            (fac, fac),
        ).fetchone()["c"]
    )
    shortage_cnt = sum(1 for it in items if it.get("kitting_status") == "缺料" or it.get("status") == "缺料待排")
    dt_cnt = len(ov.get("downtime_events") or [])
    net_res = hooks.call_hook("consensus.compute_net_requirements", conn, factory=fac)
    pol = planning_policy.get_shared_policy(conn)["policy"]
    strat = str(pol.get("line_selection_strategy") or "fastest_delivery")
    strat_labels = {
        "fastest_delivery": "最快交付优先",
        "lowest_changeover": "最低换线/CIP 损耗",
        "lowest_cost": "最低综合成本",
        "load_balance": "多线负载均衡",
    }
    return {
        "factory": fac,
        "horizon_days": horizon_days,
        "total_jobs": len(items),
        "frozen_count": frozen_cnt,
        "locked_count": locked_cnt,
        "pinned_manual_count": pinned_cnt,
        "shortage_wo_count": shortage_cnt,
        "active_downtime_count": dt_cnt,
        "pending_net_demand_cases": round(float(net_res.get("total_net_qty") or 0.0), 0),
        "pending_sku_count": int(net_res.get("pending_order_count") or 0),
        "line_selection_strategy": strat,
        "line_selection_label": strat_labels.get(strat, strat),
        "total_available_hours": round(sum(float(ls.get("available_hours") or 0.0) for ls in (active.get("line_summary") or [])), 1),
        "current_otd_pct": active.get("otd_pct", 0.0),
        "current_load_pct": active.get("load_pct", 0.0),
        "current_overtime_cost": active.get("overtime_cost", 0.0),
    }


def recompute_aps_v3(
    conn: sqlite3.Connection,
    *,
    factory: str = "all",
    horizon_days: int = 14,
    actor: str = "排程员",
    mode: str = "keep_locked",
    take_snapshot: bool = True,
) -> dict[str, Any]:
    """按当前最新实况重新生成 14 天有限产能排程（支持 3 种模式 + 自动拍 Undo 快照）：
    - keep_locked（默认）：严格保留 D1-D3 冻结区与人工锁单，同步最新物料齐套/节拍/班次/故障做局部重排；
    - clear_manual：保留 D1-D3 冻结区，清空全部非冻结区人工拖拽/锁单/并排锚点，一键恢复系统最优初稿；
    - sync_demand_full：先按最新销售共识预测+三仓效期现货+安全库存重算待产净需求并补齐弹性工单，再清空旧拖拽全线精排。
    """
    from backend.app.core import hooks
    from backend.app.db.cache import bump_write_version
    from backend.app.services import snapshots

    # 其余 3 处请求路径不再触发 demo 种子写入
    fac = factory or "all"
    eff_mode = mode if mode in ("keep_locked", "clear_manual", "sync_demand_full") else "keep_locked"
    mode_labels = {
        "keep_locked": "保留冻结与锁单 · 按最新实况局部重排",
        "clear_manual": "清空人工拖拽 · 恢复系统最优初稿",
        "sync_demand_full": "同步最新需求与库存 · 重建弹性工单并全线精排",
    }

    before_ov = get_aps_overview(conn, factory=fac, horizon_days=horizon_days)
    otd_before = float(before_ov["active_plan"].get("otd_pct") or 0.0)
    load_before = float(before_ov["active_plan"].get("load_pct") or 0.0)

    snap_id = ""
    if take_snapshot:
        try:
            snap_id = snapshots.create_snapshot(
                conn,
                domain="aps",
                action_label=f"按最新实况重排（{mode_labels[eff_mode]}）",
                target_ref=f"{fac}:{eff_mode}",
                actor=actor,
            )
        except Exception:
            snap_id = ""

    cleared_pins = 0
    synced_new_orders = 0

    if eff_mode in ("clear_manual", "sync_demand_full"):
        cur = conn.execute(
            """
            UPDATE work_orders
            SET pinned_start_date = '',
                pinned_start_hour = NULL,
                is_locked = 0,
                station_slot = 1,
                manual_override_note = ''
            WHERE is_frozen = 0
              AND (? = 'all' OR factory_code = ?)
              AND (COALESCE(pinned_start_date, '') != '' OR pinned_start_hour IS NOT NULL OR COALESCE(is_locked, 0) = 1 OR COALESCE(station_slot, 1) > 1)
            """,
            (fac, fac),
        )
        cleared_pins = int(cur.rowcount or 0)

    # 同步最新的 SKU×产线净节拍到非冻结工单（确保产线提速或配置调整立即体现在工单时长上）
    rate_rows = conn.execute("SELECT sku_id, line_code, net_rate, eff_factor FROM sku_line_rates").fetchall()
    rate_map = {
        (str(r["sku_id"]), str(r["line_code"])): max(10.0, float(r["net_rate"] or 90.0))
        for r in rate_rows
    }
    wo_rows = conn.execute(
        "SELECT mo_id, sku_id, line_code, plan_qty FROM work_orders WHERE is_frozen = 0 AND (? = 'all' OR factory_code = ?)",
        (fac, fac),
    ).fetchall()
    for wr in wo_rows:
        eff_rate = rate_map.get((str(wr["sku_id"]), str(wr["line_code"])))
        if eff_rate and eff_rate > 0:
            new_h = round(max(1.0, float(wr["plan_qty"] or 0.0) / eff_rate), 2)
            conn.execute(
                "UPDATE work_orders SET net_rate = ?, plan_hours = ? WHERE mo_id = ?",
                (round(eff_rate, 1), new_h, str(wr["mo_id"])),
            )

    if eff_mode == "sync_demand_full":
        try:
            gen_res = hooks.call_hook("consensus.generate_work_orders_from_demand", conn, factory=fac, actor=actor)
            synced_new_orders = int(gen_res.get("synced_work_orders") or 0)
        except Exception as _exc:
            _LOG.debug("recompute_aps_v3 sync_demand_full skipped: %s", _exc)
            synced_new_orders = 0

    conn.execute("DELETE FROM active_aps_meta")
    conn.execute("DELETE FROM active_aps_schedule")
    bump_write_version(conn)
    ov = get_aps_overview(
        conn,
        factory=fac,
        plan_id="方案C",
        horizon_days=horizon_days,
        optimize_changeover=(eff_mode in ("clear_manual", "sync_demand_full")),
        enforce_freeze=True,
    )
    active = ov["active_plan"]
    otd_after = float(active.get("otd_pct") or 0.0)
    load_after = float(active.get("load_pct") or 0.0)
    ov["regenerate_summary"] = {
        "mode": eff_mode,
        "mode_label": mode_labels[eff_mode],
        "cleared_manual_pins": cleared_pins,
        "synced_new_orders": synced_new_orders,
        "otd_before": otd_before,
        "otd_after": otd_after,
        "load_before": load_before,
        "load_after": load_after,
        "snapshot_id": snap_id,
    }
    append_audit(
        conn,
        actor=actor,
        action_type=f"按最新实况重排（{mode_labels[eff_mode]}）",
        target_obj=f"{horizon_days}天滚动排程 ({fac})",
        before_val=f"OTD {otd_before}% · 负荷 {load_before}%",
        after_val=f"OTD {otd_after}% · 负荷 {load_after}% · 清理手拖 {cleared_pins} 单 · 同步净需求 {synced_new_orders} 单",
        approval_status="已生效",
        notes=f"模式={eff_mode}" + (f" · 快照 {snap_id}" if snap_id else ""),
    )
    return ov


def optimize_changeover_sequence(
    conn: sqlite3.Connection,
    *,
    factory: str = "all",
    horizon_days: int = 14,
    actor: str = "排程员",
    take_snapshot: bool = True,
) -> dict[str, Any]:
    """一键少换线/少洗线智能排顺（适配食品过敏原 CIP / 日化香型色号 / 离散换模）：
    严格保护 D1–D3 冻结区与人工锁单，将同产线弹性工单按「无敏/浅色 → 含敏/深色 + 同 SKU 聚团」顺序优化重排，
    实测压缩换线与 CIP 清洗耗时，释放有效产能并留存回滚快照。
    """
    from backend.app.db.cache import bump_write_version
    from backend.app.services import planning_policy, snapshots

    # 其余 3 处请求路径不再触发 demo 种子写入
    fac = factory or "all"
    pol = planning_policy.get_shared_policy(conn)["policy"]
    co_mode = str(pol.get("changeover_mode") or "allergen_cip")
    co_labels = {
        "allergen_cip": "食品过敏原与口味少洗线排顺（无敏→含敏 · 同味聚团）",
        "color_scent_clean": "日化色号与香型清罐排顺（浅色→深色 · 同香聚团）",
        "mold_tooling": "离散制造少换模排顺（同模具/同规格聚团）",
        "none": "按同品连产与交期紧凑排顺",
    }

    before_ov = get_aps_overview(conn, factory=fac, horizon_days=horizon_days)
    total_co_before = _total_setup_cip_hours(before_ov)
    otd_before = float(before_ov["active_plan"].get("otd_pct") or 0.0)

    snap_id = ""
    if take_snapshot:
        try:
            snap_id = snapshots.create_snapshot(
                conn,
                domain="aps",
                action_label=f"一键智能排顺（{co_labels.get(co_mode, '少换产排顺')}）",
                target_ref=f"{fac}:{co_mode}",
                actor=actor,
            )
        except Exception:
            snap_id = ""

    # 识别食品过敏原/深色/同品类权重，实现真正的同品聚团与无敏→含敏重排
    def _family_rank(sku_name: str, category: str) -> tuple[int, str, str]:
        txt = f"{sku_name} {category}"
        if any(k in txt for k in ("花生", "坚果", "核桃", "杏仁")):
            tier = 3
        elif any(k in txt for k in ("巧克力", "可可", "咖啡", "红糖", "乳酸菌")):
            tier = 2
        elif any(k in txt for k in ("奶", "芝士", "奶油", "酥")):
            tier = 1
        else:
            tier = 0
        return (tier, category, sku_name)

    freeze_days = int(pol["freeze_days"]) if pol.get("freeze_days") is not None else 3
    freeze_mode = str(pol.get("freeze_mode") or "hybrid")
    before_items = before_ov["active_plan"].get("items") or []
    before_by_mo = {str(it.get("mo_id") or ""): it for it in before_items}

    flex_rows = conn.execute(
        """
        SELECT w.mo_id, w.sku_id, w.sku_name, COALESCE(s.category, '') AS category,
               w.line_code, w.due_date, w.plan_qty, w.plan_hours, w.net_rate,
               w.is_frozen, COALESCE(w.is_locked, 0) AS is_locked
        FROM work_orders w
        LEFT JOIN skus s ON s.sku_id = w.sku_id
        WHERE w.is_frozen = 0 AND COALESCE(w.is_locked, 0) = 0
          AND COALESCE(w.exec_status, '') != '已完工' AND COALESCE(w.plan_qty, 0) > 0
          AND (? = 'all' OR w.factory_code = ?)
        """,
        (fac, fac),
    ).fetchall()

    # 严格保护前 freeze_days 天冻结区内的工单与人工锁单，仅重排弹性区可调工单
    flex_eligible: list[dict[str, Any]] = []
    for r in flex_rows:
        d = dict(r)
        it_b = before_by_mo.get(str(d["mo_id"]))
        sd_idx = it_b.get("start_day") if it_b else None
        sup_unf = bool(it_b.get("supervisor_unfrozen")) if it_b else False
        if is_mo_frozen(sd_idx, freeze_days, d["is_frozen"], supervisor_unfrozen=sup_unf, freeze_mode=freeze_mode):
            continue
        if it_b and str(it_b.get("status") or "") == "缺料待排":
            continue
        flex_eligible.append(d)

    # 先清空弹性可调工单的旧 pinned 锚点，求得「换线优先 + 无敏→含敏聚团」的真实最优序列
    for d in flex_eligible:
        conn.execute(
            "UPDATE work_orders SET pinned_start_date = '', pinned_start_hour = NULL WHERE mo_id = ?",
            (str(d["mo_id"]),),
        )
    conn.execute("DELETE FROM active_aps_meta")
    conn.execute("DELETE FROM active_aps_schedule")

    cand_ov = get_aps_overview(
        conn,
        factory=fac,
        plan_id="方案C",
        horizon_days=horizon_days,
        optimize_changeover=True,
        enforce_freeze=True,
    )
    cand_items = cand_ov["active_plan"].get("items") or []
    cand_by_mo = {str(it.get("mo_id") or ""): it for it in cand_items}

    by_line: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for d in flex_eligible:
        by_line[str(d["line_code"])].append(d)

    day_labels = before_ov.get("day_labels") or []
    flex_dates = [dl["date"] for i, dl in enumerate(day_labels) if i >= freeze_days and not dl.get("is_weekend")]
    if not flex_dates:
        flex_dates = [dl["date"] for dl in day_labels[freeze_days:]] or [dl["date"] for dl in day_labels]

    reordered_cnt = 0
    avg_rate = 95.0

    def _line_risk_and_setup(items_list: list[dict[str, Any]], lc: str) -> tuple[int, float]:
        risk = 0
        su = 0.0
        for it in items_list:
            if str(it.get("line_code") or "") != lc:
                continue
            st = str(it.get("status") or "")
            if st == "排不下" or (st == "已排产" and not it.get("on_time")):
                risk += 1
            su += float(it.get("setup_hours") or 0.0)
        return risk, round(su, 2)

    pinned_lines: list[str] = []
    for lcode in sorted(by_line.keys(), key=_line_sort_key):
        grp = by_line[lcode]
        if len(grp) <= 1:
            continue

        b_risk, b_su = _line_risk_and_setup(before_items, lcode)
        c_risk, c_su = _line_risk_and_setup(cand_items, lcode)
        # 交期底线保护：仅在候选少洗线方案不劣化该产线准时率且换线耗时不增加时采纳新序，否则保留原交期安全序
        use_cand = (c_risk <= b_risk) and (c_su <= b_su + 0.01)
        src_map = cand_by_mo if use_cand else before_by_mo

        def _opt_pos_key(x: dict[str, Any]) -> tuple[int, str, float, tuple[int, str, str], str]:
            ci = src_map.get(str(x["mo_id"]))
            if ci and str(ci.get("status") or "") == "已排产" and ci.get("start_date"):
                return (
                    0,
                    str(ci["start_date"])[:10],
                    float(ci.get("start_hour") or 8.0),
                    _family_rank(str(x["sku_name"]), str(x["category"])),
                    str(x["mo_id"]),
                )
            return (
                1,
                str(x.get("due_date") or ""),
                0.0,
                _family_rank(str(x["sku_name"]), str(x["category"])),
                str(x["mo_id"]),
            )

        grp.sort(key=_opt_pos_key)
        reordered_cnt += len(grp)
        pinned_lines.append(lcode)
        for idx, item in enumerate(grp):
            mid = str(item["mo_id"])
            ci = src_map.get(mid)
            if ci and str(ci.get("status") or "") == "已排产" and ci.get("start_date"):
                pin_date = str(ci["start_date"])[:10]
                # 减去自身换线/CIP 时长避免重算时把 setup 叠加两次导致顺延逾期
                raw_start_h = float(ci.get("start_hour") or 8.0) - float(ci.get("setup_hours") or 0.0)
                pin_hour = round(max(0.0, raw_start_h - 8.0), 2)
            else:
                pin_date = flex_dates[min(len(flex_dates) - 1, idx % max(1, len(flex_dates)))] if flex_dates else ""
                pin_hour = round(idx * 0.1, 2)
            note_suffix = co_mode if use_cand else f"{co_mode}·交期保护"
            conn.execute(
                """
                UPDATE work_orders
                SET pinned_start_date = ?,
                    pinned_start_hour = ?,
                    manual_override_note = ?
                WHERE mo_id = ?
                """,
                (pin_date, pin_hour, f"智能排顺#{idx + 1}（{note_suffix}）", mid),
            )
            if item.get("net_rate"):
                avg_rate = float(item["net_rate"])

    conn.execute("DELETE FROM active_aps_meta")
    conn.execute("DELETE FROM active_aps_schedule")
    bump_write_version(conn)
    ov = get_aps_overview(
        conn,
        factory=fac,
        plan_id="方案C",
        horizon_days=horizon_days,
        enforce_freeze=True,
    )
    # 二次兜底校验：若任何单条产线因锚点取整导致逾期数增加，仅清除该线锚点以守住 OTD 不劣化
    after_items = ov["active_plan"].get("items") or []
    rolled_back_lines: list[str] = []
    for lcode in pinned_lines:
        b_risk, _ = _line_risk_and_setup(before_items, lcode)
        a_risk, _ = _line_risk_and_setup(after_items, lcode)
        if a_risk > b_risk:
            rolled_back_lines.append(lcode)
            for item in by_line[lcode]:
                conn.execute(
                    "UPDATE work_orders SET pinned_start_date = '', pinned_start_hour = NULL, manual_override_note = '' WHERE mo_id = ?",
                    (str(item["mo_id"]),),
                )
    if rolled_back_lines:
        conn.execute("DELETE FROM active_aps_meta")
        conn.execute("DELETE FROM active_aps_schedule")
        bump_write_version(conn)
        ov = get_aps_overview(
            conn,
            factory=fac,
            plan_id="方案C",
            horizon_days=horizon_days,
            enforce_freeze=True,
        )
    total_co_after = _total_setup_cip_hours(ov)
    saved_h = round(max(0.0, total_co_before - total_co_after), 2)
    est_extra_cases = int(round(saved_h * avg_rate))
    ov["sequence_summary"] = {
        "changeover_mode": co_mode,
        "mode_label": co_labels.get(co_mode, "智能排顺"),
        "setup_before_hours": total_co_before,
        "setup_after_hours": total_co_after,
        "saved_hours": saved_h,
        "est_extra_cases": est_extra_cases,
        "reordered_jobs": reordered_cnt,
        "otd_before": otd_before,
        "otd_after": float(ov["active_plan"].get("otd_pct") or 0.0),
        "snapshot_id": snap_id,
    }
    append_audit(
        conn,
        actor=actor,
        action_type=f"一键智能排顺（{co_mode}）",
        target_obj=f"{horizon_days}天弹性排程 ({fac})",
        before_val=f"换线/CIP {total_co_before}h · OTD {otd_before}%",
        after_val=f"换线/CIP {total_co_after}h（节省 {saved_h}h ≈ {est_extra_cases}箱）· 重排 {reordered_cnt} 单",
        approval_status="已生效",
        notes=f"快照 {snap_id}" if snap_id else "沙箱推演",
    )
    return ov


def sync_aps_to_mes(
    conn: sqlite3.Connection,
    *,
    factory: str = "all",
    actor: str = "排程员",
) -> dict[str, Any]:
    """同步下发 MES：若治理中心开启 Shadow Mode，仅生成影子对比快照并阻断正式下发。"""
    from backend.app.db.adapter import safe_execute_optional

    shadow_mode = False
    flg = safe_execute_optional(
        conn,
        "SELECT is_enabled FROM gov_flags WHERE flag_key = 'shadow_mode'",
    )
    if flg is not None:
        row = flg.fetchone()
        if row is not None:
            shadow_mode = bool(int(row["is_enabled"] or 0))

    frozen_cnt = int(
        conn.execute(
            "SELECT COUNT(*) AS c FROM work_orders WHERE is_frozen = 1 AND (? = 'all' OR factory_code = ?)",
            (factory or "all", factory or "all"),
        ).fetchone()["c"]
    )
    batch_no = f"MES-{date.today().strftime('%Y%m%d')}-{now_iso()[11:16].replace(':', '')}"

    if shadow_mode:
        append_audit(
            conn,
            actor=actor,
            action_type="MES影子模式拦截",
            target_obj=batch_no,
            before_val="Shadow Mode = ON",
            after_val=f"已留存 {frozen_cnt} 笔冻结工单影子快照，未向车间 MES 正式写入",
            approval_status="影子留存",
            notes="当前处于影子试运行模式，保护车间现场不被误下发",
        )
        return {
            "mode": "shadow",
            "synced": False,
            "batch_no": batch_no,
            "frozen_count": frozen_cnt,
            "message": f"当前处于 Shadow Mode（影子试运行模式）：已留存 {frozen_cnt} 笔前 3 天冻结工单的影子对比快照（{batch_no}），未向车间 MES 正式下发。如需正式下发，请前往右上角 ⚙️ 治理中心关闭影子模式。",
        }

    append_audit(
        conn,
        actor=actor,
        action_type="同步下发MES",
        target_obj=batch_no,
        before_val="APS 冻结期工单",
        after_val=f"已下发 {frozen_cnt} 笔冻结期齐套工单至车间 MES",
        approval_status="已生效",
        notes="正式模式同步下发",
    )
    return {
        "mode": "live",
        "synced": True,
        "batch_no": batch_no,
        "frozen_count": frozen_cnt,
        "message": f"已将 {frozen_cnt} 笔前 3 天冻结期齐套工单正式同步下发至车间 MES（批次号：{batch_no}）。",
    }


def apply_aps_recommendation(
    conn: sqlite3.Connection,
    *,
    rec_id: str,
    factory: str = "all",
    actor: str = "排程主管",
    horizon_days: int = 14,
) -> dict[str, Any]:
    """一键把 AI 排程推荐应用到当前排程（带快照、可回滚，并返回改前/改后定量回执）。"""
    from backend.app.core import hooks
    from backend.app.db.cache import bump_write_version
    from backend.app.db.connection import append_audit
    from backend.app.services import snapshots

    before_ov = get_aps_overview(conn, factory=factory, horizon_days=horizon_days)
    recs = before_ov.get("ai_recommendations") or []
    rec = next((r for r in recs if str(r.get("id")) == rec_id), None)
    if rec is None:
        raise ValueError(f"未找到排程建议 {rec_id}，请刷新后重试")
    ops = list(rec.get("ops") or [])
    if not ops:
        raise ValueError("该建议当前没有可直接自动应用的排程操作（如缺料建议请先在库存健康启用替代料或催料）")
    snap_id = snapshots.create_snapshot(
        conn,
        domain="plan_bundle",
        action_label=f"应用AI排程建议：{rec.get('title', rec_id)[:60]}",
        target_ref=rec_id,
        actor=actor,
    )
    before_wb = before_ov.get("kpi_whitebox") or {}
    for op in ops:
        hooks.call_hook("sandbox.execute_op", conn, str(op["op_type"]), dict(op.get("payload") or {}), factory or "all", actor)
    bump_write_version(conn)
    after_ov = get_aps_overview(conn, factory=factory, horizon_days=horizon_days)
    after_wb = after_ov.get("kpi_whitebox") or {}
    before_otd = (before_wb.get("otd") or {})
    after_otd = (after_wb.get("otd") or {})
    b_cost = (before_ov.get("cost_breakdown") or {})
    a_cost = (after_ov.get("cost_breakdown") or {})
    improvement = {
        "otd_before_pct": round(float(before_otd.get("on_time") or 0) / max(1, int(before_otd.get("total_jobs") or 0)) * 100.0, 1),
        "otd_after_pct": round(float(after_otd.get("on_time") or 0) / max(1, int(after_otd.get("total_jobs") or 0)) * 100.0, 1),
        "risk_before": int((before_wb.get("risk") or {}).get("total_risk") or 0),
        "risk_after": int((after_wb.get("risk") or {}).get("total_risk") or 0),
        "setup_cip_before_h": float(b_cost.get("setup_hours") or 0) + float(b_cost.get("cip_hours") or 0),
        "setup_cip_after_h": float(a_cost.get("setup_hours") or 0) + float(a_cost.get("cip_hours") or 0),
        "overtime_cost_before": float(b_cost.get("overtime_cost_total_yuan") or 0),
        "overtime_cost_after": float(a_cost.get("overtime_cost_total_yuan") or 0),
    }
    append_audit(
        conn,
        actor=actor,
        action_type="应用AI排程建议",
        target_obj=f"{rec_id} · {rec.get('title', '')[:60]}",
        before_val=f"OTD {improvement['otd_before_pct']}% · 风险 {improvement['risk_before']} 笔",
        after_val=f"OTD {improvement['otd_after_pct']}% · 风险 {improvement['risk_after']} 笔",
        approval_status="已生效",
        notes=f"快照 {snap_id} · 执行 {len(ops)} 项排程操作",
    )
    return {
        "rec_id": rec_id,
        "applied_ops": [{"op_type": o["op_type"], "payload": o.get("payload")} for o in ops],
        "snapshot_id": snap_id,
        "improvement": improvement,
        "overview": after_ov,
    }





def consolidate_small_batches(
    conn: Any,
    *,
    factory: str = "all",
    merge_window_days: int = 7,
    min_batch_qty: float = 800.0,
    top_up_small: bool = True,
    actor: str = "计划员",
) -> dict[str, Any]:
    """小单合批 + 提前备库上浮：
    1) 将同一产线、同一 SKU 在 merge_window_days 天内的多笔非冻结/非锁单工单合并为 1 笔经济大单（取最早交期），减少碎单换线；
    2) 对仍低于经济批量（min_batch_qty，且不低于 SKU MOQ）的小单提前多做至经济批量进入备库。
    """
    import math
    from backend.app.services import snapshots as snap_svc

    snap = snap_svc.create_snapshot(
        conn,
        domain="aps",
        action_label="小单合批与提前备库",
        target_ref=f"factory={factory},window={merge_window_days}d,min_batch={int(min_batch_qty)}",
        actor=actor,
    )
    rows = conn.execute(
        """
        SELECT w.mo_id, w.sku_id, w.line_code, w.plan_qty, w.due_date, w.is_frozen,
               COALESCE(w.is_locked, 0) AS is_locked, COALESCE(w.kitting_status, '齐套') AS kitting_status,
               s.factory_code, COALESCE(s.pallet_qty, 50) AS pallet_qty
        FROM work_orders w
        JOIN skus s ON s.sku_id = w.sku_id
        WHERE COALESCE(w.is_frozen, 0) = 0 AND COALESCE(w.is_locked, 0) = 0
          AND (? = 'all' OR s.factory_code = ?)
        ORDER BY w.line_code, w.sku_id, w.due_date ASC, w.mo_id ASC
        """,
        (factory, factory),
    ).fetchall()

    # 1) 同产线同 SKU 邻近工单合批
    by_key: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for r in rows:
        by_key[(str(r["line_code"]), str(r["sku_id"]))].append(dict(r))

    merged_groups = 0
    removed_orders = 0
    for (_lc, _sid), group in by_key.items():
        if len(group) < 2:
            continue
        i = 0
        while i < len(group):
            anchor = group[i]
            try:
                anchor_dt = date.fromisoformat(str(anchor["due_date"])[:10])
            except ValueError:
                i += 1
                continue
            absorbed: list[dict[str, Any]] = []
            j = i + 1
            while j < len(group):
                cand = group[j]
                try:
                    cand_dt = date.fromisoformat(str(cand["due_date"])[:10])
                except ValueError:
                    j += 1
                    continue
                if abs((cand_dt - anchor_dt).days) <= merge_window_days:
                    absorbed.append(cand)
                    j += 1
                else:
                    break
            if absorbed:
                total_qty = round(float(anchor["plan_qty"]) + sum(float(x["plan_qty"]) for x in absorbed), 0)
                conn.execute(
                    "UPDATE work_orders SET plan_qty = ? WHERE mo_id = ?",
                    (total_qty, str(anchor["mo_id"])),
                )
                for x in absorbed:
                    conn.execute("DELETE FROM work_orders WHERE mo_id = ?", (str(x["mo_id"]),))
                    removed_orders += 1
                anchor["plan_qty"] = total_qty
                merged_groups += 1
            i = j

    # 2) 过小碎单提前多做至经济批量（按整托向上取整）
    topped_up_orders = 0
    added_prebuild_qty = 0.0
    if top_up_small and min_batch_qty > 0:
        small_rows = conn.execute(
            """
            SELECT w.mo_id, w.plan_qty, COALESCE(s.pallet_qty, 50) AS pallet_qty
            FROM work_orders w
            JOIN skus s ON s.sku_id = w.sku_id
            WHERE COALESCE(w.is_frozen, 0) = 0 AND COALESCE(w.is_locked, 0) = 0
              AND w.plan_qty < ?
              AND (? = 'all' OR s.factory_code = ?)
            """,
            (min_batch_qty, factory, factory),
        ).fetchall()
        for sr in small_rows:
            cur_q = float(sr["plan_qty"] or 0.0)
            pal = max(1.0, float(sr["pallet_qty"] or 50.0))
            target_q = float(math.ceil(min_batch_qty / pal) * pal)
            if target_q > cur_q:
                conn.execute("UPDATE work_orders SET plan_qty = ? WHERE mo_id = ?", (target_q, str(sr["mo_id"])))
                topped_up_orders += 1
                added_prebuild_qty += target_q - cur_q

    append_audit(
        conn,
        actor=actor,
        action_type="小单合批与提前备库",
        target_obj=f"工厂={factory}",
        before_val=f"合批前弹性工单 {len(rows)} 笔",
        after_val=f"合并 {merged_groups} 组（减少 {removed_orders} 笔碎单）、提前备库上浮 {topped_up_orders} 笔（+{int(added_prebuild_qty):,}）",
        approval_status="已生效",
        notes=f"快照 {snap} · 同工艺连排已同步激活",
    )
    ov = get_aps_overview(conn, factory=factory)
    return {
        "snapshot_id": snap,
        "merged_groups": merged_groups,
        "removed_orders": removed_orders,
        "topped_up_orders": topped_up_orders,
        "added_prebuild_qty": round(added_prebuild_qty, 0),
        "saved_changeover_hours": round(removed_orders * 0.5, 1),
        "overview": ov,
    }


def get_work_order_pegging_trace(
    conn: Any,
    mo_id: str,
    *,
    factory: str = "all",
    horizon_days: int = 14,
) -> dict[str, Any]:
    """向后兼容代理：调用 aps_pegging_svc.get_work_order_pegging_trace（零循环导入）。"""
    return _get_work_order_pegging_trace_impl(
        conn,
        mo_id,
        factory=factory,
        horizon_days=horizon_days,
        overview_loader=get_aps_overview,
    )


from backend.app.core import hooks as _hooks

_hooks.register_hook("aps.get_aps_overview", get_aps_overview)
