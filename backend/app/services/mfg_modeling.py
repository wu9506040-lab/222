"""Wave 4A 核心制造建模服务（M1 产品族同源 / M2 半成品与前道 / M5 换线过敏原CIP / M6 OEE三率 / M7 FEFO与临期处置）。"""

from __future__ import annotations

import datetime as dt
import sqlite3
import uuid
from typing import Any

from backend.app.db.cache import bump_write_version
from backend.app.db.connection import append_audit
from backend.app.services import aps_order_mutations, planning_policy
from backend.app.db.wave4a_seed import (
    ALLERGEN_RANK,
    FAMILY_SPECS,
    ensure_wave4a_demo_seeded,
)


def _now_iso() -> str:
    return dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _family_color(category: str, family_id: str) -> str:
    if category in FAMILY_SPECS:
        return FAMILY_SPECS[category][4]
    for _, spec in FAMILY_SPECS.items():
        if spec[0] == family_id:
            return spec[4]
    return "#64748b"


# ─────────────────────────────────────────────────────────────────────────────
# M1: 产品族 / 变体同源（母配方影响清单 / 族预测拆分 / 改包装转库存 / 甘特同族色）
# ─────────────────────────────────────────────────────────────────────────────
def _resolve_ref_date(conn: sqlite3.Connection, ref_date: str = "") -> str:
    if ref_date and len(ref_date) >= 10:
        return ref_date[:10]
    row = conn.execute("SELECT as_of_date FROM enterprise_config WHERE id = 1").fetchone()
    if row and row["as_of_date"]:
        return str(row["as_of_date"])[:10]
    return dt.date.today().isoformat()


def update_work_order_bom_version_lock(
    conn: sqlite3.Connection,
    *,
    sku_id: str,
    bom_version: str,
    effective_from: str,
) -> int:
    """单写者工单 BOM 版本锁定更新（仅更新未冻结且交期 >= 生效日的新单）。"""
    cur = conn.execute(
        "UPDATE work_orders SET bom_version_locked = ? WHERE sku_id = ? AND is_frozen = 0 AND due_date >= ?",
        (bom_version, sku_id, effective_from),
    )
    return int(cur.rowcount or 0)


def get_product_families(conn: sqlite3.Connection) -> dict[str, Any]:
    ensure_wave4a_demo_seeded(conn)
    sku_rows = conn.execute(
        """
        SELECT s.sku_id, s.sku_name, s.category, s.main_line, s.factory_code, s.unit,
               s.family_id, s.family_name, s.flavor_attr, s.pack_spec, s.allergen_tag,
               s.parent_recipe_id, s.moq_qty, s.order_multiple_qty,
               COALESCE(fg.on_hand_qty, 0) AS on_hand_qty
        FROM skus s
        LEFT JOIN (
            SELECT sku_id, SUM(on_hand) AS on_hand_qty
            FROM finished_goods_inventory GROUP BY sku_id
        ) fg ON fg.sku_id = s.sku_id
        WHERE COALESCE(s.item_type, 'FG') != 'SFG'
        ORDER BY s.family_id, s.sku_id
        """
    ).fetchall()

    grouped: dict[str, dict[str, Any]] = {}
    for r in sku_rows:
        fid = str(r["family_id"] or "FAM-OTHER")
        cat = str(r["category"] or "")
        if fid not in grouped:
            grouped[fid] = {
                "family_id": fid,
                "family_name": str(r["family_name"] or fid),
                "category": cat,
                "parent_recipe_id": str(r["parent_recipe_id"] or f"RCP-{fid}"),
                "family_color": _family_color(cat, fid),
                "variant_count": 0,
                "total_on_hand_qty": 0.0,
                "allergens": set(),
                "variants": [],
            }
        g = grouped[fid]
        g["variant_count"] += 1
        qty = round(float(r["on_hand_qty"] or 0.0), 1)
        g["total_on_hand_qty"] = round(g["total_on_hand_qty"] + qty, 1)
        alg = str(r["allergen_tag"] or "无过敏原")
        g["allergens"].add(alg)
        g["variants"].append({
            "sku_id": str(r["sku_id"]),
            "sku_name": str(r["sku_name"]),
            "flavor_attr": str(r["flavor_attr"] or "原味"),
            "pack_spec": str(r["pack_spec"] or "标准装"),
            "allergen_tag": alg,
            "main_line": str(r["main_line"] or ""),
            "on_hand_qty": qty,
            "moq_qty": float(r["moq_qty"] or 100.0),
            "order_multiple_qty": float(r["order_multiple_qty"] or 10.0),
        })

    families = []
    for g in grouped.values():
        g["allergens"] = sorted(g["allergens"], key=lambda x: ALLERGEN_RANK.get(x, 9))
        families.append(g)

    repacks = [
        dict(r)
        for r in conn.execute(
            "SELECT * FROM sku_repack_transfers ORDER BY created_at DESC LIMIT 20"
        ).fetchall()
    ]
    return {"families": families, "repack_transfers": repacks}


