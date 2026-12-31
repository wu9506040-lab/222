"""Wave 4B 工厂资源与制造工艺扩展服务（M8 模具寿命与保养 / M9 人力技能认证 / M10 能源峰谷与蒸汽上限 / M15 联副产品与返工损耗）。"""

from __future__ import annotations

import datetime as dt
import sqlite3
import uuid
from typing import Any

from backend.app.db.cache import bump_write_version
from backend.app.db.wave4b_seed import ensure_wave4b_demo_seeded
from backend.app.db.connection import append_audit


def _now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


# ─────────────────────────────────────────────────────────────────────────────
# M8: 模具/规格件模次计数、寿命上限、换模工时与保养窗口
# ─────────────────────────────────────────────────────────────────────────────
def get_tooling_molds_board(conn: sqlite3.Connection) -> dict[str, Any]:
    ensure_wave4b_demo_seeded(conn)
    rows = [
        dict(r)
        for r in conn.execute("SELECT * FROM tooling_molds ORDER BY mold_id ASC").fetchall()
    ]
    alert_cnt = 0
    for r in rows:
        cur = int(r["current_shots"] or 0)
        mx = max(1, int(r["max_shots"] or 1))
        used_pct = round(cur / mx * 100.0, 1)
        r["used_life_pct"] = used_pct
        r["remaining_shots"] = max(0, mx - cur)
        if used_pct >= 85.0:
            alert_cnt += 1
    return {
        "molds": rows,
        "summary": {
            "total_molds": len(rows),
            "maintenance_alert_count": alert_cnt,
        },
    }


def record_mold_shots_or_maintenance(
    conn: sqlite3.Connection,
    *,
    mold_id: str,
    add_shots: int = 0,
    reset_maintenance: bool = False,
    actor: str = "模具管理员",
) -> dict[str, Any]:
    ensure_wave4b_demo_seeded(conn)
    row = conn.execute("SELECT * FROM tooling_molds WHERE mold_id = ?", (mold_id,)).fetchone()
    if not row:
        raise ValueError(f"未找到模具 {mold_id}")
    cur = int(row["current_shots"] or 0)
    mx = max(1, int(row["max_shots"] or 1))
    if reset_maintenance:
        new_shots = 0
        new_status = "在用"
        action = "模具大保复位"
    else:
        new_shots = cur + max(0, int(add_shots))
        used_pct = new_shots / mx * 100.0
        if new_shots >= mx:
            new_status = "已锁停(超寿命)"
        elif used_pct >= 92.0:
            new_status = "临期锁停"
        elif used_pct >= 85.0:
            new_status = "待保养预警"
        else:
            new_status = "在用"
        action = "登记模具模次"

    now_iso = _now_iso()
    conn.execute(
        "UPDATE tooling_molds SET current_shots = ?, status = ?, updated_at = ? WHERE mold_id = ?",
        (new_shots, new_status, now_iso, mold_id),
    )
    bump_write_version(conn)
    append_audit(
        conn, actor=actor, action_type=action, target_obj=mold_id,
        before_val=f"{cur}/{mx}", after_val=f"{new_shots}/{mx} · {new_status}",
        approval_status="已生效", notes="M8 模具模次与寿命闭环",
    )
    return {
        "mold_id": mold_id,
        "current_shots": new_shots,
        "max_shots": mx,
        "used_life_pct": round(new_shots / mx * 100.0, 1),
        "status": new_status,
    }


# ─────────────────────────────────────────────────────────────────────────────
# M9: 人力技能认证与排班约束
# ─────────────────────────────────────────────────────────────────────────────
def get_labor_skills_board(conn: sqlite3.Connection) -> dict[str, Any]:
    ensure_wave4b_demo_seeded(conn)
    rows = [
        dict(r)
        for r in conn.execute(
            "SELECT * FROM labor_skill_matrix ORDER BY line_code ASC, skill_code ASC"
        ).fetchall()
    ]
    gap_cnt = 0
    for r in rows:
        req = int(r["required_per_shift"] or 0)
        cert = int(r["certified_headcount"] or 0)
        gap = max(0, req - cert)
        r["headcount_gap"] = gap
        r["shift_constraint_status"] = "技能缺口受限" if gap > 0 else ("满编无冗余" if cert == req else "持证充足")
        if gap > 0:
            gap_cnt += 1
    return {
        "skills": rows,
        "summary": {
            "total_roles": len(rows),
            "gap_role_count": gap_cnt,
        },
    }


