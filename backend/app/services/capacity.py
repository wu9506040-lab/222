"""V8/V10 标准工时产能引擎：以「工艺路线 × SKU/产线节拍」作为唯一物理产能硬通货。

核心原则：
1. 顶层产能不再用产线固定箱/h「均值折箱」：需求按 SKU 完整工艺路线的每一道工序
   （前道/后道，可跨线）分别折算标准工时并归集到对应产线/工序；
2. 全公司/多产线聚合时按产线与 SKU 各自工艺路线独立计算有限产能后再求和，
   杜绝拿最差单线负荷倒数等比压缩全公司产能造成的缺口放大失真；
3. 需求、计划产出、有效产能、瓶颈结构性缺口严格闭合：
   planned_output_cases = Σ min(sku_qty, sku_eq_cap)
   bottleneck_gap_cases = demand_qty - planned_output_cases（= Σ max(0, sku_qty - sku_eq_cap)）
"""

from __future__ import annotations

import re
import sqlite3
from collections import defaultdict
from datetime import date
from typing import Any

def _natural_line_key(val: Any) -> tuple[int, str]:
    s = str(val or "").strip()
    return (int(re.sub(r"\D", "", s) or 9999), s)

def _parse_iso_date(raw: str) -> date | None:
    s = str(raw or "").strip()[:10]
    if len(s) != 10:
        return None
    try:
        return date.fromisoformat(s)
    except ValueError:
        return None

def _load_prebuild_policy(conn: sqlite3.Connection) -> tuple[int, bool]:
    """从统一共享策略读取旺季提前备货窗口（周）与效期管控开关。"""
    try:
        from backend.app.services import planning_policy

        pol = planning_policy.get_shared_policy(conn)["policy"]
        pb_weeks = max(0, int(pol.get("peak_prebuild_weeks", 6)))
        shelf_ctrl = bool(pol.get("enable_shelf_life_control", True))
        return pb_weeks, shelf_ctrl
    except Exception as exc:
        _LOG.warning("_load_prebuild_policy failed, falling back to default peak_prebuild_weeks=6: %s", exc)
        return 6, True

def _load_alt_line_policy(conn: sqlite3.Connection) -> tuple[bool, bool]:
    """从统一共享策略读取同工艺跨线负载均衡与跨厂分流开关。"""
    try:
        from backend.app.services import planning_policy

        pol = planning_policy.get_shared_policy(conn)["policy"]
        return (
            bool(pol.get("enable_alt_line_balancing", True)),
            bool(pol.get("allow_cross_factory_balancing", False)),
        )
    except Exception:
        return True, False

def _warehouse_free_headroom(conn: sqlite3.Connection, factory: str = "all") -> float:
    """计算成品仓剩余可用库容（箱），按工厂库存占比可加分配；无仓数据时返回 inf。"""
    try:
        cap_row = conn.execute("SELECT COALESCE(SUM(capacity_cases), 0) AS cap, COUNT(*) AS cnt FROM warehouses WHERE COALESCE(is_active, 1) = 1").fetchone()
        total_cap = float(cap_row["cap"] or 0.0) if (cap_row and int(cap_row["cnt"] or 0) > 0) else 0.0
        if total_cap <= 0:
            return float("inf")
        used_row = conn.execute("SELECT COALESCE(SUM(ws.on_hand), 0) AS oh FROM warehouse_sku_stock ws JOIN warehouses w ON w.warehouse_code = ws.warehouse_code WHERE COALESCE(w.is_active, 1) = 1").fetchone()
        used = float(used_row["oh"] or 0.0) if used_row else 0.0
        free_all, fac_n = max(0.0, total_cap - used), (factory or "all").strip().upper()
        if fac_n not in ("", "ALL") and used > 0:
            fac_row = conn.execute("SELECT COALESCE(SUM(ws.on_hand), 0.0) AS oh FROM warehouse_sku_stock ws JOIN warehouses w ON w.warehouse_code = ws.warehouse_code JOIN skus s ON s.sku_id = ws.sku_id JOIN production_lines pl ON pl.line_code = s.main_line WHERE COALESCE(w.is_active, 1) = 1 AND UPPER(pl.factory_code) = ?", (fac_n,)).fetchone()
            return round(free_all * (float(fac_row["oh"] or 0.0) if fac_row else 0.0) / used, 1)
        return round(free_all, 1)
    except Exception as exc:
        _LOG.error("_warehouse_free_headroom query failed (unverified headroom): %s", exc)
        return float("inf")