def get_parent_recipe_impact(conn: sqlite3.Connection, *, family_id: str) -> dict[str, Any]:
    ensure_wave4a_demo_seeded(conn)
    skus = conn.execute(
        """
        SELECT sku_id, sku_name, flavor_attr, pack_spec, allergen_tag, parent_recipe_id, main_line
        FROM skus WHERE family_id = ? ORDER BY sku_id
        """,
        (family_id,),
    ).fetchall()
    sku_ids = [str(r["sku_id"]) for r in skus]
    open_mos: list[dict[str, Any]] = []
    if sku_ids:
        placeholders = ",".join("?" for _ in sku_ids)
        mo_rows = conn.execute(
            f"""
            SELECT mo_id, sku_id, sku_name, line_code, plan_qty, due_date, is_frozen,
                   COALESCE(bom_version_locked, 'V1.0') AS bom_version_locked
            FROM work_orders WHERE sku_id IN ({placeholders})
            ORDER BY due_date ASC LIMIT 30
            """,
            tuple(sku_ids),
        ).fetchall()
        open_mos = [dict(m) for m in mo_rows]
    recipe_id = str(skus[0]["parent_recipe_id"]) if skus else ""
    return {
        "family_id": family_id,
        "parent_recipe_id": recipe_id,
        "impacted_sku_count": len(skus),
        "impacted_mo_count": len(open_mos),
        "impacted_skus": [dict(s) for s in skus],
        "impacted_mos": open_mos,
    }


def split_family_forecast(
    conn: sqlite3.Connection,
    *,
    family_id: str,
    total_family_qty: float,
    actor: str = "需求计划员",
) -> dict[str, Any]:
    """按历史近 8 周实绩占比将产品族总量拆解到各变体 SKU。"""
    ensure_wave4a_demo_seeded(conn)
    if total_family_qty <= 0:
        raise ValueError("产品族预测总量必须大于 0")
    skus = conn.execute(
        "SELECT sku_id, sku_name, flavor_attr, pack_spec FROM skus WHERE family_id = ? ORDER BY sku_id",
        (family_id,),
    ).fetchall()
    if not skus:
        raise ValueError(f"未找到产品族 {family_id}")

    sku_ids = [str(r["sku_id"]) for r in skus]
    ph = ",".join("?" for _ in sku_ids)
    hist_rows = conn.execute(
        f"SELECT sku_id, SUM(actual_qty) AS qty FROM sales_history WHERE sku_id IN ({ph}) GROUP BY sku_id",
        tuple(sku_ids),
    ).fetchall()
    hist_map = {str(r["sku_id"]): max(1.0, float(r["qty"] or 0.0)) for r in hist_rows}
    total_w = sum(hist_map.get(sid, 100.0) for sid in sku_ids)

    splits = []
    allocated = 0.0
    for idx, s in enumerate(skus):
        sid = str(s["sku_id"])
        share = hist_map.get(sid, 100.0) / total_w
        qty = round(total_family_qty - allocated, 1) if idx == len(skus) - 1 else round(total_family_qty * share, 1)
        allocated += qty
        splits.append({
            "sku_id": sid,
            "sku_name": str(s["sku_name"]),
            "flavor_attr": str(s["flavor_attr"] or ""),
            "pack_spec": str(s["pack_spec"] or ""),
            "share_pct": round(share * 100.0, 2),
            "allocated_qty": qty,
        })
    append_audit(
        conn, actor=actor, action_type="产品族预测拆分", target_obj=family_id,
        before_val=f"族总量 {round(total_family_qty, 1)}",
        after_val=f"已拆解至 {len(splits)} 个变体 SKU（占比加总 100%）",
        approval_status="已生效", notes="M1 族预测按历史占比拆分",
    )
    return {
        "family_id": family_id,
        "total_family_qty": round(total_family_qty, 1),
        "reconciled_sum": round(sum(x["allocated_qty"] for x in splits), 1),
        "splits": splits,
    }