def upsert_labor_skill(
    conn: sqlite3.Connection,
    *,
    line_code: str,
    skill_code: str,
    skill_name: str,
    required_per_shift: int,
    certified_headcount: int,
    shift_pattern: str = "两班倒",
    notes: str = "",
    actor: str = "生产人事主管",
) -> dict[str, Any]:
    ensure_wave4b_demo_seeded(conn)
    ln = conn.execute(
        "SELECT line_name, factory_code FROM production_lines WHERE line_code = ?",
        (line_code,),
    ).fetchone()
    line_name = str(ln["line_name"]) if ln else line_code
    fac = str(ln["factory_code"]) if ln else ""
    now_iso = _now_iso()
    conn.execute(
        """
        INSERT INTO labor_skill_matrix
        (line_code, line_name, factory_code, skill_code, skill_name,
         required_per_shift, certified_headcount, shift_pattern, is_critical, notes, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)
        ON CONFLICT(line_code, skill_code) DO UPDATE SET
            skill_name = excluded.skill_name,
            required_per_shift = excluded.required_per_shift,
            certified_headcount = excluded.certified_headcount,
            shift_pattern = excluded.shift_pattern,
            notes = excluded.notes,
            updated_at = excluded.updated_at
        """,
        (
            line_code.strip(), line_name, fac, skill_code.strip().upper(), skill_name.strip(),
            int(required_per_shift), int(certified_headcount), shift_pattern, notes, now_iso,
        ),
    )
    bump_write_version(conn)
    gap = max(0, int(required_per_shift) - int(certified_headcount))
    append_audit(
        conn, actor=actor, action_type="更新产线技能认证", target_obj=f"{line_code}:{skill_code}",
        before_val="", after_val=f"需求 {required_per_shift} / 持证 {certified_headcount}（缺口 {gap}）",
        approval_status="已生效", notes="M9 人力技能约束",
    )
    return {"line_code": line_code, "skill_code": skill_code.strip().upper(), "headcount_gap": gap}


# ─────────────────────────────────────────────────────────────────────────────
# M10: 能源/公用工程峰谷电与蒸汽/冷机并发上限
# ─────────────────────────────────────────────────────────────────────────────
def get_utility_constraints_board(conn: sqlite3.Connection) -> dict[str, Any]:
    ensure_wave4b_demo_seeded(conn)
    rows = [
        dict(r)
        for r in conn.execute("SELECT * FROM utility_constraints ORDER BY utility_id ASC").fetchall()
    ]
    tight_cnt = 0
    for r in rows:
        cap = max(0.01, float(r["max_concurrent_capacity"] or 1.0))
        load = float(r["current_peak_load"] or 0.0)
        util_pct = round(load / cap * 100.0, 1)
        r["load_pct"] = util_pct
        r["is_over_threshold"] = util_pct >= 90.0
        peak_p = float(r["peak_tariff_yuan"] or 0.0)
        valley_p = float(r["valley_tariff_yuan"] or 0.0)
        r["valley_shift_saving_pct"] = round((peak_p - valley_p) / max(0.01, peak_p) * 100.0, 1)
        if util_pct >= 90.0:
            tight_cnt += 1
    return {
        "utilities": rows,
        "summary": {
            "total_utilities": len(rows),
            "tight_alert_count": tight_cnt,
        },
    }


