"""半成品（SFG）一等公民、360° 商品画像、产线工艺批量配置与 V 型发散关系服务（Wave 6）。

纯行业无关实现：
- ZERO 硬编码 SKU 编号 / 工厂代码 / 产线编号 / 行业品类（全部从 `processes`、`skus`、`production_lines` 动态派生）
- ZERO 直接写入 `bom_stage_precedence` / `skus` / `work_orders`（统一走仓储 `mfg_engineering_repo` / `sku_repo` / `work_order_repo` / `capacity_repo`）
"""

from __future__ import annotations

import logging
import re
import sqlite3
from collections import defaultdict
from typing import Any

from backend.app.db.adapter import table_columns
from backend.app.db.cache import bump_write_version
from backend.app.db.connection import append_audit
from backend.app.db.repositories import (
    capacity_repo,
    mfg_engineering_repo,
    sku_repo,
    work_order_repo,
)
from backend.app.services import master_data

_LOG = logging.getLogger(__name__)
_PACK_SPEC_RE = re.compile(r"(\d+(?:\.\d+)?\s*(?:g|kg|ml|l|枚|粒|瓶|盒|袋|听|罐|包|件|套|张))", re.I)


def _extract_pack_spec(sku_name: str) -> str:
    m = _PACK_SPEC_RE.search(str(sku_name or ""))
    return m.group(1) if m else ""