def execute_repack_transfer(
    conn: sqlite3.Connection,
    *,
    family_id: str,
    from_sku_id: str,
    to_sku_id: str,
    qty: float,
    repack_loss_pct: float = 2.0,
    reason: str = "",
    actor: str = "库存主管",
) -> dict[str, Any]:
    """同产品族改包装转库存：校验同族同母配方，扣减源 SKU 库存、增加目标 SKU 库存并落账。"""
    ensure_wave4a_demo_seeded(conn)
    if from_sku_id == to_sku_id:
        raise ValueError("源 SKU 与目标 SKU 不能相同")
    if qty <= 0:
        raise ValueError("转包装数量必须大于 0")
    s_from = conn.execute("SELECT sku_id, sku_name, family_id, parent_recipe_id FROM skus WHERE sku_id = ?", (from_sku_id,)).fetchone()
    s_to = conn.execute("SELECT sku_id, sku_name, family_id, parent_recipe_id FROM skus WHERE sku_id = ?", (to_sku_id,)).fetchone()
    if not s_from or not s_to:
        raise ValueError("源 SKU 或目标 SKU 不存在")
    if str(s_from["family_id"]) != str(s_to["family_id"]):
        raise ValueError(f"跨产品族禁止改包装转库存（{s_from['family_id']} ≠ {s_to['family_id']}）")

    loss = max(0.0, min(20.0, float(repack_loss_pct)))
    received_qty = round(qty * (1.0 - loss / 100.0), 1)
    tid = f"RPK-{dt.datetime.now().strftime('%Y%m%d')}-{uuid.uuid4().hex[:5].upper()}"
    now_iso = _now_iso()

    # Deduct from source FG inventory (clamp at 0) & add to target FG inventory
    planning_policy.adjust_finished_goods_on_hand(conn, from_sku_id, -float(qty))
    planning_policy.adjust_finished_goods_on_hand(conn, to_sku_id, float(received_qty))
    conn.execute(
        """
        INSERT INTO sku_repack_transfers
        (transfer_id, family_id, from_sku_id, to_sku_id, qty, repack_loss_pct, received_qty, reason, actor, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (tid, str(s_from["family_id"]), from_sku_id, to_sku_id, qty, loss, received_qty, reason or "同族改包装转库存", actor, now_iso),
    )
    append_audit(
        conn, actor=actor, action_type="同族改包装转库存", target_obj=tid,
        before_val=f"{from_sku_id} 扣减 {qty}",
        after_val=f"{to_sku_id} 入账 {received_qty}（损耗 {loss}%）",
        approval_status="已生效", notes=reason or f"同母配方 {s_from['parent_recipe_id']}",
    )
    bump_write_version(conn)
    return {
        "transfer_id": tid,
        "family_id": str(s_from["family_id"]),
        "from_sku_id": from_sku_id,
        "to_sku_id": to_sku_id,
        "qty": qty,
        "repack_loss_pct": loss,
        "received_qty": received_qty,
        "created_at": now_iso,
    }


# ─────────────────────────────────────────────────────────────────────────────
# M2: 半成品库存账 + 可排产前道工单 + 绑定前道产线 + 清洗假 V 组
# ─────────────────────────────────────────────────────────────────────────────
def get_sfg_inventory_and_orders(conn: sqlite3.Connection) -> dict[str, Any]:
    ensure_wave4a_demo_seeded(conn)
    inv_rows = [
        dict(r)
        for r in conn.execute("SELECT * FROM sfg_inventory ORDER BY semi_sku_id").fetchall()
    ]
    for r in inv_rows:
        r["available_qty"] = round(max(0.0, float(r["on_hand_qty"] or 0.0) - float(r["reserved_qty"] or 0.0)), 1)

    mo_rows = [
        dict(r)
        for r in conn.execute(
            """
            SELECT mo_id, sku_id, sku_name, line_code, line_name, factory_code,
                   plan_qty, plan_hours, due_date, priority, is_frozen, stage_label, kitting_status
            FROM work_orders
            WHERE CAST(COALESCE(order_level, '') AS TEXT) = '1' OR mo_id LIKE 'MO-SFG-%'
            ORDER BY due_date ASC, mo_id ASC
            """
        ).fetchall()
    ]
    # True V-groups: only semi_sku_ids that genuinely diverge to >= 2 downstream FG SKUs
    prec_rows = conn.execute(
        "SELECT semi_sku_id, fg_sku_id, min_lag_hours, transfer_batch_ratio FROM bom_stage_precedence ORDER BY semi_sku_id, fg_sku_id"
    ).fetchall()
    by_semi: dict[str, list[dict[str, Any]]] = {}
    for p in prec_rows:
        by_semi.setdefault(str(p["semi_sku_id"]), []).append(dict(p))
    inv_map = {r["semi_sku_id"]: r for r in inv_rows}
    valid_v_groups = []
    filtered_fake_count = 0
    for semi_id, children in by_semi.items():
        unique_fgs = sorted({str(c["fg_sku_id"]) for c in children})
        if len(unique_fgs) < 2:
            filtered_fake_count += 1
            continue
        meta = inv_map.get(semi_id, {})
        valid_v_groups.append({
            "semi_sku_id": semi_id,
            "semi_sku_name": meta.get("semi_sku_name", semi_id),
            "upstream_line_code": meta.get("upstream_line_code", ""),
            "on_hand_qty": meta.get("on_hand_qty", 0.0),
            "available_qty": meta.get("available_qty", 0.0),
            "downstream_fg_count": len(unique_fgs),
            "downstream_fgs": unique_fgs,
        })
    return {
        "sfg_inventory": inv_rows,
        "upstream_work_orders": mo_rows,
        "valid_v_groups": valid_v_groups,
        "filtered_fake_v_groups": filtered_fake_count,
    }


def create_sfg_work_order(
    conn: sqlite3.Connection,
    *,
    semi_sku_id: str,
    upstream_line_code: str,
    plan_qty: float,
    due_date: str,
    actor: str = "排程主管",
) -> dict[str, Any]:
    ensure_wave4a_demo_seeded(conn)
    if plan_qty <= 0:
        raise ValueError("前道半成品工单数量必须大于 0")
    sfg = conn.execute("SELECT * FROM sfg_inventory WHERE semi_sku_id = ?", (semi_sku_id,)).fetchone()
    if not sfg:
        raise ValueError(f"未找到半成品台账 {semi_sku_id}")
    line = conn.execute("SELECT line_code, line_name, factory_code, net_rate FROM production_lines WHERE line_code = ?", (upstream_line_code,)).fetchone()
    if not line:
        raise ValueError(f"未找到前道产线 {upstream_line_code}")
    rate = max(50.0, float(line["net_rate"] or 180.0))
    hours = round(max(1.0, plan_qty / rate), 2)
    mo_id = f"MO-SFG-{dt.datetime.now().strftime('%m%d')}-{uuid.uuid4().hex[:4].upper()}"
    conn.execute(
        """
        INSERT INTO work_orders
        (mo_id, sku_id, sku_name, line_code, line_name, factory_code, plan_qty, plan_hours,
         setup_hours, net_rate, due_date, priority, is_frozen, stage_label, order_level, kitting_status, bom_version_locked)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0.5, ?, ?, '高', 0, '前道半成品工单', 1, '齐套', 'V1.0')
        """,
        (
            mo_id, semi_sku_id, str(sfg["semi_sku_name"]), str(line["line_code"]),
            str(line["line_name"]), str(line["factory_code"]), plan_qty, hours, rate, due_date,
        ),
    )
    conn.execute("UPDATE sfg_inventory SET upstream_line_code = ?, updated_at = ? WHERE semi_sku_id = ?", (upstream_line_code, _now_iso(), semi_sku_id))
    aps_order_mutations.clear_active_aps_cache(conn)
    bump_write_version(conn)
    append_audit(
        conn, actor=actor, action_type="创建前道半成品工单", target_obj=mo_id,
        before_val=f"{semi_sku_id} 绑定产线 {sfg['upstream_line_code']}",
        after_val=f"{mo_id} · {upstream_line_code} · {plan_qty}{sfg['unit']} ({hours}h)",
        approval_status="已生效", notes="M2 半成品前道排产",
    )
    return {"mo_id": mo_id, "semi_sku_id": semi_sku_id, "upstream_line_code": upstream_line_code, "plan_qty": plan_qty, "plan_hours": hours, "due_date": due_date}


# ─────────────────────────────────────────────────────────────────────────────
# M5: 族间/族内换线矩阵 + 过敏原顺序 + 共享 CIP 站排队
# ─────────────────────────────────────────────────────────────────────────────
def get_changeover_cip_matrix(conn: sqlite3.Connection) -> dict[str, Any]:
    ensure_wave4a_demo_seeded(conn)
    rules = [
        dict(r)
        for r in conn.execute(
            "SELECT * FROM sku_changeover_matrix ORDER BY line_code, changeover_type, id"
        ).fetchall()
    ]
    cip_stations = [
        dict(r)
        for r in conn.execute(
            "SELECT * FROM secondary_resources ORDER BY res_id"
        ).fetchall()
    ]
    return {
        "rules": rules,
        "allergen_sequence": [{"tag": k, "rank": v} for k, v in sorted(ALLERGEN_RANK.items(), key=lambda x: x[1])],
        "cip_stations": cip_stations,
    }


def upsert_changeover_cip_rule(
    conn: sqlite3.Connection,
    *,
    line_code: str,
    from_tag: str,
    to_tag: str,
    duration_min: int,
    needs_cip: int,
    changeover_type: str,
    cip_station_id: str = "CIP-STATION-1",
    notes: str = "",
    actor: str = "工艺工程师",
) -> dict[str, Any]:
    ensure_wave4a_demo_seeded(conn)
    dur = max(5, min(360, int(duration_min)))
    ctype = changeover_type if changeover_type in ("intra_family", "inter_family", "allergen_cip") else "inter_family"
    r_from = next((v for k, v in ALLERGEN_RANK.items() if k in from_tag), 0)
    r_to = next((v for k, v in ALLERGEN_RANK.items() if k in to_tag), 0)
    existing = conn.execute(
        "SELECT id FROM sku_changeover_matrix WHERE line_code = ? AND from_tag = ? AND to_tag = ?",
        (line_code, from_tag, to_tag),
    ).fetchone()
    if existing:
        conn.execute(
            """
            UPDATE sku_changeover_matrix
            SET duration_min = ?, needs_cip = ?, changeover_type = ?,
                allergen_from_rank = ?, allergen_to_rank = ?, cip_station_id = ?, notes = ?
            WHERE id = ?
            """,
            (dur, int(bool(needs_cip)), ctype, r_from, r_to, cip_station_id, notes, int(existing["id"])),
        )
        rid = int(existing["id"])
    else:
        cur = conn.execute(
            """
            INSERT INTO sku_changeover_matrix
            (line_code, from_tag, to_tag, duration_min, needs_cip, changeover_type,
             allergen_from_rank, allergen_to_rank, cip_station_id, notes)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (line_code, from_tag, to_tag, dur, int(bool(needs_cip)), ctype, r_from, r_to, cip_station_id, notes),
        )
        rid = int(cur.lastrowid or 0)
    aps_order_mutations.clear_active_aps_cache(conn)
    bump_write_version(conn)
    append_audit(
        conn, actor=actor, action_type="更新换线与CIP矩阵", target_obj=f"{line_code}:{from_tag}->{to_tag}",
        before_val="", after_val=f"{ctype} · {dur}min · CIP={bool(needs_cip)}",
        approval_status="已生效", notes=notes,
    )
    return {"id": rid, "line_code": line_code, "from_tag": from_tag, "to_tag": to_tag, "duration_min": dur, "needs_cip": int(bool(needs_cip)), "changeover_type": ctype, "cip_station_id": cip_station_id}


