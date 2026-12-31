"""APS 单方案排程求解核与 ATP 窗口标注模块（纯计算层，无库写入、零反向依赖 aps）。"""

from __future__ import annotations

import json
import logging
import os
import re
import sqlite3
import time
from collections import defaultdict
from datetime import date, timedelta
from typing import Any

from backend.app.db.repositories import (
    capacity_repo,
    inventory_repo,
    knowledge_rule_repo,
    mfg_engineering_repo,
    sku_repo,
    work_order_repo,
)
from backend.app.services import aps_cpsat
from backend.app.services.aps_calendar import (
    _build_day_labels,
    _normalize_wo_rates_and_hours,
    _resolve_effective_horizon,
    _resolve_plan_week_start,
)
from backend.app.services.aps_kpis import (
    _build_aps_v3_meta,
    _total_setup_cip_hours,
)
from backend.app.services.aps_pegging import (
    WORK_ORDER_BUCKET_ORDER,
    _enrich_food_pegging,
    build_work_order_breakdown,
    classify_work_order_bucket,
)
from backend.app.services.aps_solver import (
    OVERTIME_COST_PER_HOUR,
    PRIO_RANK,
    WEEKDAY_CN,
    _advance_slot,
    _apply_shifts_calendar_to_daily,
    _check_urgent_kitting,
    _day_index,
    _first_window_hit,
    _format_line_display,
    _is_allergen_job, _is_job_frozen_locked, _line_sort_key, _load_changeover_min, _load_constraints,
    _load_frozen_locks, _normalize_downtime_category, _normalize_legacy_downtime_seeds, _parse_exception_dates,
    _parse_shift_hours, _resolve_custom_start_date, _resolve_freeze_flex_min_day, _resolve_frozen_lock_line,
    _resolve_setup_minutes, _scope_matches_line, _slot_fraction, _snap_to_open_slot, is_mo_frozen, load_planning_cost_params,
)

