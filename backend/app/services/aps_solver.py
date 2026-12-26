"""APS 有限产能求解器核心辅助模块（日历班次、换线矩阵、时间槽推进、冻结判定与齐套检查）。"""

from __future__ import annotations

import json
import logging
import re
import sqlite3
from collections import defaultdict
from datetime import date, timedelta
from typing import Any

from backend.app.db.connection import now_iso
from backend.app.services.aps_calendar import _resolve_plan_week_start

_LOG = logging.getLogger(__name__)

WEEKDAY_CN = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")
PRIO_RANK = {"急": 0, "高": 1, "中": 2, "低": 3}
OVERTIME_COST_PER_HOUR = 1240.0


def _line_sort_key(line_code: Any) -> tuple[str, int, str]:
    """自然产线排序键：保证 L1, L2, ..., L9, L10, L11, L12 严格递增，杜绝 L10 排在 L2 之前。"""
    s = str(line_code or "").strip().upper()
    m = re.match(r"^([A-Z]*)(\d+)(.*)$", s)
    if m:
        return (m.group(1), int(m.group(2)), m.group(3))
    return (s, 10**9, "")


def _format_line_display(line_code: Any, line_name: Any) -> str:
    """规范产线展示名，杜绝出现 'L3 L3 饮料线' / 'L4 L4 礼盒线' 重复前缀。"""
    lc = str(line_code or "").strip()
    ln = str(line_name or "").strip()
    if not ln:
        return lc
    if lc:
        ln = re.sub(rf"^(?:{re.escape(lc)}\s+)+", f"{lc} ", ln, flags=re.IGNORECASE)
        if ln.upper().startswith(lc.upper()):
            return ln
        return f"{lc} {ln}"
    return ln


def is_mo_frozen(
    day_idx: int | None,
    freeze_days: int,
    is_frozen_flag: Any = 0,
    *,
    supervisor_unfrozen: Any = 0,
    freeze_mode: str = "hybrid",
) -> bool:
    """全系统唯一冻结区判定口径（甘特图 / 拖拽校验 / 派工单 Sheet 1 & Sheet 2 100% 统一）。"""
    if int(supervisor_unfrozen or 0) == 1 and int(is_frozen_flag or 0) != 1:
        return False
    if int(is_frozen_flag or 0) == 1:
        return True
    if str(freeze_mode or "hybrid") == "order_status":
        return False
    fd = int(freeze_days) if freeze_days is not None else 0
    if fd > 0 and day_idx is not None and 0 <= int(day_idx) < fd:
        return True
    return False


def _scope_matches_line(scope: str, line_code: str) -> bool:
    import re as _re

    s = str(scope or "").strip().upper()
    lc = str(line_code or "").strip().upper()
    if not s or s in ("ALL", "全部", "全部产线", "全厂"):
        return True
    if lc in _re.split(r"[,，、/\s]+", s):
        return True
    for m in _re.finditer(r"L(\d+)\s*[-~～至]\s*L?(\d+)", s):
        lo, hi = int(m.group(1)), int(m.group(2))
        lm = _re.match(r"^L(\d+)$", lc)
        if lm and lo <= int(lm.group(1)) <= hi:
            return True
    return False


def _parse_shift_hours(time_span: str, notes: str = "") -> float:
    import re as _re

    txt = str(time_span or "")
    m = _re.search(r"(\d{1,2}):(\d{2})\s*[-~～]\s*(\d{1,2}):(\d{2})", txt)
    if m:
        sh, sm, eh, em = int(m.group(1)), int(m.group(2)), int(m.group(3)), int(m.group(4))
        start_m = sh * 60 + sm
        end_m = eh * 60 + em
        if end_m <= start_m:
            end_m += 24 * 60
        return round((end_m - start_m) / 60.0, 2)
    m2 = _re.search(r"(\d+(?:\.\d+)?)\s*(?:h|小时)", f"{txt} {notes}", flags=_re.IGNORECASE)
    if m2:
        return round(float(m2.group(1)), 2)
    return 12.0


def _parse_exception_dates(name: str) -> list[date]:
    import re as _re

    txt = str(name or "").strip()
    m_range = _re.search(r"(\d{4}-\d{2}-\d{2})\s*[~～至\-]\s*(?:(\d{4})-)?(\d{2}-\d{2})", txt)
    if m_range:
        try:
            d1 = date.fromisoformat(m_range.group(1))
            yr2 = m_range.group(2) or m_range.group(1)[:4]
            d2 = date.fromisoformat(f"{yr2}-{m_range.group(3)}")
            if d2 >= d1 and (d2 - d1).days <= 60:
                return [d1 + timedelta(days=i) for i in range((d2 - d1).days + 1)]
        except ValueError as exc:
            _LOG.debug("_parse_exception_dates ignored invalid date in %r: %s", txt, exc)
    m_one = _re.search(r"(\d{4}-\d{2}-\d{2})", txt)
    if m_one:
        try:
            return [date.fromisoformat(m_one.group(1))]
        except ValueError as exc:
            _LOG.debug("_parse_exception_dates ignored invalid date in %r: %s", txt, exc)
    return []