def update_utility_constraint(
    conn: sqlite3.Connection,
    *,
    utility_id: str,
    max_concurrent_capacity: float,
    current_peak_load: float,
    peak_tariff_yuan: float,
    valley_tariff_yuan: float,
    actor: str = "动力设备主管",
) -> dict[str, Any]:
    ensure_wave4b_demo_seeded(conn)
    row = conn.execute("SELECT * FROM utility_constraints WHERE utility_id = ?", (utility_id,)).fetchone()
    if not row:
        raise ValueError(f"未找到公用工程约束 {utility_id}")
    now_iso = _now_iso()
    conn.execute(
        """
        UPDATE utility_constraints
        SET max_concurrent_capacity = ?, current_peak_load = ?,
            peak_tariff_yuan = ?, valley_tariff_yuan = ?, updated_at = ?
        WHERE utility_id = ?
        """,
        (
            float(max_concurrent_capacity), float(current_peak_load),
            float(peak_tariff_yuan), float(valley_tariff_yuan), now_iso, utility_id,
        ),
    )
    bump_write_version(conn)
    load_pct = round(float(current_peak_load) / max(0.01, float(max_concurrent_capacity)) * 100.0, 1)
    append_audit(
        conn, actor=actor, action_type="调整公用工程上限与峰谷电价", target_obj=utility_id,
        before_val="", after_val=f"负荷 {current_peak_load}/{max_concurrent_capacity} ({load_pct}%)",
        approval_status="已生效", notes="M10 公用工程约束更新",
    )
    return {"utility_id": utility_id, "load_pct": load_pct}


# ─────────────────────────────────────────────────────────────────────────────
# M15: 联产品/副产品/返工与损耗率
# ─────────────────────────────────────────────────────────────────────────────
def get_coproduct_rework_board(conn: sqlite3.Connection) -> dict[str, Any]:
    ensure_wave4b_demo_seeded(conn)
    rows = [
        dict(r)
        for r in conn.execute("SELECT * FROM coproduct_rework_rules ORDER BY rule_id ASC").fetchall()
    ]
    for r in rows:
        out_r = float(r["output_ratio_pct"] or 0.0)
        rec_r = float(r["rework_recovery_pct"] or 0.0)
        r["effective_recovery_pct"] = round(out_r * rec_r / 100.0, 2)
    return {"rules": rows, "total_count": len(rows)}


def create_coproduct_rework_rule(
    conn: sqlite3.Connection,
    *,
    main_sku_id: str,
    coproduct_code: str,
    coproduct_name: str,
    rule_type: str,
    output_ratio_pct: float,
    rework_recovery_pct: float,
    scrap_loss_pct: float,
    unit_value_yuan: float = 0.0,
    notes: str = "",
    actor: str = "工艺工程师",
) -> dict[str, Any]:
    ensure_wave4b_demo_seeded(conn)
    if not main_sku_id.strip() or not coproduct_code.strip():
        raise ValueError("主产品 SKU 与联副产品/返工编码不能为空")
    sku_row = conn.execute("SELECT sku_name FROM skus WHERE sku_id = ?", (main_sku_id,)).fetchone()
    sku_name = str(sku_row["sku_name"]) if sku_row else main_sku_id
    rid = f"CPR-{uuid.uuid4().hex[:4].upper()}"
    now_iso = _now_iso()
    conn.execute(
        """
        INSERT INTO coproduct_rework_rules
        (rule_id, main_sku_id, main_sku_name, coproduct_code, coproduct_name,
         rule_type, output_ratio_pct, rework_recovery_pct, scrap_loss_pct,
         unit, unit_value_yuan, notes, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'kg', ?, ?, ?)
        """,
        (
            rid, main_sku_id.strip(), sku_name, coproduct_code.strip().upper(), coproduct_name.strip(),
            rule_type or "可返工回用", float(output_ratio_pct), float(rework_recovery_pct),
            float(scrap_loss_pct), float(unit_value_yuan), notes, now_iso,
        ),
    )
    bump_write_version(conn)
    append_audit(
        conn, actor=actor, action_type="新增联副产品与返工规则", target_obj=rid,
        before_val="", after_val=f"{main_sku_id} -> {coproduct_code} ({rule_type}, 回收率 {rework_recovery_pct}%)",
        approval_status="已生效", notes="M15 联副产品与返工损耗",
    )
    return {"rule_id": rid, "status": "已生效"}