def load_capacity_base(conn: sqlite3.Connection, *, factory: str | None = None) -> dict[str, Any]:
    """读取产线/周历/SKU 主数据与 SKU×产线节拍，按需合成完整工艺路线（不写库）。"""
    fac = factory or "all"
    scoped_rows = sorted(
        conn.execute(
            "SELECT * FROM production_lines WHERE COALESCE(status, '启用') != '停用' AND (? = 'all' OR factory_code = ?)",
            (fac, fac),
        ).fetchall(),
        key=lambda r: _natural_line_key(r["line_code"]),
    )
    lines = {str(r["line_code"]): dict(r) for r in scoped_rows}
    all_rows = sorted(
        conn.execute("SELECT * FROM production_lines WHERE COALESCE(status, '启用') != '停用'").fetchall(),
        key=lambda r: _natural_line_key(r["line_code"]),
    )
    all_lines = {str(r["line_code"]): dict(r) for r in all_rows}
    skus = {
        str(r["sku_id"]): dict(r)
        for r in conn.execute(
            "SELECT sku_id, sku_name, category, main_line, factory_code, status, unit, shelf_life_days FROM skus WHERE (? = 'all' OR factory_code = ?)",
            (fac, fac),
        ).fetchall()
    }
    from backend.app.services import rate_resolver

    rate_ctx = rate_resolver.load_effective_rates(conn, factory="all", include_disabled=False)
    rates: dict[tuple[str, str], dict[str, Any]] = {}
    for r in conn.execute("SELECT * FROM sku_line_rates").fetchall():
        rd = dict(r)
        sid_k, lc_k = str(rd["sku_id"]), str(rd["line_code"])
        entry = (rate_ctx.get("by_pair") or {}).get((sid_k, lc_k))
        if entry is not None:
            rd["net_rate"] = entry["effective_rate"]
        rates[(sid_k, lc_k)] = rd

    routes: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in conn.execute("SELECT * FROM routing_operations ORDER BY sku_id, op_seq").fetchall():
        routes[str(r["sku_id"])].append(dict(r))

    # 为尚未配置工艺路线的在售 SKU 合成单工序默认路线（企业可在配置中心覆盖为主备产线/多工序）
    for sid, sku in skus.items():
        status = str(sku.get("status") or "")
        if status in ("停产", "半成品"):
            continue
        ops = routes.get(sid) or []
        if ops:
            continue
        primary = next(((lc, rec) for (s, lc), rec in rates.items() if s == sid and int(rec.get("is_primary") or 0) == 1), None)
        lc = primary[0] if primary else str(sku.get("main_line") or (next(iter(lines.keys())) if lines else ""))
        if lc not in all_lines:
            lc = next(iter(lines.keys())) if lines else lc
        rate = rate_resolver.resolve_rate(
            rate_ctx,
            sid,
            lc,
            fallback_line_rate=float((all_lines.get(lc) or {}).get("net_rate") or 60.0),
        )
        routes[sid] = [
            {
                "sku_id": sid,
                "op_seq": 1,
                "op_name": "主工序（默认）",
                "process_code": str(sku.get("primary_process_code") or ""),
                "line_code": lc,
                "std_rate": round(max(1.0, rate), 2),
                "wait_after_hours": 0.0,
                "max_wait_hours": 0.0,
                "station_count": 1,
                "aux_resource": "",
                "crew_count": 0,
                "mold_count": 0,
                "is_primary": 1,
            }
        ]
    # 为每条路线补齐三层联动有效 rate
    for sid, ops in routes.items():
        for op in ops:
            lc = str(op.get("line_code") or "")
            pair_entry = (rate_ctx.get("by_pair") or {}).get((sid, lc))
            if str(op.get("op_name") or "") == "主工序（默认）" and pair_entry is not None:
                rate = float(pair_entry["effective_rate"])
            else:
                rate = float(op.get("std_rate") or 0.0)
                if rate <= 0 and pair_entry is not None:
                    rate = float(pair_entry["effective_rate"])
                if rate <= 0:
                    rate = rate_resolver.resolve_rate(
                        rate_ctx,
                        sid,
                        lc,
                        fallback_line_rate=float((all_lines.get(lc) or {}).get("net_rate") or 60.0),
                    )
            op["_rate"] = max(1.0, rate)
            op["line_code"] = lc

    return {
        "lines": lines,
        "all_lines": all_lines,
        "skus": skus,
        "routes": routes,
        "rates": rates,
        "alt_lines_by_sku": rate_ctx.get("by_sku") or {},
        "rate_ctx": rate_ctx,
        "factory": fac,
    }


def _calendar_map(conn: sqlite3.Connection, weeks: set[str]) -> dict[tuple[str, str], dict[str, Any]]:
    out: dict[tuple[str, str], dict[str, Any]] = {}
    if not weeks:
        return out
    rows = conn.execute(
        f"SELECT * FROM line_weekly_calendar WHERE week_start IN ({','.join(['?'] * len(weeks))})",
        tuple(sorted(weeks)),
    ).fetchall()
    for r in rows:
        out[(str(r["line_code"]), str(r["week_start"])[:10])] = dict(r)
    return out


def _line_design_hours(avail_h: float, eff_ratio: float) -> float:
    return 0.0 if avail_h <= 0 else avail_h / max(0.5, min(1.0, float(eff_ratio or 0.95)))


def _read_cny_clamped_hours(rec: dict[str, Any], linfo: dict[str, Any], h_day: float) -> float:
    avail = float(rec.get("available_hours") or 0.0)
    awd, bwd = rec.get("actual_workdays"), rec.get("base_workdays")
    if awd is not None and bwd is not None and float(bwd or 0.0) > 0 and 0.0 <= float(awd) < float(bwd):
        return min(avail, float(awd) * float(linfo.get("hours_per_day") or rec.get("hours_per_day") or 12.0))
    return avail