def _apply_shifts_calendar_to_daily(
    conn: sqlite3.Connection,
    week_start: date,
    horizon_days: int,
    lines: dict[str, dict[str, Any]],
    daily_calendar: dict[tuple[str, str], dict[str, Any]],
) -> None:
    """V10 G-01: 将配置中心 shifts_calendar（班次与日历例外）真实接入产线日历可用工时计算；
    仅填充未被 line_daily_calendar 手工覆写的产线×日期格。"""
    from backend.app.db.adapter import safe_execute_optional

    cur = safe_execute_optional(conn, "SELECT * FROM shifts_calendar ORDER BY id")
    if cur is None:
        return
    rows = [dict(r) for r in cur.fetchall()]
    if not rows:
        return

    shift_rows = [r for r in rows if str(r.get("item_type") or "") == "班次"]
    exc_rows = [r for r in rows if str(r.get("item_type") or "") == "日历例外"]

    # 1) 班次启停与每日工时：按产线汇总处于「生效」状态的基准班次总工时
    for lc, linfo in lines.items():
        matched_shifts = [r for r in shift_rows if _scope_matches_line(str(r.get("scope") or ""), lc)]
        if not matched_shifts:
            continue
        default_hpd = float(linfo.get("hours_per_day") or 12.0)
        wk_days_cnt = int(linfo.get("workdays_per_wk") or 6)
        continuous_ops = int(linfo.get("continuous_ops") or 0) == 1
        rest_wd_raw = linfo.get("rest_weekday")
        rest_wd = -1 if continuous_ops else (int(rest_wd_raw) if rest_wd_raw is not None else (6 if wk_days_cnt <= 6 else -1))
        workdays = [0, 1, 2, 3, 4, 5, 6] if (rest_wd < 0 or rest_wd > 6) else [d for d in range(7) if d != rest_wd]

        has_line_specific = any(
            str(sr.get("scope") or "").strip().upper() not in ("", "ALL", "全部", "全部产线", "全厂")
            for sr in matched_shifts
        )
        active_base_h = 0.0
        for sr in matched_shifts:
            st = str(sr.get("status") or "").strip()
            nt = str(sr.get("notes") or "")
            if st != "生效":
                continue
            # 「仅在加班方案中启用」的班次不计入常规白班基准工时，避免改变既有单班基线
            if "仅在加班" in nt or "加班专用" in nt:
                continue
            active_base_h += _parse_shift_hours(str(sr.get("time_span") or ""), nt)
        active_base_h = round(min(24.0, max(0.0, active_base_h)), 2)

        # 全厂默认 12h（08:00-20:00）基线不压缩更高工时产线，仅当显式配置该线班次或全厂班次偏离默认时生效
        if not has_line_specific and abs(active_base_h - 12.0) <= 0.05 and default_hpd > 12.0:
            continue

        if abs(active_base_h - default_hpd) > 0.05:
            for d_i in range(horizon_days):
                if (d_i % 7) not in workdays:
                    continue
                d_iso = (week_start + timedelta(days=d_i)).isoformat()
                if (lc, d_iso) in daily_calendar:
                    continue
                daily_calendar[(lc, d_iso)] = {
                    "line_code": lc,
                    "plan_date": d_iso,
                    "shift_mode": "shutdown" if active_base_h <= 0.01 else ("double_shift" if active_base_h >= 14.0 else "standard"),
                    "base_hours": active_base_h,
                    "overtime_hours": 0.0,
                    "is_off": 1 if active_base_h <= 0.01 else 0,
                    "source": "shifts_calendar",
                }

    # 2) 日历例外（停机/大修/放假/临时加开）
    horizon_dates = {(week_start + timedelta(days=d_i)).isoformat() for d_i in range(horizon_days)}
    for er in exc_rows:
        st = str(er.get("status") or "").strip()
        if st not in ("生效", "计划"):
            continue
        exc_dates = _parse_exception_dates(str(er.get("name") or ""))
        if not exc_dates:
            continue
        scope = str(er.get("scope") or "全部产线")
        ot_ok = str(er.get("overtime_ok") or "否").strip()
        txt = f"{er.get('name') or ''} {er.get('notes') or ''}"
        is_extra_open = any(k in txt for k in ("加开", "临时开班", "加班班次", "补班"))
        for dt_obj in exc_dates:
            d_iso = dt_obj.isoformat()
            if d_iso not in horizon_dates:
                continue
            for lc, linfo in lines.items():
                if not _scope_matches_line(scope, lc):
                    continue
                if (lc, d_iso) in daily_calendar and daily_calendar[(lc, d_iso)].get("source") != "shifts_calendar":
                    continue
                if is_extra_open:
                    eh = _parse_shift_hours(str(er.get("time_span") or ""), str(er.get("notes") or ""))
                    daily_calendar[(lc, d_iso)] = {
                        "line_code": lc,
                        "plan_date": d_iso,
                        "shift_mode": "overtime_custom",
                        "base_hours": eh,
                        "overtime_hours": 0.0,
                        "is_off": 0,
                        "source": "shifts_calendar",
                    }
                elif ot_ok == "否" and any(k in txt for k in ("停机", "大修", "放假", "休息", "停产", "不排产", "保养")):
                    daily_calendar[(lc, d_iso)] = {
                        "line_code": lc,
                        "plan_date": d_iso,
                        "shift_mode": "shutdown",
                        "base_hours": 0.0,
                        "overtime_hours": 0.0,
                        "is_off": 1,
                        "source": "shifts_calendar",
                    }


