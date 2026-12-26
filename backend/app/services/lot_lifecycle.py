"""v12.6 通用批次生命周期（Lot）、完工放行门禁（Release Gate）与客户/渠道准入规则服务。

设计要点（完全行业无关，通过 Industry Pack 术语词典映射）：
- 食品快消：保质期 FEFO + 微生物 QA 放行 + 渠道允收期（如 KA ≥ 2/3、商超 ≥ 1/2、电商 ≥ 1/3）
- 医药美妆：GMP 批签发 + 效期 FEFO + 医院/药房效期准入
- 3C电子：老化测试/OQC 放行 + 潮敏件/电池库龄准入
- 流程化工：化验固化放行 + 批次活性期管理
"""

from __future__ import annotations

from datetime import date, timedelta
import logging
import sqlite3
from typing import Any
import uuid

from backend.app.core.industry_packs import get_platform_capabilities
from backend.app.db.adapter import table_exists
from backend.app.db.cache import bump_write_version
from backend.app.db.connection import append_audit, now_iso

_LOG = logging.getLogger(__name__)


def _is_hold_status(qc_status: Any) -> bool:
    return str(qc_status or "").strip().lower() in ("qc_hold", "待检", "待放行", "hold")


def _is_released_status(qc_status: Any) -> bool:
    return str(qc_status or "").strip().lower() in ("released", "放行", "已放行")


def sync_finished_goods_batches_from_lots(
    conn: sqlite3.Connection,
    *,
    lot_id: str | None = None,
) -> int:
    """以 inventory_lots 为唯一成品批次真值源，单向同步到兼容表 finished_goods_batches，消除双表割裂。"""
    has_batches = table_exists(conn, "finished_goods_batches")
    if not has_batches:
        return 0

    where = "WHERE l.lot_id = ?" if lot_id else ""
    params: tuple[Any, ...] = (lot_id,) if lot_id else ()
    rows = conn.execute(
        f"""
        SELECT l.*, COALESCE(s.sku_name, l.sku_id) AS sku_name,
               COALESCE(s.main_line, '') AS main_line,
               COALESCE(s.shelf_life_days, 180) AS shelf_life_days
        FROM inventory_lots l
        LEFT JOIN skus s ON s.sku_id = l.sku_id
        {where}
        """,
        params,
    ).fetchall()
    ts = now_iso()
    synced = 0
    for r in rows:
        b_no = str(r["lot_no"] or r["lot_id"])
        qty = float(r["qty"] or 0.0)
        qst = str(r["qc_status"] or "released")
        status_cn = "待检" if _is_hold_status(qst) else ("已耗尽" if qty <= 0.01 else "已放行")
        conn.execute(
            """
            INSERT INTO finished_goods_batches
            (batch_no, sku_id, sku_name, mo_id, line_code, warehouse_code, production_date, expiry_date,
             total_shelf_life_days, qty, remaining_qty, status, qa_release_at, qa_checked_at, created_at, updated_at)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(batch_no) DO UPDATE SET
                remaining_qty=excluded.remaining_qty,
                status=excluded.status,
                qa_release_at=excluded.qa_release_at,
                qa_checked_at=excluded.qa_checked_at,
                updated_at=excluded.updated_at
            """,
            (
                b_no,
                str(r["sku_id"]),
                str(r["sku_name"]),
                str(r["source_mo"] or ""),
                str(r["main_line"] or ""),
                str(r["warehouse_code"]),
                str(r["mfg_date"]),
                str(r["expire_date"]),
                max(1, int(r["shelf_life_days"] or 180)),
                qty,
                qty,
                status_cn,
                str(r["release_available_at"] or ts[:10]),
                ts if status_cn == "已放行" else "",
                ts,
                ts,
            ),
        )
        synced += 1
    return synced


