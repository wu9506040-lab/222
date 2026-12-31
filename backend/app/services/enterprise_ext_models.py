"""Wave 4C 质量、成本、生命周期、物流、设备PM与ESG扩展服务（M18/M19/M22/M23/M24/M25）。"""

from __future__ import annotations

import datetime as dt
import sqlite3
import uuid
from typing import Any

from backend.app.db.cache import bump_write_version
from backend.app.db.connection import append_audit
from backend.app.db.wave4c_seed import ensure_wave4c_demo_seeded


def _now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


# ─────────────────────────────────────────────────────────────────────────────
# M18: 质量检验、不合格品处置 MRB 与客诉 8D 闭环
# ─────────────────────────────────────────────────────────────────────────────
def get_quality_mrb_board(conn: sqlite3.Connection) -> dict[str, Any]:
    ensure_wave4c_demo_seeded(conn)
    rows = [
        dict(r)
        for r in conn.execute(
            "SELECT * FROM quality_mrb_records ORDER BY status DESC, mrb_id DESC"
        ).fetchall()
    ]
    hold_total = round(sum(float(r["hold_qty"] or 0.0) for r in rows if r["status"] == "QA扣留中"), 1)
    pending_cnt = sum(1 for r in rows if r["status"] == "QA扣留中")
    return {
        "records": rows,
        "summary": {
            "total_records": len(rows),
            "pending_hold_count": pending_cnt,
            "qa_hold_total_qty": hold_total,
        },
    }


def decide_quality_mrb(
    conn: sqlite3.Connection,
    *,
    mrb_id: str,
    mrb_disposition: str,
    root_cause_8d: str = "",
    actor: str = "质量总监",
) -> dict[str, Any]:
    ensure_wave4c_demo_seeded(conn)
    row = conn.execute("SELECT * FROM quality_mrb_records WHERE mrb_id = ?", (mrb_id,)).fetchone()
    if not row:
        raise ValueError(f"未找到 MRB 评审单 {mrb_id}")
    if mrb_disposition not in ("返工", "降级特采", "报废", "退供应商", "合格放行"):
        raise ValueError("MRB 处置结论必须是：返工 / 降级特采 / 报废 / 退供应商 / 合格放行")
    now_iso = _now_iso()
    conn.execute(
        """
        UPDATE quality_mrb_records
        SET mrb_disposition = ?, root_cause_8d = COALESCE(NULLIF(?, ''), root_cause_8d),
            status = '已处置闭环', actor = ?, updated_at = ?
        WHERE mrb_id = ?
        """,
        (mrb_disposition, root_cause_8d.strip(), actor, now_iso, mrb_id),
    )
    bump_write_version(conn)
    append_audit(
        conn, actor=actor, action_type="MRB质量评审落账", target_obj=mrb_id,
        before_val=str(row["mrb_disposition"]), after_val=f"{mrb_disposition}（已处置闭环）",
        approval_status="已生效", notes="M18 质量扣留处置闭环",
    )
    return {"mrb_id": mrb_id, "mrb_disposition": mrb_disposition, "status": "已处置闭环"}


# ─────────────────────────────────────────────────────────────────────────────
# M19: 财务标准成本 vs 实际成本差异与边际贡献台账
# ─────────────────────────────────────────────────────────────────────────────
def get_cost_variance_board(conn: sqlite3.Connection) -> dict[str, Any]:
    ensure_wave4c_demo_seeded(conn)
    rows = [
        dict(r)
        for r in conn.execute("SELECT * FROM sku_cost_variance_ledger ORDER BY sku_id ASC").fetchall()
    ]
    total_var_yuan = 0.0
    low_margin_cnt = 0
    for r in rows:
        std_total = round(
            float(r["std_material_cost"] or 0.0)
            + float(r["std_pack_cost"] or 0.0)
            + float(r["std_labor_overhead"] or 0.0)
            + float(r["std_changeover_energy"] or 0.0),
            2,
        )
        act = round(float(r["actual_unit_cost"] or 0.0), 2)
        price = max(0.01, float(r["selling_price_yuan"] or 0.01))
        qty = float(r["monthly_sales_qty"] or 0.0)
        unit_var = round(act - std_total, 2)
        margin_pct = round((price - act) / price * 100.0, 1)
        contrib_yuan = round((price - act) * qty, 1)
        r["std_total_cost"] = std_total
        r["unit_variance_yuan"] = unit_var
        r["monthly_variance_yuan"] = round(unit_var * qty, 1)
        r["gross_margin_pct"] = margin_pct
        r["monthly_contribution_yuan"] = contrib_yuan
        r["margin_alert"] = margin_pct < 25.0
        total_var_yuan += r["monthly_variance_yuan"]
        if margin_pct < 25.0:
            low_margin_cnt += 1
    return {
        "rows": rows,
        "summary": {
            "sku_count": len(rows),
            "monthly_cost_variance_yuan": round(total_var_yuan, 1),
            "low_margin_alert_count": low_margin_cnt,
        },
    }