def _resolve_custom_start_date(conn: sqlite3.Connection, start_date: str | None) -> tuple[date, bool]:
    """解析排程起始日：若用户传入有效 YYYY-MM-DD 则按自定义起始日排程，否则回退默认计划周。"""
    default_start = _resolve_plan_week_start(conn)
    if start_date and str(start_date).strip():
        try:
            d = date.fromisoformat(str(start_date).strip()[:10])
            return d, d != default_start
        except ValueError as exc:
            _LOG.debug("_resolve_custom_start_date ignored invalid start_date %r: %s", start_date, exc)
    return default_start, False


def _load_constraints(conn: sqlite3.Connection) -> dict[str, dict[str, Any]]:
    rows = conn.execute("SELECT * FROM aps_constraints").fetchall()
    return {str(r["item_name"]): dict(r) for r in rows}


def load_planning_cost_params(conn: sqlite3.Connection) -> dict[str, Any]:
    """统一读取可配置的加班策略与成本参数（来自 aps_constraints，可被配置中心或企业规则文档覆写）。"""
    constraints = _load_constraints(conn)

    def _val(name: str, default: float) -> float:
        row = constraints.get(name)
        if not row or row.get("value_num") is None:
            return default
        return float(row["value_num"])

    def _flag(name: str, default: bool) -> bool:
        row = constraints.get(name)
        if not row:
            return default
        if not bool(row.get("is_enabled", 1)):
            return False
        v = row.get("value_num")
        return bool(float(v) > 0) if v is not None else default

    daily_ot = _val("加班工时上限", 2.0)
    allow_wknd = _flag("允许周末加班", True)
    wknd_ot = _val("周末加班工时上限", min(4.0, max(daily_ot, 2.0))) if allow_wknd else 0.0
    ot_rate = _val("加班综合费率", OVERTIME_COST_PER_HOUR)
    sub_cost = _val("外协单件成本", 40.0)
    delay_cost = _val("延交沟通折扣成本", 7.5)
    extra_shift_h = _val("夜班日增工时", 4.0)
    extra_shift_wk_cost = _val("夜班周增成本", 8500.0)
    return {
        "daily_ot_cap_h": max(0.0, daily_ot),
        "allow_weekend_ot": allow_wknd,
        "weekend_ot_cap_h": max(0.0, wknd_ot),
        "overtime_cost_per_hour": max(0.0, ot_rate),
        "subcontract_cost_per_unit": max(0.0, sub_cost),
        "delay_cost_per_unit": max(0.0, delay_cost),
        "extra_shift_hours_per_day": max(1.0, extra_shift_h),
        "extra_shift_weekly_cost": max(0.0, extra_shift_wk_cost),
        "source": "aps_constraints（支持配置中心及企业知识库文档自动覆写）",
    }


def _load_frozen_locks(conn: sqlite3.Connection) -> dict[str, dict[str, Any]]:
    """读取当前生效排程中已锁定的冻结工单原始槽位，用于冻结期真正锁定原位。"""
    from backend.app.db.adapter import safe_execute_optional

    cur = safe_execute_optional(
        conn,
        "SELECT mo_id, line_code, start_date, end_date, item_json FROM active_aps_schedule WHERE is_frozen = 1 AND status = '已排产'",
    )
    if cur is None:
        return {}
    locks: dict[str, dict[str, Any]] = {}
    for r in cur.fetchall():
        try:
            it = json.loads(r["item_json"] or "{}")
        except Exception:
            it = {}
        if it.get("start_day") is not None and it.get("end_day") is not None:
            locks[str(r["mo_id"])] = {
                "line_code": str(r["line_code"]),
                "start_day": int(it["start_day"]),
                "start_hour": float(it.get("start_hour") or 8.0),
                "end_day": int(it["end_day"]),
                "end_hour": float(it.get("end_hour") or 8.0),
                "start_date": str(r["start_date"] or it.get("start_date") or ""),
                "end_date": str(r["end_date"] or it.get("end_date") or ""),
                "start_slot": it.get("start_slot"),
                "end_slot": it.get("end_slot"),
                "setup_start_slot": it.get("setup_start_slot"),
                "setup_end_slot": it.get("setup_end_slot"),
                "setup_hours": float(it.get("setup_hours") or 0.0),
                "setup_type": str(it.get("setup_type") or ""),
                "used_overtime": bool(it.get("used_overtime", False)),
                "overtime_hours": float(it.get("overtime_hours") or 0.0),
            }
    return locks


