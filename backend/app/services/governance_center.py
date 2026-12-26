"""兼容层：原双层治理中心接口已收口到 V9 单一数据源配置与排障中心（services/config_center.py）。

本模块不再生成任何假对账曲线、假影子收益、预设脏数据或演示 Trace；
只返回真实库存对账、真实隔离区、真实规则投影与真实变更单，保证旧接口/旧测试字段形状兼容。
"""

from __future__ import annotations

import json
import math
from typing import Any

from backend.app.db.connection import append_audit, now_iso

DEFAULT_FREEZE_DAYS = 3


def ensure_governance_center_seeded(conn: Any) -> None:
    from backend.app.services import config_center

    config_center.ensure_config_center_schema(conn)


def _policy_payload(conn: Any) -> dict[str, Any]:
    rows = [
        dict(r)
        for r in conn.execute(
            "SELECT policy_key, label, category, value_num, unit, min_num, max_num, description, updated_by, updated_at "
            "FROM gov_policies ORDER BY category ASC, policy_key ASC"
        ).fetchall()
    ]
    by_key = {str(r["policy_key"]): r for r in rows}
    freeze_days = int(float(by_key.get("aps_freeze_days", {}).get("value_num", DEFAULT_FREEZE_DAYS)))
    return {
        "items": rows,
        "freeze_days": freeze_days,
        "flex_days": max(0, 14 - freeze_days),
        "lock_weekly": bool(float(by_key.get("demand_lock_weekly", {}).get("value_num", 1)) >= 0.5),
        "deadband_pct": float(by_key.get("safety_stock_deadband_pct", {}).get("value_num", 15)),
    }


def _flags_payload(conn: Any) -> dict[str, Any]:
    rows = [
        dict(r)
        for r in conn.execute(
            "SELECT flag_key, label, is_enabled, description, updated_by, updated_at FROM gov_flags ORDER BY flag_key ASC"
        ).fetchall()
    ]
    by_key = {str(r["flag_key"]): r for r in rows}
    return {
        "items": rows,
        "shadow_mode": bool(int(by_key.get("shadow_mode", {}).get("is_enabled", 0))),
        "breaker_enabled": bool(int(by_key.get("recon_breaker", {}).get("is_enabled", 0))),
    }


def get_governance_center(conn: Any) -> dict[str, Any]:
    from backend.app.services import config_center

    ensure_governance_center_seeded(conn)
    recon = config_center.get_reconciliation(conn)
    quarantine = config_center.list_quarantine(conn)
    crs = config_center.list_change_requests(conn, limit=20)
    as_of = str(recon["today"]["recon_date"]) if recon.get("today") else ""
    history = recon.get("history") or []
    runs: list[dict[str, Any]] = []
    try:
        runs = [dict(r) for r in conn.execute("SELECT * FROM gov_shadow_runs ORDER BY run_date DESC LIMIT 12").fetchall()]
    except Exception:
        runs = []
    latest = runs[0] if runs else None
    payload = {
        "as_of": as_of,
        "reconciliation": {
            "today": recon["today"],
            "history": history,
            "threshold_pct": recon["threshold_pct"],
            "breach_days": recon["breach_days"],
            "last_breach_date": recon["last_breach_date"],
            "max_diff_pct": recon["max_diff_pct"],
        },
        "quarantine": {
            "items": quarantine["items"],
            "pending_count": quarantine["pending_count"],
            "pending_rows": quarantine["pending_rows"],
            "integrity_pct": 100.0 if quarantine["pending_count"] == 0 else round(max(0.0, 100.0 - quarantine["pending_rows"] * 0.5), 2),
            "resolved_count": quarantine["resolved_count"],
        },
        "clock": _policy_payload(conn),
        "flags": _flags_payload(conn),
        "shadow": {
            "day_index": len(runs),
            "latest": latest,
            "runs": runs,
            "accuracy_delta_pct": float(latest["accuracy_delta_pct"]) if latest else 0.0,
            "saved_changeover_hours": max([float(r["saved_changeover_hours"]) for r in runs], default=0.0),
        },
        "unit_conversions": {"items": [], "corrected_count": 0},
        "change_requests": {"items": crs["items"][:8], "pending_count": crs["pending_count"]},
    }
    return _clamp_future_date_fields(payload, as_of) if as_of else payload


def _clamp_future_date_fields(obj: Any, today_iso: str) -> Any:
    """兼容旧接口约定：展示日期一律不晚于企业基准日（仅用于旧治理中心兼容视图）。"""
    import re as _re

    date_re = _re.compile(r"(\d{4}-\d{2}-\d{2})")

    def _fix_text(text: str) -> str:
        return date_re.sub(lambda m: today_iso if m.group(1) > today_iso else m.group(1), text)

    if isinstance(obj, dict):
        return {k: (_fix_text(v) if isinstance(v, str) else _clamp_future_date_fields(v, today_iso)) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_clamp_future_date_fields(x, today_iso) for x in obj]
    if isinstance(obj, str):
        return _fix_text(obj) if date_re.search(obj) else obj
    return obj


def run_reconciliation(conn: Any, actor: str = "系统") -> dict[str, Any]:
    from backend.app.services import config_center

    return config_center.save_reconciliation(conn, actor=actor)


def resolve_quarantine(conn: Any, item_id: str, action: str, actor: str = "数据管理员") -> dict[str, Any]:
    from backend.app.services import config_center

    if action == "fix":
        return config_center.fix_quarantine_item(conn, item_id=item_id, actor=actor)
    return config_center.ignore_quarantine_item(conn, item_id=item_id, actor=actor)


