"""主数据全量 CRUD 与引用完整性校验服务（WP-D5）。

覆盖：工厂 / 仓库 / 渠道 / 产线 / SKU / 物料 / BOM / 单位换算。
红线：
- 新增或修改产线、SKU 时必须校验 factory_code 存在于 factories，绝不隐式兜底 DG；
- 新增或修改 BOM 时必须校验 sku_id 与 material_id 存在；
- shelf_life_days 允许显式 NULL（无保质期行业）和 9999（永久），绝不强制改写为 180；
- 所有写操作统一 bump_write_version 并写入不可篡改 audit_logs。
"""

from __future__ import annotations

import sqlite3
from typing import Any

from backend.app.db.cache import bump_write_version
from backend.app.db.connection import append_audit, now_iso


def _ensure_factory_exists(conn: sqlite3.Connection, factory_code: str) -> str:
    fc = str(factory_code or "").strip()
    if not fc:
        raise ValueError("factory_code 不能为空（请先创建工厂主数据）")
    row = conn.execute("SELECT 1 FROM factories WHERE factory_code = ?", (fc,)).fetchone()
    if not row:
        raise ValueError(f"工厂编码「{fc}」不存在，请先在工厂主数据中创建")
    return fc


# ── 1. Factories ─────────────────────────────────────────────────────────────