def _load_changeover_min(conn: sqlite3.Connection) -> dict[str, float]:
    rows = conn.execute("SELECT scenario, duration_min FROM changeover_matrix").fetchall()
    return {str(r["scenario"]): float(r["duration_min"]) for r in rows}


def _resolve_setup_minutes(
    linfo: dict[str, Any],
    setup_matrix: dict[str, float],
    prev_cat: str | None,
    cur_cat: str,
) -> float:
    """优先使用配置中心可编辑的 changeover_matrix，保证工艺修改实时影响 APS 排产。"""
    same_sku_cat = (
        setup_matrix.get("同品类换 SKU")
        or setup_matrix.get("同品类换线")
        or float(linfo.get("changeover_min") or 15.0)
    )
    cross_cat = setup_matrix.get("跨品类换线") or setup_matrix.get("跨品类大清洗") or max(40.0, same_sku_cat * 2.0)
    mold_change = next(
        (v for k, v in setup_matrix.items() if "换模" in k or "礼盒" in k or "大换" in k),
        None,
    )
    if prev_cat and prev_cat != cur_cat:
        return float(cross_cat)
    line_base = float(linfo.get("changeover_min") or 15.0)
    # 若该产线本身是重换模产线（基准换线 >= 45 分钟），结合换模矩阵项；否则以可编辑的同品类换 SKU 为准
    if line_base >= 45.0:
        return float(mold_change if mold_change is not None else max(line_base, same_sku_cat))
    return float(same_sku_cat)


def _day_index(date_str: str, week_start: date, max_day: int = 6) -> int:
    try:
        d = date.fromisoformat(date_str[:10])
        return max(0, min(max_day, (d - week_start).days))
    except ValueError:
        return min(5, max_day)


def _slot_fraction(day_idx: int, hour: float, day_start: float, slot_span: float) -> float:
    """把 (day_idx, hour) 映射到 [0.0, horizon_days] 连续无重叠坐标。"""
    rel = max(0.0, min(1.0, (hour - day_start) / max(slot_span, 1.0)))
    return round(day_idx + rel, 4)


def _normalize_downtime_category(ev: dict[str, Any]) -> tuple[str, str, int, str]:
    """将停机事件归一化为严格三态语义：(event_category[PM|BD|PdM], status[active|recovered|degraded|converted], degraded_speed_pct, source)。"""
    raw_cat = str(ev.get("event_category") or "").strip()
    dtype = str(ev.get("down_type") or "").strip()
    if raw_cat in ("PM", "BD", "PdM"):
        cat = raw_cat
    elif "预警" in dtype or "PdM" in dtype or "隐患" in dtype:
        cat = "PdM"
    elif "故障" in dtype or "抢修" in dtype:
        cat = "BD"
    else:
        cat = "PM"

    raw_st = str(ev.get("status") or "active").strip().lower()
    st = raw_st if raw_st in ("active", "recovered", "degraded", "converted") else "active"
    sp = int(ev.get("degraded_speed_pct") or 100)
    sp = max(40, min(100, sp))
    src = str(ev.get("source") or "").strip()
    if not src:
        src = "MES/Andon 实时报修" if cat == "BD" else ("IoT 传感器预测预警" if cat == "PdM" else "CMMS/设备维保计划")
    return cat, st, sp, src


