"""FJSP 多对多工序路由网络、多层 BOM 展开与工作中心（工艺池）汇总模块。

纯只读计算模块：
- ZERO SQL writes（仅读取 processes / process_line_compat / routing_operations / sku_line_rates /
  bom_stage_precedence / bom_items / production_lines / skus）
- ZERO food_factory_seed 导入
- ZERO 静默 except ...: pass（统一通过 _LOG.debug 记录）

输出：
- work_centers: 按工艺聚合的工作中心（多条兼容产线 + 共用该工艺的多个 SKU）
- sku_process_matrix: 多对多 SKU ↔ 工艺 ↔ 主/替代产线覆盖矩阵
- order_networks: 订单/SKU 级多层 BOM 上下游 + 真实时间轴对齐的 FJSP 工序条与转移批搭接
- pegging_links / mo_network_map: 跨产线上下游关联连线与工单高亮邻接表
"""

from __future__ import annotations

import logging
import sqlite3
from collections import defaultdict
from typing import Any

_LOG = logging.getLogger(__name__)


def _safe_rows(conn: sqlite3.Connection, sql: str, params: tuple[Any, ...] = ()) -> list[dict[str, Any]]:
    try:
        return [dict(r) for r in conn.execute(sql, params).fetchall()]
    except sqlite3.OperationalError as exc:
        _LOG.debug("fjsp_network query skipped (%s): %s", sql[:48], exc)
        return []