# ─────────────────────────────────────────────────────────────────────────────
# M6: OEE 三率（时间/性能/良品）折算可用产能并标注负荷分母口径
# ─────────────────────────────────────────────────────────────────────────────
def get_line_oee_summary(conn: sqlite3.Connection, *, factory: str = "all") -> dict[str, Any]:
    ensure_wave4a_demo_seeded(conn)
    where = "" if factory in ("", "all") else "WHERE factory_code = ?"
    params: tuple[Any, ...] = () if not where else (factory,)
    rows = conn.execute(
        f"""
        SELECT line_code, line_name, factory_code, category, workdays_per_wk, hours_per_day,
               weekly_hours, std_rate, eff_ratio, net_rate,
               COALESCE(oee_availability, 0.88) AS oee_availability,
               COALESCE(oee_performance, 0.92) AS oee_performance,
               COALESCE(oee_quality, 0.985) AS oee_quality
        FROM production_lines {where}
        ORDER BY CAST(SUBSTR(line_code, 2) AS INTEGER), line_code
        """,
        params,
    ).fetchall()
    items = []
    for r in rows:
        av = float(r["oee_availability"] or 0.88)
        pf = float(r["oee_performance"] or 0.92)
        ql = float(r["oee_quality"] or 0.985)
        oee = round(av * pf * ql, 4)
        nom_wk = float(r["weekly_hours"] or (float(r["workdays_per_wk"] or 6) * float(r["hours_per_day"] or 12)))
        eff_wk = round(nom_wk * oee, 2)
        eff_rate = round(float(r["std_rate"] or 120.0) * pf * ql, 1)
        items.append({
            "line_code": str(r["line_code"]),
            "line_name": str(r["line_name"]),
            "factory_code": str(r["factory_code"]),
            "category": str(r["category"] or ""),
            "nominal_weekly_hours": round(nom_wk, 2),
            "oee_availability": round(av, 4),
            "oee_performance": round(pf, 4),
            "oee_quality": round(ql, 4),
            "oee_pct": round(oee * 100.0, 1),
            "effective_weekly_hours": eff_wk,
            "std_rate": round(float(r["std_rate"] or 0.0), 1),
            "effective_net_rate": eff_rate,
            "denominator_label": f"OEE 折算可用工时 {eff_wk}h/周（名义 {round(nom_wk, 1)}h × OEE {round(oee * 100.0, 1)}%）",
        })
    avg_oee = round(sum(x["oee_pct"] for x in items) / max(1, len(items)), 1)
    return {
        "denominator_formula": "可用产能 = 名义班次工时 × 时间稼动率(A) × 性能稼动率(P) × 良品率(Q)",
        "avg_oee_pct": avg_oee,
        "lines": items,
    }