def _normalize_legacy_downtime_seeds(conn: sqlite3.Connection, week_start: date) -> None:
    """幂等清洗历史不合理的未来「突发故障」种子数据：未来日期停机归类为计划检修(PM)或预测隐患预警(PdM)。"""
    conn.execute(
        "CREATE TABLE IF NOT EXISTS system_seed_flags (flag_key TEXT PRIMARY KEY, done_at TEXT NOT NULL DEFAULT '')"
    )
    if conn.execute("SELECT 1 FROM system_seed_flags WHERE flag_key = 'downtime_v61_normalized'").fetchone():
        return
    cols = {str(r["name"]) for r in conn.execute("PRAGMA table_info(downtime_events)").fetchall()}
    if not {"event_category", "status", "degraded_speed_pct", "source"}.issubset(cols):
        return
    anchor_iso = week_start.isoformat()
    rows = conn.execute("SELECT * FROM downtime_events").fetchall()
    for r in rows:
        ev = dict(r)
        ev_id = ev["id"]
        sd = str(ev.get("start_date") or "")[:10]
        lc = str(ev.get("line_code") or "").upper()
        dtype = str(ev.get("down_type") or "")
        if "故障" in dtype and sd > anchor_iso:
            if lc == "L3" and sd <= (week_start + timedelta(days=13)).isoformat():
                conn.execute(
                    """
                    UPDATE downtime_events
                    SET event_category = 'PdM', down_type = '设备预测预警', status = 'active',
                        degraded_speed_pct = 100, source = 'IoT 传感器预测预警',
                        reason = 'IoT 振动与温升监测预警：灌装阀组轴承轻度异常（可转计划检修或降速扛单）'
                    WHERE id = ?
                    """,
                    (ev_id,),
                )
            else:
                new_reason = str(ev.get("reason") or "")
                if "温控故障" in new_reason:
                    new_reason = "浇注机温控模块计划校温与预防性检修（6h）"
                elif "故障" in new_reason:
                    new_reason = new_reason.replace("故障", "计划预防性检修")
                conn.execute(
                    """
                    UPDATE downtime_events
                    SET event_category = 'PM', down_type = '计划检修', status = 'active',
                        degraded_speed_pct = 100, source = 'CMMS/设备维保计划', reason = ?
                    WHERE id = ?
                    """,
                    (new_reason, ev_id),
                )
        else:
            cat, st, sp, src = _normalize_downtime_category(ev)
            conn.execute(
                "UPDATE downtime_events SET event_category = ?, status = ?, degraded_speed_pct = ?, source = ? WHERE id = ?",
                (cat, st, sp, src, ev_id),
            )
    conn.execute(
        "INSERT INTO system_seed_flags (flag_key, done_at) VALUES ('downtime_v61_normalized', ?) ON CONFLICT (flag_key) DO UPDATE SET done_at = EXCLUDED.done_at",
        (now_iso(),),
    )


def _snap_to_open_slot(
    day_i: int,
    hr: float,
    *,
    workdays: list[int],
    day_start: float,
    day_end: float,
    allow_overtime: bool,
    overtime_cap_h: float,
    allow_weekend_ot: bool,
    weekend_ot_cap_h: float | None,
    blocked_slots: list[tuple[int, float, int, float]],
    daily_caps: dict[int, tuple[float, float, bool]],
    max_day: int,
) -> tuple[int, float, bool]:
    """将任意起始时刻精确吸附到下一个真实可用产能槽起点（自动跳过停机窗、已占工单区间及休息日）。"""
    d, h = day_i, hr
    wknd_cap = float(weekend_ot_cap_h) if weekend_ot_cap_h is not None else float(overtime_cap_h)
    for _ in range(300):
        changed = True
        while changed:
            changed = False
            for bs_d, bs_h, be_d, be_h in blocked_slots:
                if (d, h) >= (bs_d, bs_h - 1e-6) and (d, h) < (be_d, be_h - 1e-6):
                    d, h = be_d, be_h
                    changed = True
        if d > max_day:
            return max_day, day_end, True
        override = daily_caps.get(d)
        if override is not None:
            ov_base_h, ov_ot_h, ov_is_off = override
            if ov_is_off or (ov_base_h + ov_ot_h) <= 1e-6:
                d += 1
                h = day_start
                continue
            effective_end = day_start + ov_base_h + max(0.0, ov_ot_h)
        else:
            is_workday = (d % 7) in workdays
            if not is_workday:
                if not (allow_overtime and allow_weekend_ot) or wknd_cap <= 1e-6:
                    d += 1
                    h = day_start
                    continue
                effective_end = day_start + min(wknd_cap, max(0.0, day_end - day_start + overtime_cap_h))
            else:
                effective_end = day_end + (overtime_cap_h if allow_overtime else 0.0)
        if h < day_start:
            h = day_start
        if h >= effective_end - 1e-6:
            d += 1
            h = day_start
            continue
        return d, round(h, 2), False
    return max_day, day_end, True


def _first_window_hit(
    start: tuple[int, float],
    end: tuple[int, float],
    windows: list[tuple[int, float, int, float]] | tuple[tuple[int, float, int, float], ...],
) -> tuple[int, float, int, float] | None:
    """返回工单区间命中的第一个停机/锁定窗（用于顺延整单，避免甘特图上横穿维修块）。"""
    for w in windows:
        if (start[0], start[1]) < (w[2], w[3] - 1e-6) and (w[0], w[1]) < (end[0], end[1] - 1e-6):
            return w
    return None


