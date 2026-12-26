"""v15.2 智能拆批、DDMRP 绿区缓冲吸收与跨线同工艺拼单引擎（Stage C）。

核心原则（严格对齐 SAP PP/DS、Opcenter 与 DDMRP 标准能力）：
1. 产线上限动态拆批（Lot Splitting）+ 绿区缓冲吸收（Buffer Absorption）：
   - 当非冻结工单数量超出单日产线上限 `daily_cap_cases` 时，自动截断为当天做满 `today_cap_qty`（按整批倍数 `lot_multiple_cases` 取整）；
   - 对余下 `remainder` 实施最小拆批阈值保护 `min_split = max(min_split_qty_cases, pallet_qty)`，严防碎单雪崩：
     * 若 `remainder < min_split` 且预计库存仍在 DDMRP 黄线以上（绿区健康）→ 自动吸收免补，并记录至绿区静默日志；
     * 若 `remainder >= min_split` → 拆为子工单 `{mo_id}-S1`（维持 `parent_mo_id`）；
     * 若 `remainder < min_split` 且库存逼近黄/红区 → 标记 `merge_into_next_campaign=True`，建议并入下次同工艺合批而非单开微单。
2. 跨线同工艺拼单（Cross-Line Campaign + Alternative Routing）：
   - 按 `process_code` + 2 天交期桶聚合，在 `sku_line_rates (is_enabled=1)` 工艺兼容产线之间识别可合并的同工艺工单；
   - 严守过敏原隔离红线（不把坚果/乳制品/蛋类过敏原品与普通品混拼）与单日产能上限。
"""

from __future__ import annotations

import math
import re
import sqlite3
from collections import defaultdict
from datetime import date, timedelta
from typing import Any

from backend.app.db.cache import bump_write_version
from backend.app.db.connection import append_audit, now_iso

_ALLERGEN_RE = re.compile(r"(坚果|核桃|杏仁|腰果|开心果|花生|乳|奶|芝士|蛋)")


def _has_allergen(sku_name: str, category: str = "") -> bool:
    return bool(_ALLERGEN_RE.search(f"{sku_name} {category}"))


def _load_policy(conn: sqlite3.Connection) -> dict[str, Any]:
    try:
        from backend.app.services import planning_policy

        return dict(planning_policy.get_shared_policy(conn).get("policy") or {})
    except Exception:
        return {}