def update_line_oee(
    conn: sqlite3.Connection,
    *,
    line_code: str,
    oee_availability: float,
    oee_performance: float,
    oee_quality: float,
    actor: str = "制造总监",
) -> dict[str, Any]:
    ensure_wave4a_demo_seeded(conn)
    row = conn.execute("SELECT line_code, std_rate, weekly_hours, oee_availability, oee_performance, oee_quality FROM production_lines WHERE line_code = ?", (line_code,)).fetchone()
    if not row:
        raise ValueError(f"未找到产线 {line_code}")
    av = round(max(0.3, min(1.0, float(oee_availability))), 4)
    pf = round(max(0.3, min(1.0, float(oee_performance))), 4)
    ql = round(max(0.5, min(1.0, float(oee_quality))), 4)
    oee = round(av * pf * ql, 4)
    std_rate = float(row["std_rate"] or 120.0)
    new_net_rate = round(std_rate * pf * ql, 1)
    nom_wk = float(row["weekly_hours"] or 72.0)
    eff_wk = round(nom_wk * oee, 2)
    conn.execute(
        """
        UPDATE production_lines
        SET oee_availability = ?, oee_performance = ?, oee_quality = ?,
            eff_ratio = ?, net_rate = ?
        WHERE line_code = ?
        """,
        (av, pf, ql, oee, new_net_rate, line_code),
    )
    aps_order_mutations.clear_active_aps_cache(conn)
    bump_write_version(conn)
    append_audit(
        conn, actor=actor, action_type="更新产线OEE三率", target_obj=line_code,
        before_val=f"A={row['oee_availability']} P={row['oee_performance']} Q={row['oee_quality']}",
        after_val=f"A={av} P={pf} Q={ql} -> OEE={round(oee*100,1)}% · 可用{eff_wk}h/周",
        approval_status="已生效", notes="M6 OEE 三率折算可用产能",
    )
    return {
        "line_code": line_code,
        "oee_availability": av,
        "oee_performance": pf,
        "oee_quality": ql,
        "oee_pct": round(oee * 100.0, 1),
        "effective_weekly_hours": eff_wk,
        "effective_net_rate": new_net_rate,
    }