def _advance_slot(
    cur_day: int,
    cur_hour: float,
    duration_h: float,
    *,
    workdays: list[int],
    day_start: float,
    day_end: float,
    allow_overtime: bool,
    overtime_cap_h: float,
    allow_weekend_ot: bool = True,
    weekend_ot_cap_h: float | None = None,
    blocked_slots: list[tuple[int, float, int, float]] | None = None,
    daily_caps: dict[int, tuple[float, float, bool]] | None = None,
    max_day: int = 6,
    day_usage: dict[int, float] | None = None,
) -> tuple[int, float, bool, bool, float]:
    """在有限产能日历上推进工时（支持逐日班次/加班覆写 + 冻结原位避让），返回 (结束日, 结束小时, 是否溢出, 是否加班, 加班小时数)。"""
    d = cur_day
    h = cur_hour
    rem = duration_h
    used_ot = False
    ot_hours = 0.0
    overflow = False
    guard = 0
    wknd_cap = float(weekend_ot_cap_h) if weekend_ot_cap_h is not None else float(overtime_cap_h)
    blocks = blocked_slots or []
    d_caps = daily_caps or {}

    def _skip_blocked(day_i: int, hr: float) -> tuple[int, float]:
        """若当前时间点落入已锁定冻结工单占用区间，自动顺延到冻结区间结束之后。"""
        changed = True
        while changed:
            changed = False
            for bs_d, bs_h, be_d, be_h in blocks:
                if (day_i, hr) >= (bs_d, bs_h - 1e-6) and (day_i, hr) < (be_d, be_h - 1e-6):
                    day_i, hr = be_d, be_h
                    changed = True
        return day_i, hr

    while rem > 1e-6 and guard < 400:
        guard += 1
        d, h = _skip_blocked(d, h)
        if d > max_day:
            overflow = True
            return max_day, day_end, True, used_ot, round(ot_hours, 2)
        override = d_caps.get(d)
        if override is not None:
            ov_base_h, ov_ot_h, ov_is_off = override
            if ov_is_off or (ov_base_h + ov_ot_h) <= 1e-6:
                d += 1
                h = day_start
                continue
            is_workday = ov_base_h > 1e-6
            day_base_end = day_start + ov_base_h
            effective_end = day_start + ov_base_h + max(0.0, ov_ot_h)
        else:
            is_workday = (d % 7) in workdays
            day_base_end = day_end
            if not is_workday:
                if not (allow_overtime and allow_weekend_ot) or wknd_cap <= 1e-6:
                    d += 1
                    h = day_start
                    continue
                # 非工作日仅开放可配置的周末加班上限（绝不白送整班正常工时），且全部计为加班工时
                effective_end = day_start + min(wknd_cap, max(0.0, day_end - day_start + overtime_cap_h))
            else:
                effective_end = day_end + (overtime_cap_h if allow_overtime else 0.0)
        if h < day_start:
            h = day_start
        if h >= effective_end - 1e-6:
            d += 1
            h = day_start
            continue
        # 若当天后续存在冻结工单起点，单段推进不得侵入该冻结区间
        next_block_start = effective_end
        for bs_d, bs_h, _, _ in blocks:
            if bs_d == d and bs_h > h + 1e-6:
                next_block_start = min(next_block_start, bs_h)
        avail_chunk = max(0.0, next_block_start - h)
        if avail_chunk <= 1e-6:
            d, h = _skip_blocked(d, next_block_start)
            continue
        take = min(avail_chunk, rem)
        if day_usage is not None:
            day_usage[d] = day_usage.get(d, 0.0) + take
        if not is_workday:
            used_ot = True
            ot_hours += take
        elif h + take > day_base_end:
            used_ot = True
            ot_hours += max(0.0, (h + take) - max(h, day_base_end))
        h += take
        rem -= take
    return d, round(h, 2), overflow, used_ot, round(ot_hours, 2)