def ensure_sfg_and_vtype_schema(conn: sqlite3.Connection) -> dict[str, Any]:
    """幂等升级半成品字段、清零假默认重叠比，并按工艺动态补齐 V 型共前道半成品母料。"""
    changed = False
    sku_cols = set(table_columns(conn, "skus"))
    if "item_type" not in sku_cols:
        conn.execute("ALTER TABLE skus ADD COLUMN item_type TEXT NOT NULL DEFAULT 'finished'")
        changed = True

    reset_cnt = work_order_repo.reset_legacy_default_overlap(conn)
    if reset_cnt > 0:
        changed = True

    mfg_engineering_repo.ensure_bom_stage_precedence_table(conn)

    # 动态按 primary_process_code 聚合现有在售成品 SKU，挑选前 2 个 SKU 最多的工艺自动生成公共半成品母料
    proc_map = {
        str(r["process_code"]): dict(r)
        for r in conn.execute("SELECT process_code, process_name, category FROM processes ORDER BY process_code").fetchall()
    }
    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in conn.execute(
        "SELECT sku_id, sku_name, category, main_line, factory_code, primary_process_code, unit "
        "FROM skus WHERE COALESCE(item_type, 'finished') != 'semi_finished' AND status != '停产' "
        "ORDER BY sku_id ASC"
    ).fetchall():
        d = dict(r)
        pc = str(d.get("primary_process_code") or "").strip()
        if pc and pc in proc_map and str(d.get("main_line") or "").strip():
            grouped[pc].append(d)

    seeded_sfg = 0
    seeded_links = 0
    seeded_sfg_meta: list[tuple[str, str, str]] = []
    top_procs = sorted(grouped.items(), key=lambda kv: (-len(kv[1]), kv[0]))[:3]
    for pc, members in top_procs:
        if len(members) < 2:
            continue
        pinfo = proc_map[pc]
        lead = members[0]
        sfg_id = f"SFG-{pc.replace('PROC-', '')}-BASE"
        sfg_name = f"{pinfo['process_name']}通用基料（半成品）"
        existing = conn.execute("SELECT sku_id, item_type FROM skus WHERE sku_id = ?", (sfg_id,)).fetchone()
        if existing is None or str(existing["item_type"] or "") != "semi_finished":
            sku_repo.upsert_sku_master(
                conn,
                sku_id=sfg_id,
                sku_name=sfg_name,
                brand="通用母料",
                category=str(pinfo.get("category") or lead.get("category") or "通用"),
                main_channel="内部领用",
                main_line=str(lead["main_line"]),
                factory_code=str(lead["factory_code"]),
                unit="kg",
                shelf_life_days=14,
                demand_class="A-X",
                status="在售",
                unit_price=0.0,
                unit_cost=15.0,
                gross_margin=0.0,
                owner="工艺部",
                primary_process_code=pc,
                fulfillment_mode="MTS",
                is_decoupling_point=1,
                item_type="semi_finished",
            )
            seeded_sfg += 1
            changed = True
        seeded_sfg_meta.append((sfg_id, sfg_name, pc))

        for fg in members[:3]:
            spec = _extract_pack_spec(str(fg["sku_name"]))
            note = f"共前道{pinfo['process_name']}母料 → 后道分化：{fg['sku_name']}{f'（{spec}）' if spec else ''}"
            if mfg_engineering_repo.ensure_bom_stage_link(
                conn,
                fg_sku_id=str(fg["sku_id"]),
                semi_sku_id=sfg_id,
                min_lag_hours=1.5,
                max_lag_hours=24.0,
                transfer_batch_ratio=0.25,
                stage_note=note,
            ):
                seeded_links += 1
                changed = True

    # A型合流（N 半成品 -> 1 真实多线总装/组合装成品）：仅选择已有跨线多工序路线或非 SFG 半成品前置的总装品
    valid_assembly_ids: set[str] = set()
    if len(seeded_sfg_meta) >= 2:
        used_procs = {pc for _, _, pc in seeded_sfg_meta}
        multi_line_fgs = {
            str(r["sku_id"])
            for r in conn.execute(
                "SELECT sku_id FROM routing_operations WHERE COALESCE(line_code, '') != '' "
                "GROUP BY sku_id HAVING COUNT(DISTINCT line_code) >= 2"
            ).fetchall()
        }
        prior_assembly_fgs = {
            str(r["fg_sku_id"])
            for r in conn.execute(
                "SELECT DISTINCT fg_sku_id FROM bom_stage_precedence WHERE semi_sku_id NOT LIKE 'SFG-%'"
            ).fetchall()
        }
        assembly_hints = ("套装", "组合", "总装", "礼包")
        assembly_candidates = [
            d
            for members_list in (v for k, v in grouped.items() if k not in used_procs)
            for d in members_list
            if (
                str(d["sku_id"]) in multi_line_fgs
                or str(d["sku_id"]) in prior_assembly_fgs
                or any(h in str(d.get("sku_name") or "") for h in assembly_hints)
            )
        ]
        assembly_candidates.sort(key=lambda x: str(x["sku_id"]))
        selected_assemblies = assembly_candidates[:2]
        valid_assembly_ids = {str(x["sku_id"]) for x in selected_assemblies}
        for fg in selected_assemblies:
            for idx_s, (sfg_id, sfg_name, _pc) in enumerate(seeded_sfg_meta[:2]):
                if mfg_engineering_repo.ensure_bom_stage_link(
                    conn,
                    fg_sku_id=str(fg["sku_id"]),
                    semi_sku_id=sfg_id,
                    min_lag_hours=2.0 if idx_s == 0 else 1.0,
                    max_lag_hours=36.0,
                    transfer_batch_ratio=0.0,
                    stage_note=f"A型合流子件：{sfg_name} → 汇入 {fg['sku_name']} 齐套总装",
                ):
                    seeded_links += 1
                    changed = True

    cleaned_stale = mfg_engineering_repo.cleanup_non_assembly_atype_links(conn, valid_assembly_ids)
    if cleaned_stale > 0:
        changed = True

    if changed:
        conn.commit()
    return {"reset_overlap_rows": reset_cnt, "seeded_sfg": seeded_sfg, "seeded_links": seeded_links}