def ensure_lot_tables(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS inventory_lots (
            lot_id TEXT PRIMARY KEY,
            sku_id TEXT NOT NULL,
            warehouse_code TEXT NOT NULL,
            lot_no TEXT NOT NULL,
            mfg_date TEXT NOT NULL,
            expire_date TEXT NOT NULL,
            qty REAL NOT NULL DEFAULT 0,
            qc_status TEXT NOT NULL DEFAULT 'released',
            release_available_at TEXT NOT NULL DEFAULT '',
            source_mo TEXT NOT NULL DEFAULT '',
            updated_at TEXT NOT NULL DEFAULT ''
        )
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS ix_inventory_lots_sku_wh ON inventory_lots(sku_id, warehouse_code, qc_status, expire_date)"
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS channel_eligibility_rules (
            rule_id TEXT PRIMARY KEY,
            channel_name TEXT NOT NULL UNIQUE,
            min_remaining_ratio REAL NOT NULL DEFAULT 0.333,
            hold_hours_default REAL NOT NULL DEFAULT 48.0,
            description TEXT NOT NULL DEFAULT '',
            updated_at TEXT NOT NULL DEFAULT ''
        )
        """
    )

    # 幂等初始化默认渠道准入规则
    rc = int(conn.execute("SELECT COUNT(*) FROM channel_eligibility_rules").fetchone()[0])
    if rc == 0:
        ts = now_iso()
        defaults = [
            ("ELIG-KA", "重点KA/大型商超", 0.667, 48.0, "要求剩余保质期 >= 2/3（66.7%，与配置中心/渠道账本同源）", ts),
            ("ELIG-EC", "线上电商", 0.500, 24.0, "要求剩余保质期 >= 1/2（50.0%，与配置中心/渠道账本同源）", ts),
            ("ELIG-TT", "特通/流通渠道", 0.333, 24.0, "要求剩余保质期 >= 1/3（33.3%，与配置中心/渠道账本同源）", ts),
            ("ELIG-GEN", "通用工业/直供", 0.000, 12.0, "无强制效期门槛，放行即可发运", ts),
        ]
        for d_row in defaults:
            conn.execute(
                """
                INSERT INTO channel_eligibility_rules
                (rule_id, channel_name, min_remaining_ratio, hold_hours_default, description, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(rule_id) DO NOTHING
                """,
                d_row,
            )


def _as_of_date(conn: sqlite3.Connection) -> date:
    try:
        row = conn.execute("SELECT as_of_date FROM enterprise_config WHERE id = 1").fetchone()
        if row and row["as_of_date"]:
            return date.fromisoformat(str(row["as_of_date"])[:10])
    except Exception as exc:
        _LOG.warning("_as_of_date fallback to today: %s", exc)
    return date.today()


def ensure_lots_seeded(conn: sqlite3.Connection) -> None:
    """若批次表为空，基于现有 warehouse_sku_stock 确定性拆分为新鲜/常规/临期/待放行批次（总数量守恒）。"""
    ensure_lot_tables(conn)
    cnt = int(conn.execute("SELECT COUNT(*) FROM inventory_lots").fetchone()[0])
    if cnt > 0:
        return

    # 确保 warehouse_sku_stock 已存在
    if not table_exists(conn, "warehouse_sku_stock"):
        return

    as_of = _as_of_date(conn)
    ts = now_iso()
    sku_life = {
        str(r["sku_id"]): max(30, int(r["shelf_life_days"] or 180))
        for r in conn.execute("SELECT sku_id, shelf_life_days FROM skus").fetchall()
    }
    rows = conn.execute(
        "SELECT sku_id, warehouse_code, on_hand, min_shelf_life_days, total_shelf_life_days FROM warehouse_sku_stock WHERE on_hand > 0 ORDER BY sku_id, warehouse_code"
    ).fetchall()

    inserts: list[tuple[Any, ...]] = []
    for idx, r in enumerate(rows):
        sid = str(r["sku_id"])
        wcode = str(r["warehouse_code"])
        on_hand = float(r["on_hand"] or 0.0)
        exp_q = min(on_hand, (float(r["on_hand"] or 0.0) * 0.15 if float(r["min_shelf_life_days"] or 90) < float(r["total_shelf_life_days"] or 180) * 0.45 else 0.0))
        life = sku_life.get(sid, 180)
        rem = max(0.0, on_hand - exp_q)

        # 约 10%（每 3 条取 1 条）模拟刚完工入库尚在放行门禁（qc_hold）的新批次
        qa_q = round(rem * 0.12, 0) if (idx % 3 == 0 and rem >= 80) else 0.0
        fresh_q = round((rem - qa_q) * 0.65, 0)
        mid_q = round(max(0.0, rem - qa_q - fresh_q), 0)

        if qa_q > 0:
            mfg = as_of - timedelta(days=1)
            exp = mfg + timedelta(days=life)
            inserts.append((
                f"LOT-{sid}-{wcode}-QA",
                sid,
                wcode,
                f"B{mfg.strftime('%Y%m%d')}-Q",
                mfg.isoformat(),
                exp.isoformat(),
                qa_q,
                "qc_hold",
                (as_of + timedelta(days=2)).isoformat(),
                f"MO-NEW-{idx + 1:03d}",
                ts,
            ))
        if fresh_q > 0:
            mfg = as_of - timedelta(days=max(5, int(life * 0.12)))
            exp = mfg + timedelta(days=life)
            inserts.append((
                f"LOT-{sid}-{wcode}-A",
                sid,
                wcode,
                f"B{mfg.strftime('%Y%m%d')}-A",
                mfg.isoformat(),
                exp.isoformat(),
                fresh_q,
                "released",
                as_of.isoformat(),
                "",
                ts,
            ))
        if mid_q > 0:
            mfg = as_of - timedelta(days=max(15, int(life * 0.42)))
            exp = mfg + timedelta(days=life)
            inserts.append((
                f"LOT-{sid}-{wcode}-B",
                sid,
                wcode,
                f"B{mfg.strftime('%Y%m%d')}-B",
                mfg.isoformat(),
                exp.isoformat(),
                mid_q,
                "released",
                as_of.isoformat(),
                "",
                ts,
            ))
        if exp_q > 0:
            mfg = as_of - timedelta(days=max(20, int(life * 0.78)))
            exp = mfg + timedelta(days=life)
            inserts.append((
                f"LOT-{sid}-{wcode}-C",
                sid,
                wcode,
                f"B{mfg.strftime('%Y%m%d')}-C",
                mfg.isoformat(),
                exp.isoformat(),
                exp_q,
                "released",
                as_of.isoformat(),
                "",
                ts,
            ))

    if inserts:
        conn.executemany(
            """
            INSERT OR IGNORE INTO inventory_lots
            (lot_id, sku_id, warehouse_code, lot_no, mfg_date, expire_date, qty, qc_status, release_available_at, source_mo, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            inserts,
        )


def get_lot_lifecycle_overview(
    conn: sqlite3.Connection,
    *,
    warehouse: str = "all",
    sku_id: str | None = None,
    qc_status: str = "all",
    limit: int = 80,
) -> dict[str, Any]:
    ensure_lots_seeded(conn)
    as_of = _as_of_date(conn)
    pack = get_platform_capabilities(conn)

    sku_map = {
        str(r["sku_id"]): {"sku_name": str(r["sku_name"]), "category": str(r["category"] or ""), "shelf_life_days": max(30, int(r["shelf_life_days"] or 180))}
        for r in conn.execute("SELECT sku_id, sku_name, category, shelf_life_days FROM skus").fetchall()
    }
    wh_map = {}
    if table_exists(conn, "warehouses"):
        wh_map = {
            str(r["warehouse_code"]): str(r["warehouse_name"])
            for r in conn.execute("SELECT warehouse_code, warehouse_name FROM warehouses").fetchall()
        }

    rules = [
        dict(r)
        for r in conn.execute("SELECT * FROM channel_eligibility_rules ORDER BY min_remaining_ratio DESC").fetchall()
    ]

    clauses = ["qty > 0"]
    params: list[Any] = []
    if warehouse and warehouse != "all":
        clauses.append("warehouse_code = ?")
        params.append(warehouse)
    if sku_id:
        clauses.append("sku_id = ?")
        params.append(sku_id)
    if qc_status and qc_status != "all":
        if _is_hold_status(qc_status):
            clauses.append("qc_status IN ('qc_hold', '待检', '待放行')")
        elif _is_released_status(qc_status):
            clauses.append("qc_status IN ('released', '放行', '已放行')")
        else:
            clauses.append("qc_status = ?")
            params.append(qc_status)

    where_sql = " AND ".join(clauses)

    # WP-13: 全局 KPI 聚合必须在 LIMIT 分页之前对全量匹配批次执行，防止分页截断失真
    all_matching_rows = conn.execute(
        f"SELECT sku_id, expire_date, qty, qc_status FROM inventory_lots WHERE {where_sql}",
        params,
    ).fetchall()
    total_lots_all = len(all_matching_rows)
    total_released_qty = 0.0
    total_qa_hold_qty = 0.0
    total_qa_hold_lots = 0
    total_near_expiry_qty = 0.0
    for ar in all_matching_rows:
        sid = str(ar["sku_id"])
        sinfo = sku_map.get(sid, {"sku_name": sid, "category": "", "shelf_life_days": 180})
        try:
            exp_dt = date.fromisoformat(str(ar["expire_date"])[:10])
            rem_days = (exp_dt - as_of).days
        except ValueError:
            rem_days = sinfo["shelf_life_days"]
        life = sinfo["shelf_life_days"]
        rem_ratio = max(0.0, min(1.0, rem_days / max(1, life)))
        qty = float(ar["qty"] or 0.0)
        if _is_hold_status(ar["qc_status"]):
            total_qa_hold_qty += qty
            total_qa_hold_lots += 1
        else:
            total_released_qty += qty
        if rem_ratio < 0.333:
            total_near_expiry_qty += qty

    rows = conn.execute(
        f"SELECT * FROM inventory_lots WHERE {where_sql} ORDER BY CASE WHEN qc_status IN ('qc_hold','待检','待放行') THEN 0 ELSE 1 END, expire_date ASC LIMIT ?",
        (*params, max(1, min(300, limit))),
    ).fetchall()

    items: list[dict[str, Any]] = []
    for r in rows:
        sid = str(r["sku_id"])
        sinfo = sku_map.get(sid, {"sku_name": sid, "category": "", "shelf_life_days": 180})
        exp_dt = date.fromisoformat(str(r["expire_date"])[:10])
        rem_days = (exp_dt - as_of).days
        life = sinfo["shelf_life_days"]
        rem_ratio = round(max(0.0, min(1.0, rem_days / max(1, life))), 3)
        qty = float(r["qty"] or 0.0)
        raw_qst = str(r["qc_status"])
        qst = "qc_hold" if _is_hold_status(raw_qst) else "released"

        eligible_channels = [
            str(rule["channel_name"])
            for rule in rules
            if qst == "released" and rem_ratio >= float(rule["min_remaining_ratio"] or 0.0)
        ]
        items.append(
            {
                "lot_id": str(r["lot_id"]),
                "lot_no": str(r["lot_no"]),
                "sku_id": sid,
                "sku_name": sinfo["sku_name"],
                "category": sinfo["category"],
                "warehouse_code": str(r["warehouse_code"]),
                "warehouse_name": wh_map.get(str(r["warehouse_code"]), str(r["warehouse_code"])),
                "mfg_date": str(r["mfg_date"]),
                "expire_date": str(r["expire_date"]),
                "remaining_days": rem_days,
                "remaining_ratio": rem_ratio,
                "remaining_pct": round(rem_ratio * 100, 1),
                "qty": round(qty, 0),
                "qc_status": qst,
                "release_available_at": str(r["release_available_at"] or ""),
                "eligible_channels": eligible_channels,
                "risk_level": "hold" if qst == "qc_hold" else ("risk" if rem_ratio < 0.333 else ("warn" if rem_ratio < 0.5 else "ok")),
            }
        )

    return {
        "enabled": bool(pack["capabilities"].get("cap_lot_lifecycle") or pack["capabilities"].get("cap_release_gate")),
        "release_gate_label": pack["terminology"].get("release_gate", "完工放行门禁"),
        "lot_lifecycle_label": pack["terminology"].get("lot_lifecycle", "批次生命周期"),
        "summary": {
            "total_lots": total_lots_all,
            "returned_lots": len(items),
            "released_qty": round(total_released_qty, 0),
            "qa_hold_qty": round(total_qa_hold_qty, 0),
            "qa_hold_lots": total_qa_hold_lots,
            "near_expiry_qty": round(total_near_expiry_qty, 0),
        },
        "eligibility_rules": rules,
        "lots": items,
    }


def release_qa_lot(conn: sqlite3.Connection, *, lot_id: str, actor: str = "质量放行员") -> dict[str, Any]:
    ensure_lots_seeded(conn)
    row = conn.execute("SELECT * FROM inventory_lots WHERE lot_id = ?", (lot_id,)).fetchone()
    if row is None:
        raise ValueError(f"未找到批次：{lot_id}")
    if _is_released_status(row["qc_status"]):
        return {"lot_id": lot_id, "qc_status": "released", "unlocked_qty": 0.0, "message": "该批次已放行，无需重复操作"}

    ts = now_iso()
    sid = str(row["sku_id"])
    wcode = str(row["warehouse_code"])
    qty = float(row["qty"] or 0.0)
    as_of = _as_of_date(conn)

    conn.execute(
        "UPDATE inventory_lots SET qc_status = 'released', release_available_at = ?, updated_at = ? WHERE lot_id = ?",
        (ts[:10], ts, lot_id),
    )

    # WP-13: QA 放行实时同步成品可用库存（warehouse_sku_stock + finished_goods_inventory）与兼容批次表
    new_wh_oh = qty
    has_ws = table_exists(conn, "warehouse_sku_stock")
    if has_ws and qty > 0:
        ws_row = conn.execute(
            "SELECT on_hand FROM warehouse_sku_stock WHERE warehouse_code = ? AND sku_id = ?",
            (wcode, sid),
        ).fetchone()
        if ws_row is not None:
            new_wh_oh = round(float(ws_row["on_hand"] or 0.0) + qty, 2)
            conn.execute(
                "UPDATE warehouse_sku_stock SET on_hand = ? WHERE warehouse_code = ? AND sku_id = ?",
                (new_wh_oh, wcode, sid),
            )
        else:
            sku_info = conn.execute("SELECT shelf_life_days FROM skus WHERE sku_id = ?", (sid,)).fetchone()
            tot_life = max(30, int((sku_info["shelf_life_days"] if sku_info else 180) or 180))
            try:
                rem_days = max(1, (date.fromisoformat(str(row["expire_date"])[:10]) - as_of).days)
            except ValueError:
                rem_days = tot_life
            conn.execute(
                """
                INSERT INTO warehouse_sku_stock
                (warehouse_code, sku_id, on_hand, in_transit, safety_stock, avg_wk_demand, min_shelf_life_days, total_shelf_life_days)
                VALUES (?,?,?,0,0,0,?,?)
                """,
                (wcode, sid, round(qty, 2), rem_days, tot_life),
            )

    new_fg_oh = new_wh_oh
    has_fg = table_exists(conn, "finished_goods_inventory")
    if has_fg and qty > 0:
        if has_ws:
            agg = conn.execute(
                "SELECT COALESCE(SUM(on_hand), 0) AS s FROM warehouse_sku_stock WHERE sku_id = ?",
                (sid,),
            ).fetchone()
            new_fg_oh = round(float(agg["s"] or 0.0), 2) if agg else new_wh_oh
            conn.execute(
                "UPDATE finished_goods_inventory SET on_hand = ? WHERE sku_id = ?",
                (new_fg_oh, sid),
            )
        else:
            conn.execute(
                "UPDATE finished_goods_inventory SET on_hand = ROUND(COALESCE(on_hand, 0) + ?, 2) WHERE sku_id = ?",
                (qty, sid),
            )
            fg_row = conn.execute("SELECT on_hand FROM finished_goods_inventory WHERE sku_id = ?", (sid,)).fetchone()
            new_fg_oh = round(float(fg_row["on_hand"] or 0.0), 2) if fg_row else new_wh_oh

    sync_finished_goods_batches_from_lots(conn, lot_id=lot_id)

    append_audit(
        conn,
        actor=actor,
        action_type="批次放行解锁",
        target_obj=f"{sid} / {row['lot_no']}",
        before_val=f"qc_hold ({qty:,.0f})",
        after_val=f"released ({qty:,.0f}) · 仓可用 {new_wh_oh:,.0f}",
        approval_status="已生效",
        notes=f"放行门禁通过，已解锁 {qty:,.0f} 实时同步至 {wcode} 可用库存与 ATP",
    )
    write_ver = bump_write_version(conn)
    return {
        "lot_id": lot_id,
        "lot_no": str(row["lot_no"]),
        "sku_id": sid,
        "warehouse_code": wcode,
        "qc_status": "released",
        "unlocked_qty": round(qty, 0),
        "new_warehouse_on_hand": new_wh_oh,
        "new_fg_on_hand": new_fg_oh,
        "write_version": write_ver,
        "message": f"批次 {row['lot_no']} 已放行，解锁 {qty:,.0f} 实时同步至可发库存（ATP）",
    }


release_lot = release_qa_lot


def update_eligibility_rule(
    conn: sqlite3.Connection,
    *,
    channel_name: str,
    min_remaining_ratio: float,
    hold_hours_default: float = 48.0,
    description: str = "",
    actor: str = "计划管理员",
) -> dict[str, Any]:
    ensure_lot_tables(conn)
    ratio = max(0.0, min(0.95, float(min_remaining_ratio)))
    hold_h = max(0.0, min(720.0, float(hold_hours_default)))
    ts = now_iso()
    existing = conn.execute("SELECT rule_id FROM channel_eligibility_rules WHERE channel_name = ?", (channel_name,)).fetchone()
    if existing:
        conn.execute(
            """
            UPDATE channel_eligibility_rules
            SET min_remaining_ratio = ?, hold_hours_default = ?, description = ?, updated_at = ?
            WHERE channel_name = ?
            """,
            (ratio, hold_h, description, ts, channel_name),
        )
        rid = str(existing["rule_id"])
    else:
        rid = f"ELIG-{uuid.uuid4().hex[:6].upper()}"
        conn.execute(
            """
            INSERT INTO channel_eligibility_rules
            (rule_id, channel_name, min_remaining_ratio, hold_hours_default, description, updated_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (rid, channel_name, ratio, hold_h, description, ts),
        )
    append_audit(
        conn,
        actor=actor,
        action_type="更新渠道准入规则",
        target_obj=channel_name,
        before_val="",
        after_val=f"剩余寿命>={round(ratio * 100, 1)}% · 放行门禁 {hold_h:.0f}h",
        approval_status="已生效",
        notes=description,
    )
    return {"rule_id": rid, "channel_name": channel_name, "min_remaining_ratio": ratio, "hold_hours_default": hold_h}