# 旧治理参数 key → 单一权威规则字段
_POLICY_KEY_MAP: dict[str, tuple[str, float, float]] = {
    "aps_freeze_days": ("freeze_days", 0, 7),
    "demand_lock_weekly": ("demand_lock_weekly", 0, 1),
    "safety_stock_deadband_pct": ("safety_stock_deadband_pct", 5, 30),
    "dirty_data_sla_hours": ("dirty_data_sla_hours", 1, 48),
}


def update_policy(conn: Any, policy_key: str, value_num: float, actor: str = "企业管理员") -> dict[str, Any]:
    from backend.app.services import planning_policy

    ensure_governance_center_seeded(conn)
    if policy_key not in _POLICY_KEY_MAP:
        raise ValueError(f"未找到治理参数 {policy_key}（请到配置与排障中心 → 计划规则统一维护）")
    field, lo, hi = _POLICY_KEY_MAP[policy_key]
    val = float(value_num)
    if val < lo or val > hi:
        raise ValueError(f"{policy_key} 取值须在 {lo:g}–{hi:g} 之间")
    cur = planning_policy.get_shared_policy(conn)["policy"]
    before = cur.get(field)
    if field in ("demand_lock_weekly",):
        patch_val: Any = bool(val >= 0.5)
    elif field in ("freeze_days",):
        patch_val = int(round(val))
    else:
        patch_val = val
    planning_policy.update_shared_policy(conn, patch={field: patch_val}, actor=actor)
    return {"policy_key": policy_key, "value_num": val, "before_num": before}


def set_flag(conn: Any, flag_key: str, enabled: bool, actor: str = "企业管理员") -> dict[str, Any]:
    from backend.app.services import planning_policy

    ensure_governance_center_seeded(conn)
    field_map = {"shadow_mode": "shadow_mode", "recon_breaker": "recon_breaker_enabled"}
    field = field_map.get(flag_key)
    if field is None:
        raise ValueError(f"未找到治理开关 {flag_key}")
    cur = planning_policy.get_shared_policy(conn)["policy"]
    before = bool(cur.get(field))
    planning_policy.update_shared_policy(conn, patch={field: bool(enabled)}, actor=actor)
    return {"flag_key": flag_key, "is_enabled": bool(enabled), "before": before}


def replay_unit_conversion(conn: Any, record_id: str, actor: str = "运维工程师") -> dict[str, Any]:
    raise ValueError("单位换算重放演示已下线：请在「基础主数据 → 多单位换算」直接维护各 SKU 换算并查看导入校验结果")


def next_change_request_no(conn: Any) -> dict[str, Any]:
    from backend.app.services import config_center

    no = config_center._next_cr_no(conn)
    return {"cr_no": no, "date": now_iso()[:10]}


def create_change_request(
    conn: Any,
    *,
    scenario: str,
    scope: str,
    kpi_preview: dict[str, Any],
    actor: str,
    note: str = "",
    cr_no: str | None = None,
    kind: str = "policy",
    patch: dict[str, Any] | None = None,
    payload: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """兼容旧调用（沙箱转正自动签发变更单）；带 patch/payload 时走真实审批流。"""
    from backend.app.services import config_center

    ensure_governance_center_seeded(conn)
    if patch or payload or kind != "policy":
        res = config_center.create_config_change_request(
            conn, kind=kind, patch=patch, payload=payload,
            scenario=scenario, scope=scope, actor=actor, note=note, kpi_preview=kpi_preview,
        )
        if cr_no and cr_no != res.get("cr_no"):
            conn.execute("UPDATE gov_change_requests SET cr_no = ? WHERE cr_no = ?", (cr_no, res["cr_no"]))
            res["cr_no"] = cr_no
        return res
    no = cr_no or config_center._next_cr_no(conn)
    if conn.execute("SELECT 1 FROM gov_change_requests WHERE cr_no = ?", (no,)).fetchone():
        raise ValueError(f"变更单 {no} 已存在")
    conn.execute(
        "INSERT INTO gov_change_requests (cr_no, created_at, scenario, scope, kpi_preview_json, status, actor, note) "
        "VALUES (?,?,?,?,?,?,?,?)",
        (no, now_iso(), scenario, scope, json.dumps(kpi_preview, ensure_ascii=False), "待审批", actor, note),
    )
    append_audit(
        conn, actor=actor, action_type="生成统一变更单", target_obj=no,
        before_val="", after_val=scope, approval_status="待审批", notes=scenario,
    )
    return {"cr_no": no, "status": "待审批", "scenario": scenario, "scope": scope}


def get_change_requests(conn: Any, limit: int = 8) -> dict[str, Any]:
    from backend.app.services import config_center

    data = config_center.list_change_requests(conn, limit=limit)
    for it in data["items"]:
        it.setdefault("kpi_preview", {})
    return data


def approve_change_request(conn: Any, cr_no: str, actor: str = "企业管理员") -> dict[str, Any]:
    from backend.app.services import config_center

    return config_center.approve_change_request(conn, cr_no, actor=actor)


def reject_change_request(conn: Any, cr_no: str, actor: str = "企业管理员", reason: str = "") -> dict[str, Any]:
    from backend.app.services import config_center

    return config_center.reject_change_request(conn, cr_no, actor=actor, reason=reason)