def compute_capacity(
    conn: sqlite3.Connection,
    demands: list[dict[str, Any]],
    *,
    factory: str | None = None,
    allowed_skus: set[str] | None = None,
    base: dict[str, Any] | None = None,
    availability_override: dict[tuple[str, str], tuple[float, float]] | None = None,
    prebuild_weeks: int | None = None,
    enable_prebuild: bool | None = None,
    warehouse_headroom_cases: float | None = None,
    enable_alt_line_balancing: bool | None = None,
    allow_cross_factory_balancing: bool | None = None,
) -> dict[str, Any]:
    """按 SKU 完整工艺路线折算标准工时并按产线独立计算有限产能后再求和，支持跨周真实提前备库与同工艺跨线负载均衡。

    demands 每行须含 sku_id, week_start, qty（箱）。
    availability_override: {(period_key, line_code): (available_hours, design_hours)}，用于月度/自定义周期聚合。
    """
    b = base or load_capacity_base(conn, factory=factory)
    lines = b["lines"]
    all_lines = b["all_lines"]
    skus = b["skus"]
    routes = b["routes"]
    alt_lines_by_sku = b.get("alt_lines_by_sku") or {}
    fac = b["factory"]

    pol_pb_weeks, enable_shelf_life_ctrl = _load_prebuild_policy(conn)
    pol_alt_en, pol_cross_fac = _load_alt_line_policy(conn)
    eff_alt_enabled = pol_alt_en if enable_alt_line_balancing is None else bool(enable_alt_line_balancing)
    eff_cross_fac = pol_cross_fac if allow_cross_factory_balancing is None else bool(allow_cross_factory_balancing)
    if enable_prebuild is False or availability_override is not None:
        eff_pb_weeks = 0
    elif prebuild_weeks is not None:
        eff_pb_weeks = max(0, int(prebuild_weeks))
    else:
        eff_pb_weeks = pol_pb_weeks

    by_week_sku: dict[str, dict[str, float]] = defaultdict(lambda: defaultdict(float))
    weeks: set[str] = set()
    for row in demands or []:
        sid = str(row.get("sku_id") or "")
        ws = str(row.get("week_start") or "")[:10]
        qty = float(row.get("qty") or 0.0)
        if not sid or not ws:
            continue
        if allowed_skus is not None and sid not in allowed_skus:
            continue
        if sid not in skus:
            continue
        weeks.add(ws)
        if qty > 0:
            by_week_sku[ws][sid] += qty
    cal = _calendar_map(conn, weeks)

    # 每线每周产能：优先读取企业周历有效工时（available_hours），缺失时使用产线标准周工时
    def _line_hours(lc: str, ws: str) -> tuple[float, float]:
        if availability_override is not None and (ws, lc) in availability_override:
            ov = availability_override[(ws, lc)]
            return round(max(0.0, float(ov[0])), 2), round(max(float(ov[1]), float(ov[0]), 0.0), 2)
        rec = cal.get((lc, ws))
        linfo = lines.get(lc) or all_lines.get(lc) or {}
        h_day = float(linfo.get("hours_per_day") or 8.0)
        if rec is not None:
            avail = _read_cny_clamped_hours(rec, linfo, h_day)
            eff = float(rec.get("eff_ratio") if rec.get("eff_ratio") is not None else linfo.get("eff_ratio") or 0.95)
            if avail <= 0 and bool(rec.get("is_off")):
                return 0.0, 0.0
        else:
            wk_days = float(linfo.get("workdays_per_wk") or 6)
            avail = h_day * wk_days
            eff = float(linfo.get("eff_ratio") or 0.95)
        design = _line_design_hours(avail, eff)
        return round(max(0.0, avail), 2), round(max(design, avail), 2)

    sorted_weeks = sorted(weeks)
    week_out: dict[str, dict[str, Any]] = {}
    avail_h_map: dict[str, dict[str, float]] = defaultdict(dict)
    design_h_map: dict[str, dict[str, float]] = defaultdict(dict)
    spare_h_map: dict[str, dict[str, float]] = defaultdict(dict)
    base_req_h_map: dict[str, dict[str, float]] = defaultdict(dict)
    agg_demand_qty = 0.0
    agg_demand_hours = 0.0
    agg_factory_avail_hours = 0.0
    agg_weeks = 0

    for ws in sorted_weeks:
        sku_qty = by_week_sku.get(ws, {})
        total_qty = round(sum(sku_qty.values()), 1)
        req_hours_by_line: dict[str, float] = defaultdict(float)
        line_mix_qty: dict[str, float] = defaultdict(float)
        line_ops: dict[str, set[str]] = defaultdict(set)
        sku_lines_map: dict[str, list[str]] = defaultdict(list)

        for sid, qty in sku_qty.items():
            if qty <= 0:
                continue
            for op in routes.get(sid, []):
                lc = str(op.get("line_code") or "")
                if lc not in lines and fac != "all":
                    if lc not in all_lines:
                        continue
                rate = float(op.get("_rate") or 60.0)
                hrs = qty / max(1.0, rate)
                req_hours_by_line[lc] += hrs
                line_mix_qty[lc] += qty
                line_ops[lc].add(f"{sid}#{op.get('op_seq')}")
                if lc not in sku_lines_map[sid]:
                    sku_lines_map[sid].append(lc)

        total_hours = round(sum(req_hours_by_line.values()), 2)
        mix_rate = round(total_qty / total_hours, 3) if total_hours > 0 and total_qty > 0 else 0.0

        line_rows: list[dict[str, Any]] = []
        line_ratio_map: dict[str, float] = {}
        line_design_ratio_map: dict[str, float] = {}
        worst_ratio: float | None = None
        worst_line = ""
        worst_load = 0.0
        available_sum = 0.0
        factory_avail_sum = 0.0

        candidate_lines = sorted(
            set(lines.keys()) | set(req_hours_by_line.keys()),
            key=_natural_line_key,
        )
        for lc in candidate_lines:
            av, ds = _line_hours(lc, ws)
            avail_h_map[ws][lc] = av
            design_h_map[ws][lc] = ds
            if lc in lines:
                factory_avail_sum += av
            req_h = req_hours_by_line.get(lc, 0.0)
            base_req_h_map[ws][lc] = req_h
            spare_h_map[ws][lc] = max(0.0, av - req_h)
            if req_h <= 0:
                continue
            available_sum += av
            ratio = (av / req_h) if av > 0 else 0.0
            d_ratio = (ds / req_h) if ds > 0 else 0.0
            line_ratio_map[lc] = ratio
            line_design_ratio_map[lc] = max(ratio, d_ratio)
            load_pct = round((req_h / av) * 100.0, 1) if av > 0 else 999.0
            l_qty = line_mix_qty.get(lc, 0.0)
            l_eq_cases = round(l_qty * ratio, 1)
            l_planned_cases = round(min(l_qty, l_eq_cases), 1)
            l_gap_cases = round(max(0.0, l_qty - l_planned_cases), 1)
            used_h = round(min(av, req_h), 2)
            line_rows.append(
                {
                    "line_code": lc,
                    "line_name": str((lines.get(lc) or all_lines.get(lc) or {}).get("line_name") or lc),
                    "required_hours": round(req_h, 2),
                    "used_hours": used_h,
                    "prebuild_hours": 0.0,
                    "prebuild_cases": 0.0,
                    "total_hours_with_prebuild": round(req_h, 2),
                    "spare_hours": round(max(0.0, av - req_h), 2),
                    "available_hours": round(av, 2),
                    "design_hours": round(ds, 2),
                    "load_pct_before_prebuild": load_pct,
                    "load_pct": load_pct,
                    "equivalent_cases": l_eq_cases,
                    "planned_cases": l_planned_cases,
                    "gap_cases": l_gap_cases,
                    "mix_qty": round(l_qty, 1),
                    "op_count": len(line_ops.get(lc, set())),
                }
            )
            if worst_ratio is None or ratio < worst_ratio or (abs(ratio - worst_ratio) < 1e-9 and load_pct > worst_load):
                worst_ratio = ratio
                worst_line = lc
                worst_load = load_pct

        # V10 独立产线/SKU 有限产能求和：每个 SKU 仅受其自身工艺路线产线的产能约束，再汇总全厂
        sku_eq_cap_sum = 0.0
        sku_des_cap_sum = 0.0
        sku_planned_sum = 0.0
        sku_gap_sum = 0.0
        sku_cap_detail: dict[str, dict[str, float]] = {}

        for sid, qty in sku_qty.items():
            if qty <= 0:
                continue
            s_lines = [lc for lc in sku_lines_map.get(sid, []) if lc in line_ratio_map]
            if s_lines:
                s_ratio = min(line_ratio_map[lc] for lc in s_lines)
                s_d_ratio = min(line_design_ratio_map[lc] for lc in s_lines)
            else:
                s_ratio = 1.0
                s_d_ratio = 1.0
            s_eq = qty * max(0.0, s_ratio)
            s_des = max(s_eq, qty * max(0.0, s_d_ratio))
            s_plan = min(qty, s_eq)
            s_gap = max(0.0, qty - s_plan)
            sku_eq_cap_sum += s_eq
            sku_des_cap_sum += s_des
            sku_planned_sum += s_plan
            sku_gap_sum += s_gap
            sku_cap_detail[sid] = {
                "demand_qty": round(qty, 2),
                "effective_capacity_cases": round(s_eq, 2),
                "planned_output_cases": round(s_plan, 2),
                "bottleneck_gap_cases": round(s_gap, 2),
                "prebuild_in_qty": 0.0,
                "prebuild_use_qty": 0.0,
                "effective_supply_qty": round(s_plan, 2),
                "net_gap_after_prebuild": round(s_gap, 2),
            }

        if not line_rows or worst_ratio is None:
            bottleneck_ratio = 1.0 if total_qty <= 0 else 0.0
            worst_line = ""
            worst_load = 0.0
            eq_cap_cases = 0.0
            design_cases = 0.0
            planned_cases = round(total_qty, 1) if total_qty <= 0 else 0.0
            gap_cases = round(max(0.0, total_qty - planned_cases), 1)
        else:
            bottleneck_ratio = max(0.0, worst_ratio)
            eq_cap_cases = round(sku_eq_cap_sum, 1)
            design_cases = round(max(eq_cap_cases, sku_des_cap_sum), 1)
            planned_cases = round(min(total_qty, sku_planned_sum), 1)
            gap_cases = round(max(0.0, total_qty - planned_cases), 1)

        weighted_load = round((total_hours / available_sum) * 100.0, 1) if available_sum > 0 else 0.0
        base_used_hours = round(sum(float(lr["used_hours"]) for lr in line_rows), 2)
        week_out[ws] = {
            "week": ws,
            "demand_qty": total_qty,
            "demand_hours": total_hours,
            "used_hours": base_used_hours,
            "available_hours": round(available_sum, 2),
            "factory_available_hours": round(factory_avail_sum, 2),
            "effective_capacity_cases": eq_cap_cases,
            "design_capacity_cases": design_cases,
            "planned_output_cases": planned_cases,
            "planned_output_qty": planned_cases,
            "bottleneck_gap_cases": gap_cases,
            "bottleneck_ratio": round(bottleneck_ratio, 4),
            "bottleneck_line": worst_line,
            "bottleneck_line_name": str((lines.get(worst_line) or all_lines.get(worst_line) or {}).get("line_name") or worst_line),
            "bottleneck_load_pct": round(worst_load, 1),
            "load_pct_before_prebuild": round(worst_load, 1),
            "load_pct": round(worst_load, 1),
            "weighted_load_pct": weighted_load,
            "mix_cases_per_hour": mix_rate,
            "prebuild_in_qty": 0.0,
            "prebuild_in_hours": 0.0,
            "prebuild_use_qty": 0.0,
            "prebuild_buffer_qty": 0.0,
            "effective_supply_qty": planned_cases,
            "net_gap_after_prebuild": gap_cases,
            "prebuild_details": [],
            "alt_line_resolved_qty": 0.0,
            "alt_line_hours": 0.0,
            "alt_line_details": [],
            "net_gap_after_balance": gap_cases,
            "effective_supply_after_balance": planned_cases,
            "lines": line_rows,
            "sku_demand": {k: round(v, 1) for k, v in sku_qty.items()},
            "sku_cap_detail": sku_cap_detail,
        }
        agg_demand_qty += total_qty
        agg_demand_hours += total_hours
        agg_factory_avail_hours += available_sum
        agg_weeks += 1

    # WP-11 真实跨周提前备库（Pre-build）：
    # 当未来峰值周 W+k 需求超出有效产能时，向前追溯 W+k-1 .. W+k-peak_prebuild_weeks 的兼容产线空闲工时，
    # 在严守成品仓容余量与 SKU 效期红线（提前期 <= 1/3 保质期）的前提下，将可行备库量真实前移至前期空闲周。
    wh_headroom = (
        max(0.0, float(warehouse_headroom_cases))
        if warehouse_headroom_cases is not None
        else _warehouse_free_headroom(conn, factory=factory)
    )
    week_dates = [_parse_iso_date(ws) for ws in sorted_weeks]
    can_prebuild = eff_pb_weeks > 0 and len(sorted_weeks) >= 2 and all(d is not None for d in week_dates)
    all_prebuild_details: list[dict[str, Any]] = []
    buffer_held: list[float] = [0.0 for _ in sorted_weeks]

    if can_prebuild:
        prebuild_in_qty: dict[str, float] = defaultdict(float)
        prebuild_in_hours: dict[str, float] = defaultdict(float)
        prebuild_use_qty: dict[str, float] = defaultdict(float)
        prebuild_in_line_hours: dict[str, dict[str, float]] = defaultdict(lambda: defaultdict(float))
        prebuild_in_line_cases: dict[str, dict[str, float]] = defaultdict(lambda: defaultdict(float))
        prebuild_in_sku: dict[str, dict[str, float]] = defaultdict(lambda: defaultdict(float))
        prebuild_use_sku: dict[str, dict[str, float]] = defaultdict(lambda: defaultdict(float))
        week_prebuild_details: dict[str, list[dict[str, Any]]] = defaultdict(list)

        for k in range(1, len(sorted_weeks)):
            ws_k = sorted_weeks[k]
            dt_k = week_dates[k]
            assert dt_k is not None
            sku_detail_k = week_out[ws_k]["sku_cap_detail"]
            gap_skus = [
                (sid, float(det.get("bottleneck_gap_cases") or 0.0))
                for sid, det in sku_detail_k.items()
                if float(det.get("bottleneck_gap_cases") or 0.0) > 1e-4
            ]
            # 优先缓解缺口最大的 SKU（确定性排序）
            gap_skus.sort(key=lambda item: (-item[1], item[0]))

            for sid, raw_gap in gap_skus:
                rem_gap = raw_gap
                sku_ops = [
                    op for op in (routes.get(sid) or [])
                    if str(op.get("line_code") or "") in lines or str(op.get("line_code") or "") in all_lines
                ]
                if not sku_ops:
                    continue
                shelf_life_days = float((skus.get(sid) or {}).get("shelf_life_days") or 180.0)
                if shelf_life_days <= 0:
                    shelf_life_days = 180.0
                # 效期硬约束：提前备库前置天数不得超过保质期的 1/3（保障旺季出货仍剩 >= 2/3 效期）
                max_lead_days = (shelf_life_days / 3.0) if enable_shelf_life_ctrl else float("inf")

                # 按产线汇总该 SKU 每箱所需标准工时（兼容同产线多道工序，如前道+后道共用 L2）
                hrs_per_case_by_line: dict[str, float] = defaultdict(float)
                for op in sku_ops:
                    lc = str(op.get("line_code") or "")
                    rate = max(1.0, float(op.get("_rate") or 60.0))
                    hrs_per_case_by_line[lc] += 1.0 / rate

                for j in range(k - 1, max(-1, k - eff_pb_weeks - 1), -1):
                    if rem_gap <= 1e-4:
                        break
                    ws_j = sorted_weeks[j]
                    dt_j = week_dates[j]
                    assert dt_j is not None
                    lead_days = (dt_k - dt_j).days
                    if lead_days <= 0 or lead_days > eff_pb_weeks * 7:
                        continue
                    if lead_days > max_lead_days + 1e-6:
                        continue

                    # 兼容产线（SKU 完整工艺路线所有工序）在前期周 ws_j 的剩余空闲产能上限
                    max_q_lines = float("inf")
                    for lc, h_per_case in hrs_per_case_by_line.items():
                        if h_per_case <= 0:
                            continue
                        if lc not in spare_h_map[ws_j]:
                            av_j, ds_j = _line_hours(lc, ws_j)
                            avail_h_map[ws_j][lc] = av_j
                            design_h_map[ws_j][lc] = ds_j
                            base_req_h_map[ws_j][lc] = 0.0
                            spare_h_map[ws_j][lc] = av_j
                        max_q_lines = min(max_q_lines, max(0.0, spare_h_map[ws_j][lc]) / h_per_case)

                    if max_q_lines <= 1e-4:
                        continue

                    # 成品仓容硬约束：备库在 j .. k-1 各周均占用仓库余量，取最小剩余仓容
                    if wh_headroom < float("inf"):
                        max_q_wh = min(max(0.0, wh_headroom - buffer_held[m]) for m in range(j, k))
                    else:
                        max_q_wh = float("inf")

                    alloc_q = min(rem_gap, max_q_lines, max_q_wh)
                    if alloc_q <= 1e-4:
                        continue

                    alloc_hrs = 0.0
                    used_lines: list[str] = []
                    for lc, h_per_case in hrs_per_case_by_line.items():
                        h = alloc_q * h_per_case
                        spare_h_map[ws_j][lc] = max(0.0, spare_h_map[ws_j][lc] - h)
                        prebuild_in_line_hours[ws_j][lc] += h
                        prebuild_in_line_cases[ws_j][lc] += alloc_q
                        alloc_hrs += h
                        if lc not in used_lines:
                            used_lines.append(lc)

                    prebuild_in_qty[ws_j] += alloc_q
                    prebuild_in_hours[ws_j] += alloc_hrs
                    prebuild_use_qty[ws_k] += alloc_q
                    prebuild_in_sku[ws_j][sid] += alloc_q
                    prebuild_use_sku[ws_k][sid] += alloc_q
                    for m in range(j, k):
                        buffer_held[m] += alloc_q
                    rem_gap -= alloc_q

                    rec = {
                        "sku_id": sid,
                        "from_week": ws_j,
                        "to_week": ws_k,
                        "qty": round(alloc_q, 1),
                        "hours": round(alloc_hrs, 2),
                        "lines": used_lines,
                        "lead_weeks": k - j,
                        "lead_days": lead_days,
                        "shelf_life_days": int(round(shelf_life_days)),
                    }
                    all_prebuild_details.append(rec)
                    week_prebuild_details[ws_j].append(rec)
                    week_prebuild_details[ws_k].append(rec)

        # 将真实 Pre-build 工时与数量回写各周及产线明细（保持 planned_output_cases + bottleneck_gap_cases == demand_qty 闭合）
        for idx, ws in enumerate(sorted_weeks):
            w = week_out[ws]
            pb_in = round(prebuild_in_qty.get(ws, 0.0), 1)
            pb_in_h = round(prebuild_in_hours.get(ws, 0.0), 2)
            pb_use = round(prebuild_use_qty.get(ws, 0.0), 1)
            pb_buf = round(buffer_held[idx], 1)

            line_map = {str(lr["line_code"]): lr for lr in w["lines"]}
            extra_avail_h = 0.0
            for lc, pb_h in prebuild_in_line_hours.get(ws, {}).items():
                if pb_h <= 1e-6:
                    continue
                pb_q = prebuild_in_line_cases[ws].get(lc, 0.0)
                if lc not in line_map:
                    av_l = avail_h_map[ws].get(lc, 0.0)
                    ds_l = design_h_map[ws].get(lc, av_l)
                    extra_avail_h += av_l
                    line_map[lc] = {
                        "line_code": lc,
                        "line_name": str((lines.get(lc) or all_lines.get(lc) or {}).get("line_name") or lc),
                        "required_hours": 0.0,
                        "used_hours": 0.0,
                        "prebuild_hours": 0.0,
                        "prebuild_cases": 0.0,
                        "total_hours_with_prebuild": 0.0,
                        "spare_hours": round(av_l, 2),
                        "available_hours": round(av_l, 2),
                        "design_hours": round(ds_l, 2),
                        "load_pct_before_prebuild": 0.0,
                        "load_pct": 0.0,
                        "equivalent_cases": 0.0,
                        "planned_cases": 0.0,
                        "gap_cases": 0.0,
                        "mix_qty": 0.0,
                        "op_count": 0,
                    }
                lr = line_map[lc]
                av_l = float(lr["available_hours"])
                base_req_h = float(lr["required_hours"])
                total_h = base_req_h + pb_h
                used_h = min(av_l, base_req_h) + pb_h if av_l > 0 else total_h
                if av_l > 0:
                    used_h = min(av_l, used_h)
                lr["prebuild_hours"] = round(pb_h, 2)
                lr["prebuild_cases"] = round(pb_q, 1)
                lr["used_hours"] = round(used_h, 2)
                lr["total_hours_with_prebuild"] = round(total_h, 2)
                lr["spare_hours"] = round(max(0.0, av_l - total_h), 2)
                if av_l > 0:
                    lr["load_pct"] = round((total_h / av_l) * 100.0, 1)

            w["lines"] = sorted(line_map.values(), key=lambda lr: _natural_line_key(lr["line_code"]))
            if extra_avail_h > 0:
                w["available_hours"] = round(float(w["available_hours"]) + extra_avail_h, 2)
                agg_factory_avail_hours += extra_avail_h

            # 同步更新周度已用工时、总产出（含提前备库）、综合负荷与有效供给
            w["used_hours"] = round(sum(float(lr["used_hours"]) for lr in w["lines"]), 2)
            if w["lines"]:
                peak_lr = max(w["lines"], key=lambda lr: (float(lr["load_pct"]), -_natural_line_key(lr["line_code"])[0]))
                w["load_pct"] = round(float(peak_lr["load_pct"]), 1)
                w["bottleneck_load_pct"] = round(float(peak_lr["load_pct"]), 1)
                if not w["bottleneck_line"]:
                    w["bottleneck_line"] = str(peak_lr["line_code"])
                    w["bottleneck_line_name"] = str(peak_lr["line_name"])
            if float(w["available_hours"]) > 0:
                w["weighted_load_pct"] = round(
                    ((float(w["demand_hours"]) + pb_in_h) / float(w["available_hours"])) * 100.0, 1
                )

            base_plan = float(w["planned_output_cases"])
            eff_supply = round(min(float(w["demand_qty"]), base_plan + pb_use), 1)
            net_gap = round(max(0.0, float(w["demand_qty"]) - eff_supply), 1)
            w["prebuild_in_qty"] = pb_in
            w["prebuild_in_hours"] = pb_in_h
            w["prebuild_use_qty"] = pb_use
            w["prebuild_buffer_qty"] = pb_buf
            w["planned_output_qty"] = round(base_plan + pb_in, 1)
            w["effective_supply_qty"] = eff_supply
            w["net_gap_after_prebuild"] = net_gap
            w["prebuild_details"] = week_prebuild_details.get(ws, [])

            for sid, det in w["sku_cap_detail"].items():
                s_pb_in = round(prebuild_in_sku[ws].get(sid, 0.0), 2)
                s_pb_use = round(prebuild_use_sku[ws].get(sid, 0.0), 2)
                s_eff_sup = round(min(float(det["demand_qty"]), float(det["planned_output_cases"]) + s_pb_use), 2)
                det["prebuild_in_qty"] = s_pb_in
                det["prebuild_use_qty"] = s_pb_use
                det["effective_supply_qty"] = s_eff_sup
                det["net_gap_after_prebuild"] = round(max(0.0, float(det["demand_qty"]) - s_eff_sup), 2)

    # Pillar 1 Waterfall Layer 2：同工艺兼容产线负载均衡（Alternative Routing Load Balancing）
    # 严守 WP-11 不变量：保留 bottleneck_gap_cases 与 net_gap_after_prebuild 原语义，新增 alt_line_resolved_qty 与 net_gap_after_balance。
    all_alt_transfers: list[dict[str, Any]] = []
    if eff_alt_enabled and alt_lines_by_sku:
        for ws in sorted_weeks:
            w = week_out[ws]
            sku_detail_w = w["sku_cap_detail"]
            gap_skus_w = [
                (sid, float(det.get("net_gap_after_prebuild") if det.get("net_gap_after_prebuild") is not None else det.get("bottleneck_gap_cases") or 0.0))
                for sid, det in sku_detail_w.items()
            ]
            gap_skus_w = [(sid, g) for sid, g in gap_skus_w if g > 1e-4]
            gap_skus_w.sort(key=lambda item: (-item[1], item[0]))

            week_transfers: list[dict[str, Any]] = []
            line_map = {str(lr["line_code"]): lr for lr in w["lines"]}
            alt_in_hours_by_line: dict[str, float] = defaultdict(float)
            alt_in_cases_by_line: dict[str, float] = defaultdict(float)
            week_alt_qty = 0.0
            week_alt_hrs = 0.0

            for sid, rem_gap in gap_skus_w:
                sku_info = skus.get(sid) or {}
                sku_fac = str(sku_info.get("factory_code") or "")
                ops = routes.get(sid) or []
                primary_lc = str(ops[0].get("line_code") or "") if ops else str(sku_info.get("main_line") or "")
                # 仅对单工序（默认主线）且存在兼容备线的 SKU 进行同工艺跨线分流
                if len(ops) > 1:
                    sku_detail_w[sid]["alt_line_resolved_qty"] = 0.0
                    sku_detail_w[sid]["net_gap_after_balance"] = round(rem_gap, 2)
                    continue
                from backend.app.services import rate_resolver as _rr_cap
                eff_op = ops[0] if (ops and ops[0].get("process_code")) else {"process_code": str(sku_info.get("primary_process_code") or ""), "line_code": primary_lc}
                cands_raw = _rr_cap.resolve_operation_candidates(conn, sid, eff_op, factory=("all" if eff_cross_fac else (sku_fac or "all")), rate_ctx=None) if eff_op.get("process_code") else (alt_lines_by_sku.get(sid) or [])
                candidates = [
                    c for c in cands_raw
                    if str(c.get("line_code") or "") != primary_lc
                    and str(c.get("line_code") or "") in lines
                    and (eff_cross_fac or not sku_fac or str(c.get("factory_code") or "") == sku_fac)
                ]
                candidates.sort(
                    key=lambda c: (
                        0 if (sku_fac and str(c.get("factory_code") or "") == sku_fac) else 1,
                        int(c.get("priority") or 99),
                        -float(c.get("effective_rate") or 0.0),
                        str(c.get("line_code") or ""),
                    )
                )
                sku_alt_q = 0.0
                for cand in candidates:
                    if rem_gap <= 1e-4:
                        break
                    alt_lc = str(cand.get("line_code") or "")
                    if alt_lc not in spare_h_map[ws]:
                        av_a, ds_a = _line_hours(alt_lc, ws)
                        avail_h_map[ws][alt_lc] = av_a
                        design_h_map[ws][alt_lc] = ds_a
                        base_req_h_map[ws][alt_lc] = 0.0
                        spare_h_map[ws][alt_lc] = av_a
                    spare_h = max(0.0, float(spare_h_map[ws].get(alt_lc, 0.0)))
                    if spare_h <= 1e-4:
                        continue
                    alt_rate = max(1.0, float(cand.get("effective_rate") or 60.0))
                    xfer_q = min(rem_gap, spare_h * alt_rate)
                    if xfer_q <= 1e-4:
                        continue
                    xfer_h = xfer_q / alt_rate
                    spare_h_map[ws][alt_lc] = max(0.0, spare_h - xfer_h)
                    alt_in_hours_by_line[alt_lc] += xfer_h
                    alt_in_cases_by_line[alt_lc] += xfer_q
                    rem_gap -= xfer_q
                    sku_alt_q += xfer_q
                    week_alt_qty += xfer_q
                    week_alt_hrs += xfer_h
                    xfer_rec = {
                        "week": ws,
                        "sku_id": sid,
                        "from_line": primary_lc,
                        "to_line": alt_lc,
                        "to_line_name": str(cand.get("line_name") or (lines.get(alt_lc) or {}).get("line_name") or alt_lc),
                        "process_code": str(cand.get("process_code") or ""),
                        "qty": round(xfer_q, 1),
                        "hours": round(xfer_h, 2),
                        "target_rate": round(alt_rate, 2),
                        "same_factory": bool(sku_fac and str(cand.get("factory_code") or "") == sku_fac),
                    }
                    week_transfers.append(xfer_rec)
                    all_alt_transfers.append(xfer_rec)

                sku_detail_w[sid]["alt_line_resolved_qty"] = round(sku_alt_q, 2)
                sku_detail_w[sid]["net_gap_after_balance"] = round(max(0.0, rem_gap), 2)

            for sid, det in sku_detail_w.items():
                if "alt_line_resolved_qty" not in det:
                    det["alt_line_resolved_qty"] = 0.0
                    det["net_gap_after_balance"] = round(
                        float(det.get("net_gap_after_prebuild") if det.get("net_gap_after_prebuild") is not None else det.get("bottleneck_gap_cases") or 0.0),
                        2,
                    )

            for lc, x_h in alt_in_hours_by_line.items():
                if x_h <= 1e-6:
                    continue
                x_q = alt_in_cases_by_line[lc]
                if lc not in line_map:
                    av_l = avail_h_map[ws].get(lc, 0.0)
                    ds_l = design_h_map[ws].get(lc, av_l)
                    line_map[lc] = {
                        "line_code": lc,
                        "line_name": str((lines.get(lc) or all_lines.get(lc) or {}).get("line_name") or lc),
                        "required_hours": 0.0,
                        "used_hours": 0.0,
                        "prebuild_hours": 0.0,
                        "prebuild_cases": 0.0,
                        "total_hours_with_prebuild": 0.0,
                        "spare_hours": round(av_l, 2),
                        "available_hours": round(av_l, 2),
                        "design_hours": round(ds_l, 2),
                        "load_pct_before_prebuild": 0.0,
                        "load_pct": 0.0,
                        "equivalent_cases": 0.0,
                        "planned_cases": 0.0,
                        "gap_cases": 0.0,
                        "mix_qty": 0.0,
                        "op_count": 0,
                    }
                lr = line_map[lc]
                av_l = float(lr["available_hours"] or 0.0)
                new_used = min(av_l, float(lr["used_hours"] or 0.0) + x_h) if av_l > 0 else float(lr["used_hours"] or 0.0) + x_h
                lr["alt_in_hours"] = round(x_h, 2)
                lr["alt_in_cases"] = round(x_q, 1)
                lr["used_hours"] = round(new_used, 2)
                lr["spare_hours"] = round(max(0.0, float(spare_h_map[ws].get(lc, 0.0))), 2)
                lr["load_pct_after_balance"] = round((new_used / av_l) * 100.0, 1) if av_l > 0 else 0.0

            w["lines"] = sorted(line_map.values(), key=lambda lr: _natural_line_key(lr["line_code"]))
            w["alt_line_resolved_qty"] = round(week_alt_qty, 1)
            w["alt_line_hours"] = round(week_alt_hrs, 2)
            w["alt_line_details"] = week_transfers
            base_net_gap = float(w.get("net_gap_after_prebuild") if w.get("net_gap_after_prebuild") is not None else w.get("bottleneck_gap_cases") or 0.0)
            w["net_gap_after_balance"] = round(max(0.0, base_net_gap - week_alt_qty), 1)
            w["effective_supply_after_balance"] = round(
                min(float(w["demand_qty"]), float(w.get("effective_supply_qty") or w["planned_output_cases"]) + week_alt_qty),
                1,
            )
    else:
        for w in week_out.values():
            w["alt_line_resolved_qty"] = 0.0
            w["alt_line_hours"] = 0.0
            w["alt_line_details"] = []
            w["net_gap_after_balance"] = round(
                float(w.get("net_gap_after_prebuild") if w.get("net_gap_after_prebuild") is not None else w.get("bottleneck_gap_cases") or 0.0),
                1,
            )
            w["effective_supply_after_balance"] = round(float(w.get("effective_supply_qty") or w["planned_output_cases"]), 1)

    agg_hours = sum(v["demand_hours"] for v in week_out.values())
    agg_weighted = round((agg_hours / agg_factory_avail_hours) * 100.0, 1) if agg_factory_avail_hours > 0 else 0.0
    total_pb_qty = round(sum(float(v.get("prebuild_in_qty") or 0.0) for v in week_out.values()), 1)
    total_pb_hrs = round(sum(float(v.get("prebuild_in_hours") or 0.0) for v in week_out.values()), 2)
    raw_total_gap = round(sum(float(v.get("bottleneck_gap_cases") or 0.0) for v in week_out.values()), 1)
    net_total_gap = round(sum(float(v.get("net_gap_after_prebuild") or 0.0) for v in week_out.values()), 1)
    total_alt_qty = round(sum(float(v.get("alt_line_resolved_qty") or 0.0) for v in week_out.values()), 1)
    total_alt_hrs = round(sum(float(v.get("alt_line_hours") or 0.0) for v in week_out.values()), 2)
    net_bal_gap = round(sum(float(v.get("net_gap_after_balance") or 0.0) for v in week_out.values()), 1)

    grouped_pairs: dict[tuple[str, str, str], dict[str, Any]] = {}
    for rec in all_alt_transfers:
        gk = (str(rec["from_line"]), str(rec["to_line"]), str(rec["process_code"]))
        if gk not in grouped_pairs:
            grouped_pairs[gk] = {
                "from_line": gk[0],
                "to_line": gk[1],
                "to_line_name": str(rec["to_line_name"]),
                "process_code": gk[2],
                "same_factory": bool(rec["same_factory"]),
                "total_qty": 0.0,
                "total_hours": 0.0,
                "skus": set(),
            }
        grouped_pairs[gk]["total_qty"] += float(rec["qty"])
        grouped_pairs[gk]["total_hours"] += float(rec["hours"])
        grouped_pairs[gk]["skus"].add(str(rec["sku_id"]))
    top_transfers = sorted(
        [
            {
                "from_line": v["from_line"],
                "to_line": v["to_line"],
                "to_line_name": v["to_line_name"],
                "process_code": v["process_code"],
                "same_factory": v["same_factory"],
                "total_qty": round(v["total_qty"], 1),
                "total_hours": round(v["total_hours"], 2),
                "sku_count": len(v["skus"]),
            }
            for v in grouped_pairs.values()
        ],
        key=lambda x: -x["total_qty"],
    )
    return {
        "weeks": week_out,
        "aggregate": {
            "weeks": agg_weeks,
            "demand_qty": round(agg_demand_qty, 1),
            "demand_hours": round(agg_demand_hours, 2),
            "weighted_load_pct": agg_weighted,
            "prebuild_total_qty": total_pb_qty,
            "prebuild_total_hours": total_pb_hrs,
            "raw_bottleneck_gap_qty": raw_total_gap,
            "net_gap_after_prebuild": net_total_gap,
            "alt_line_resolved_qty": total_alt_qty,
            "alt_line_total_hours": total_alt_hrs,
            "net_gap_after_balance": net_bal_gap,
        },
        "prebuild_summary": {
            "enabled": can_prebuild,
            "prebuild_weeks": eff_pb_weeks,
            "shelf_life_control_enabled": enable_shelf_life_ctrl,
            "warehouse_headroom_cases": None if wh_headroom == float("inf") else round(wh_headroom, 1),
            "total_prebuild_qty": total_pb_qty,
            "total_prebuild_hours": total_pb_hrs,
            "peak_buffer_qty": round(max(buffer_held) if buffer_held else 0.0, 1),
            "raw_total_gap": raw_total_gap,
            "net_gap_after_prebuild": net_total_gap,
            "details": all_prebuild_details,
        },
        "balance_summary": {
            "enabled": eff_alt_enabled,
            "allow_cross_factory": eff_cross_fac,
            "total_raw_gap": raw_total_gap,
            "total_prebuild_resolved": round(max(0.0, raw_total_gap - net_total_gap), 1),
            "total_alt_line_resolved": total_alt_qty,
            "total_alt_line_hours": total_alt_hrs,
            "net_gap_after_balance": net_bal_gap,
            "top_transfers": top_transfers,
        },
        "base": b,
    }