def list_factories(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    return [dict(r) for r in conn.execute("SELECT * FROM factories ORDER BY factory_code").fetchall()]


def upsert_factory(conn: sqlite3.Connection, data: dict[str, Any], *, actor: str = "数据管理员") -> dict[str, Any]:
    fc = str(data.get("factory_code") or "").strip()
    fn = str(data.get("factory_name") or "").strip()
    if not fc or not fn:
        raise ValueError("factory_code 与 factory_name 均为必填")
    existed = conn.execute("SELECT 1 FROM factories WHERE factory_code = ?", (fc,)).fetchone()
    conn.execute(
        """
        INSERT INTO factories (factory_code, factory_name, location, lines_text, planner, timezone, status)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(factory_code) DO UPDATE SET
            factory_name = excluded.factory_name,
            location = excluded.location,
            lines_text = excluded.lines_text,
            planner = excluded.planner,
            timezone = excluded.timezone,
            status = excluded.status
        """,
        (
            fc,
            fn,
            str(data.get("location") or "").strip(),
            str(data.get("lines_text") or "").strip(),
            str(data.get("planner") or "").strip(),
            str(data.get("timezone") or "Asia/Shanghai").strip(),
            str(data.get("status") or "启用").strip(),
        ),
    )
    bump_write_version(conn)
    append_audit(
        conn, actor=actor, action_type="修改工厂" if existed else "新增工厂",
        target_obj=fc, before_val="", after_val=fn, approval_status="已生效", notes="WP-D5 主数据 CRUD",
    )
    return dict(conn.execute("SELECT * FROM factories WHERE factory_code = ?", (fc,)).fetchone())


def delete_factory(conn: sqlite3.Connection, factory_code: str, *, actor: str = "数据管理员") -> dict[str, Any]:
    fc = str(factory_code or "").strip()
    row = conn.execute("SELECT 1 FROM factories WHERE factory_code = ?", (fc,)).fetchone()
    if not row:
        raise ValueError(f"工厂 {fc} 不存在")
    used_lines = int(conn.execute("SELECT COUNT(*) AS c FROM production_lines WHERE factory_code = ?", (fc,)).fetchone()["c"])
    used_skus = int(conn.execute("SELECT COUNT(*) AS c FROM skus WHERE factory_code = ?", (fc,)).fetchone()["c"])
    if used_lines > 0 or used_skus > 0:
        raise ValueError(f"工厂 {fc} 仍被 {used_lines} 条产线 / {used_skus} 个 SKU 引用，请先迁移或删除子项")
    conn.execute("DELETE FROM factories WHERE factory_code = ?", (fc,))
    bump_write_version(conn)
    append_audit(conn, actor=actor, action_type="删除工厂", target_obj=fc, before_val=fc, after_val="已删除", approval_status="已生效", notes="WP-D5 主数据 CRUD")
    return {"deleted": True, "factory_code": fc}


# ── 2. Warehouses ────────────────────────────────────────────────────────────


def list_warehouses(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    return [dict(r) for r in conn.execute("SELECT * FROM warehouses ORDER BY warehouse_code").fetchall()]


def upsert_warehouse(conn: sqlite3.Connection, data: dict[str, Any], *, actor: str = "数据管理员") -> dict[str, Any]:
    wc = str(data.get("warehouse_code") or "").strip()
    wn = str(data.get("warehouse_name") or "").strip()
    if not wc or not wn:
        raise ValueError("warehouse_code 与 warehouse_name 均为必填")
    cap = float(data.get("capacity_cases") if data.get("capacity_cases") is not None else 10000.0)
    if cap <= 0:
        raise ValueError("capacity_cases 必须大于 0")
    existed = conn.execute("SELECT 1 FROM warehouses WHERE warehouse_code = ?", (wc,)).fetchone()
    conn.execute(
        """
        INSERT INTO warehouses (warehouse_code, warehouse_name, role, region, capacity_cases, freight_per_truck, cases_per_truck, is_active)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(warehouse_code) DO UPDATE SET
            warehouse_name = excluded.warehouse_name,
            role = excluded.role,
            region = excluded.region,
            capacity_cases = excluded.capacity_cases,
            freight_per_truck = excluded.freight_per_truck,
            cases_per_truck = excluded.cases_per_truck,
            is_active = excluded.is_active
        """,
        (
            wc,
            wn,
            str(data.get("role") or "RDC").strip(),
            str(data.get("region") or "").strip(),
            cap,
            float(data.get("freight_per_truck") if data.get("freight_per_truck") is not None else 10000.0),
            float(data.get("cases_per_truck") if data.get("cases_per_truck") is not None else 1500.0),
            int(1 if data.get("is_active", True) else 0),
        ),
    )
    bump_write_version(conn)
    append_audit(
        conn, actor=actor, action_type="修改仓库" if existed else "新增仓库",
        target_obj=wc, before_val="", after_val=f"{wn} cap={cap}", approval_status="已生效", notes="WP-D5 主数据 CRUD",
    )
    return dict(conn.execute("SELECT * FROM warehouses WHERE warehouse_code = ?", (wc,)).fetchone())


def delete_warehouse(conn: sqlite3.Connection, warehouse_code: str, *, actor: str = "数据管理员") -> dict[str, Any]:
    wc = str(warehouse_code or "").strip()
    if not conn.execute("SELECT 1 FROM warehouses WHERE warehouse_code = ?", (wc,)).fetchone():
        raise ValueError(f"仓库 {wc} 不存在")
    conn.execute("DELETE FROM warehouses WHERE warehouse_code = ?", (wc,))
    bump_write_version(conn)
    append_audit(conn, actor=actor, action_type="删除仓库", target_obj=wc, before_val=wc, after_val="已删除", approval_status="已生效", notes="WP-D5 主数据 CRUD")
    return {"deleted": True, "warehouse_code": wc}


# ── 3. Channels ──────────────────────────────────────────────────────────────


def list_channels(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    return [dict(r) for r in conn.execute("SELECT * FROM channels ORDER BY channel_name").fetchall()]


def upsert_channel(conn: sqlite3.Connection, data: dict[str, Any], *, actor: str = "数据管理员") -> dict[str, Any]:
    cn = str(data.get("channel_name") or "").strip()
    if not cn:
        raise ValueError("channel_name 不能为空")
    existed = conn.execute("SELECT 1 FROM channels WHERE channel_name = ?", (cn,)).fetchone()
    conn.execute(
        """
        INSERT INTO channels (channel_name, description, order_trait, data_source, owner)
        VALUES (?, ?, ?, ?, ?)
        ON CONFLICT(channel_name) DO UPDATE SET
            description = excluded.description,
            order_trait = excluded.order_trait,
            data_source = excluded.data_source,
            owner = excluded.owner
        """,
        (
            cn,
            str(data.get("description") or "").strip(),
            str(data.get("order_trait") or "").strip(),
            str(data.get("data_source") or "").strip(),
            str(data.get("owner") or "").strip(),
        ),
    )
    bump_write_version(conn)
    append_audit(
        conn, actor=actor, action_type="修改渠道" if existed else "新增渠道",
        target_obj=cn, before_val="", after_val=cn, approval_status="已生效", notes="WP-D5 主数据 CRUD",
    )
    return dict(conn.execute("SELECT * FROM channels WHERE channel_name = ?", (cn,)).fetchone())


def delete_channel(conn: sqlite3.Connection, channel_name: str, *, actor: str = "数据管理员") -> dict[str, Any]:
    cn = str(channel_name or "").strip()
    if not conn.execute("SELECT 1 FROM channels WHERE channel_name = ?", (cn,)).fetchone():
        raise ValueError(f"渠道 {cn} 不存在")
    conn.execute("DELETE FROM channels WHERE channel_name = ?", (cn,))
    bump_write_version(conn)
    append_audit(conn, actor=actor, action_type="删除渠道", target_obj=cn, before_val=cn, after_val="已删除", approval_status="已生效", notes="WP-D5 主数据 CRUD")
    return {"deleted": True, "channel_name": cn}


# ── 4. Production Lines ──────────────────────────────────────────────────────


def list_production_lines(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    return [dict(r) for r in conn.execute("SELECT * FROM production_lines ORDER BY line_code").fetchall()]


def upsert_production_line(conn: sqlite3.Connection, data: dict[str, Any], *, actor: str = "数据管理员") -> dict[str, Any]:
    lc = str(data.get("line_code") or "").strip()
    ln = str(data.get("line_name") or "").strip()
    if not lc or not ln:
        raise ValueError("line_code 与 line_name 均为必填")
    fc = _ensure_factory_exists(conn, str(data.get("factory_code") or ""))
    hpd = float(data.get("hours_per_day") if data.get("hours_per_day") is not None else 12.0)
    wpw = int(data.get("workdays_per_wk") if data.get("workdays_per_wk") is not None else 6)
    std_rate = float(data.get("std_rate") if data.get("std_rate") is not None else 100.0)
    eff_ratio = float(data.get("eff_ratio") if data.get("eff_ratio") is not None else 0.92)
    net_rate = float(data.get("net_rate") if data.get("net_rate") is not None else round(std_rate * eff_ratio, 2))
    existed = conn.execute("SELECT 1 FROM production_lines WHERE line_code = ?", (lc,)).fetchone()
    conn.execute(
        """
        INSERT INTO production_lines
        (line_code, line_name, factory_code, category, shift_text, workdays_per_wk, hours_per_day, weekly_hours,
         std_rate, eff_ratio, net_rate, changeover_min, status, notes)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(line_code) DO UPDATE SET
            line_name = excluded.line_name,
            factory_code = excluded.factory_code,
            category = excluded.category,
            shift_text = excluded.shift_text,
            workdays_per_wk = excluded.workdays_per_wk,
            hours_per_day = excluded.hours_per_day,
            weekly_hours = excluded.weekly_hours,
            std_rate = excluded.std_rate,
            eff_ratio = excluded.eff_ratio,
            net_rate = excluded.net_rate,
            changeover_min = excluded.changeover_min,
            status = excluded.status,
            notes = excluded.notes
        """,
        (
            lc, ln, fc,
            str(data.get("category") or "通用").strip(),
            str(data.get("shift_text") or "08:00-20:00").strip(),
            wpw, hpd, round(hpd * wpw, 1),
            std_rate, eff_ratio, net_rate,
            float(data.get("changeover_min") if data.get("changeover_min") is not None else 30.0),
            str(data.get("status") or "启用").strip(),
            str(data.get("notes") or "").strip(),
        ),
    )
    bump_write_version(conn)
    append_audit(
        conn, actor=actor, action_type="修改产线" if existed else "新增产线",
        target_obj=lc, before_val="", after_val=f"{ln} @ {fc}", approval_status="已生效", notes="WP-D5 主数据 CRUD",
    )
    return dict(conn.execute("SELECT * FROM production_lines WHERE line_code = ?", (lc,)).fetchone())


def delete_production_line(conn: sqlite3.Connection, line_code: str, *, actor: str = "数据管理员") -> dict[str, Any]:
    lc = str(line_code or "").strip()
    if not conn.execute("SELECT 1 FROM production_lines WHERE line_code = ?", (lc,)).fetchone():
        raise ValueError(f"产线 {lc} 不存在")
    conn.execute("DELETE FROM production_lines WHERE line_code = ?", (lc,))
    bump_write_version(conn)
    append_audit(conn, actor=actor, action_type="删除产线", target_obj=lc, before_val=lc, after_val="已删除", approval_status="已生效", notes="WP-D5 主数据 CRUD")
    return {"deleted": True, "line_code": lc}


# ── 5. SKUs ──────────────────────────────────────────────────────────────────


def list_skus(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    return [dict(r) for r in conn.execute("SELECT * FROM skus ORDER BY sku_id").fetchall()]


def _normalize_shelf_life(raw: Any) -> int | None:
    if raw is None or str(raw).strip() == "":
        return None
    val = int(float(str(raw).strip()))
    if val < 0:
        raise ValueError("shelf_life_days 不能为负数")
    return val


def upsert_sku(conn: sqlite3.Connection, data: dict[str, Any], *, actor: str = "数据管理员") -> dict[str, Any]:
    sid = str(data.get("sku_id") or "").strip()
    sn = str(data.get("sku_name") or "").strip()
    if not sid or not sn:
        raise ValueError("sku_id 与 sku_name 均为必填")
    fc = _ensure_factory_exists(conn, str(data.get("factory_code") or ""))
    ml = str(data.get("main_line") or "").strip()
    if ml and not conn.execute("SELECT 1 FROM production_lines WHERE line_code = ?", (ml,)).fetchone():
        raise ValueError(f"主产线「{ml}」不存在，请先创建产线")
    sl_days = _normalize_shelf_life(data.get("shelf_life_days"))
    up = float(data.get("unit_price") if data.get("unit_price") is not None else 0.0)
    uc = float(data.get("unit_cost") if data.get("unit_cost") is not None else 0.0)
    gm = round((up - uc) / up, 4) if (up > 0 and uc >= 0) else float(data.get("gross_margin") or 0.0)
    existed = conn.execute("SELECT 1 FROM skus WHERE sku_id = ?", (sid,)).fetchone()
    conn.execute(
        """
        INSERT INTO skus
        (sku_id, sku_name, brand, category, main_channel, main_line, factory_code, unit, shelf_life_days,
         demand_class, status, unit_price, unit_cost, gross_margin, owner)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(sku_id) DO UPDATE SET
            sku_name = excluded.sku_name,
            brand = excluded.brand,
            category = excluded.category,
            main_channel = excluded.main_channel,
            main_line = excluded.main_line,
            factory_code = excluded.factory_code,
            unit = excluded.unit,
            shelf_life_days = excluded.shelf_life_days,
            demand_class = excluded.demand_class,
            status = excluded.status,
            unit_price = excluded.unit_price,
            unit_cost = excluded.unit_cost,
            gross_margin = excluded.gross_margin,
            owner = excluded.owner
        """,
        (
            sid, sn,
            str(data.get("brand") or "").strip(),
            str(data.get("category") or "通用").strip(),
            str(data.get("main_channel") or "").strip(),
            ml, fc,
            str(data.get("unit") or "").strip() or "件",
            sl_days,
            str(data.get("demand_class") or "B-Y").strip(),
            str(data.get("status") or "在售").strip(),
            up, uc, gm,
            str(data.get("owner") or "").strip(),
        ),
    )
    bump_write_version(conn)
    append_audit(
        conn, actor=actor, action_type="修改SKU" if existed else "新增SKU",
        target_obj=sid, before_val="", after_val=f"{sn} unit={data.get('unit') or '件'} sl={sl_days}", approval_status="已生效", notes="WP-D5 主数据 CRUD",
    )
    return dict(conn.execute("SELECT * FROM skus WHERE sku_id = ?", (sid,)).fetchone())


def delete_sku(conn: sqlite3.Connection, sku_id: str, *, actor: str = "数据管理员") -> dict[str, Any]:
    sid = str(sku_id or "").strip()
    if not conn.execute("SELECT 1 FROM skus WHERE sku_id = ?", (sid,)).fetchone():
        raise ValueError(f"SKU {sid} 不存在")
    conn.execute("DELETE FROM skus WHERE sku_id = ?", (sid,))
    bump_write_version(conn)
    append_audit(conn, actor=actor, action_type="删除SKU", target_obj=sid, before_val=sid, after_val="已删除", approval_status="已生效", notes="WP-D5 主数据 CRUD")
    return {"deleted": True, "sku_id": sid}


# ── 6. Materials ─────────────────────────────────────────────────────────────


def list_materials(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    return [dict(r) for r in conn.execute("SELECT * FROM materials ORDER BY material_id").fetchall()]


def upsert_material(conn: sqlite3.Connection, data: dict[str, Any], *, actor: str = "数据管理员") -> dict[str, Any]:
    mid = str(data.get("material_id") or "").strip()
    mn = str(data.get("material_name") or "").strip()
    if not mid or not mn:
        raise ValueError("material_id 与 material_name 均为必填")
    existed = conn.execute("SELECT 1 FROM materials WHERE material_id = ?", (mid,)).fetchone()
    conn.execute(
        """
        INSERT INTO materials (material_id, material_name, unit, supplier, lead_time_days, safety_stock, moq, notes)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(material_id) DO UPDATE SET
            material_name = excluded.material_name,
            unit = excluded.unit,
            supplier = excluded.supplier,
            lead_time_days = excluded.lead_time_days,
            safety_stock = excluded.safety_stock,
            moq = excluded.moq,
            notes = excluded.notes
        """,
        (
            mid, mn,
            str(data.get("unit") or "kg").strip(),
            str(data.get("supplier") or "").strip(),
            int(data.get("lead_time_days") if data.get("lead_time_days") is not None else 7),
            float(data.get("safety_stock") if data.get("safety_stock") is not None else 0.0),
            float(data.get("moq") if data.get("moq") is not None else 0.0),
            str(data.get("notes") or "").strip(),
        ),
    )
    try:
        has_wo = conn.execute("SELECT 1 FROM work_orders LIMIT 1").fetchone()
        if has_wo:
            from backend.app.services import aps

            aps.sync_all_work_order_material_etas(conn)
    except Exception:
        pass
    bump_write_version(conn)
    append_audit(
        conn, actor=actor, action_type="修改物料" if existed else "新增物料",
        target_obj=mid, before_val="", after_val=mn, approval_status="已生效", notes="WP-D5 主数据 CRUD",
    )
    return dict(conn.execute("SELECT * FROM materials WHERE material_id = ?", (mid,)).fetchone())


def delete_material(conn: sqlite3.Connection, material_id: str, *, actor: str = "数据管理员") -> dict[str, Any]:
    mid = str(material_id or "").strip()
    if not conn.execute("SELECT 1 FROM materials WHERE material_id = ?", (mid,)).fetchone():
        raise ValueError(f"物料 {mid} 不存在")
    conn.execute("DELETE FROM materials WHERE material_id = ?", (mid,))
    bump_write_version(conn)
    append_audit(conn, actor=actor, action_type="删除物料", target_obj=mid, before_val=mid, after_val="已删除", approval_status="已生效", notes="WP-D5 主数据 CRUD")
    return {"deleted": True, "material_id": mid}


# ── 7. BOM Items ─────────────────────────────────────────────────────────────


def list_bom_items(conn: sqlite3.Connection, sku_id: str | None = None) -> list[dict[str, Any]]:
    if sku_id:
        return [dict(r) for r in conn.execute("SELECT * FROM bom_items WHERE sku_id = ? ORDER BY id", (sku_id,)).fetchall()]
    return [dict(r) for r in conn.execute("SELECT * FROM bom_items ORDER BY sku_id, id").fetchall()]


def upsert_bom_item(conn: sqlite3.Connection, data: dict[str, Any], *, actor: str = "数据管理员") -> dict[str, Any]:
    sid = str(data.get("sku_id") or "").strip()
    mid = str(data.get("material_id") or "").strip()
    if not sid or not mid:
        raise ValueError("sku_id 与 material_id 均为必填")
    srow = conn.execute("SELECT sku_name FROM skus WHERE sku_id = ?", (sid,)).fetchone()
    mrow = conn.execute("SELECT material_name, unit FROM materials WHERE material_id = ?", (mid,)).fetchone()
    if not srow:
        raise ValueError(f"SKU「{sid}」不存在")
    if not mrow:
        raise ValueError(f"物料「{mid}」不存在")
    usage = float(data.get("usage_per_unit") if data.get("usage_per_unit") is not None else (data.get("qty_per_unit") or 0.0))
    if usage <= 0:
        raise ValueError("usage_per_unit 必须大于 0")
    conn.execute(
        """
        INSERT INTO bom_items (sku_id, sku_name, material_id, material_name, unit, usage_per_unit, scrap_rate, notes)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(sku_id, material_id) DO UPDATE SET
            sku_name = excluded.sku_name,
            material_name = excluded.material_name,
            unit = excluded.unit,
            usage_per_unit = excluded.usage_per_unit,
            scrap_rate = excluded.scrap_rate,
            notes = excluded.notes
        """,
        (
            sid, str(srow["sku_name"]),
            mid, str(mrow["material_name"]),
            str(data.get("unit") or mrow["unit"] or "").strip(),
            usage,
            float(data.get("scrap_rate") if data.get("scrap_rate") is not None else 0.0),
            str(data.get("notes") or "").strip(),
        ),
    )
    bump_write_version(conn)
    append_audit(
        conn, actor=actor, action_type="维护BOM",
        target_obj=f"{sid}->{mid}", before_val="", after_val=f"usage={usage}", approval_status="已生效", notes="WP-D5 主数据 CRUD",
    )
    return dict(conn.execute("SELECT * FROM bom_items WHERE sku_id = ? AND material_id = ?", (sid, mid)).fetchone())


def delete_bom_item(conn: sqlite3.Connection, sku_id: str, material_id: str, *, actor: str = "数据管理员") -> dict[str, Any]:
    conn.execute("DELETE FROM bom_items WHERE sku_id = ? AND material_id = ?", (sku_id, material_id))
    bump_write_version(conn)
    append_audit(conn, actor=actor, action_type="删除BOM", target_obj=f"{sku_id}->{material_id}", before_val="", after_val="已删除", approval_status="已生效", notes="WP-D5 主数据 CRUD")
    return {"deleted": True, "sku_id": sku_id, "material_id": material_id}


# ── 8. Unit Conversions (sku_unit_conversions) ───────────────────────────────


def list_unit_conversions(conn: sqlite3.Connection, sku_id: str | None = None) -> list[dict[str, Any]]:
    if sku_id:
        return [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM sku_unit_conversions WHERE sku_id = ? OR sku_id = '*' ORDER BY sku_id, unit_name",
                (sku_id,),
            ).fetchall()
        ]
    return [dict(r) for r in conn.execute("SELECT * FROM sku_unit_conversions ORDER BY sku_id, unit_name").fetchall()]


def upsert_unit_conversion(conn: sqlite3.Connection, data: dict[str, Any], *, actor: str = "数据管理员") -> dict[str, Any]:
    sid = str(data.get("sku_id") or "*").strip() or "*"
    uname = str(data.get("unit_name") or data.get("from_unit") or "").strip()
    if not uname:
        raise ValueError("unit_name 不能为空")
    factor = float(data.get("factor_to_base") if data.get("factor_to_base") is not None else 1.0)
    if factor <= 0:
        raise ValueError("factor_to_base 必须大于 0")
    conn.execute(
        """
        INSERT INTO sku_unit_conversions (sku_id, unit_name, factor_to_base, is_base, notes, updated_at)
        VALUES (?, ?, ?, ?, ?, ?)
        ON CONFLICT(sku_id, unit_name) DO UPDATE SET
            factor_to_base = excluded.factor_to_base,
            is_base = excluded.is_base,
            notes = excluded.notes,
            updated_at = excluded.updated_at
        """,
        (sid, uname, factor, int(1 if data.get("is_base") else 0), str(data.get("notes") or "").strip(), now_iso()),
    )
    bump_write_version(conn)
    append_audit(
        conn, actor=actor, action_type="维护单位换算",
        target_obj=f"{sid}:{uname}", before_val="", after_val=f"factor={factor}", approval_status="已生效", notes="WP-D5 单位换算",
    )
    return dict(conn.execute("SELECT * FROM sku_unit_conversions WHERE sku_id = ? AND unit_name = ?", (sid, uname)).fetchone())


def delete_unit_conversion(conn: sqlite3.Connection, sku_id: str, unit_name: str, *, actor: str = "数据管理员") -> dict[str, Any]:
    conn.execute("DELETE FROM sku_unit_conversions WHERE sku_id = ? AND unit_name = ?", (sku_id, unit_name))
    bump_write_version(conn)
    append_audit(conn, actor=actor, action_type="删除单位换算", target_obj=f"{sku_id}:{unit_name}", before_val="", after_val="已删除", approval_status="已生效", notes="WP-D5 单位换算")
    return {"deleted": True, "sku_id": sku_id, "unit_name": unit_name}