_LOG = logging.getLogger(__name__)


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
    conn: Any = None,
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
    from backend.app.core import industry_packs as _ip_sk
    cip_keywords = [str(k) for k in (cip_params.get("keywords") or _ip_sk.get_sensitive_attr_keywords(conn)) if str(k).strip()]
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
    flex_freeze_min_day = _resolve_freeze_flex_min_day(conn, f_locks, eff_freeze)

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
        lc_eff = _resolve_frozen_lock_line(wo, eff_freeze, f_locks, lines)
        d_wo = dict(wo); d_wo["line_code"] = lc_eff
        by_line[lc_eff].append(d_wo)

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
                if _is_job_frozen_locked(j, eff_freeze, f_locks):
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
            if _is_job_frozen_locked(j, eff_freeze, f_locks):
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
            food_cip_kws = tuple(cip_params.get("deep_cip_keywords") or _ip_sk.get_deep_clean_keywords(conn))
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
            raw_dur_h = round(float(j["plan_hours"]) * rem_ratio, 2)
            ov_ratio = max(0.0, min(0.8, float(j.get("overlap_ratio") if j.get("overlap_ratio") is not None else 0.0)))
            tb_saved_h = round(raw_dur_h * min(0.4, ov_ratio * 0.5), 2) if ov_ratio > 0 else 0.0
            dur_h = round(max(1.0, raw_dur_h - tb_saved_h), 2) if tb_saved_h > 0 else raw_dur_h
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
                    if stage_tag == "flex" and flex_freeze_min_day > 0 and int(j.get("supervisor_unfrozen") or 0) != 1:
                        e_day = max(e_day, flex_freeze_min_day)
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
                "reroute_reason": str(j.get("_reroute_reason") or ""),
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
                "overlap_ratio": round(ov_ratio, 2),
                "transfer_batch_saved_h": tb_saved_h,
                "raw_plan_hours": raw_dur_h,
                "stage_segments": [],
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
                "delay_reason": (
                    "排程窗产能饱和且暂无兼容空闲产线"
                    if overflow
                    else (
                        f"物料未齐套（{str(j.get('shortage_detail') or '缺料拦截')}）"
                        if str(j["kitting_status"]) == "缺料"
                        else (
                            (
                                f"手工固定开工日（{str(j.get('pinned_start_date'))[:10]}）过晚，预计 {end_date_str} 完工（晚于交期 {str(j['due_date'])}）"
                                if str(j.get("pinned_start_date") or "").strip()
                                else (
                                    f"冻结单占用前段工时，预计 {end_date_str} 完工（晚于交期 {str(j['due_date'])}）"
                                    if any(bool(x.get("is_frozen")) for x in items_out)
                                    else f"产线负荷紧张，预计 {end_date_str} 完工（晚于交期 {str(j['due_date'])}）"
                                )
                            )
                            if not on_time
                            else ""
                        )
                    )
                ),
                "conflict_reasons": (
                    (["缺料拦截"] if (str(j["kitting_status"]) == "缺料" and not bool(j.get("_atp_unlocked", False))) else [])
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
        day_cursor_h: dict[int, float] = defaultdict(lambda: 8.0)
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
                eff_dt_h = min(imp_b, h_per_day)
                dt_h_by_day[sd_b] += eff_dt_h
                if 0 <= sd_b <= max_day and eff_dt_h > 0:
                    slices_by_day[sd_b].append({
                        "mo_id": str(blk.get("id") or "DT"),
                        "sku_id": "",
                        "sku_name": str(blk.get("down_type") or "检修停机"),
                        "kind": "downtime",
                        "start_hour": 8.0,
                        "end_hour": round(8.0 + eff_dt_h, 2),
                        "start_clock": _fmt_clock(8.0),
                        "end_clock": _fmt_clock(8.0 + eff_dt_h),
                        "hours": round(eff_dt_h, 2),
                        "qty": 0,
                        "station_slot": 1,
                        "setup_type": str(blk.get("reason") or ""),
                    })
                    day_cursor_h[sd_b] = max(day_cursor_h[sd_b], round(8.0 + eff_dt_h, 2))

        used_h_by_day: dict[int, float] = defaultdict(float)
        used_qty_by_day: dict[int, float] = defaultdict(float)
        sku_set_by_day: dict[int, set[str]] = defaultdict(set)
        ordered_for_slices = sorted(items_out, key=lambda x: (int(x["start_day"]) if x.get("start_day") is not None else 9999, float(x.get("start_hour") or 8.0), int(x.get("station_slot") or 1), str(x.get("mo_id") or "")))
        for it_o in ordered_for_slices:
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
                        raw_st = max(8.0, float(it_o.get("start_hour") or 8.0) - setup_i)
                        st_h = day_cursor_h[di] if slot_i == 1 else raw_st
                        su_h = min(rem_setup_left, float(hrs_x)) if rem_setup_left > 0.01 else 0.0
                        rem_setup_left = max(0.0, rem_setup_left - su_h)
                        day_parts.append((di, st_h, su_h, max(0.0, float(hrs_x) - su_h)))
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
            load_d = round((used_h_d / cap_h_d) * 100.0, 1) if cap_h_d > 0 else 0.0
            capacity_missing_d = bool(cap_h_d <= 0 and used_h_d > 0.1)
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
            conn=conn,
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

        frozen = [j for j in runnable if _is_job_frozen_locked(j, eff_freeze, f_locks)]
        free = [j for j in runnable if not _is_job_frozen_locked(j, eff_freeze, f_locks)]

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

    # 第二轮：主/备产线跨线自动救火（启用 op_alt_line_routing 时，自动把非冻结已齐套的溢出/延期工单分流至兼容空闲产线）
    rerouted_count = 0
    if use_alt_routing:
        _rescue_rates_ctx: dict[str, Any] = {}
        try:
            from backend.app.services import rate_resolver as _rr_rescue

            _rescue_rates_ctx = _rr_rescue.load_effective_rates(conn, factory="all") if conn is not None else {}
        except (sqlite3.OperationalError, ValueError, TypeError) as exc:
            _LOG.warning("round2 rescue rate_resolver load failed: %s", exc)
            _rescue_rates_ctx = {}
        _rescue_by_sku = _rescue_rates_ctx.get("by_sku") or {}
        _rescue_by_pair = _rescue_rates_ctx.get("by_pair") or {}

        for orig_lc in sorted(lines.keys(), key=_line_sort_key):
            ev = line_eval[orig_lc]
            if ev["ov_n"] == 0 and ev["late_n"] == 0:
                continue
            risk_map: dict[str, dict[str, Any]] = {}
            for x in ev["items"]:
                if x.get("is_frozen") or str(x.get("kitting_status") or "") == "缺料":
                    continue
                if x["status"] == "排不下" or (x["status"] == "已排产" and not x["on_time"]):
                    risk_map[str(x["mo_id"])] = x
            if not risk_map:
                continue
            orig_load_pct = round(((ev["line_sched_h"] + ev["line_setup_h"]) / max(ev["eff_avail"], 1e-6)) * 100.0, 1)
            frozen_o, free_o = line_runnable[orig_lc]
            remaining_free: list[dict[str, Any]] = []
            moved_any = False

            for job in free_o:
                mo_key = str(job["mo_id"])
                r_item = risk_map.get(mo_key)
                if r_item is None:
                    remaining_free.append(job)
                    continue
                is_overflow_job = str(r_item.get("status")) == "排不下"
                orig_end_day = int(r_item["end_day"]) if r_item.get("end_day") is not None else 999
                orig_factory = str(lines[orig_lc].get("factory_code") or "")
                sid_j = str(job["sku_id"])

                # 兼容产线优先级：同厂主兼容线 → 同厂备选兼容线 → 跨厂同工艺兼容线 → alt_routing_map
                cand_entries: list[tuple[str, float]] = []
                seen_lc: set[str] = {orig_lc}
                sku_compat = [e for e in (_rescue_by_sku.get(sid_j) or []) if str(e.get("line_code")) in lines and str(e.get("line_code")) != orig_lc]
                sku_compat.sort(key=lambda e: (0 if str(e.get("factory_code")) == orig_factory else 1, 0 if e.get("is_primary") else 1, int(e.get("priority") or 99), -float(e.get("effective_rate") or 0.0)))
                for e in sku_compat:
                    tlc_e = str(e["line_code"])
                    if tlc_e not in seen_lc:
                        seen_lc.add(tlc_e)
                        cand_entries.append((tlc_e, float(e.get("effective_rate") or 0.0)))
                for tlc_f in (alt_routing_map.get(orig_lc) or []):
                    if tlc_f in lines and tlc_f not in seen_lc:
                        seen_lc.add(tlc_f)
                        pair_e = _rescue_by_pair.get((sid_j, tlc_f))
                        r_val = float(pair_e["effective_rate"]) if pair_e and float(pair_e.get("effective_rate") or 0) > 0 else float(lines[tlc_f].get("net_rate") or 60.0) * alt_eff_ratio
                        cand_entries.append((tlc_f, max(1.0, r_val)))

                best_target: str | None = None
                best_target_eval: dict[str, Any] | None = None
                best_target_job: dict[str, Any] | None = None
                best_target_free: list[dict[str, Any]] | None = None
                best_rank: tuple[Any, ...] | None = None

                for tlc, eff_rate in cand_entries:
                    trial_job = dict(job)
                    trial_job["line_code"] = tlc
                    if eff_rate > 0 and float(job.get("plan_qty") or 0.0) > 0:
                        trial_job["plan_hours"] = round(float(job["plan_qty"]) / eff_rate, 2)
                        trial_job["net_rate"] = round(eff_rate, 2)
                    else:
                        trial_job["plan_hours"] = round(float(job["plan_hours"]) / alt_eff_ratio, 2)
                    trial_job["_rerouted_from"] = orig_lc
                    orig_reason_tag = "排不下" if is_overflow_job else f"负荷{orig_load_pct:.0f}%延期"
                    trial_job["_reroute_reason"] = f"自动跨线救火：{orig_lc}({orig_reason_tag})→{tlc}（兼容节拍 {eff_rate:.0f}/h）"

                    f_t, fr_t = line_runnable[tlc]
                    cur_t_ev = line_eval[tlc]
                    # 仅当目标线按交期顺序插入时才能最大化利用空闲时段，避免被无故排到最后导致溢出
                    trial_free = sorted(
                        list(fr_t) + [trial_job],
                        key=lambda z: (str(z.get("due_date") or "2099-12-31"), str(z.get("mo_id") or "")),
                    )
                    trial_ev = _simulate_line(tlc, f_t + trial_free)
                    moved_item = next((x for x in trial_ev["items"] if str(x["mo_id"]) == mo_key), None)
                    # 溢出救火若按交期排在尾部仍排不下，再尝试插到自由队列最前以充分利用前段空档
                    if is_overflow_job and (moved_item is None or moved_item["status"] == "排不下"):
                        trial_free_front = [trial_job] + list(fr_t)
                        trial_ev_front = _simulate_line(tlc, f_t + trial_free_front)
                        moved_front = next((x for x in trial_ev_front["items"] if str(x["mo_id"]) == mo_key), None)
                        if (
                            moved_front is not None
                            and moved_front["status"] != "排不下"
                            and trial_ev_front["ov_n"] <= cur_t_ev["ov_n"]
                            and trial_ev_front["late_n"] <= cur_t_ev["late_n"]
                        ):
                            trial_ev = trial_ev_front
                            moved_item = moved_front
                            trial_free = trial_free_front
                    # 若非冻结单自身固定开工日过晚导致物理上无法准时完工，允许在救火试算中放宽该冲突固定日
                    if (
                        (moved_item is None or moved_item["status"] == "排不下" or (not is_overflow_job and not moved_item["on_time"]))
                        and str(trial_job.get("pinned_start_date") or "").strip()
                        and not bool(trial_job.get("is_frozen"))
                    ):
                        old_pin = str(trial_job.get("pinned_start_date"))[:10]
                        trial_job_relax = dict(trial_job)
                        trial_job_relax["pinned_start_date"] = ""
                        trial_job_relax["_reroute_reason"] = f"自动跨线救火：{orig_lc}({orig_reason_tag}，原固定日 {old_pin} 过晚已放宽)→{tlc}（兼容节拍 {eff_rate:.0f}/h）"
                        trial_free_relax = sorted(
                            list(fr_t) + [trial_job_relax],
                            key=lambda z: (str(z.get("due_date") or "2099-12-31"), str(z.get("mo_id") or "")),
                        )
                        trial_ev_relax = _simulate_line(tlc, f_t + trial_free_relax)
                        moved_relax = next((x for x in trial_ev_relax["items"] if str(x["mo_id"]) == mo_key), None)
                        if moved_relax is not None and moved_relax["status"] != "排不下" and (is_overflow_job or moved_relax["on_time"]):
                            trial_job = trial_job_relax
                            trial_ev = trial_ev_relax
                            moved_item = moved_relax
                            trial_free = trial_free_relax
                    if moved_item is None or moved_item["status"] == "排不下":
                        continue
                    if trial_ev["ov_n"] > cur_t_ev["ov_n"]:
                        continue
                    if is_overflow_job:
                        if trial_ev["late_n"] > cur_t_ev["late_n"] + 1:
                            continue
                        rank_k = (0 if moved_item["on_time"] else 1, 0 if str(lines[tlc].get("factory_code")) == orig_factory else 1, trial_ev["late_n"], trial_ev["obj_score"])
                    else:
                        new_end_day = int(moved_item["end_day"]) if moved_item.get("end_day") is not None else 999
                        if not moved_item["on_time"] and new_end_day >= orig_end_day:
                            continue
                        if trial_ev["late_n"] > cur_t_ev["late_n"] and not moved_item["on_time"]:
                            continue
                        if (trial_ev["late_n"] - cur_t_ev["late_n"]) >= 1:
                            continue
                        rank_k = (0 if moved_item["on_time"] else 1, 0 if str(lines[tlc].get("factory_code")) == orig_factory else 1, new_end_day, trial_ev["obj_score"])
                    if best_rank is None or rank_k < best_rank:
                        best_rank = rank_k
                        best_target = tlc
                        best_target_eval = trial_ev
                        best_target_job = trial_job
                        best_target_free = trial_free

                if best_target and best_target_eval and best_target_job:
                    f_t, fr_t = line_runnable[best_target]
                    line_runnable[best_target] = (
                        f_t,
                        list(best_target_free)
                        if best_target_free is not None
                        else sorted(
                            list(fr_t) + [best_target_job],
                            key=lambda z: (str(z.get("due_date") or "2099-12-31"), str(z.get("mo_id") or "")),
                        ),
                    )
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
                "reroute_reason": "",
                "delay_reason": f"物料未齐套（{str(j.get('shortage_detail') or '缺料拦截')}）",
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
            "job_count": sum(1 for x in ev["items"] if x["status"] == "已排产"), "plan_qty": round(sum(float(x.get("plan_qty") or 0.0) for x in ev["items"] if x["status"] == "已排产"), 1),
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
    *,
    horizon_days: int = 14,
) -> list[dict[str, Any]]:
    """动态 ATP/CTP 物料到货时间窗计算：
    仅当在途物料能补足缺口、计入质检放行后的 usable_date <= 排程窗末尾 且 <= 工单交期 due_date 时，
    自动解锁工单自该到料日起排程；无在途或到货晚于交期的真缺料单仍由 KB-010 严拦。
    """
    inv_map = {
        str(r["material_id"]): dict(r)
        for r in conn.execute("SELECT * FROM material_inventory").fetchall()
    }
    bom_by_sku: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for b in conn.execute("SELECT sku_id, material_id, usage_per_unit FROM bom_items").fetchall():
        bom_by_sku[str(b["sku_id"])].append(dict(b))

    eff_days = max(6, int(horizon_days) - 1)
    week_end = week_start + timedelta(days=eff_days)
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
                # 需依赖在途物料：必须在途量能补足缺口且预计到货日在排程窗内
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
            # 累计齐套场景：单单 on_hand 充足、但因前序高优工单占用导致本单被标为缺料且已有真实在途到货日（material_eta_date）时，
            # 仅当 BOM 中确有在途 PO 物料且到货日 <= 排程窗末尾与交期，才按该到货日解锁排程
            if can_unlock and latest_eta is None:
                po_eta_raw = str(w.get("material_usable_date") or w.get("material_eta_date") or "").strip()
                has_real_po = any(
                    float((inv_map.get(str(b["material_id"])) or {}).get("in_transit") or 0.0) > 0.0
                    and str((inv_map.get(str(b["material_id"])) or {}).get("eta_date") or "").strip() != ""
                    for b in bom
                )
                if po_eta_raw and has_real_po:
                    try:
                        po_d = date.fromisoformat(po_eta_raw[:10])
                        if po_d <= week_end:
                            latest_eta = po_d
                    except ValueError:
                        latest_eta = None
            if can_unlock and latest_eta is not None:
                unlock_d = latest_eta
                usable_raw = str(w.get("material_usable_date") or "").strip()
                if usable_raw:
                    try:
                        usable_d = date.fromisoformat(usable_raw[:10])
                        if usable_d > unlock_d:
                            unlock_d = usable_d
                    except ValueError as exc:
                        _LOG.debug("ignore invalid material_usable_date %s: %s", usable_raw, exc)
                due_ok = True
                due_raw = str(w.get("due_date") or "").strip()
                if due_raw:
                    try:
                        due_d = date.fromisoformat(due_raw[:10])
                        if unlock_d > due_d:
                            due_ok = False
                    except ValueError as exc:
                        _LOG.debug("ignore invalid due_date %s: %s", due_raw, exc)
                if due_ok and unlock_d <= week_end:
                    w["_atp_unlocked"] = True
                    w["_atp_earliest_day"] = max(0, min(eff_days, (unlock_d - week_start).days))
                    w["_material_eta_date"] = unlock_d.isoformat()
        out.append(w)
    return out