def list_semi_finished_goods(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    ensure_sfg_and_vtype_schema(conn)
    rows = conn.execute(
        """
        SELECT s.*,
               COALESCE(p.process_name, '') AS primary_process_name,
               (SELECT COUNT(1) FROM bom_stage_precedence b WHERE b.semi_sku_id = s.sku_id) AS downstream_count
        FROM skus s
        LEFT JOIN processes p ON p.process_code = s.primary_process_code
        WHERE COALESCE(s.item_type, 'finished') = 'semi_finished'
           OR COALESCE(s.is_decoupling_point, 0) = 1
        ORDER BY s.sku_id
        """
    ).fetchall()
    return [dict(r) for r in rows]


def get_sku_profile(conn: sqlite3.Connection, sku_id: str) -> dict[str, Any]:
    ensure_sfg_and_vtype_schema(conn)
    sid = str(sku_id or "").strip()
    sku_row = conn.execute(
        """
        SELECT s.*, COALESCE(p.process_name, '') AS primary_process_name
        FROM skus s
        LEFT JOIN processes p ON p.process_code = s.primary_process_code
        WHERE s.sku_id = ?
        """,
        (sid,),
    ).fetchone()
    if sku_row is None:
        raise ValueError(f"未找到商品/半成品：{sid}")
    sku = dict(sku_row)
    sku["item_type"] = str(sku.get("item_type") or "finished")
    sku["pack_spec"] = _extract_pack_spec(str(sku.get("sku_name") or ""))
    sku["is_decoupling_point"] = bool(int(sku.get("is_decoupling_point") or 0))

    ops = [
        dict(r)
        for r in conn.execute(
            """
            SELECT ro.*, COALESCE(p.process_name, '') AS process_name, COALESCE(pl.line_name, '') AS line_name
            FROM routing_operations ro
            LEFT JOIN processes p ON p.process_code = ro.process_code
            LEFT JOIN production_lines pl ON pl.line_code = ro.line_code
            WHERE ro.sku_id = ?
            ORDER BY ro.op_seq ASC, ro.id ASC
            """,
            (sid,),
        ).fetchall()
    ]

    compat_lines = [
        dict(r)
        for r in conn.execute(
            """
            SELECT slr.line_code, COALESCE(pl.line_name, slr.line_code) AS line_name,
                   COALESCE(slr.net_rate, 0.0) AS net_rate, COALESCE(slr.eff_factor, 1.0) AS eff_factor,
                   COALESCE(slr.is_primary, 0) AS is_primary, COALESCE(slr.process_code, '') AS process_code
            FROM sku_line_rates slr
            LEFT JOIN production_lines pl ON pl.line_code = slr.line_code
            WHERE slr.sku_id = ? AND COALESCE(slr.is_enabled, 1) = 1
            ORDER BY slr.is_primary DESC, slr.line_code ASC
            """,
            (sid,),
        ).fetchall()
    ]

    bom_items = [
        dict(r)
        for r in conn.execute(
            """
            SELECT id, material_id, material_name, unit, usage_per_unit,
                   COALESCE(scrap_rate, 0.0) AS scrap_rate,
                   COALESCE(child_type, '原料') AS child_type,
                   COALESCE(stage_name, '') AS stage_name,
                   COALESCE(notes, '') AS notes
            FROM bom_items
            WHERE sku_id = ?
            ORDER BY stage_name ASC, id ASC
            """,
            (sid,),
        ).fetchall()
    ]

    sfg_upstream = [
        dict(r)
        for r in conn.execute(
            """
            SELECT b.fg_sku_id, b.semi_sku_id, COALESCE(s.sku_name, b.semi_sku_id) AS semi_sku_name,
                   COALESCE(s.main_line, '') AS semi_main_line,
                   COALESCE(s.primary_process_code, '') AS semi_process_code,
                   b.min_lag_hours, b.max_lag_hours, b.transfer_batch_ratio, b.stage_note
            FROM bom_stage_precedence b
            LEFT JOIN skus s ON s.sku_id = b.semi_sku_id
            WHERE b.fg_sku_id = ?
            ORDER BY b.semi_sku_id ASC
            """,
            (sid,),
        ).fetchall()
    ]

    upstream_ids = [str(u["semi_sku_id"]) for u in sfg_upstream]
    divergent_peers: list[dict[str, Any]] = []
    if upstream_ids:
        ph = ",".join("?" for _ in upstream_ids)
        divergent_peers = [
            dict(r)
            for r in conn.execute(
                f"""
                SELECT DISTINCT b.fg_sku_id AS sku_id, COALESCE(s.sku_name, b.fg_sku_id) AS sku_name,
                       COALESCE(s.main_line, '') AS main_line, b.semi_sku_id,
                       b.min_lag_hours, b.transfer_batch_ratio, b.stage_note
                FROM bom_stage_precedence b
                LEFT JOIN skus s ON s.sku_id = b.fg_sku_id
                WHERE b.semi_sku_id IN ({ph}) AND b.fg_sku_id != ?
                ORDER BY b.semi_sku_id, b.fg_sku_id
                """,
                tuple(upstream_ids) + (sid,),
            ).fetchall()
        ]

    downstream_finished = [
        dict(r)
        for r in conn.execute(
            """
            SELECT b.fg_sku_id AS sku_id, COALESCE(s.sku_name, b.fg_sku_id) AS sku_name,
                   COALESCE(s.main_line, '') AS main_line,
                   COALESCE(s.category, '') AS category,
                   b.min_lag_hours, b.max_lag_hours, b.transfer_batch_ratio, b.stage_note
            FROM bom_stage_precedence b
            LEFT JOIN skus s ON s.sku_id = b.fg_sku_id
            WHERE b.semi_sku_id = ?
            ORDER BY b.fg_sku_id ASC
            """,
            (sid,),
        ).fetchall()
    ]

    all_processes = [
        dict(r)
        for r in conn.execute("SELECT process_code, process_name, category, default_rate FROM processes ORDER BY process_code").fetchall()
    ]
    all_lines = [
        dict(r)
        for r in conn.execute("SELECT line_code, line_name, factory_code, category, COALESCE(parallel_stations, 1) AS parallel_stations FROM production_lines ORDER BY line_code").fetchall()
    ]
    all_compat = [
        dict(r)
        for r in conn.execute("SELECT process_code, line_code, priority, eff_factor, is_enabled FROM process_line_compat WHERE COALESCE(is_enabled, 1) = 1").fetchall()
    ]
    all_sfg_skus = list_semi_finished_goods(conn)
    all_skus_brief = [
        dict(r)
        for r in conn.execute("SELECT sku_id, sku_name, COALESCE(item_type, 'finished') AS item_type, category FROM skus ORDER BY item_type DESC, sku_id ASC").fetchall()
    ]

    return {
        "sku": sku,
        "routing_operations": ops,
        "compatible_lines": compat_lines,
        "bom_items": bom_items,
        "sfg_upstream": sfg_upstream,
        "divergent_peers": divergent_peers,
        "downstream_finished": downstream_finished,
        "all_processes": all_processes,
        "all_lines": all_lines,
        "process_line_compat": all_compat,
        "all_sfg_skus": all_sfg_skus,
        "all_skus": all_skus_brief,
    }


def update_sku_profile(
    conn: sqlite3.Connection,
    sku_id: str,
    payload: dict[str, Any],
    *,
    actor: str = "工艺工程师",
) -> dict[str, Any]:
    ensure_sfg_and_vtype_schema(conn)
    sid = str(sku_id or "").strip()
    cur_row = conn.execute("SELECT * FROM skus WHERE sku_id = ?", (sid,)).fetchone()
    if cur_row is None:
        raise ValueError(f"未找到商品/半成品：{sid}")
    cur = dict(cur_row)

    item_type = str(payload.get("item_type") or cur.get("item_type") or "finished").strip().lower()
    if item_type not in ("finished", "semi_finished"):
        item_type = "finished"

    sku_update = {
        "sku_id": sid,
        "sku_name": str(payload.get("sku_name") or cur.get("sku_name") or sid),
        "brand": str(cur.get("brand") or ""),
        "category": str(payload.get("category") or cur.get("category") or "通用"),
        "main_channel": str(cur.get("main_channel") or ""),
        "main_line": str(payload.get("main_line") if payload.get("main_line") is not None else (cur.get("main_line") or "")).strip(),
        "factory_code": str(cur.get("factory_code") or ""),
        "unit": str(payload.get("unit") or cur.get("unit") or "件"),
        "shelf_life_days": cur.get("shelf_life_days"),
        "demand_class": str(cur.get("demand_class") or "B-Y"),
        "status": str(cur.get("status") or "在售"),
        "unit_price": float(cur.get("unit_price") or 0.0),
        "unit_cost": float(cur.get("unit_cost") or 0.0),
        "gross_margin": float(cur.get("gross_margin") or 0.0),
        "owner": str(cur.get("owner") or ""),
        "primary_process_code": str(payload.get("primary_process_code") if payload.get("primary_process_code") is not None else (cur.get("primary_process_code") or "")).strip(),
        "fulfillment_mode": str(payload.get("fulfillment_mode") or cur.get("fulfillment_mode") or "MTS"),
        "is_decoupling_point": bool(payload.get("is_decoupling_point") if payload.get("is_decoupling_point") is not None else (item_type == "semi_finished" or bool(cur.get("is_decoupling_point")))),
    }
    master_data.upsert_sku(conn, sku_update, actor=actor)
    sku_repo.upsert_sku_master(
        conn,
        sku_id=sku_update["sku_id"],
        sku_name=sku_update["sku_name"],
        brand=sku_update["brand"],
        category=sku_update["category"],
        main_channel=sku_update["main_channel"],
        main_line=sku_update["main_line"],
        factory_code=sku_update["factory_code"],
        unit=sku_update["unit"],
        shelf_life_days=sku_update["shelf_life_days"],
        demand_class=sku_update["demand_class"],
        status=sku_update["status"],
        unit_price=sku_update["unit_price"],
        unit_cost=sku_update["unit_cost"],
        gross_margin=sku_update["gross_margin"],
        owner=sku_update["owner"],
        primary_process_code=sku_update["primary_process_code"],
        fulfillment_mode=sku_update["fulfillment_mode"],
        is_decoupling_point=1 if sku_update["is_decoupling_point"] else 0,
        item_type=item_type,
    )

    if payload.get("routing_operations") is not None:
        master_data.replace_sku_routing_operations(conn, sid, list(payload["routing_operations"]), actor=actor)

    if payload.get("sfg_upstream") is not None:
        valid_links = []
        for link in payload["sfg_upstream"]:
            semi_id = str(link.get("semi_sku_id") or "").strip()
            if not semi_id or semi_id == sid:
                continue
            if not conn.execute("SELECT 1 FROM skus WHERE sku_id = ?", (semi_id,)).fetchone():
                raise ValueError(f"上游半成品「{semi_id}」不存在")
            valid_links.append(link)
        mfg_engineering_repo.replace_bom_stage_links_for_fg(conn, sid, valid_links)

    bump_write_version(conn)
    append_audit(
        conn, actor=actor, action_type="更新商品画像与工艺",
        target_obj=sid, before_val="", after_val=f"type={item_type} proc={sku_update['primary_process_code']}",
        approval_status="已生效", notes="Wave 6 商品画像 360°",
    )
    return get_sku_profile(conn, sid)


def update_line_processes(
    conn: sqlite3.Connection,
    line_code: str,
    payload: dict[str, Any],
    *,
    actor: str = "工艺工程师",
) -> dict[str, Any]:
    lc = str(line_code or "").strip().upper()
    if not conn.execute("SELECT 1 FROM production_lines WHERE line_code = ?", (lc,)).fetchone():
        raise ValueError(f"产线「{lc}」不存在")

    if payload.get("parallel_stations") is not None:
        ps = max(1, min(8, int(payload["parallel_stations"])))
        capacity_repo.update_line_fields(conn, lc, {"parallel_stations": ps})

    if payload.get("processes") is not None:
        for item in payload["processes"]:
            pc = str(item.get("process_code") or "").strip()
            if not pc:
                continue
            master_data.upsert_process_line_compat(
                conn,
                {
                    "process_code": pc,
                    "line_code": lc,
                    "priority": max(1, int(item.get("priority") or 2)),
                    "eff_factor": max(0.1, float(item.get("eff_factor") or 1.0)),
                    "is_enabled": bool(item.get("is_enabled", True)),
                },
                actor=actor,
            )

    bump_write_version(conn)
    append_audit(
        conn, actor=actor, action_type="更新产线支持工艺",
        target_obj=lc, before_val="", after_val=f"processes={len(payload.get('processes') or [])}",
        approval_status="已生效", notes="Wave 6 产线工艺矩阵",
    )
    line_row = dict(conn.execute("SELECT * FROM production_lines WHERE line_code = ?", (lc,)).fetchone())
    compat_rows = [
        dict(r)
        for r in conn.execute(
            "SELECT * FROM process_line_compat WHERE line_code = ? ORDER BY priority ASC, process_code ASC",
            (lc,),
        ).fetchall()
    ]
    return {"line": line_row, "processes": compat_rows}


def enrich_aps_plan_items(conn: sqlite3.Connection, items: list[dict[str, Any]]) -> None:
    """为 APS 工单条补充真实工序名、工艺名、成品/半成品类型与上游半成品名称，并清理遗留假 0.35 overlap_ratio（Wave 6）。"""
    try:
        ensure_sfg_and_vtype_schema(conn)
    except Exception as exc:
        _LOG.debug("ensure_sfg_and_vtype_schema skipped: %s", exc)
    proc_map = {
        str(r["process_code"]): str(r["process_name"])
        for r in conn.execute("SELECT process_code, process_name FROM processes").fetchall()
    }
    has_item_type = "item_type" in set(table_columns(conn, "skus"))
    sku_sel = (
        "SELECT sku_id, primary_process_code, COALESCE(item_type, 'finished') AS item_type FROM skus"
        if has_item_type
        else "SELECT sku_id, primary_process_code, 'finished' AS item_type FROM skus"
    )
    sku_map = {str(r["sku_id"]): dict(r) for r in conn.execute(sku_sel).fetchall()}
    first_op: dict[str, str] = {}
    for ro in conn.execute("SELECT sku_id, op_name FROM routing_operations ORDER BY sku_id, op_seq ASC, id ASC").fetchall():
        first_op.setdefault(str(ro["sku_id"]), str(ro["op_name"] or ""))
    up_sfg: dict[str, str] = {}
    try:
        for bp in conn.execute(
            "SELECT b.fg_sku_id, COALESCE(s.sku_name, b.semi_sku_id) AS semi_name "
            "FROM bom_stage_precedence b LEFT JOIN skus s ON s.sku_id = b.semi_sku_id"
        ).fetchall():
            up_sfg.setdefault(str(bp["fg_sku_id"]), str(bp["semi_name"] or ""))
    except sqlite3.OperationalError as exc:
        _LOG.debug("bom_stage_precedence read skipped: %s", exc)
    for item in items:
        sid = str(item.get("sku_id") or "")
        sm = sku_map.get(sid) or {}
        pc = str(item.get("process_code") or sm.get("primary_process_code") or "")
        item.setdefault("process_code", pc)
        item.setdefault("process_name", proc_map.get(pc, ""))
        item.setdefault("op_name", first_op.get(sid, "") or proc_map.get(pc, ""))
        item.setdefault("item_type", str(sm.get("item_type") or "finished"))
        item.setdefault("upstream_sfg_name", up_sfg.get(sid, ""))
        raw_ov = float(item.get("overlap_ratio") if item.get("overlap_ratio") is not None else 0.0)
        if abs(raw_ov - 0.35) < 0.001 and not str(item.get("manual_override_note") or "").strip() and int(item.get("station_slot") or 1) <= 1:
            item["overlap_ratio"] = 0.0