def update_sku_actual_cost(
    conn: sqlite3.Connection,
    *,
    sku_id: str,
    actual_unit_cost: float,
    selling_price_yuan: float,
    actor: str = "财务成本会计",
) -> dict[str, Any]:
    ensure_wave4c_demo_seeded(conn)
    row = conn.execute("SELECT * FROM sku_cost_variance_ledger WHERE sku_id = ?", (sku_id,)).fetchone()
    if not row:
        raise ValueError(f"未找到成本台账 SKU {sku_id}")
    now_iso = _now_iso()
    conn.execute(
        "UPDATE sku_cost_variance_ledger SET actual_unit_cost = ?, selling_price_yuan = ?, updated_at = ? WHERE sku_id = ?",
        (float(actual_unit_cost), float(selling_price_yuan), now_iso, sku_id),
    )
    bump_write_version(conn)
    margin_pct = round((float(selling_price_yuan) - float(actual_unit_cost)) / max(0.01, float(selling_price_yuan)) * 100.0, 1)
    append_audit(
        conn, actor=actor, action_type="更新SKU实际成本与售价", target_obj=sku_id,
        before_val=f"实际 ¥{row['actual_unit_cost']} / 售价 ¥{row['selling_price_yuan']}",
        after_val=f"实际 ¥{actual_unit_cost} / 售价 ¥{selling_price_yuan} (毛利率 {margin_pct}%)",
        approval_status="已生效", notes="M19 成本差异重算",
    )
    return {"sku_id": sku_id, "gross_margin_pct": margin_pct}


# ─────────────────────────────────────────────────────────────────────────────
# M22: 新品上市 NPI 爬坡与老品退市 EOL 切换
# ─────────────────────────────────────────────────────────────────────────────
def get_npi_eol_board(conn: sqlite3.Connection) -> dict[str, Any]:
    ensure_wave4c_demo_seeded(conn)
    rows = [
        dict(r)
        for r in conn.execute("SELECT * FROM npi_eol_lifecycle ORDER BY lifecycle_type ASC, milestone_date ASC").fetchall()
    ]
    eol_risk_total = round(sum(float(r["eol_remaining_mat_yuan"] or 0.0) for r in rows), 1)
    return {
        "items": rows,
        "summary": {
            "total_items": len(rows),
            "npi_count": sum(1 for r in rows if r["lifecycle_type"] == "NPI新品"),
            "eol_obsolete_risk_yuan": eol_risk_total,
        },
    }