# ─────────────────────────────────────────────────────────────────────────────
# M7: 效期 FEFO 硬约束评估 + 临期分池处置单落账
# ─────────────────────────────────────────────────────────────────────────────
def get_fefo_pool_board(conn: sqlite3.Connection, *, ref_date: str = "") -> dict[str, Any]:
    ref_date = _resolve_ref_date(conn, ref_date)
    ensure_wave4a_demo_seeded(conn)
    ref_d = dt.date.fromisoformat(ref_date)
    rules = [dict(r) for r in conn.execute("SELECT * FROM channel_shelf_life_rules ORDER BY min_accept_pct DESC").fetchall()]
    min_ka_pct = max([float(r.get("min_accept_pct") or 66.7) for r in rules] or [66.7])

    batches = conn.execute(
        """
        SELECT batch_no, sku_id, sku_name, warehouse_code, production_date, expiry_date,
               total_shelf_life_days, remaining_qty, status
        FROM finished_goods_batches
        WHERE remaining_qty > 0
        ORDER BY expiry_date ASC
        LIMIT 80
        """
    ).fetchall()

    near_expiry = []
    blocked_total_qty = 0.0
    for b in batches:
        try:
            exp_d = dt.date.fromisoformat(str(b["expiry_date"])[:10])
            rem_days = (exp_d - ref_d).days
        except Exception:
            rem_days = 30
        total_days = max(1, int(b["total_shelf_life_days"] or 90))
        ratio_pct = round(max(0.0, min(100.0, rem_days / total_days * 100.0)), 1)
        is_blocked_ka = ratio_pct < min_ka_pct
        if is_blocked_ka:
            blocked_total_qty += float(b["remaining_qty"] or 0.0)
        if ratio_pct < 70.0 or len(near_expiry) < 12:
            near_expiry.append({
                "batch_no": str(b["batch_no"]),
                "sku_id": str(b["sku_id"]),
                "sku_name": str(b["sku_name"]),
                "warehouse_code": str(b["warehouse_code"] or "WH-DG"),
                "expiry_date": str(b["expiry_date"])[:10],
                "remaining_days": rem_days,
                "remaining_ratio_pct": ratio_pct,
                "remaining_qty": round(float(b["remaining_qty"] or 0.0), 1),
                "fefo_blocked_for_ka": is_blocked_ka,
                "recommended_pool": "销毁报废池" if rem_days <= 5 else ("公益捐赠池" if rem_days <= 15 else ("员工内购池" if ratio_pct < 40 else "折扣特卖池")),
            })

    disposals = [
        dict(r)
        for r in conn.execute("SELECT * FROM near_expiry_disposal_orders ORDER BY created_at DESC LIMIT 30").fetchall()
    ]
    return {
        "ref_date": ref_date,
        "ka_min_accept_pct": min_ka_pct,
        "fefo_blocked_total_qty": round(blocked_total_qty, 1),
        "channel_rules": rules,
        "near_expiry_batches": near_expiry[:25],
        "disposal_orders": disposals,
    }