def _check_urgent_kitting(conn: sqlite3.Connection, sku_id: str, qty: float) -> tuple[str, str, float]:
    """实时核查插单所需的 BOM 物料可用余量（含损耗率、安全库存红线、缺失台账判缺料），返回 (齐套状态, 缺料说明, 最大缺口比)。"""
    from backend.app.db.adapter import safe_execute_optional

    bom_cur = safe_execute_optional(
        conn,
        "SELECT material_id, material_name, usage_per_unit, COALESCE(scrap_rate, 0.0) AS scrap_rate, unit FROM bom_items WHERE sku_id = ?",
        (sku_id,),
    )
    bom = bom_cur.fetchall() if bom_cur is not None else conn.execute(
        "SELECT material_id, material_name, usage_per_unit, 0.0 AS scrap_rate, unit FROM bom_items WHERE sku_id = ?",
        (sku_id,),
    ).fetchall()
    if not bom:
        return "齐套", "", 0.0

    inv_map = {
        str(r["material_id"]): dict(r)
        for r in conn.execute("SELECT * FROM material_inventory").fetchall()
    }
    try:
        try:
            from app.services.aps_enterprise_constraints import get_quarantined_qty_map
        except ImportError:
            from backend.app.services.aps_enterprise_constraints import get_quarantined_qty_map
        qms_hold_map = get_quarantined_qty_map(conn)
    except Exception:
        qms_hold_map = {}
    max_ratio = 0.0
    details: list[str] = []
    for b in bom:
        mid = str(b["material_id"])
        scrap = max(0.0, min(0.5, float(b["scrap_rate"] or 0.0)))
        need = qty * float(b["usage_per_unit"] or 0.0) * (1.0 + scrap)
        if need <= 1e-6:
            continue
        m = inv_map.get(mid)
        if m is None:
            max_ratio = 1.0
            details.append(f"{mid} {b['material_name']} 缺少库存台账（缺 {need:.1f}{b['unit']}）")
            continue
        qms_q = float(qms_hold_map.get(mid, 0.0))
        usable_oh = max(0.0, float(m["on_hand"] or 0.0) - float(m["safety_stock"] or 0.0) - qms_q)
        free_q = max(0.0, usable_oh + float(m["in_transit"] or 0.0) - float(m["plan_week_demand"] or 0.0))
        if need > free_q + 1e-6:
            gap = round(need - free_q, 1)
            ratio = gap / max(need, 1e-6)
            max_ratio = max(max_ratio, ratio)
            hold_tag = f"（含QMS质量隔离 {qms_q:.0f}{b['unit']}）" if qms_q > 0 else ""
            details.append(f"{mid} {b['material_name']} 缺 {gap}{b['unit']}{hold_tag}")
    if max_ratio > 0.2:
        return "缺料", "；".join(details), round(max_ratio, 3)
    if max_ratio > 0:
        return "部分齐套", "；".join(details), round(max_ratio, 3)
    return "齐套", "", 0.0


def _build_stage_segments(category: str, plan_hours: float, overlap_ratio: float = 0.35) -> list[dict[str, Any]]:
    """根据食品品类与前道→后道转批重叠比例，生成真实多工序流水重叠甘特分段（用于展开子行与工单抽屉可视化）。"""
    tot_h = max(0.25, float(plan_hours or 1.0))
    ov = max(0.0, min(0.8, float(overlap_ratio if overlap_ratio is not None else 0.35)))
    cat = str(category or "")
    if "糖" in cat or "零食" in cat:
        names = ("前道熬糖/拌料", "冷却成型/静置", "高速枕包/装盒")
        shares = (0.38, 0.24, 0.38)
    elif "饮料" in cat or "冲调" in cat:
        names = ("前道配料/杀菌", "保温/理化抽检", "无菌灌装/贴标")
        shares = (0.35, 0.25, 0.40)
    elif "礼盒" in cat:
        names = ("内袋分装/备料", "质检/称重复核", "礼盒装配/塑封")
        shares = (0.36, 0.20, 0.44)
    else:
        names = ("前道和面/烘焙", "冷却静置/检重", "成品包装/装箱")
        shares = (0.40, 0.22, 0.38)

    d1, d2, d3 = [round(tot_h * s, 2) for s in shares]
    # 重叠转批：前道完成 (1 - ov) 比例即转入下道并行作业
    t1_s = 0.0
    t1_e = d1
    t2_s = round(max(0.0, t1_e * (1.0 - ov)), 2)
    t2_e = round(t2_s + d2, 2)
    t3_s = round(max(t2_s, t2_e - d2 * ov), 2)
    t3_e = round(t3_s + d3, 2)
    span = max(t3_e, 0.1)
    tones = ("prep", "qc", "pack")
    segs = []
    for idx, (nm, ts, te, dur) in enumerate(zip(names, (t1_s, t2_s, t3_s), (t1_e, t2_e, t3_e), (d1, d2, d3))):
        segs.append({
            "step_no": idx + 1,
            "stage_name": nm,
            "tone": tones[idx],
            "hours": dur,
            "start_pct": round((ts / span) * 100.0, 1),
            "width_pct": round(max(12.0, ((te - ts) / span) * 100.0), 1),
        })
    return segs


def _is_allergen_job(
    job: dict[str, Any],
    keywords: list[str],
    sku_tags: dict[str, str] | None = None,
) -> bool:
    if not keywords:
        return False
    sku_id = str(job.get("sku_id") or "")
    haystack = " ".join(
        [
            str(job.get("sku_name") or ""),
            str(job.get("category") or ""),
            (sku_tags or {}).get(sku_id, ""),
        ]
    )
    return any(kw and kw in haystack for kw in keywords)