def capacity_closure_check(week_row: dict[str, Any], tol: float = 0.15) -> bool:
    """闭合校验纯函数：需求 = 计划产出 + 瓶颈结构性缺口，且有效产能 >= 计划产出。"""
    d = float(week_row.get("demand_qty") or 0.0)
    planned = float(week_row.get("planned_output_cases") or 0.0)
    gap = float(week_row.get("bottleneck_gap_cases") or 0.0)
    eff = float(week_row.get("effective_capacity_cases") or 0.0)
    design = float(week_row.get("design_capacity_cases") or 0.0)
    if abs((planned + gap) - d) > tol:
        return False
    if planned > eff + tol and d > eff + tol:
        return False
    if design + tol < eff:
        return False
    return True


def category_capacity_gaps(
    conn: sqlite3.Connection,
    demands: list[dict[str, Any]],
    *,
    factory: str | None = None,
    base: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """按品类汇总标准工时引擎的等效产能与结构性缺口（与全公司周度缺口 100% 严格加总闭合）。"""
    b = base or load_capacity_base(conn, factory=factory)
    full_snap = compute_capacity(conn, demands, factory=factory, base=b)
    full_weeks = full_snap["weeks"]
    cats = sorted({str(s.get("category") or "其他") for s in b["skus"].values()})
    sku_to_cat = {sid: str(s.get("category") or "其他") for sid, s in b["skus"].items()}
    routes = b["routes"]

    rows: list[dict[str, Any]] = []
    for cat in cats:
        cat_dem_qty = 0.0
        cat_dem_hours = 0.0
        cat_eff_cap = 0.0
        cat_gap = 0.0
        cat_pb_use = 0.0
        cat_net_gap = 0.0
        cat_peak_load = 0.0
        cat_bn_line = ""
        for ws, wrow in full_weeks.items():
            line_load_map = {str(lr["line_code"]): float(lr.get("load_pct") or 0.0) for lr in (wrow.get("lines") or [])}
            for sid, detail in (wrow.get("sku_cap_detail") or {}).items():
                if sku_to_cat.get(sid) != cat:
                    continue
                q = float(detail.get("demand_qty") or 0.0)
                cat_dem_qty += q
                cat_eff_cap += float(detail.get("effective_capacity_cases") or 0.0)
                cat_gap += float(detail.get("bottleneck_gap_cases") or 0.0)
                cat_pb_use += float(detail.get("prebuild_use_qty") or 0.0)
                cat_net_gap += float(detail.get("net_gap_after_prebuild") if detail.get("net_gap_after_prebuild") is not None else detail.get("bottleneck_gap_cases") or 0.0)
                for op in routes.get(sid, []):
                    lc = str(op.get("line_code") or "")
                    rate = float(op.get("_rate") or 60.0)
                    cat_dem_hours += q / max(1.0, rate)
                    lp = line_load_map.get(lc, 0.0)
                    if lp > cat_peak_load:
                        cat_peak_load = lp
                        cat_bn_line = lc
        rows.append(
            {
                "category": cat,
                "demand_qty": round(cat_dem_qty, 1),
                "demand_hours": round(cat_dem_hours, 1),
                "effective_capacity_cases": round(cat_eff_cap, 1),
                "bottleneck_gap_cases": round(cat_gap, 1),
                "prebuild_use_cases": round(cat_pb_use, 1),
                "net_gap_after_prebuild": round(cat_net_gap, 1),
                "peak_load_pct": round(cat_peak_load, 1),
                "bottleneck_line": cat_bn_line,
            }
        )
    total_gap = round(sum(float(v.get("bottleneck_gap_cases") or 0.0) for v in full_weeks.values()), 1)
    total_net_gap = round(sum(float(v.get("net_gap_after_prebuild") or 0.0) for v in full_weeks.values()), 1)
    return {"categories": rows, "capacity_gap_units": total_gap, "net_gap_after_prebuild": total_net_gap}
