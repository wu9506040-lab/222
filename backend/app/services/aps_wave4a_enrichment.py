"""Wave 4A APS 排程与网络增强器（M1 同族色 / M2 半成品库存与真V组 / M5 共享CIP排队 / M6 OEE三率分母 / M7 FEFO硬约束 / M14 BOM版本锁定）。"""

from __future__ import annotations

import datetime as dt
import sqlite3
from typing import Any

from backend.app.db.wave4a_seed import (
    ALLERGEN_RANK,
    FAMILY_SPECS,
)


def _family_color(category: str, family_id: str) -> str:
    if category in FAMILY_SPECS:
        return FAMILY_SPECS[category][4]
    for _, spec in FAMILY_SPECS.items():
        if spec[0] == family_id:
            return spec[4]
    return "#64748b"


def enrich_aps_overview_wave4a(conn: sqlite3.Connection, overview: dict[str, Any]) -> dict[str, Any]:
    """在 APS 概览输出上叠加 Wave 4A 真实主数据与约束核算（零侵入现有求解器内核行数棘轮）。"""
    active_plan = overview.get("active_plan")
    if not isinstance(active_plan, dict):
        return overview

    # 1. 加载 SKU 产品族/过敏原/BOM锁定 + 产线 OEE 三率 + FEFO 禁发量
    sku_meta: dict[str, dict[str, Any]] = {}
    for r in conn.execute(
        """
        SELECT sku_id, category, COALESCE(family_id, '') AS family_id,
               COALESCE(family_name, '') AS family_name,
               COALESCE(flavor_attr, '') AS flavor_attr,
               COALESCE(pack_spec, '') AS pack_spec,
               COALESCE(allergen_tag, '无过敏原') AS allergen_tag
        FROM skus
        """
    ).fetchall():
        fid = str(r["family_id"] or "")
        cat = str(r["category"] or "")
        alg = str(r["allergen_tag"] or "无过敏原")
        sku_meta[str(r["sku_id"])] = {
            "family_id": fid,
            "family_name": str(r["family_name"] or fid),
            "family_color": _family_color(cat, fid),
            "flavor_attr": str(r["flavor_attr"] or ""),
            "pack_spec": str(r["pack_spec"] or ""),
            "allergen_tag": alg,
            "allergen_rank": ALLERGEN_RANK.get(alg, 0),
        }

    bom_lock_by_mo = {
        str(r["mo_id"]): str(r["bom_version_locked"] or "V1.0")
        for r in conn.execute("SELECT mo_id, COALESCE(bom_version_locked, 'V1.0') AS bom_version_locked FROM work_orders").fetchall()
    }

    # M7 FEFO hard constraint: count batches per SKU below KA 66.7% remaining shelf life
    _ref_raw = str(overview.get("ref_date") or overview.get("start_date") or "")[:10]
    if not _ref_raw:
        _r = conn.execute("SELECT as_of_date FROM enterprise_config WHERE id = 1").fetchone()
        _ref_raw = str(_r["as_of_date"] or "")[:10] if _r else dt.date.today().isoformat()
    ref_d = dt.date.fromisoformat(_ref_raw)
    min_accept_pct = 66.7
    fefo_blocked_by_sku: dict[str, float] = {}
    fefo_eligible_by_sku: dict[str, float] = {}
    for b in conn.execute(
        "SELECT sku_id, expiry_date, total_shelf_life_days, remaining_qty FROM finished_goods_batches WHERE remaining_qty > 0"
    ).fetchall():
        sid = str(b["sku_id"])
        qty = float(b["remaining_qty"] or 0.0)
        try:
            rem_days = (dt.date.fromisoformat(str(b["expiry_date"])[:10]) - ref_d).days
        except Exception:
            rem_days = 45
        tot_days = max(1, int(b["total_shelf_life_days"] or 90))
        ratio_pct = max(0.0, min(100.0, rem_days / tot_days * 100.0))
        if ratio_pct < min_accept_pct:
            fefo_blocked_by_sku[sid] = round(fefo_blocked_by_sku.get(sid, 0.0) + qty, 1)
        else:
            fefo_eligible_by_sku[sid] = round(fefo_eligible_by_sku.get(sid, 0.0) + qty, 1)

    # 2. Enrich items (M1 family color + M5 allergen descending CIP & shared CIP station queue + M7 FEFO + M14 BOM version)
    items = active_plan.get("items") or []
    cip_events: list[tuple[float, dict[str, Any]]] = []
    prev_by_line: dict[str, dict[str, Any]] = {}
    for it in items:
        sid = str(it.get("sku_id") or "")
        mo_id = str(it.get("mo_id") or "")
        sm = sku_meta.get(sid, {})
        it["family_id"] = sm.get("family_id", "")
        it["family_name"] = sm.get("family_name", "")
        it["family_color"] = sm.get("family_color", "#64748b")
        it["allergen_tag"] = sm.get("allergen_tag", "无过敏原")
        it["allergen_rank"] = sm.get("allergen_rank", 0)
        it["bom_version_locked"] = bom_lock_by_mo.get(mo_id, "V1.0")
        blk_q = fefo_blocked_by_sku.get(sid, 0.0)
        elig_q = fefo_eligible_by_sku.get(sid, 0.0)
        it["fefo_blocked_qty"] = blk_q
        it["fefo_eligible_qty"] = elig_q
        it["fefo_min_accept_pct"] = min_accept_pct

        lc = str(it.get("line_code") or "")
        prev = prev_by_line.get(lc)
        prev_rank = int(prev.get("allergen_rank") or 0) if prev else 0
        cur_rank = int(it.get("allergen_rank") or 0)
        needs_cip = ("CIP" in str(it.get("setup_type") or "")) or (prev is not None and prev_rank > cur_rank)
        if needs_cip and it.get("status") == "已排产":
            start_h = float(it.get("start_hour") or 0.0)
            cip_events.append((start_h, it))
        if it.get("status") == "已排产":
            prev_by_line[lc] = it

    # Simulate shared CIP station (CIP-STATION-1) queueing across lines
    cip_events.sort(key=lambda x: x[0])
    station_free_at = 0.0
    total_cip_queue_h = 0.0
    cip_queue_by_line: dict[str, float] = {}
    cip_windows: list[dict[str, Any]] = []
    for start_h, it in cip_events:
        clean_h = max(0.75, float(it.get("setup_hours") or 1.25))
        req_start = max(0.0, start_h - clean_h)
        queue_wait_h = round(max(0.0, station_free_at - req_start), 2)
        actual_start = round(req_start + queue_wait_h, 2)
        actual_end = round(actual_start + clean_h, 2)
        station_free_at = actual_end
        total_cip_queue_h = round(total_cip_queue_h + queue_wait_h, 2)
        lc = str(it.get("line_code") or "")
        cip_queue_by_line[lc] = round(cip_queue_by_line.get(lc, 0.0) + queue_wait_h, 2)
        win = {
            "station_id": "CIP-STATION-1",
            "line_code": lc,
            "mo_id": str(it.get("mo_id") or ""),
            "start_h": actual_start,
            "end_h": actual_end,
            "clean_h": round(clean_h, 2),
            "queue_wait_h": queue_wait_h,
            "allergen_tag": str(it.get("allergen_tag") or ""),
        }
        it["cip_window"] = win
        it["cip_queue_wait_h"] = queue_wait_h
        cip_windows.append(win)

    # 3. Enrich line_summary with M6 OEE three-rates & load denominator label
    oee_map: dict[str, tuple[float, float, float]] = {}
    for r in conn.execute(
        "SELECT line_code, COALESCE(oee_availability, 0.88) AS a, COALESCE(oee_performance, 0.92) AS p, COALESCE(oee_quality, 0.985) AS q FROM production_lines"
    ).fetchall():
        oee_map[str(r["line_code"])] = (float(r["a"]), float(r["p"]), float(r["q"]))

    for ls in active_plan.get("line_summary") or []:
        lc = str(ls.get("line_code") or "")
        av, pf, ql = oee_map.get(lc, (0.88, 0.92, 0.985))
        oee = round(av * pf * ql, 4)
        nom_h = float(ls.get("available_hours") or 0.0)
        eff_h = round(nom_h * oee, 2)
        sched_h = float(ls.get("scheduled_hours") or 0.0) + cip_queue_by_line.get(lc, 0.0)
        ls["oee_availability"] = round(av, 4)
        ls["oee_performance"] = round(pf, 4)
        ls["oee_quality"] = round(ql, 4)
        ls["oee_pct"] = round(oee * 100.0, 1)
        ls["nominal_available_hours"] = round(nom_h, 2)
        ls["oee_effective_hours"] = eff_h
        ls["oee_load_pct"] = round((sched_h / max(eff_h, 1e-6)) * 100.0, 1)
        ls["cip_queue_hours"] = cip_queue_by_line.get(lc, 0.0)
        ls["load_denominator_label"] = f"分母: OEE折算可用 {eff_h}h (名义{round(nom_h,1)}h×{round(oee*100,1)}%)"

    kpis = active_plan.get("kpis")
    if isinstance(kpis, dict):
        kpis["cip_queue_hours"] = total_cip_queue_h
        kpis["fefo_blocked_total_qty"] = round(sum(fefo_blocked_by_sku.values()), 1)
        kpis["load_denominator_basis"] = "OEE三率折算可用工时(A×P×Q)"
    active_plan["cip_windows"] = cip_windows

    # 4. M2: Enrich FJSP network V-groups with real sfg_inventory & upstream line binding & filter fake V-groups (<2)
    fjsp = overview.get("fjsp_network")
    if isinstance(fjsp, dict):
        sfg_inv = {
            str(r["semi_sku_id"]): dict(r)
            for r in conn.execute("SELECT * FROM sfg_inventory").fetchall()
        }
        sfg_mos_by_sku: dict[str, list[str]] = {}
        for r in conn.execute("SELECT mo_id, sku_id FROM work_orders WHERE COALESCE(order_level, 0) = 1").fetchall():
            sfg_mos_by_sku.setdefault(str(r["sku_id"]), []).append(str(r["mo_id"]))

        clean_div = []
        for g in fjsp.get("divergent_groups") or []:
            seen_fg: set[str] = set()
            dedup_branches = []
            for br in g.get("downstream_branches") or []:
                fid = str(br.get("fg_sku_id") or "")
                if fid and fid not in seen_fg:
                    seen_fg.add(fid)
                    dedup_branches.append(br)
            if len(dedup_branches) < 2:
                continue
            sid = str(g.get("semi_sku_id") or "")
            inv = sfg_inv.get(sid, {})
            g["downstream_branches"] = dedup_branches
            g["branch_count"] = len(dedup_branches)
            if inv.get("upstream_line_code"):
                g["upstream_line_code"] = str(inv["upstream_line_code"])
            g["sfg_on_hand_qty"] = round(float(inv.get("on_hand_qty") or 0.0), 1)
            g["sfg_available_qty"] = round(max(0.0, float(inv.get("on_hand_qty") or 0.0) - float(inv.get("reserved_qty") or 0.0)), 1)
            g["sfg_unit"] = str(inv.get("unit") or "kg")
            g["upstream_mo_ids"] = sfg_mos_by_sku.get(sid, g.get("upstream_mo_ids") or [])
            clean_div.append(g)
        fjsp["divergent_groups"] = clean_div
        summary = fjsp.get("summary")
        if isinstance(summary, dict):
            summary["divergent_group_count"] = len(clean_div)

    return overview