def evaluate_smart_batching(
    conn: sqlite3.Connection,
    *,
    factory: str = "all",
    horizon_days: int = 14,
    work_orders: list[dict[str, Any]] | None = None,
    lines: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """只读评估当前可执行的绿区余量吸收、动态拆批与跨线同工艺拼单建议（零副作用、零 DDL）。"""
    from backend.app.services import safety_stock_engine

    pol = _load_policy(conn)
    en_split = bool(pol.get("enable_dynamic_lot_split", True))
    en_absorb = bool(pol.get("enable_green_buffer_absorption", True))
    en_campaign = bool(pol.get("enable_cross_line_campaign", True))
    min_split_cfg = max(20.0, float(pol.get("min_split_qty_cases", 200)))
    lot_mult = max(10.0, float(pol.get("lot_multiple_cases", 50)))
    deep_cip_h = max(0.25, float(pol.get("cip_deep_clean_min", pol.get("allergen_cip_minutes", 45))) / 60.0)
    light_chg_h = max(0.1, float(pol.get("changeover_light_min", pol.get("standard_changeover_minutes", 15))) / 60.0)
    fac = (factory or "all").strip() or "all"

    if lines is None:
        line_rows = conn.execute(
            "SELECT * FROM production_lines WHERE COALESCE(status, '启用') != '停用' AND (? = 'all' OR factory_code = ?)",
            (fac, fac),
        ).fetchall()
        lines = {str(r["line_code"]): dict(r) for r in line_rows}

    if work_orders is None:
        wo_rows = conn.execute(
            """
            SELECT w.*, COALESCE(s.category, '') AS category, COALESCE(s.pallet_qty, 50) AS pallet_qty
            FROM work_orders w
            LEFT JOIN skus s ON s.sku_id = w.sku_id
            WHERE (? = 'all' OR w.factory_code = ?)
            ORDER BY w.due_date ASC, w.mo_id ASC
            """,
            (fac, fac),
        ).fetchall()
        work_orders = [dict(r) for r in wo_rows]

    # 工艺映射
    proc_map: dict[str, dict[str, Any]] = {
        str(r["process_code"]): dict(r)
        for r in conn.execute("SELECT * FROM processes").fetchall()
    }
    proc_by_cat = {str(p.get("category") or ""): str(p["process_code"]) for p in proc_map.values() if p.get("category")}

    # 兼容产线与节拍
    compat_rates: dict[str, dict[str, dict[str, Any]]] = defaultdict(dict)
    for r in conn.execute("SELECT * FROM sku_line_rates WHERE COALESCE(is_enabled, 1) = 1").fetchall():
        d = dict(r)
        compat_rates[str(d["sku_id"])][str(d["line_code"])] = d

    ddmrp_bands = safety_stock_engine.get_sku_ddmrp_bands(conn, factory=fac, auto_seed=False)

    buffer_absorptions: list[dict[str, Any]] = []
    lot_splits: list[dict[str, Any]] = []

    free_wos: list[dict[str, Any]] = []
    for wo in work_orders:
        if int(wo.get("is_frozen") or 0) == 1 or int(wo.get("is_locked") or 0) == 1:
            continue
        kit_st = str(wo.get("kitting_status") or "齐套")
        if kit_st == "缺料":
            continue
        lc = str(wo.get("line_code") or "")
        if lc not in lines:
            continue
        if str(wo.get("parent_mo_id") or "").strip():
            continue
        free_wos.append(wo)

    # 1. 产线上限动态拆批 + DDMRP 绿区缓冲吸收
    for wo in free_wos:
        sid = str(wo.get("sku_id") or "")
        lc = str(wo.get("line_code") or "")
        line = lines[lc]
        hpd = max(8.0, float(line.get("hours_per_day") or 12.0))
        rate = max(10.0, float(wo.get("net_rate") or line.get("net_rate") or 100.0))
        daily_cap = math.floor((rate * hpd) / lot_mult) * lot_mult
        if daily_cap <= 0:
            daily_cap = rate * hpd
        plan_qty = round(float(wo.get("plan_qty") or 0.0), 1)
        if plan_qty <= daily_cap + 1.0:
            continue

        remainder = round(plan_qty - daily_cap, 1)
        band = ddmrp_bands.get(sid) or {}
        pallet_qty = float(wo.get("pallet_qty") or band.get("pallet_qty") or 50.0)
        min_split = max(min_split_cfg, pallet_qty)
        on_hand = float(band.get("on_hand") or 0.0)
        yellow_q = float(band.get("yellow_reorder_qty") or 0.0)
        zone = str(band.get("zone") or "green")
        proj_after_skip = on_hand + daily_cap - float(band.get("weekly_demand") or 0.0) * (3.0 / 7.0)
        safe_in_green = (zone == "green") or (yellow_q > 0 and proj_after_skip >= yellow_q)

        if en_absorb and remainder < min_split and safe_in_green:
            buffer_absorptions.append(
                {
                    "mo_id": str(wo["mo_id"]),
                    "sku_id": sid,
                    "sku_name": str(wo.get("sku_name") or sid),
                    "line_code": lc,
                    "original_qty": plan_qty,
                    "scheduled_qty": round(daily_cap, 1),
                    "absorbed_qty": remainder,
                    "ddmrp_zone": zone,
                    "min_split_guard": round(min_split, 1),
                    "reason": f"余量 {remainder:g} 箱低于最小拆批量 {min_split:g} 箱且库存位于 DDMRP 绿区，自动吸收免开微单",
                }
            )
        elif en_split and remainder >= min_split:
            lot_splits.append(
                {
                    "mo_id": str(wo["mo_id"]),
                    "sku_id": sid,
                    "sku_name": str(wo.get("sku_name") or sid),
                    "line_code": lc,
                    "original_qty": plan_qty,
                    "primary_qty": round(daily_cap, 1),
                    "split_qty": remainder,
                    "min_split_guard": round(min_split, 1),
                    "merge_into_next_campaign": False,
                    "reason": f"超出单日产线上限 {daily_cap:g} 箱，自动截断当日做满并拆分 {remainder:g} 箱子工单",
                }
            )
        elif en_split:
            lot_splits.append(
                {
                    "mo_id": str(wo["mo_id"]),
                    "sku_id": sid,
                    "sku_name": str(wo.get("sku_name") or sid),
                    "line_code": lc,
                    "original_qty": plan_qty,
                    "primary_qty": round(daily_cap, 1),
                    "split_qty": remainder,
                    "min_split_guard": round(min_split, 1),
                    "merge_into_next_campaign": True,
                    "reason": f"余量 {remainder:g} 箱低于最小拆批量且逼近黄/红区，建议并入下一笔同工艺合批而非单开微单",
                }
            )

    # 2. 跨线同工艺拼单（Campaign + Alternative Routing）
    cross_line_campaigns: list[dict[str, Any]] = []
    if en_campaign and free_wos:
        buckets: dict[tuple[str, int, int], list[dict[str, Any]]] = defaultdict(list)
        try:
            ref_d = min(date.fromisoformat(str(w["due_date"])[:10]) for w in free_wos if w.get("due_date"))
        except ValueError:
            ref_d = date(2026, 12, 7)

        for wo in free_wos:
            sid = str(wo.get("sku_id") or "")
            lc = str(wo.get("line_code") or "")
            cat = str(wo.get("category") or "")
            r_entry = compat_rates.get(sid, {}).get(lc) or {}
            pcode = str(r_entry.get("process_code") or proc_by_cat.get(cat) or "")
            if not pcode:
                continue
            try:
                d_off = (date.fromisoformat(str(wo["due_date"])[:10]) - ref_d).days
            except ValueError:
                d_off = 0
            if d_off > max(horizon_days, 14):
                continue
            bucket_idx = max(0, d_off // 2)
            allg = 1 if _has_allergen(str(wo.get("sku_name") or ""), cat) else 0
            buckets[(pcode, bucket_idx, allg)].append(wo)

        camp_idx = 0
        for (pcode, _bidx, _allg), grp in sorted(buckets.items()):
            distinct_lines = sorted({str(w["line_code"]) for w in grp})
            if len(distinct_lines) < 2:
                continue
            # 按单量降序尝试把较小工单并入同工艺兼容主线
            sorted_grp = sorted(grp, key=lambda w: float(w.get("plan_qty") or 0.0), reverse=True)
            anchor = sorted_grp[0]
            target_lc = str(anchor["line_code"])
            target_line = lines.get(target_lc)
            if not target_line:
                continue
            t_hpd = max(8.0, float(target_line.get("hours_per_day") or 12.0))
            t_daily_cap = float(target_line.get("net_rate") or 100.0) * t_hpd
            combined_qty = float(anchor.get("plan_qty") or 0.0)
            merged_wos: list[dict[str, Any]] = [anchor]
            saved_setup_h = 0.0
            extra_run_h = 0.0
            for cand in sorted_grp[1:]:
                if str(cand["line_code"]) == target_lc:
                    continue
                c_sid = str(cand["sku_id"])
                c_qty = float(cand.get("plan_qty") or 0.0)
                if combined_qty + c_qty > t_daily_cap:
                    continue
                alt_rate_rec = compat_rates.get(c_sid, {}).get(target_lc)
                if not alt_rate_rec:
                    continue
                old_rate = max(10.0, float(cand.get("net_rate") or 100.0))
                new_rate = max(10.0, float(alt_rate_rec.get("net_rate") or old_rate))
                run_delta = (c_qty / new_rate) - (c_qty / old_rate)
                chg_save = light_chg_h if str(cand["sku_id"]) != str(anchor["sku_id"]) else deep_cip_h
                chg_save = max(chg_save, 0.5)
                if chg_save <= run_delta + 0.05:
                    continue
                combined_qty += c_qty
                saved_setup_h += chg_save
                extra_run_h += max(0.0, run_delta)
                merged_wos.append(cand)
            if len(merged_wos) >= 2:
                camp_idx += 1
                pname = str((proc_map.get(pcode) or {}).get("process_name") or pcode)
                net_gain = round(saved_setup_h - extra_run_h, 2)
                cross_line_campaigns.append(
                    {
                        "campaign_id": f"CMP-{camp_idx:03d}",
                        "process_code": pcode,
                        "process_name": pname,
                        "target_line_code": target_lc,
                        "target_line_name": str(target_line.get("line_name") or target_lc),
                        "mo_ids": [str(w["mo_id"]) for w in merged_wos],
                        "sku_names": [str(w.get("sku_name") or w["sku_id"]) for w in merged_wos],
                        "combined_qty": round(combined_qty, 1),
                        "line_daily_cap": round(t_daily_cap, 1),
                        "saved_setup_hours": round(saved_setup_h, 2),
                        "net_gain_hours": net_gain,
                        "summary": f"同工艺「{pname}」跨线合批至 {target_lc}（合量 {combined_qty:,.0f} / 日上限 {t_daily_cap:,.0f} 箱，省换线 {saved_setup_h:.2f}h）",
                    }
                )

    return {
        "enabled_flags": {
            "enable_dynamic_lot_split": en_split,
            "enable_green_buffer_absorption": en_absorb,
            "enable_cross_line_campaign": en_campaign,
            "min_split_qty_cases": round(min_split_cfg, 1),
        },
        "buffer_absorptions": buffer_absorptions[:30],
        "lot_splits": lot_splits[:30],
        "cross_line_campaigns": cross_line_campaigns[:20],
        "counts": {
            "absorbed_count": len(buffer_absorptions),
            "absorbed_qty_total": round(sum(x["absorbed_qty"] for x in buffer_absorptions), 1),
            "split_count": len(lot_splits),
            "campaign_count": len(cross_line_campaigns),
            "saved_setup_hours": round(sum(x["saved_setup_hours"] for x in cross_line_campaigns), 2),
        },
    }


def apply_smart_batching(
    conn: sqlite3.Connection,
    *,
    factory: str = "all",
    horizon_days: int = 14,
    apply_absorptions: bool = True,
    apply_splits: bool = True,
    apply_campaigns: bool = True,
    actor: str = "智能排程引擎",
) -> dict[str, Any]:
    """执行已识别的绿区余量吸收、动态拆批与跨线同工艺拼单（支持快照回滚）。"""
    from backend.app.db.migrations import ensure_v15_2_industrial_schema
    from backend.app.services import plan_branch_store, snapshots

    ensure_v15_2_industrial_schema(conn)
    plan = evaluate_smart_batching(conn, factory=factory, horizon_days=horizon_days)
    if (
        (not apply_absorptions or not plan["buffer_absorptions"])
        and (not apply_splits or not [x for x in plan["lot_splits"] if not x.get("merge_into_next_campaign")])
        and (not apply_campaigns or not plan["cross_line_campaigns"])
    ):
        return {
            "applied": False,
            "snapshot_id": "",
            "absorbed_applied": 0,
            "splits_applied": 0,
            "campaigns_applied": 0,
            "summary": plan,
            "message": "当前排程无需拆批、绿区吸收或跨线拼单",
        }

    snap_id = snapshots.create_snapshot(
        conn,
        domain="plan_bundle",
        action_label="智能拆批/绿区吸收/跨线同工艺拼单",
        target_ref=f"factory={factory}",
        actor=actor,
    )
    absorbed_n = 0
    splits_n = 0
    camps_n = 0

    if apply_absorptions:
        for ab in plan["buffer_absorptions"]:
            wo = conn.execute("SELECT plan_qty, net_rate, notes FROM work_orders WHERE mo_id = ?", (ab["mo_id"],)).fetchone()
            if not wo:
                continue
            rate = max(10.0, float(wo["net_rate"] or 100.0))
            new_q = float(ab["scheduled_qty"])
            new_h = round(new_q / rate, 2)
            note = f"{wo['notes'] or ''} | [v15.2绿区吸收-{ab['absorbed_qty']:g}箱]".strip(" |")
            conn.execute(
                "UPDATE work_orders SET plan_qty = ?, plan_hours = ?, notes = ? WHERE mo_id = ?",
                (new_q, new_h, note, ab["mo_id"]),
            )
            plan_branch_store.record_green_auto_adjustment(
                conn,
                action_type="green_buffer_absorption",
                sku_id=ab["sku_id"],
                mo_id=ab["mo_id"],
                line_code=ab["line_code"],
                qty_delta=-float(ab["absorbed_qty"]),
                summary=f"{ab['mo_id']} {ab['sku_name']} 绿区自动吸收余量 {ab['absorbed_qty']:g} 箱（免开微单）",
                detail=ab,
            )
            absorbed_n += 1

    if apply_splits:
        for sp in plan["lot_splits"]:
            if sp.get("merge_into_next_campaign"):
                continue
            wo = conn.execute("SELECT * FROM work_orders WHERE mo_id = ?", (sp["mo_id"],)).fetchone()
            if not wo:
                continue
            child_id = f"{sp['mo_id']}-S1"
            if conn.execute("SELECT 1 FROM work_orders WHERE mo_id = ?", (child_id,)).fetchone():
                continue
            w = dict(wo)
            rate = max(10.0, float(w.get("net_rate") or 100.0))
            p_qty = float(sp["primary_qty"])
            c_qty = float(sp["split_qty"])
            conn.execute(
                "UPDATE work_orders SET plan_qty = ?, plan_hours = ?, original_plan_qty = COALESCE(NULLIF(original_plan_qty, 0), ?) WHERE mo_id = ?",
                (p_qty, round(p_qty / rate, 2), float(sp["original_qty"]), sp["mo_id"]),
            )
            try:
                next_due = (date.fromisoformat(str(w["due_date"])[:10]) + timedelta(days=1)).isoformat()
            except ValueError:
                next_due = str(w.get("due_date") or "")
            conn.execute(
                """
                INSERT INTO work_orders
                (mo_id, sku_id, sku_name, line_code, line_name, factory_code,
                 plan_qty, plan_hours, setup_hours, net_rate, due_date, priority,
                 is_frozen, kitting_status, parent_mo_id, stage_label, order_level, notes)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?, 0, ?, ?, '动态拆批续单', 'FG', ?)
                """,
                (
                    child_id, w["sku_id"], w["sku_name"], w["line_code"], w["line_name"], w["factory_code"],
                    c_qty, round(c_qty / rate, 2), 0.0, rate, next_due, w["priority"],
                    w["kitting_status"], sp["mo_id"], f"由 {sp['mo_id']} 按单日产线上限自动拆出（{c_qty:g}箱）",
                ),
            )
            splits_n += 1

    if apply_campaigns:
        for cmp in plan["cross_line_campaigns"]:
            t_lc = cmp["target_line_code"]
            t_ln = cmp["target_line_name"]
            for mid in cmp["mo_ids"][1:]:
                wo = conn.execute("SELECT sku_id, plan_qty, line_code FROM work_orders WHERE mo_id = ?", (mid,)).fetchone()
                if not wo or str(wo["line_code"]) == t_lc:
                    continue
                rr = conn.execute(
                    "SELECT net_rate FROM sku_line_rates WHERE sku_id = ? AND line_code = ?",
                    (str(wo["sku_id"]), t_lc),
                ).fetchone()
                if not rr:
                    continue
                n_rate = max(10.0, float(rr["net_rate"] or 100.0))
                p_qty = float(wo["plan_qty"] or 0.0)
                conn.execute(
                    "UPDATE work_orders SET line_code = ?, line_name = ?, net_rate = ?, plan_hours = ? WHERE mo_id = ?",
                    (t_lc, t_ln, n_rate, round(p_qty / n_rate, 2), mid),
                )
            camps_n += 1

    conn.execute("DELETE FROM active_aps_schedule")
    conn.execute("DELETE FROM active_aps_meta")
    bump_write_version(conn)
    append_audit(
        conn,
        actor=actor,
        action_type="执行智能拆批与跨线同工艺拼单",
        target_obj=f"smart_batching({factory})",
        before_val=f"snapshot={snap_id}",
        after_val=f"absorb={absorbed_n}, split={splits_n}, campaign={camps_n}",
        approval_status="已生效",
        notes="支持一键撤销回滚",
    )
    return {
        "applied": True,
        "snapshot_id": snap_id,
        "absorbed_applied": absorbed_n,
        "splits_applied": splits_n,
        "campaigns_applied": camps_n,
        "summary": evaluate_smart_batching(conn, factory=factory, horizon_days=horizon_days),
        "message": f"已完成：绿区吸收 {absorbed_n} 笔 · 动态拆批 {splits_n} 单 · 跨线同工艺拼单 {camps_n} 组",
    }