def _fmt_axis_clock(axis_hour: float, hpd: float) -> str:
    safe_hpd = max(1.0, hpd)
    safe_h = max(0.0, float(axis_hour))
    day_idx = int(safe_h // safe_hpd)
    in_day = safe_h - day_idx * safe_hpd
    clock_h = 8.0 + in_day
    total_min = int(round(clock_h * 60.0))
    extra_d, rem_m = divmod(total_min, 24 * 60)
    hh, mm = divmod(rem_m, 60)
    prefix = f"D{day_idx + 1} " if extra_d == 0 else f"D{day_idx + 1 + extra_d} "
    return f"{prefix}{hh:02d}:{mm:02d}"


def _empty_network(horizon_days: int = 14, hpd: float = 12.0) -> dict[str, Any]:
    return {
        "summary": {
            "work_center_count": 0,
            "multi_op_sku_count": 0,
            "multi_level_bom_sku_count": 0,
            "shared_process_sku_count": 0,
            "total_pegging_links": 0,
            "total_op_bars": 0,
            "horizon_days": horizon_days,
            "hours_per_day": hpd,
        },
        "work_centers": [],
        "sku_process_matrix": [],
        "order_networks": [],
        "divergent_groups": [],
        "convergent_groups": [],
        "pegging_links": [],
        "mo_network_map": {},
    }


def build_fjsp_routing_network(
    conn: sqlite3.Connection,
    plan: dict[str, Any],
    day_labels: list[tuple[str, str]],
    factory: str = "all",
) -> dict[str, Any]:
    items = plan.get("items") or []
    line_summary = plan.get("line_summary") or []
    horizon_days = max(1, len(day_labels))
    hpd = max(8.0, float((items[0].get("axis_hours_per_day") if items else None) or 12.0))
    total_axis_h = horizon_days * hpd

    procs = _safe_rows(
        conn,
        "SELECT process_code, process_name, COALESCE(category, '') AS category, COALESCE(default_rate, 60.0) AS default_rate FROM processes ORDER BY process_code",
    )
    proc_by_code = {str(p["process_code"]): p for p in procs}

    plc_rows = _safe_rows(
        conn,
        "SELECT process_code, line_code, COALESCE(priority, 1) AS priority, COALESCE(eff_factor, 1.0) AS eff_factor, COALESCE(is_enabled, 1) AS is_enabled FROM process_line_compat WHERE COALESCE(is_enabled, 1) = 1 ORDER BY process_code, priority, line_code",
    )
    lines_rows = _safe_rows(
        conn,
        "SELECT line_code, line_name, COALESCE(factory_code, '') AS factory_code, COALESCE(category, '') AS category, COALESCE(hours_per_day, 12.0) AS hours_per_day, COALESCE(net_rate, 60.0) AS net_rate FROM production_lines ORDER BY line_code",
    )
    line_by_code = {str(l["line_code"]): l for l in lines_rows}
    if factory and factory != "all":
        visible_lines = {lc for lc, l in line_by_code.items() if str(l.get("factory_code")) == factory}
        if not visible_lines:
            visible_lines = {str(l.get("line_code")) for l in line_summary if l.get("line_code")}
    else:
        visible_lines = set(line_by_code.keys())

    line_sum_by_code = {str(ls["line_code"]): ls for ls in line_summary if ls.get("line_code")}

    sku_rows = _safe_rows(conn, "SELECT sku_id, sku_name, COALESCE(category, '') AS category FROM skus")
    sku_by_id = {str(s["sku_id"]): s for s in sku_rows}

    rate_rows = _safe_rows(
        conn,
        "SELECT sku_id, line_code, COALESCE(net_rate, 60.0) AS net_rate, COALESCE(eff_factor, 1.0) AS eff_factor, COALESCE(is_primary, 0) AS is_primary, COALESCE(process_code, '') AS process_code FROM sku_line_rates WHERE COALESCE(is_enabled, 1) = 1 ORDER BY sku_id, is_primary DESC, line_code",
    )
    rates_by_sku: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in rate_rows:
        rates_by_sku[str(r["sku_id"])].append(r)

    routing_rows = _safe_rows(
        conn,
        """
        SELECT sku_id, op_seq, op_name, COALESCE(line_code, '') AS line_code,
               COALESCE(std_rate, 60.0) AS std_rate, COALESCE(wait_after_hours, 0.0) AS wait_after_hours,
               COALESCE(max_wait_hours, 0.0) AS max_wait_hours, COALESCE(process_code, '') AS process_code,
               COALESCE(aux_resource, '') AS aux_resource, COALESCE(notes, '') AS notes
        FROM routing_operations
        ORDER BY sku_id, op_seq
        """,
    )
    routing_by_sku: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in routing_rows:
        op_name = str(r.get("op_name") or "")
        notes = str(r.get("notes") or "")
        if "标准工序" in op_name or "默认工艺路线" in notes:
            continue
        routing_by_sku[str(r["sku_id"])].append(r)

    prec_rows = _safe_rows(
        conn,
        """
        SELECT fg_sku_id, semi_sku_id, COALESCE(min_lag_hours, 0.0) AS min_lag_hours,
               COALESCE(max_lag_hours, 0.0) AS max_lag_hours, COALESCE(stage_note, '') AS stage_note,
               COALESCE(transfer_batch_ratio, 0.0) AS transfer_batch_ratio
        FROM bom_stage_precedence
        ORDER BY fg_sku_id, semi_sku_id
        """,
    )
    prec_by_fg: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for pr in prec_rows:
        prec_by_fg[str(pr["fg_sku_id"])].append(pr)

    bom_rows = _safe_rows(
        conn,
        """
        SELECT bi.sku_id, bi.material_id, COALESCE(bi.material_name, mi.material_name, bi.material_id) AS material_name,
               COALESCE(bi.unit, 'kg') AS unit, COALESCE(bi.usage_per_unit, 0.0) AS usage_per_unit,
               COALESCE(bi.scrap_rate, 0.0) AS scrap_rate, COALESCE(bi.child_type, '原料') AS child_type,
               COALESCE(bi.stage_name, '') AS stage_name, COALESCE(mi.on_hand, 0.0) AS on_hand,
               COALESCE(mi.in_transit, 0.0) AS in_transit, COALESCE(mi.eta_date, '') AS eta_date
        FROM bom_items bi
        LEFT JOIN material_inventory mi ON mi.material_id = bi.material_id
        ORDER BY bi.sku_id, bi.id
        """,
    )
    bom_by_sku: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for br in bom_rows:
        bom_by_sku[str(br["sku_id"])].append(br)

    # Index process -> compatible lines from process_line_compat
    compat_lines_by_proc: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for pl in plc_rows:
        pc = str(pl["process_code"])
        lc = str(pl["line_code"])
        if lc not in visible_lines:
            continue
        compat_lines_by_proc[pc].append(pl)

    # Index items by SKU
    items_by_sku: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for it in items:
        items_by_sku[str(it.get("sku_id") or "")].append(it)

    def _alt_lines_for(sku_id: str, proc_code: str, assigned_lc: str) -> list[dict[str, Any]]:
        out_map: dict[str, dict[str, Any]] = {}
        for pl in compat_lines_by_proc.get(proc_code, []):
            lc = str(pl["line_code"])
            l_info = line_by_code.get(lc, {})
            out_map[lc] = {
                "line_code": lc,
                "line_name": str(l_info.get("line_name") or lc),
                "eff_factor": round(float(pl.get("eff_factor") or 1.0), 3),
                "net_rate": round(float(l_info.get("net_rate") or 60.0) * float(pl.get("eff_factor") or 1.0), 1),
                "is_primary": int(pl.get("priority") or 1) == 1,
            }
        for sr in rates_by_sku.get(sku_id, []):
            lc = str(sr["line_code"])
            if lc not in visible_lines:
                continue
            l_info = line_by_code.get(lc, {})
            out_map[lc] = {
                "line_code": lc,
                "line_name": str(l_info.get("line_name") or lc),
                "eff_factor": round(float(sr.get("eff_factor") or 1.0), 3),
                "net_rate": round(float(sr.get("net_rate") or 60.0), 1),
                "is_primary": bool(sr.get("is_primary")),
            }
        res = list(out_map.values())
        res.sort(key=lambda x: (0 if x["line_code"] == assigned_lc else 1, 0 if x["is_primary"] else 1, x["line_code"]))
        return res

    # Fallback process inference by line code
    primary_proc_by_line: dict[str, str] = {}
    for pc, pls in compat_lines_by_proc.items():
        for pl in pls:
            lc = str(pl["line_code"])
            if int(pl.get("priority") or 99) == 1 and lc not in primary_proc_by_line:
                primary_proc_by_line[lc] = pc
    for pc, pls in compat_lines_by_proc.items():
        for pl in pls:
            primary_proc_by_line.setdefault(str(pl["line_code"]), pc)

    def _resolve_proc_code(sku_id: str, op_proc: str, line_code: str) -> str:
        if op_proc and op_proc in proc_by_code:
            return op_proc
        for sr in rates_by_sku.get(sku_id, []):
            if str(sr["line_code"]) == line_code and sr.get("process_code") and str(sr["process_code"]) in proc_by_code:
                return str(sr["process_code"])
        if line_code in primary_proc_by_line:
            return primary_proc_by_line[line_code]
        return op_proc or f"PROC-{line_code}"

    # Build Order / BOM / Routing Networks + Pegging Links + Work Center SKU usage
    order_networks: list[dict[str, Any]] = []
    pegging_links: list[dict[str, Any]] = []
    mo_neighbors: dict[str, set[str]] = defaultdict(set)
    wc_sku_agg: dict[str, dict[str, dict[str, Any]]] = defaultdict(dict)
    total_op_bars = 0
    sku_process_matrix: list[dict[str, Any]] = []

    def _add_link(
        from_mo: str,
        from_sku: str,
        from_line: str,
        from_end: float,
        to_mo: str,
        to_sku: str,
        to_line: str,
        to_start: float,
        link_type: str,
        min_lag: float,
        tb_ratio: float,
        label: str,
    ) -> None:
        pegging_links.append({
            "id": f"{link_type}:{from_mo}->{to_mo}:{len(pegging_links)}",
            "from_mo_id": from_mo,
            "from_sku_id": from_sku,
            "from_line": from_line,
            "from_end_hour": round(from_end, 2),
            "to_mo_id": to_mo,
            "to_sku_id": to_sku,
            "to_line": to_line,
            "to_start_hour": round(to_start, 2),
            "link_type": link_type,
            "min_lag_hours": round(min_lag, 2),
            "transfer_batch_ratio": round(tb_ratio, 3),
            "label": label,
        })
        if from_mo and to_mo and from_mo != to_mo:
            mo_neighbors[from_mo].add(to_mo)
            mo_neighbors[to_mo].add(from_mo)

    for sku_id, sku_items in items_by_sku.items():
        if not sku_id:
            continue
        sku_meta = sku_by_id.get(sku_id, {})
        sku_name = str(sku_meta.get("sku_name") or (sku_items[0].get("sku_name") if sku_items else sku_id))
        category = str(sku_meta.get("category") or (sku_items[0].get("category") if sku_items else ""))
        db_ops = routing_by_sku.get(sku_id, [])
        fg_precs = prec_by_fg.get(sku_id, [])
        has_multi_op = len(db_ops) >= 2
        has_multi_level = len(fg_precs) > 0

        # Resolve upstream BOM semi-finished dependencies
        bom_upstream: list[dict[str, Any]] = []
        for pr in fg_precs:
            semi_id = str(pr["semi_sku_id"])
            semi_meta = sku_by_id.get(semi_id, {})
            semi_name = str(semi_meta.get("sku_name") or semi_id)
            semi_mos_raw = sorted(
                [x for x in items_by_sku.get(semi_id, []) if x.get("axis_start_hour") is not None],
                key=lambda x: float(x.get("axis_start_hour") or 0.0),
            )
            upstream_mos = []
            for sm in semi_mos_raw:
                s_st = float(sm.get("axis_start_hour") or 0.0)
                s_dur = max(0.5, float(sm.get("duration_hours") or sm.get("plan_hours") or 1.0))
                s_ed = min(total_axis_h, s_st + s_dur)
                s_lc = str(sm.get("line_code") or "")
                upstream_mos.append({
                    "mo_id": str(sm.get("mo_id") or ""),
                    "line_code": s_lc,
                    "line_name": str((line_by_code.get(s_lc) or {}).get("line_name") or s_lc),
                    "start_date": str(sm.get("start_date") or ""),
                    "end_date": str(sm.get("end_date") or sm.get("start_date") or ""),
                    "axis_start_hour": round(s_st, 2),
                    "axis_end_hour": round(s_ed, 2),
                    "duration_hours": round(s_dur, 2),
                    "plan_qty": round(float(sm.get("plan_qty") or 0.0), 1),
                    "status": str(sm.get("status") or ""),
                })
            bom_upstream.append({
                "semi_sku_id": semi_id,
                "semi_sku_name": semi_name,
                "min_lag_hours": round(float(pr.get("min_lag_hours") or 0.0), 2),
                "max_lag_hours": round(float(pr.get("max_lag_hours") or 0.0), 2),
                "transfer_batch_ratio": round(float(pr.get("transfer_batch_ratio") or 0.0), 3),
                "stage_note": str(pr.get("stage_note") or ""),
                "upstream_mos": upstream_mos,
            })

        total_qty = round(sum(float(x.get("plan_qty") or 0.0) for x in sku_items), 1)
        total_hours = round(sum(float(x.get("plan_hours") or 0.0) for x in sku_items), 2)
        real_order_qty = round(sum(float((x.get("pegging") or {}).get("order_qty_sum") or 0.0) for x in sku_items), 1)
        forecast_qty = round(max(0.0, total_qty - real_order_qty), 1)

        # BOM leaf materials
        bom_materials: list[dict[str, Any]] = []
        for br in bom_by_sku.get(sku_id, []):
            usage = float(br.get("usage_per_unit") or 0.0)
            scrap = float(br.get("scrap_rate") or 0.0)
            need = round(total_qty * usage * (1.0 + max(0.0, scrap)), 2)
            on_hand = round(float(br.get("on_hand") or 0.0), 2)
            bom_materials.append({
                "material_id": str(br["material_id"]),
                "material_name": str(br["material_name"]),
                "unit": str(br["unit"]),
                "usage_per_unit": round(usage, 4),
                "total_need": need,
                "on_hand": on_hand,
                "in_transit": round(float(br.get("in_transit") or 0.0), 2),
                "gap_qty": round(max(0.0, need - on_hand), 2),
                "stage_name": str(br.get("stage_name") or ""),
                "eta_date": str(br.get("eta_date") or ""),
            })

        mo_chains: list[dict[str, Any]] = []
        lines_used_set: set[str] = set()
        procs_used_set: set[str] = set()
        env_start = total_axis_h
        env_end = 0.0

        sorted_sku_items = sorted(sku_items, key=lambda x: (float(x.get("axis_start_hour") or 9999.0), str(x.get("mo_id") or "")))
        default_tb = float(fg_precs[0].get("transfer_batch_ratio") or 0.0) if fg_precs else 0.0

        # Group same-SKU sibling MOs into mo_neighbors
        if len(sorted_sku_items) > 1:
            mo_ids_same = [str(x.get("mo_id") or "") for x in sorted_sku_items if x.get("mo_id")]
            for m1 in mo_ids_same:
                for m2 in mo_ids_same:
                    if m1 != m2:
                        mo_neighbors[m1].add(m2)

        for it in sorted_sku_items:
            mo_id = str(it.get("mo_id") or "")
            lc = str(it.get("line_code") or "")
            qty = float(it.get("plan_qty") or 0.0)
            mo_dur = max(0.5, float(it.get("duration_hours") or it.get("plan_hours") or 1.0))
            if it.get("axis_start_hour") is None:
                continue
            mo_st = max(0.0, float(it.get("axis_start_hour") or 0.0))
            mo_ed = min(total_axis_h, mo_st + mo_dur)
            mo_tb = default_tb if default_tb > 0 else float(it.get("overlap_ratio") or 0.0)
            operations: list[dict[str, Any]] = []

            if has_multi_op:
                # Compute real durations from routing_operations std_rate
                op_specs: list[tuple[dict[str, Any], float, float, str, str]] = []
                for op in db_ops:
                    op_lc = str(op.get("line_code") or lc)
                    op_pc = _resolve_proc_code(sku_id, str(op.get("process_code") or ""), op_lc)
                    op_rate = max(1.0, float(op.get("std_rate") or 60.0))
                    op_dur = round(min(total_axis_h * 0.45, max(0.5, qty / op_rate)), 2)
                    op_wait = round(max(0.0, float(op.get("wait_after_hours") or 0.0)), 2)
                    op_specs.append((op, op_dur, op_wait, op_lc, op_pc))

                # Anchor the operation matching mo.line_code (or final op) to mo_st
                anchor_idx = len(op_specs) - 1
                for i_op, (_, _, _, op_lc, _) in enumerate(op_specs):
                    if op_lc == lc:
                        anchor_idx = i_op
                        break
                pre_offset = sum(op_specs[k][1] * (1.0 - max(0.0, min(0.75, mo_tb))) + op_specs[k][2] for k in range(anchor_idx))
                cur_st = max(0.0, mo_st - pre_offset)
                prev_st = 0.0
                prev_ed = 0.0
                prev_wait = 0.0
                prev_dur = 0.0
                for idx_op, (op, op_dur, op_wait, op_lc, op_pc) in enumerate(op_specs):
                    tb = max(0.0, min(0.75, mo_tb)) if idx_op > 0 else 0.0
                    if idx_op > 0:
                        raw_next_st = prev_st + prev_dur * (1.0 - tb) + prev_wait
                        next_ed = max(raw_next_st + op_dur, prev_ed + prev_wait + min(op_dur, 0.5))
                        next_ed = min(total_axis_h, next_ed)
                        cur_st = max(0.0, next_ed - op_dur)
                        cur_ed = next_ed
                        overlap_h = round(max(0.0, prev_ed - cur_st), 2)
                        prec_type = "SS+转批搭接" if overlap_h > 0.05 else ("FS+静置等待" if prev_wait > 0.05 else "FS顺序接续")
                    else:
                        cur_ed = min(total_axis_h, cur_st + op_dur)
                        cur_st = max(0.0, cur_ed - op_dur)
                        overlap_h = 0.0
                        prec_type = "首道开工"
                    proc_name = str((proc_by_code.get(op_pc) or {}).get("process_name") or op_pc)
                    line_name = str((line_by_code.get(op_lc) or {}).get("line_name") or op_lc)
                    alt_lines = _alt_lines_for(sku_id, op_pc, op_lc)
                    operations.append({
                        "op_seq": int(op.get("op_seq") or (idx_op + 1)),
                        "op_name": str(op.get("op_name") or f"工序{idx_op + 1}"),
                        "process_code": op_pc,
                        "process_name": proc_name,
                        "line_code": op_lc,
                        "line_name": line_name,
                        "alt_lines": alt_lines,
                        "duration_hours": round(cur_ed - cur_st, 2),
                        "wait_after_hours": op_wait,
                        "max_wait_hours": round(float(op.get("max_wait_hours") or 0.0), 2),
                        "axis_start_hour": round(cur_st, 2),
                        "axis_end_hour": round(cur_ed, 2),
                        "start_clock": _fmt_axis_clock(cur_st, hpd),
                        "end_clock": _fmt_axis_clock(cur_ed, hpd),
                        "transfer_batch_ratio": round(tb, 3),
                        "transfer_overlap_hours": overlap_h,
                        "precedence_type": prec_type,
                    })
                    lines_used_set.add(op_lc)
                    procs_used_set.add(op_pc)
                    env_start = min(env_start, cur_st)
                    env_end = max(env_end, min(total_axis_h, cur_ed + op_wait))
                    total_op_bars += 1
                    wc_entry = wc_sku_agg[op_pc].setdefault(sku_id, {
                        "sku_id": sku_id, "sku_name": sku_name, "mo_count": 0,
                        "total_qty": 0.0, "total_hours": 0.0, "lines_used": set(),
                    })
                    wc_entry["mo_count"] += 1
                    wc_entry["total_qty"] += qty
                    wc_entry["total_hours"] += max(0.0, cur_ed - cur_st)
                    wc_entry["lines_used"].add(op_lc)
                    prev_st, prev_ed, prev_wait, prev_dur = cur_st, cur_ed, op_wait, op_dur
            else:
                op0 = db_ops[0] if db_ops else {}
                op_pc = _resolve_proc_code(sku_id, str(op0.get("process_code") or ""), lc)
                proc_name = str((proc_by_code.get(op_pc) or {}).get("process_name") or op_pc)
                line_name = str((line_by_code.get(lc) or {}).get("line_name") or lc)
                op_name = str(op0.get("op_name") or f"{proc_name}（单道）")
                alt_lines = _alt_lines_for(sku_id, op_pc, lc)
                operations.append({
                    "op_seq": int(op0.get("op_seq") or 1),
                    "op_name": op_name,
                    "process_code": op_pc,
                    "process_name": proc_name,
                    "line_code": lc,
                    "line_name": line_name,
                    "alt_lines": alt_lines,
                    "duration_hours": round(mo_ed - mo_st, 2),
                    "wait_after_hours": round(float(op0.get("wait_after_hours") or 0.0), 2),
                    "max_wait_hours": round(float(op0.get("max_wait_hours") or 0.0), 2),
                    "axis_start_hour": round(mo_st, 2),
                    "axis_end_hour": round(mo_ed, 2),
                    "start_clock": _fmt_axis_clock(mo_st, hpd),
                    "end_clock": _fmt_axis_clock(mo_ed, hpd),
                    "transfer_batch_ratio": 0.0,
                    "transfer_overlap_hours": 0.0,
                    "precedence_type": "单道直排",
                })
                lines_used_set.add(lc)
                procs_used_set.add(op_pc)
                env_start = min(env_start, mo_st)
                env_end = max(env_end, mo_ed)
                total_op_bars += 1
                wc_entry = wc_sku_agg[op_pc].setdefault(sku_id, {
                    "sku_id": sku_id, "sku_name": sku_name, "mo_count": 0,
                    "total_qty": 0.0, "total_hours": 0.0, "lines_used": set(),
                })
                wc_entry["mo_count"] += 1
                wc_entry["total_qty"] += qty
                wc_entry["total_hours"] += max(0.0, mo_ed - mo_st)
                wc_entry["lines_used"].add(lc)

            mo_chains.append({
                "mo_id": mo_id,
                "line_code": lc,
                "line_name": str((line_by_code.get(lc) or {}).get("line_name") or lc),
                "plan_qty": round(qty, 1),
                "plan_hours": round(float(it.get("plan_hours") or 0.0), 2),
                "setup_hours": round(float(it.get("setup_hours") or 0.0), 2),
                "start_date": str(it.get("start_date") or ""),
                "end_date": str(it.get("end_date") or it.get("start_date") or ""),
                "due_date": str(it.get("due_date") or ""),
                "on_time": bool(it.get("on_time", True)),
                "status": str(it.get("status") or ""),
                "is_frozen": bool(it.get("is_frozen", False)),
                "overlap_ratio": round(mo_tb, 3),
                "axis_start_hour": round(mo_st, 2),
                "axis_end_hour": round(mo_ed, 2),
                "operations": operations,
            })

            # Add BOM upstream -> this MO pegging links
            for up in bom_upstream:
                for um in up["upstream_mos"]:
                    _add_link(
                        um["mo_id"], up["semi_sku_id"], um["line_code"], um["axis_end_hour"],
                        mo_id, sku_id, lc, operations[0]["axis_start_hour"] if operations else mo_st,
                        "BOM半成品", up["min_lag_hours"], up["transfer_batch_ratio"],
                        f"{up['semi_sku_id']} ({um['line_code']}) → {sku_id} ({lc})",
                    )

        if not mo_chains:
            continue

        order_networks.append({
            "sku_id": sku_id,
            "sku_name": sku_name,
            "category": category,
            "total_qty": total_qty,
            "total_hours": total_hours,
            "mo_count": len(mo_chains),
            "lines_used": sorted(lines_used_set),
            "processes_used": sorted(procs_used_set),
            "has_multi_op": has_multi_op,
            "has_multi_level_bom": has_multi_level,
            "demand_source": str((sorted_sku_items[0].get("pegging") or {}).get("demand_source") or "预测净需求补产"),
            "real_order_qty": real_order_qty,
            "forecast_qty": forecast_qty,
            "envelope_start_hour": round(env_start if env_start < total_axis_h else 0.0, 2),
            "envelope_end_hour": round(env_end, 2),
            "bom_upstream": bom_upstream,
            "bom_materials": bom_materials,
            "mo_chains": mo_chains,
        })

        # SKU x Process Matrix entry
        proc_entries = []
        compat_all_lines: set[str] = set()
        seen_op_keys: set[tuple[str, int]] = set()
        for op in mo_chains[0]["operations"]:
            key = (op["process_code"], op["op_seq"])
            if key in seen_op_keys:
                continue
            seen_op_keys.add(key)
            for al in op["alt_lines"]:
                compat_all_lines.add(al["line_code"])
            proc_entries.append({
                "process_code": op["process_code"],
                "process_name": op["process_name"],
                "op_seq": op["op_seq"],
                "op_name": op["op_name"],
                "primary_line": op["line_code"],
                "alt_lines": op["alt_lines"],
            })
        sku_process_matrix.append({
            "sku_id": sku_id,
            "sku_name": sku_name,
            "category": category,
            "main_line": mo_chains[0]["line_code"],
            "processes": proc_entries,
            "process_count": len({p["process_code"] for p in proc_entries}),
            "compatible_line_count": len(compat_all_lines),
            "has_multi_level_bom": has_multi_level,
        })

    # Sort multi-level BOM & multi-op SKUs first
    order_networks.sort(
        key=lambda x: (
            0 if x["has_multi_level_bom"] else 1,
            0 if x["has_multi_op"] else 1,
            -len(x["lines_used"]),
            -float(x["total_qty"]),
            x["sku_id"],
        )
    )
    sku_process_matrix.sort(
        key=lambda x: (
            0 if x["has_multi_level_bom"] else 1,
            -int(x["process_count"]),
            -int(x["compatible_line_count"]),
            x["sku_id"],
        )
    )

    # Build Work Centers (Process Pools)
    all_pc = sorted(set(proc_by_code.keys()) | set(wc_sku_agg.keys()))
    work_centers: list[dict[str, Any]] = []
    shared_process_sku_ids: set[str] = set()
    for pc in all_pc:
        p_info = proc_by_code.get(pc, {})
        pl_list = compat_lines_by_proc.get(pc, [])
        wc_lines: list[dict[str, Any]] = []
        tot_sched_h = 0.0
        tot_avail_h = 0.0
        tot_jobs = 0
        for pl in pl_list:
            lc = str(pl["line_code"])
            l_info = line_by_code.get(lc, {})
            ls = line_sum_by_code.get(lc, {})
            sh = float(ls.get("scheduled_hours") or 0.0)
            ah = float(ls.get("available_hours") or 0.0)
            jc = int(ls.get("job_count") or 0)
            tot_sched_h += sh
            tot_avail_h += ah
            tot_jobs += jc
            wc_lines.append({
                "line_code": lc,
                "line_name": str(l_info.get("line_name") or lc),
                "priority": int(pl.get("priority") or 1),
                "is_primary": int(pl.get("priority") or 1) == 1,
                "eff_factor": round(float(pl.get("eff_factor") or 1.0), 3),
                "scheduled_hours": round(sh, 1),
                "available_hours": round(ah, 1),
                "load_pct": round(float(ls.get("load_pct") or 0.0), 1),
                "job_count": jc,
            })
        shared_skus = []
        for entry in wc_sku_agg.get(pc, {}).values():
            shared_skus.append({
                "sku_id": entry["sku_id"],
                "sku_name": entry["sku_name"],
                "mo_count": int(entry["mo_count"]),
                "total_qty": round(float(entry["total_qty"]), 1),
                "total_hours": round(float(entry["total_hours"]), 2),
                "lines_used": sorted(entry["lines_used"]),
            })
        shared_skus.sort(key=lambda x: (-float(x["total_hours"]), x["sku_id"]))
        if len(shared_skus) >= 2:
            for s in shared_skus:
                shared_process_sku_ids.add(s["sku_id"])
        if not wc_lines and not shared_skus:
            continue
        avg_load = round((tot_sched_h / tot_avail_h) * 100.0, 1) if tot_avail_h > 0 else 0.0
        work_centers.append({
            "process_code": pc,
            "process_name": str(p_info.get("process_name") or pc),
            "category": str(p_info.get("category") or ""),
            "lines": wc_lines,
            "shared_skus": shared_skus,
            "line_count": len(wc_lines),
            "sku_count": len(shared_skus),
            "total_jobs": tot_jobs,
            "total_hours": round(tot_sched_h, 1),
            "total_available_hours": round(tot_avail_h, 1),
            "avg_load_pct": avg_load,
            "is_bottleneck": avg_load >= 80.0,
        })
    work_centers.sort(key=lambda x: (-float(x["avg_load_pct"]), -int(x["sku_count"]), x["process_code"]))

    # Wave 6: V 型共前道发散组（1 个半成品母料 -> N 个不同口味/包装的成品 SKU）
    div_by_semi: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for pr in prec_rows:
        semi_id = str(pr.get("semi_sku_id") or "")
        fg_id = str(pr.get("fg_sku_id") or "")
        if not semi_id or not fg_id:
            continue
        fg_info = sku_by_id.get(fg_id, {})
        fg_items = items_by_sku.get(fg_id, [])
        fg_lines = sorted({str(it.get("line_code") or "") for it in fg_items if it.get("line_code")})
        div_by_semi[semi_id].append({
            "sku_id": fg_id,
            "sku_name": str(fg_info.get("sku_name") or fg_id),
            "category": str(fg_info.get("category") or ""),
            "main_line": fg_lines[0] if fg_lines else str(fg_info.get("main_line") or ""),
            "lines_used": fg_lines,
            "min_lag_hours": float(pr.get("min_lag_hours") or 0.0),
            "max_lag_hours": float(pr.get("max_lag_hours") or 0.0),
            "transfer_batch_ratio": float(pr.get("transfer_batch_ratio") or 0.0),
            "stage_note": str(pr.get("stage_note") or ""),
            "mo_ids": [str(it.get("mo_id") or "") for it in fg_items if it.get("mo_id")],
            "mo_count": len(fg_items),
        })
    divergent_groups: list[dict[str, Any]] = []
    for semi_id, branches in sorted(div_by_semi.items()):
        if len(branches) < 2:
            continue
        s_info = sku_by_id.get(semi_id, {})
        s_items = items_by_sku.get(semi_id, [])
        divergent_groups.append({
            "semi_sku_id": semi_id,
            "semi_sku_name": str(s_info.get("sku_name") or semi_id),
            "category": str(s_info.get("category") or ""),
            "upstream_line_code": str(s_info.get("main_line") or (s_items[0].get("line_code") if s_items else "")),
            "upstream_mo_ids": [str(it.get("mo_id") or "") for it in s_items if it.get("mo_id")],
            "branch_count": len(branches),
            "downstream_branches": branches,
        })

    # Wave 6: A 型多半成品合流组（N 个上游半成品 -> 1 个总装/礼盒成品 SKU，标识关键路径瓶颈子件）
    conv_by_fg: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for pr in prec_rows:
        semi_id = str(pr.get("semi_sku_id") or "")
        fg_id = str(pr.get("fg_sku_id") or "")
        if not semi_id or not fg_id:
            continue
        s_info = sku_by_id.get(semi_id, {})
        s_items = items_by_sku.get(semi_id, [])
        conv_by_fg[fg_id].append({
            "semi_sku_id": semi_id,
            "semi_sku_name": str(s_info.get("sku_name") or semi_id),
            "main_line": str(s_info.get("main_line") or (s_items[0].get("line_code") if s_items else "")),
            "min_lag_hours": float(pr.get("min_lag_hours") or 0.0),
            "max_lag_hours": float(pr.get("max_lag_hours") or 0.0),
            "transfer_batch_ratio": float(pr.get("transfer_batch_ratio") or 0.0),
            "stage_note": str(pr.get("stage_note") or ""),
            "mo_ids": [str(it.get("mo_id") or "") for it in s_items if it.get("mo_id")],
            "mo_count": len(s_items),
            "is_critical_path": False,
        })
    convergent_groups: list[dict[str, Any]] = []
    for fg_id, up_inputs in sorted(conv_by_fg.items()):
        if len(up_inputs) < 2:
            continue
        crit_idx = max(range(len(up_inputs)), key=lambda i: (float(up_inputs[i]["min_lag_hours"]), int(up_inputs[i]["mo_count"])))
        up_inputs[crit_idx]["is_critical_path"] = True
        fg_info = sku_by_id.get(fg_id, {})
        fg_items = items_by_sku.get(fg_id, [])
        fg_lines = sorted({str(it.get("line_code") or "") for it in fg_items if it.get("line_code")})
        convergent_groups.append({
            "fg_sku_id": fg_id,
            "fg_sku_name": str(fg_info.get("sku_name") or fg_id),
            "category": str(fg_info.get("category") or ""),
            "downstream_line_code": fg_lines[0] if fg_lines else str(fg_info.get("main_line") or ""),
            "downstream_mo_ids": [str(it.get("mo_id") or "") for it in fg_items if it.get("mo_id")],
            "downstream_mo_count": len(fg_items),
            "upstream_count": len(up_inputs),
            "upstream_inputs": up_inputs,
        })

    return {
        "summary": {
            "work_center_count": len(work_centers),
            "multi_op_sku_count": sum(1 for n in order_networks if n["has_multi_op"]),
            "multi_level_bom_sku_count": sum(1 for n in order_networks if n["has_multi_level_bom"]),
            "shared_process_sku_count": len(shared_process_sku_ids),
            "divergent_group_count": len(divergent_groups),
            "convergent_group_count": len(convergent_groups),
            "total_pegging_links": len(pegging_links),
            "total_op_bars": total_op_bars,
            "horizon_days": horizon_days,
            "hours_per_day": hpd,
        },
        "work_centers": work_centers,
        "sku_process_matrix": sku_process_matrix,
        "order_networks": order_networks,
        "divergent_groups": divergent_groups,
        "convergent_groups": convergent_groups,
        "pegging_links": pegging_links,
        "mo_network_map": {k: sorted(v) for k, v in mo_neighbors.items()},
    }


def safe_build_fjsp_routing_network(
    conn: sqlite3.Connection,
    plan: dict[str, Any],
    day_labels: list[tuple[str, str]],
    factory: str = "all",
) -> dict[str, Any]:
    try:
        return build_fjsp_routing_network(conn, plan, day_labels, factory=factory)
    except Exception as exc:
        _LOG.debug("safe_build_fjsp_routing_network fallback: %s", exc)
        return _empty_network(max(1, len(day_labels)), 12.0)