def create_npi_eol_item(
    conn: sqlite3.Connection,
    *,
    lifecycle_type: str,
    sku_id: str,
    sku_name: str,
    replacement_sku_id: str = "",
    milestone_date: str = "",
    ramp_up_pct_w1: float = 30.0,
    trial_yield_pct: float = 92.0,
    initial_launch_qty: float = 2000.0,
    eol_remaining_mat_yuan: float = 0.0,
    notes: str = "",
    actor: str = "产品生命周期经理",
) -> dict[str, Any]:
    ensure_wave4c_demo_seeded(conn)
    if not sku_id.strip():
        raise ValueError("SKU 编码不能为空")
    prefix = "NPI" if "NPI" in lifecycle_type else "EOL"
    lid = f"{prefix}-{dt.date.today().strftime('%Y%m')}-{uuid.uuid4().hex[:3].upper()}"
    now_iso = _now_iso()
    status = "爬坡中" if prefix == "NPI" else "清尾中"
    conn.execute(
        """
        INSERT INTO npi_eol_lifecycle
        (lifecycle_id, lifecycle_type, sku_id, sku_name, replacement_sku_id, milestone_date,
         ramp_up_pct_w1, ramp_up_pct_w4, trial_yield_pct, initial_launch_qty,
         eol_remaining_mat_yuan, status, notes, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            lid, lifecycle_type, sku_id.strip(), sku_name.strip() or sku_id.strip(),
            replacement_sku_id.strip(), milestone_date or dt.date.today().isoformat(),
            float(ramp_up_pct_w1), min(100.0, float(ramp_up_pct_w1) + 45.0),
            float(trial_yield_pct), float(initial_launch_qty), float(eol_remaining_mat_yuan),
            status, notes, now_iso,
        ),
    )
    bump_write_version(conn)
    append_audit(
        conn, actor=actor, action_type="登记NPI/EOL生命周期", target_obj=lid,
        before_val="", after_val=f"{lifecycle_type} · {sku_id} · 里程碑 {milestone_date}",
        approval_status="已生效", notes="M22 新品爬坡与退市切换",
    )
    return {"lifecycle_id": lid, "status": status}


# ─────────────────────────────────────────────────────────────────────────────
# M23: 物流发运装车配载、冷链温区与干线时效
# ─────────────────────────────────────────────────────────────────────────────
def get_logistics_loads_board(conn: sqlite3.Connection) -> dict[str, Any]:
    ensure_wave4c_demo_seeded(conn)
    rows = [
        dict(r)
        for r in conn.execute("SELECT * FROM logistics_dispatch_loads ORDER BY dispatch_date ASC, load_id ASC").fetchall()
    ]
    low_fill_cnt = 0
    for r in rows:
        cbm_pct = round(float(r["loaded_cbm"] or 0.0) / max(0.1, float(r["truck_capacity_cbm"] or 1.0)) * 100.0, 1)
        ton_pct = round(float(r["loaded_tons"] or 0.0) / max(0.1, float(r["truck_capacity_tons"] or 1.0)) * 100.0, 1)
        fill_pct = max(cbm_pct, ton_pct)
        r["cbm_fill_pct"] = cbm_pct
        r["ton_fill_pct"] = ton_pct
        r["effective_fill_pct"] = fill_pct
        r["needs_consolidation"] = fill_pct < 75.0
        if fill_pct < 75.0:
            low_fill_cnt += 1
    return {
        "loads": rows,
        "summary": {
            "total_loads": len(rows),
            "low_fill_alert_count": low_fill_cnt,
        },
    }


def dispatch_logistics_load(
    conn: sqlite3.Connection, *, load_id: str, actor: str = "物流调度员"
) -> dict[str, Any]:
    ensure_wave4c_demo_seeded(conn)
    row = conn.execute("SELECT * FROM logistics_dispatch_loads WHERE load_id = ?", (load_id,)).fetchone()
    if not row:
        raise ValueError(f"未找到车次配载单 {load_id}")
    next_status = "已发车" if row["status"] != "已发车" else "已签收"
    conn.execute(
        "UPDATE logistics_dispatch_loads SET status = ?, updated_at = ? WHERE load_id = ?",
        (next_status, _now_iso(), load_id),
    )
    bump_write_version(conn)
    append_audit(
        conn, actor=actor, action_type="物流车次状态推进", target_obj=load_id,
        before_val=str(row["status"]), after_val=next_status, approval_status="已生效", notes="M23 装车配载发运",
    )
    return {"load_id": load_id, "status": next_status}


# ─────────────────────────────────────────────────────────────────────────────
# M24: 设备预防性维护 PM 计划、MTBF/MTTR 与关键备件库存
# ─────────────────────────────────────────────────────────────────────────────
def get_equipment_pm_board(conn: sqlite3.Connection) -> dict[str, Any]:
    ensure_wave4c_demo_seeded(conn)
    rows = [
        dict(r)
        for r in conn.execute("SELECT * FROM equipment_pm_spares ORDER BY next_pm_date ASC, equip_id ASC").fetchall()
    ]
    shortage_cnt = 0
    for r in rows:
        mtbf = float(r["mtbf_hours"] or 1.0)
        mttr = float(r["mttr_hours"] or 0.0)
        r["inherent_availability_pct"] = round(mtbf / max(0.1, mtbf + mttr) * 100.0, 2)
        gap = max(0, int(r["spare_safety_min"] or 0) - int(r["spare_on_hand"] or 0))
        r["spare_gap_qty"] = gap
        if gap > 0:
            shortage_cnt += 1
    return {
        "equipments": rows,
        "summary": {
            "total_equipments": len(rows),
            "spare_shortage_count": shortage_cnt,
        },
    }


def complete_equipment_pm(
    conn: sqlite3.Connection, *, equip_id: str, restock_spares: int = 0, actor: str = "设备维保主管"
) -> dict[str, Any]:
    ensure_wave4c_demo_seeded(conn)
    row = conn.execute("SELECT * FROM equipment_pm_spares WHERE equip_id = ?", (equip_id,)).fetchone()
    if not row:
        raise ValueError(f"未找到设备 {equip_id}")
    cur_d = dt.date.fromisoformat(str(row["next_pm_date"])[:10]) if row["next_pm_date"] else dt.date.today()
    next_d = (cur_d + dt.timedelta(days=max(7, int(row["pm_cycle_days"] or 30)))).isoformat()
    new_spares = int(row["spare_on_hand"] or 0) + max(0, int(restock_spares))
    new_status = "正常" if new_spares >= int(row["spare_safety_min"] or 0) else "缺备件预警"
    conn.execute(
        "UPDATE equipment_pm_spares SET next_pm_date = ?, spare_on_hand = ?, status = ?, updated_at = ? WHERE equip_id = ?",
        (next_d, new_spares, new_status, _now_iso(), equip_id),
    )
    bump_write_version(conn)
    append_audit(
        conn, actor=actor, action_type="完成设备PM保养并更新备件", target_obj=equip_id,
        before_val=str(row["next_pm_date"]), after_val=f"下次PM {next_d} · 备件 {new_spares}",
        approval_status="已生效", notes="M24 预防性维护闭环",
    )
    return {"equip_id": equip_id, "next_pm_date": next_d, "spare_on_hand": new_spares, "status": new_status}


# ─────────────────────────────────────────────────────────────────────────────
# M25: ESG 碳足迹核算、能耗强度与合规证照台账
# ─────────────────────────────────────────────────────────────────────────────
def get_esg_carbon_board(conn: sqlite3.Connection) -> dict[str, Any]:
    ensure_wave4c_demo_seeded(conn)
    rows = [
        dict(r)
        for r in conn.execute("SELECT * FROM esg_carbon_ledger ORDER BY period_month DESC, factory_code ASC").fetchall()
    ]
    total_co2 = 0.0
    over_target_cnt = 0
    for r in rows:
        tot = round(float(r["scope1_gas_tco2e"] or 0.0) + float(r["scope2_elec_tco2e"] or 0.0), 2)
        out_k = max(0.01, float(r["output_k_cases"] or 1.0))
        # kg CO2e per 1k cases -> tCO2e * 1000 / (k_cases * 1000) * 1000? Wait: tCO2e / k_cases = kg CO2e / case; * 1000 -> kg / k_cases.
        # Let's keep clean standard unit: tCO2e * 1000 / (output_k_cases * 1000) = kg CO2e / 箱; or kg CO2e / 千箱 = tCO2e / output_k_cases * 1000
        # Using kg CO2e / 千箱 directly: tot (t) / out_k (k_cases) = kg/箱 (e.g. 160.9 / 8.6 = 18.7 kg/千箱? Actually 160.9 t / 8.6 万箱 = 18.7 kg/千箱).
        intensity = round(tot / out_k, 1)
        r["total_tco2e"] = tot
        r["carbon_intensity_kg"] = intensity
        r["is_over_target"] = intensity > float(r["target_intensity_kg"] or 18.0)
        total_co2 += tot
        if r["is_over_target"]:
            over_target_cnt += 1
    return {
        "records": rows,
        "summary": {
            "total_tco2e": round(total_co2, 2),
            "over_target_factory_count": over_target_cnt,
            "avg_green_power_pct": round(sum(float(r["green_power_pct"] or 0.0) for r in rows) / max(1, len(rows)), 1),
        },
    }


def upsert_esg_carbon_record(
    conn: sqlite3.Connection,
    *,
    factory_code: str,
    period_month: str,
    scope1_gas_tco2e: float,
    scope2_elec_tco2e: float,
    output_k_cases: float,
    green_power_pct: float,
    actor: str = "EHS合规专员",
) -> dict[str, Any]:
    ensure_wave4c_demo_seeded(conn)
    fc = factory_code.strip().upper()
    pm = period_month.strip()
    rid = f"ESG-{fc}-{pm.replace('-', '')}"
    now_iso = _now_iso()
    conn.execute(
        """
        INSERT INTO esg_carbon_ledger
        (record_id, factory_code, period_month, scope1_gas_tco2e, scope2_elec_tco2e,
         output_k_cases, green_power_pct, target_intensity_kg, compliance_cert_status,
         cert_expiry_date, notes, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, 17.5, '有效', '', '月度能耗碳排登记', ?)
        ON CONFLICT(record_id) DO UPDATE SET
            scope1_gas_tco2e = excluded.scope1_gas_tco2e,
            scope2_elec_tco2e = excluded.scope2_elec_tco2e,
            output_k_cases = excluded.output_k_cases,
            green_power_pct = excluded.green_power_pct,
            updated_at = excluded.updated_at
        """,
        (rid, fc, pm, float(scope1_gas_tco2e), float(scope2_elec_tco2e), float(output_k_cases), float(green_power_pct), now_iso),
    )
    bump_write_version(conn)
    tot = round(float(scope1_gas_tco2e) + float(scope2_elec_tco2e), 2)
    intensity = round(tot / max(0.01, float(output_k_cases)), 1)
    append_audit(
        conn, actor=actor, action_type="登记ESG碳排与能耗台账", target_obj=rid,
        before_val="", after_val=f"总碳排 {tot} tCO2e · 碳强度 {intensity} · 绿电 {green_power_pct}%",
        approval_status="已生效", notes="M25 ESG碳足迹核算",
    )
    return {"record_id": rid, "total_tco2e": tot, "carbon_intensity_kg": intensity}