def _is_category_compatible(sku_cat: str, line_cat: str) -> bool:
    """判断 SKU 品类与产线品类是否工艺兼容（严禁跨不兼容品类配对，如饮料线配坚果）。"""
    sc = str(sku_cat or "").strip()
    lc = str(line_cat or "").strip()
    if lc in ("通用", "备用"):
        return True
    if not sc or not lc:
        return False
    return sc == lc or (sc in lc) or (lc in sc)


def get_sku_line_rates(conn: sqlite3.Connection) -> dict[str, dict[str, Any]]:
    """读取全部 SKU × 工艺兼容产线独立节拍（无 aps 依赖，供 aps/aps_closed_loop 共用）。"""
    from backend.app.db.adapter import safe_execute_optional

    lines = {
        str(r["line_code"]): {
            "line_name": str(r["line_name"]),
            "category": str(r["category"] or ""),
            "net_rate": float(r["net_rate"] or 60.0),
            "hours_per_day": float(r["hours_per_day"] or 8.0),
        }
        for r in conn.execute("SELECT line_code, line_name, category, net_rate, hours_per_day FROM production_lines").fetchall()
    }
    skus = [
        dict(r)
        for r in conn.execute("SELECT * FROM skus WHERE status != '停产' ORDER BY sku_id").fetchall()
    ]
    stored: dict[tuple[str, str], dict[str, Any]] = {}
    rate_cur = safe_execute_optional(conn, "SELECT * FROM sku_line_rates")
    if rate_cur is not None:
        for r in rate_cur.fetchall():
            rd = dict(r)
            stored[(str(rd["sku_id"]), str(rd["line_code"]))] = rd

    compat_by_process: dict[str, set[str]] = defaultdict(set)
    compat_by_category: dict[str, set[str]] = defaultdict(set)
    proc_cur = safe_execute_optional(
        conn,
        """
        SELECT plc.process_code, plc.line_code, COALESCE(plc.is_enabled, 1) AS is_enabled,
               COALESCE(p.category, '') AS category
        FROM process_line_compat plc
        LEFT JOIN processes p ON p.process_code = plc.process_code
        """,
    )
    if proc_cur is not None:
        for r in proc_cur.fetchall():
            rd = dict(r)
            if int(rd.get("is_enabled") if rd.get("is_enabled") is not None else 1) == 0:
                continue
            pcode = str(rd.get("process_code") or "").strip()
            lcode = str(rd.get("line_code") or "").strip()
            pcat = str(rd.get("category") or "").strip()
            if pcode and lcode:
                compat_by_process[pcode].add(lcode)
            if pcat and lcode:
                compat_by_category[pcat].add(lcode)

    rates_map: dict[str, dict[str, Any]] = {}
    for s in skus:
        sid = str(s["sku_id"])
        ml = str(s.get("main_line") or "")
        sku_cat = str(s.get("category") or "")
        sku_proc = str(s.get("process_code") or "").strip()

        allowed_lines: set[str] = set()
        if ml and ml in lines:
            allowed_lines.add(ml)
        if sku_proc and sku_proc in compat_by_process:
            allowed_lines.update(lc for lc in compat_by_process[sku_proc] if lc in lines)
        elif sku_cat and sku_cat in compat_by_category:
            allowed_lines.update(lc for lc in compat_by_category[sku_cat] if lc in lines)
        else:
            for lc, linfo in lines.items():
                if _is_category_compatible(sku_cat, linfo["category"]):
                    allowed_lines.add(lc)
        for (st_sid, st_lc), rec in stored.items():
            if st_sid == sid and st_lc in lines:
                if int(rec.get("is_enabled") if rec.get("is_enabled") is not None else 1) != 0:
                    allowed_lines.add(st_lc)

        for lc in sorted(allowed_lines):
            linfo = lines[lc]
            rec = stored.get((sid, lc))
            if rec is not None and int(rec.get("is_enabled") if rec.get("is_enabled") is not None else 1) == 0:
                continue
            is_primary = (lc == ml) or bool(rec and int(rec.get("is_primary") or 0) == 1)
            if rec:
                net_rate = round(float(rec["net_rate"] or linfo["net_rate"]), 2)
                eff_factor = round(float(rec["eff_factor"] or 1.0), 3)
            else:
                eff_factor = 1.0 if is_primary else 0.90
                net_rate = round(linfo["net_rate"] * eff_factor, 2)
            rates_map[f"{sid}@{lc}"] = {
                "sku_id": sid,
                "sku_name": str(s["sku_name"]),
                "line_code": lc,
                "line_name": linfo["line_name"],
                "net_rate": net_rate,
                "eff_factor": eff_factor,
                "is_primary": is_primary,
                "is_enabled": True,
                "daily_capacity_cases": round(net_rate * linfo["hours_per_day"], 0),
                "is_custom": rec is not None,
            }
    return rates_map