def create_near_expiry_disposal(
    conn: sqlite3.Connection,
    *,
    batch_no: str,
    qty: float,
    pool_type: str,
    discount_pct: float = 35.0,
    notes: str = "",
    actor: str = "库存主管",
    ref_date: str = "",
) -> dict[str, Any]:
    """创建临期分池处置单并实扣批次可用库存 + 写入 stock_ledger 与审计日志。"""
    ensure_wave4a_demo_seeded(conn)
    if qty <= 0:
        raise ValueError("处置数量必须大于 0")
    batch = conn.execute(
        "SELECT batch_no, sku_id, sku_name, warehouse_code, expiry_date, total_shelf_life_days, remaining_qty FROM finished_goods_batches WHERE batch_no = ?",
        (batch_no,),
    ).fetchone()
    if not batch:
        raise ValueError(f"未找到成品批次 {batch_no}")
    avail = float(batch["remaining_qty"] or 0.0)
    if qty > avail + 1e-6:
        raise ValueError(f"处置数量 {qty} 超过批次可用余量 {avail}")

    ref_d = dt.date.fromisoformat(ref_date)
    exp_d = dt.date.fromisoformat(str(batch["expiry_date"])[:10])
    rem_days = (exp_d - ref_d).days
    tot_days = max(1, int(batch["total_shelf_life_days"] or 90))
    ratio_pct = round(max(0.0, min(100.0, rem_days / tot_days * 100.0)), 1)

    sku_row = conn.execute("SELECT unit_price FROM skus WHERE sku_id = ?", (str(batch["sku_id"]),)).fetchone()
    unit_price = float((sku_row["unit_price"] if sku_row else 48.0) or 48.0)
    disc = max(0.0, min(100.0, float(discount_pct)))
    recovered = round(qty * unit_price * (1.0 - disc / 100.0), 2)
    did = f"DSP-{dt.datetime.now().strftime('%Y%m%d')}-{uuid.uuid4().hex[:5].upper()}"
    now_iso = _now_iso()

    conn.execute(
        "UPDATE finished_goods_batches SET remaining_qty = MAX(0, remaining_qty - ?), updated_at = ? WHERE batch_no = ?",
        (qty, now_iso, batch_no),
    )
    planning_policy.adjust_finished_goods_on_hand(conn, str(batch["sku_id"]), -float(qty))
    conn.execute(
        """
        INSERT INTO near_expiry_disposal_orders
        (disposal_id, batch_no, sku_id, sku_name, qty, remaining_days, remaining_ratio_pct,
         pool_type, discount_pct, recovered_yuan, status, notes, created_by, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, '已落账', ?, ?, ?)
        """,
        (did, batch_no, str(batch["sku_id"]), str(batch["sku_name"]), qty, rem_days, ratio_pct, pool_type, disc, recovered, notes, actor, now_iso),
    )
    append_audit(
        conn, actor=actor, action_type="临期分池处置落账", target_obj=did,
        before_val=f"批次 {batch_no} 余量 {avail}",
        after_val=f"转入「{pool_type}」{qty}箱 · 回收 ¥{recovered}（余量 {round(avail - qty, 1)}）",
        approval_status="已生效", notes=notes or f"剩余效期 {rem_days}天 ({ratio_pct}%)",
    )
    bump_write_version(conn)
    return {
        "disposal_id": did,
        "batch_no": batch_no,
        "sku_id": str(batch["sku_id"]),
        "qty": qty,
        "pool_type": pool_type,
        "recovered_yuan": recovered,
        "remaining_after": round(max(0.0, avail - qty), 1),
    }
