"""分级自治引擎 + 企业规则文档一键自动配置 + 全局 AI 追问收口（预留角色域）+ 全链路一键/定时自动运行。"""

from __future__ import annotations

import io
import json
import re
import sqlite3
import time
import uuid
import xml.etree.ElementTree as ET
import zipfile
from datetime import datetime, timedelta
from typing import Any

import openpyxl

from backend.app.agent import llm_client
from backend.app.db.connection import append_audit, now_iso
from backend.app.services import (
    aps_orchestrator,
    cleaning_orchestrator,
    demand_orchestrator,
    factor_studio,
    multimodal_parser,
    proactive,
    sop,
)

ROLE_OPTIONS = ("数据管理员", "需求计划员", "排程主管", "管理层")


def _safe_json(raw: str | None, default: Any) -> Any:
    if not raw:
        return default
    try:
        return json.loads(raw)
    except Exception:
        return default


# ============================================================================
# 1. 分级自治策略（strict / exception_auto / high_auto）
# ============================================================================


def ensure_autonomy_and_schedule_seeded(conn: sqlite3.Connection) -> None:
    from backend.app.db.migrations import ensure_v15_stage1_schema

    ensure_v15_stage1_schema(conn)
    ts = now_iso()
    if not conn.execute("SELECT 1 FROM autonomy_policy WHERE id = 1").fetchone():
        conn.execute(
            """
            INSERT INTO autonomy_policy
            (id, autonomy_mode, auto_clean_low_risk, max_demand_total_delta_pct, max_aps_ot_cost_increase, auto_adopt_clean_factors,
             auto_merge_delay_minutes, auto_merge_clock_mode, auto_merge_work_start, auto_merge_work_end, auto_merge_risk_ceiling,
             revert_window_hours, max_auto_merges_per_day, trust_window_days, trust_min_samples, trust_adoption_threshold, updated_at)
            VALUES (1, 'branch_confirm', 1, 12.0, 5000.0, 1, 120, 'work_hours_only', '08:30', '18:00', 'low_only', 48, 3, 14, 10, 0.90, ?)
            """,
            (ts,),
        )
    if not conn.execute("SELECT 1 FROM auto_plan_schedule WHERE id = 1").fetchone():
        nxt = _compute_next_run("daily", 0, "06:30", 24)
        conn.execute(
            """
            INSERT INTO auto_plan_schedule
            (id, is_enabled, cadence, run_weekday, run_time, run_times_json, run_weekdays_json, timezone,
             interval_hours, factory, notify_mode, notify_time, quiet_hours_start, quiet_hours_end,
             notify_channels_json, remind_before_auto_merge_minutes, escalate_after_minutes, escalate_target_role,
             last_run_at, next_run_at, last_run_id, updated_at)
            VALUES (1, 1, 'daily', 0, '06:30', '["06:30"]', '[1,2,3,4,5]', 'Asia/Shanghai',
                    24, 'all', 'scheduled_window', '08:30', '22:00', '08:00',
                    '["in_app"]', 30, 180, '管理层', '', ?, '', ?)
            """,
            (nxt, ts),
        )
    else:
        # 仅在首次升级 v15.1 时为存量库幂等上电，绝不覆盖后续用户主动关闭的配置
        try:
            flag = conn.execute(
                "SELECT 1 FROM system_seed_flags WHERE flag_key = 'v15_1_autonomy_enabled'"
            ).fetchone()
            if not flag:
                nxt = _compute_next_run("daily", 0, "06:30", 24)
                conn.execute(
                    "UPDATE auto_plan_schedule SET is_enabled = 1, cadence = CASE WHEN cadence = 'weekly' THEN 'daily' ELSE cadence END, next_run_at = CASE WHEN next_run_at = '' THEN ? ELSE next_run_at END, updated_at = ? WHERE id = 1",
                    (nxt, ts),
                )
                conn.execute(
                    "INSERT INTO system_seed_flags (flag_key, applied_at, done_at) VALUES ('v15_1_autonomy_enabled', ?, ?) ON CONFLICT(flag_key) DO NOTHING",
                    (ts, ts),
                )
        except Exception:
            pass

    default_rules = [
        ("demand_publish", 10.0, 3000.0, 150000.0, 20000.0, "需求计划员"),
        ("mps_generate", 12.0, 4000.0, 200000.0, 20000.0, "需求计划员"),
        ("aps_approve", 12.0, 5000.0, 200000.0, 20000.0, "排程主管"),
        ("safety_stock_apply", 15.0, 3000.0, 180000.0, 25000.0, "需求计划员"),
        ("event_apply", 10.0, 3000.0, 150000.0, 20000.0, "需求计划员"),
        ("expiry_action", 8.0, 2000.0, 120000.0, 15000.0, "排程主管"),
    ]
    for dt, d_pct, ot_c, inv_c, waste_c, role in default_rules:
        if not conn.execute("SELECT 1 FROM autonomy_rules WHERE decision_type = ?", (dt,)).fetchone():
            conn.execute(
                """
                INSERT INTO autonomy_rules
                (decision_type, max_demand_delta_pct, max_ot_cost_increase, max_inventory_value_delta,
                 max_waste_cost_delta, owner_role, delegate_role, enabled, updated_at)
                VALUES (?,?,?,?,?,?, '', 1, ?)
                """,
                (dt, d_pct, ot_c, inv_c, waste_c, role, ts),
            )


def get_autonomy_policy(conn: sqlite3.Connection) -> dict[str, Any]:
    ensure_autonomy_and_schedule_seeded(conn)
    row = conn.execute("SELECT * FROM autonomy_policy WHERE id = 1").fetchone()
    assert row is not None
    d = dict(row)
    d["auto_clean_low_risk"] = bool(d["auto_clean_low_risk"])
    d["auto_adopt_clean_factors"] = bool(d["auto_adopt_clean_factors"])
    mode_labels = {
        "strict": "严格审核模式（全部步骤逐项人工确认）",
        "branch_confirm": "L1 · 分支确认模式（推荐默认：后台自动算完5步，终点1次确认合并）",
        "timeout_auto_merge": "L1.5 · 超时自动合并（低风险分支超时静默合并，高风险永久待审）",
        "exception_auto": "L2 · 例外自治模式（护栏内秒合可撤销，超阈值转人工拍板）",
        "high_auto": "高度自治模式（除硬护栏与重大超阈值外全自动闭环）",
    }
    d["mode_label"] = mode_labels.get(str(d["autonomy_mode"]), str(d["autonomy_mode"]))
    return d


def update_autonomy_policy(
    conn: sqlite3.Connection,
    *,
    autonomy_mode: str | None = None,
    auto_clean_low_risk: bool | None = None,
    max_demand_total_delta_pct: float | None = None,
    max_aps_ot_cost_increase: float | None = None,
    auto_adopt_clean_factors: bool | None = None,
    auto_merge_delay_minutes: int | None = None,
    auto_merge_clock_mode: str | None = None,
    auto_merge_work_start: str | None = None,
    auto_merge_work_end: str | None = None,
    auto_merge_risk_ceiling: str | None = None,
    revert_window_hours: int | None = None,
    max_auto_merges_per_day: int | None = None,
    trust_window_days: int | None = None,
    trust_min_samples: int | None = None,
    trust_adoption_threshold: float | None = None,
    actor: str = "管理员",
) -> dict[str, Any]:
    from backend.app.db.cache import bump_write_version
    from backend.app.services import plan_branch

    cur = get_autonomy_policy(conn)
    valid_modes = ("strict", "branch_confirm", "timeout_auto_merge", "exception_auto", "high_auto")
    mode = autonomy_mode if autonomy_mode in valid_modes else cur["autonomy_mode"]
    new_clean = cur["auto_clean_low_risk"] if auto_clean_low_risk is None else bool(auto_clean_low_risk)
    new_dem = cur["max_demand_total_delta_pct"] if max_demand_total_delta_pct is None else max(1.0, float(max_demand_total_delta_pct))
    new_aps = cur["max_aps_ot_cost_increase"] if max_aps_ot_cost_increase is None else max(0.0, float(max_aps_ot_cost_increase))
    new_fac = cur["auto_adopt_clean_factors"] if auto_adopt_clean_factors is None else bool(auto_adopt_clean_factors)
    delay_m = int(cur.get("auto_merge_delay_minutes", 120)) if auto_merge_delay_minutes is None else max(0, min(10080, int(auto_merge_delay_minutes)))
    clock_m = auto_merge_clock_mode if auto_merge_clock_mode in ("work_hours_only", "wall_clock") else str(cur.get("auto_merge_clock_mode") or "work_hours_only")
    w_start = auto_merge_work_start.strip() if (auto_merge_work_start and ":" in auto_merge_work_start) else str(cur.get("auto_merge_work_start") or "08:30")
    w_end = auto_merge_work_end.strip() if (auto_merge_work_end and ":" in auto_merge_work_end) else str(cur.get("auto_merge_work_end") or "18:00")
    # 硬安全锁：默认保持 low_only
    risk_ceil = auto_merge_risk_ceiling if auto_merge_risk_ceiling in ("low_only",) else str(cur.get("auto_merge_risk_ceiling") or "low_only")
    rev_h = int(cur.get("revert_window_hours", 48)) if revert_window_hours is None else max(1, min(720, int(revert_window_hours)))
    max_auto = int(cur.get("max_auto_merges_per_day", 3)) if max_auto_merges_per_day is None else max(1, min(50, int(max_auto_merges_per_day)))
    t_win = int(cur.get("trust_window_days", 14)) if trust_window_days is None else max(3, min(90, int(trust_window_days)))
    t_min = int(cur.get("trust_min_samples", 10)) if trust_min_samples is None else max(1, min(200, int(trust_min_samples)))
    t_thr = float(cur.get("trust_adoption_threshold", 0.90)) if trust_adoption_threshold is None else max(0.5, min(1.0, float(trust_adoption_threshold)))

    conn.execute(
        """
        UPDATE autonomy_policy
        SET autonomy_mode=?, auto_clean_low_risk=?, max_demand_total_delta_pct=?,
            max_aps_ot_cost_increase=?, auto_adopt_clean_factors=?,
            auto_merge_delay_minutes=?, auto_merge_clock_mode=?, auto_merge_work_start=?,
            auto_merge_work_end=?, auto_merge_risk_ceiling=?, revert_window_hours=?,
            max_auto_merges_per_day=?, trust_window_days=?, trust_min_samples=?,
            trust_adoption_threshold=?, updated_at=?
        WHERE id = 1
        """,
        (
            mode, 1 if new_clean else 0, new_dem, new_aps, 1 if new_fac else 0,
            delay_m, clock_m, w_start, w_end, risk_ceil, rev_h,
            max_auto, t_win, t_min, t_thr, now_iso(),
        ),
    )
    recalced = plan_branch.recalculate_pending_branch_timers(conn)
    bump_write_version(conn)
    append_audit(
        conn, actor=actor, action_type="更新AI自治策略", target_obj="autonomy_policy",
        before_val=cur["autonomy_mode"],
        after_val=f"{mode} (延迟{delay_m}m/{clock_m}, 熔断{max_auto}/日, 预测±{new_dem}%, 加班¥{new_aps:.0f}, 重算待审分支{recalced}条)",
        approval_status="已生效", notes="切换企业 AI 分级自治模式与超时合并参数",
    )
    return get_autonomy_policy(conn)


def list_autonomy_rules(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    ensure_autonomy_and_schedule_seeded(conn)
    rows = conn.execute("SELECT * FROM autonomy_rules ORDER BY decision_type").fetchall()
    out: list[dict[str, Any]] = []
    for r in rows:
        d = dict(r)
        d["enabled"] = bool(d["enabled"])
        out.append(d)
    return out


def update_autonomy_rule(
    conn: sqlite3.Connection,
    decision_type: str,
    *,
    max_demand_delta_pct: float | None = None,
    max_ot_cost_increase: float | None = None,
    max_inventory_value_delta: float | None = None,
    max_waste_cost_delta: float | None = None,
    owner_role: str | None = None,
    delegate_role: str | None = None,
    enabled: bool | None = None,
    actor: str = "管理员",
) -> dict[str, Any]:
    ensure_autonomy_and_schedule_seeded(conn)
    row = conn.execute("SELECT * FROM autonomy_rules WHERE decision_type = ?", (decision_type,)).fetchone()
    if not row:
        raise ValueError(f"未找到自治护栏规则：{decision_type}")
    cur = dict(row)
    d_pct = cur["max_demand_delta_pct"] if max_demand_delta_pct is None else max(0.5, float(max_demand_delta_pct))
    ot_c = cur["max_ot_cost_increase"] if max_ot_cost_increase is None else max(0.0, float(max_ot_cost_increase))
    inv_c = cur["max_inventory_value_delta"] if max_inventory_value_delta is None else max(0.0, float(max_inventory_value_delta))
    waste_c = cur["max_waste_cost_delta"] if max_waste_cost_delta is None else max(0.0, float(max_waste_cost_delta))
    o_role = owner_role if (owner_role and owner_role in ROLE_OPTIONS) else str(cur["owner_role"])
    del_role = cur["delegate_role"] if delegate_role is None else str(delegate_role)
    en = bool(cur["enabled"]) if enabled is None else bool(enabled)
    conn.execute(
        """
        UPDATE autonomy_rules
        SET max_demand_delta_pct=?, max_ot_cost_increase=?, max_inventory_value_delta=?,
            max_waste_cost_delta=?, owner_role=?, delegate_role=?, enabled=?, updated_at=?
        WHERE decision_type = ?
        """,
        (d_pct, ot_c, inv_c, waste_c, o_role, del_role, 1 if en else 0, now_iso(), decision_type),
    )
    append_audit(
        conn, actor=actor, action_type="更新自治护栏规则", target_obj=decision_type,
        before_val=f"demand±{cur['max_demand_delta_pct']}%, ot¥{cur['max_ot_cost_increase']}",
        after_val=f"demand±{d_pct}%, ot¥{ot_c}, role={o_role}, enabled={en}",
        approval_status="已生效", notes="更新分层护栏与审批角色",
    )
    updated = dict(conn.execute("SELECT * FROM autonomy_rules WHERE decision_type = ?", (decision_type,)).fetchone())
    updated["enabled"] = bool(updated["enabled"])
    return updated


# ============================================================================
# 2. 全局 AI 追问收口中心（预留 owner_role 面向未来多角色无痛切分）
# ============================================================================


def _next_clarification_id(conn: sqlite3.Connection) -> str:
    rows = conn.execute("SELECT clarification_id FROM ai_clarifications").fetchall()
    nums = [int(m.group(1)) for r in rows if (m := re.search(r"CLR-(\d+)", str(r["clarification_id"])))]
    return f"CLR-{max(nums, default=0) + 1:03d}"


def create_clarification(
    conn: sqlite3.Connection,
    *,
    domain: str,
    owner_role: str,
    severity: str,
    question: str,
    context_detail: str,
    options: list[str],
    recommended_option: str = "",
    source_ref: str = "",
    action_map: dict[str, Any] | None = None,
) -> dict[str, Any]:
    # 同问题未回答时幂等去重，防止重复轰炸用户；若有新 action_map 则同步更新绑定动作
    dup = conn.execute(
        "SELECT * FROM ai_clarifications WHERE question = ? AND status = '待回答' LIMIT 1",
        (question,),
    ).fetchone()
    if dup:
        if action_map:
            conn.execute(
                "UPDATE ai_clarifications SET action_map_json = ?, source_ref = ? WHERE clarification_id = ?",
                (json.dumps(action_map, ensure_ascii=False), source_ref or dup["source_ref"], dup["clarification_id"]),
            )
            dup = conn.execute("SELECT * FROM ai_clarifications WHERE clarification_id = ?", (dup["clarification_id"],)).fetchone()
        d = dict(dup)
        d["options"] = _safe_json(d.pop("options_json", "[]"), [])
        d["action_map"] = _safe_json(d.pop("action_map_json", "{}"), {})
        return d
    cid = _next_clarification_id(conn)
    role = owner_role if owner_role in ROLE_OPTIONS else "需求计划员"
    ts = now_iso()
    conn.execute(
        """
        INSERT INTO ai_clarifications
        (clarification_id, domain, owner_role, severity, question, context_detail, options_json,
         recommended_option, status, answer_value, created_kb_rule_id, source_ref, action_map_json, created_at, answered_at)
        VALUES (?,?,?,?,?,?,?,?,'待回答','','',?,?,?, '')
        """,
        (
            cid, domain, role, severity, question, context_detail,
            json.dumps(options, ensure_ascii=False), recommended_option,
            source_ref, json.dumps(action_map or {}, ensure_ascii=False), ts,
        ),
    )
    row = conn.execute("SELECT * FROM ai_clarifications WHERE clarification_id = ?", (cid,)).fetchone()
    assert row is not None
    d = dict(row)
    d["options"] = _safe_json(d.pop("options_json", "[]"), [])
    d["action_map"] = _safe_json(d.pop("action_map_json", "{}"), {})
    return d


def list_clarifications(
    conn: sqlite3.Connection,
    *,
    owner_role: str = "all",
    status: str = "待回答",
) -> list[dict[str, Any]]:
    sql = "SELECT * FROM ai_clarifications WHERE 1=1"
    params: list[Any] = []
    if owner_role and owner_role != "all":
        sql += " AND owner_role = ?"
        params.append(owner_role)
    if status and status != "all":
        sql += " AND status = ?"
        params.append(status)
    sql += " ORDER BY CASE severity WHEN '高' THEN 0 WHEN '中' THEN 1 ELSE 2 END, created_at DESC LIMIT 30"
    out: list[dict[str, Any]] = []
    for r in conn.execute(sql, params).fetchall():
        d = dict(r)
        d["options"] = _safe_json(d.pop("options_json", "[]"), [])
        d["action_map"] = _safe_json(d.pop("action_map_json", "{}"), {})
        out.append(d)
    return out


def _execute_bound_clarification_action(
    conn: sqlite3.Connection,
    spec: dict[str, Any],
    *,
    actor: str,
) -> str:
    """在回答追问的同一事务中，真正执行绑定到选项上的草案审批/重排/下发动作。"""
    action = str(spec.get("action") or "")
    draft_id = str(spec.get("draft_id") or "")
    factory = str(spec.get("factory") or "all")

    if action == "approve_cleaning_draft" and draft_id:
        res = cleaning_orchestrator.apply_cleaning_draft(conn, draft_id=draft_id, decision="approve", actor=actor)
        return f"已立刻执行 12 步数据清洗草案 {draft_id}（健康分 {res['shadow_diff'].get('health_score_after', '')}）"

    if action == "approve_demand_draft" and draft_id:
        res = demand_orchestrator.review_demand_draft(conn, draft_id=draft_id, decision="approve", actor=actor)
        ver = res["published"]["version"] if res.get("published") else draft_id
        return f"已立刻批准预测草案 {draft_id} 并发布为线上新版本 {ver}"

    if action == "recalc_demand_no_uncensor":
        demand_orchestrator.update_demand_operator(
            conn, op_id="dop_stockout_uncensor", is_enabled=False, actor=actor
        )
        dr = demand_orchestrator.run_ai_demand_orchestration(
            conn, factory=factory, user_intent="关闭断货还原保守重算", actor=actor
        )
        res = demand_orchestrator.review_demand_draft(conn, draft_id=dr["draft_id"], decision="approve", actor=actor)
        ver = res["published"]["version"] if res.get("published") else dr["draft_id"]
        return f"已关闭断货还原并保守重算发布版本 {ver}"

    if action == "approve_aps_draft" and draft_id:
        res = aps_orchestrator.review_aps_draft(conn, draft_id=draft_id, decision="approve", actor=actor)
        return f"已立刻批准排产草案 {draft_id} 并落库全厂唯一生效排程表"

    if action == "reorchestrate_aps_alt_routing":
        aps_orchestrator.update_operator(conn, op_id="op_alt_line_routing", is_enabled=True, actor=actor)
        dr = aps_orchestrator.run_ai_aps_orchestration(
            conn, factory=factory, user_intent="开启跨线分流消除产能溢出", actor=actor, horizon_days=14
        )
        aps_orchestrator.review_aps_draft(conn, draft_id=dr["draft_id"], decision="approve", actor=actor)
        return f"已启用跨线分流重排并生成生效排程 {dr['draft_id']}（14天滚动，准时率 {dr['result_plan'].get('otd_pct')}%）"

    if action == "commit_mps":
        res = sop.commit_mps_work_orders(conn, factory=factory, actor=actor)
        return f"已立刻生成 {res.get('created_count', 0)} 张 MPS 生产工单并同步至排程待排池"

    return ""


def answer_clarification(
    conn: sqlite3.Connection,
    *,
    clarification_id: str,
    answer_value: str,
    ignore: bool = False,
    actor: str = "计划主管",
) -> dict[str, Any]:
    """回答 AI 追问：一次回答，既沉淀 KB 规则更新算子，又立刻执行绑定在选项上的草案审批/发布/重排动作！"""
    row = conn.execute("SELECT * FROM ai_clarifications WHERE clarification_id = ?", (clarification_id,)).fetchone()
    if row is None:
        raise ValueError(f"未找到待确认问题：{clarification_id}")
    ts = now_iso()
    if ignore:
        conn.execute(
            "UPDATE ai_clarifications SET status='已忽略', answer_value='忽略', answered_at=? WHERE clarification_id=?",
            (ts, clarification_id),
        )
        upd = conn.execute("SELECT * FROM ai_clarifications WHERE clarification_id = ?", (clarification_id,)).fetchone()
        d = dict(upd)
        d["options"] = _safe_json(d.pop("options_json", "[]"), [])
        d["action_map"] = _safe_json(d.pop("action_map_json", "{}"), {})
        return {"clarification": d, "routed": None, "executed_action_summary": ""}

    ans = answer_value.strip()
    if not ans:
        raise ValueError("请选择或输入确认答案")

    # 结合原问题上下文组装一条清晰的规则，直接走全链路经验路由沉淀进 KB 并更新算子
    combined_rule = f"{row['domain']}规则确认：{ans}（针对：{row['question'][:40]}）"
    routed = proactive.route_unified_experience(conn, experience_text=combined_rule, actor=actor)
    kb_id = routed["created_rule"]["rule_id"]

    # 额外处理清洗算子常见追问（如箱规 1箱=N件 / 大促保留 / 红冲模式）
    if row["domain"] == "数据清洗":
        cleaning_orchestrator.ensure_cleaning_seeded(conn)
        um = re.search(r"1\s*箱\s*[=＝]\s*(\d+)", ans)
        if um:
            cleaning_orchestrator.update_cleaning_operator(
                conn, op_id="cop_03_unit_convert", is_enabled=True,
                params={"unit_map": {"箱": int(um.group(1)), "提": 6, "件": 1, "盒": 1}}, actor=actor,
            )
        if "保留" in ans or "大促" in ans:
            cleaning_orchestrator.update_cleaning_operator(
                conn, op_id="cop_09_promo_outlier", is_enabled=True,
                params={"protect_promo_weeks": True}, actor=actor,
            )
        elif "平滑" in ans:
            cleaning_orchestrator.update_cleaning_operator(
                conn, op_id="cop_09_promo_outlier", is_enabled=True,
                params={"protect_promo_weeks": False}, actor=actor,
            )
        if "红冲" in ans:
            cleaning_orchestrator.update_cleaning_operator(
                conn, op_id="cop_08_return_redflush", is_enabled=True,
                params={"mode": "redflush_net"}, actor=actor,
            )

    # 执行绑定在追问选项上的真实业务动作（批准发布预测 / 生效排程 / 执行清洗 / 生成工单）
    action_map = _safe_json(row["action_map_json"] if "action_map_json" in row.keys() else "{}", {})
    executed_summary = ""
    matched_spec = action_map.get(ans) if isinstance(action_map, dict) else None
    if matched_spec is None and isinstance(action_map, dict):
        for k, v in action_map.items():
            if k and (k in ans or ans in k):
                matched_spec = v
                break
    if isinstance(matched_spec, dict) and matched_spec.get("action"):
        try:
            executed_summary = _execute_bound_clarification_action(conn, matched_spec, actor=actor)
        except Exception as exc:
            executed_summary = f"规则已沉淀，但自动执行绑定草案时提示：{exc}"

    conn.execute(
        "UPDATE ai_clarifications SET status='已解答生效', answer_value=?, created_kb_rule_id=?, answered_at=? WHERE clarification_id=?",
        (ans, kb_id, ts, clarification_id),
    )
    upd = conn.execute("SELECT * FROM ai_clarifications WHERE clarification_id = ?", (clarification_id,)).fetchone()
    d = dict(upd)
    d["options"] = _safe_json(d.pop("options_json", "[]"), [])
    d["action_map"] = _safe_json(d.pop("action_map_json", "{}"), {})
    return {"clarification": d, "routed": routed, "executed_action_summary": executed_summary}


# ============================================================================
# 3. 企业规则文档一键解析 → 全平台 4 域自动配参 + 主动追问缺失口径
# ============================================================================


def _extract_text_from_document(filename: str, content: bytes, *, conn: sqlite3.Connection | None = None) -> str:
    res = multimodal_parser.extract_text_from_file(filename, content, conn=conn)
    return str(res.get("text") or "")


def _next_import_id(conn: sqlite3.Connection) -> str:
    rows = conn.execute("SELECT import_id FROM rule_doc_imports").fetchall()
    nums = [int(m.group(1)) for r in rows if (m := re.search(r"DOC-(\d+)", str(r["import_id"])))]
    return f"DOC-{max(nums, default=0) + 1:03d}"


def parse_rule_document(
    conn: sqlite3.Connection,
    *,
    filename: str,
    raw_text: str | None = None,
    content_bytes: bytes | None = None,
    auto_apply: bool = False,
    actor: str = "计划主管",
) -> dict[str, Any]:
    """解析企业制度/规则文档（.md/.txt/.docx/.xlsx/.csv 或原文粘贴）：
    一次性抽取 4 域结构化规则与算子配置补丁，并自动识别文档缺失/歧义项生成追问卡片。
    """
    cleaning_orchestrator.ensure_cleaning_seeded(conn)
    factor_studio.ensure_factor_studio_seeded(conn)
    demand_orchestrator.ensure_demand_orchestration_seeded(conn)
    aps_orchestrator.ensure_aps_orchestration_seeded(conn)

    text = raw_text.strip() if raw_text else _extract_text_from_document(filename, content_bytes or b"", conn=conn)
    if not text:
        raise ValueError("规则文档内容为空，请上传包含规则条款的文件或粘贴制度正文")

    # 按句子/行拆分规则条款
    clauses = [
        c.strip(" -•*0123456789.、\t")
        for c in re.split(r"[\r\n]+|[。；;]", text)
        if len(c.strip()) >= 6
    ]

    extracted_rules: list[dict[str, Any]] = []
    config_patches: dict[str, Any] = {
        "cleaning": {},
        "factors": [],
        "demand": {},
        "aps": {},
    }
    clarifications: list[dict[str, Any]] = []

    # 1) 扫描清洗口径
    box_m = re.search(r"1\s*箱\s*[=＝为]\s*(\d+)\s*(?:件|盒|瓶)?", text)
    if box_m:
        cnt = int(box_m.group(1))
        config_patches["cleaning"]["cop_03_unit_convert"] = {"enabled": True, "params": {"unit_map": {"箱": cnt, "提": 6, "件": 1, "盒": 1}}}
        extracted_rules.append({"domain": "数据清洗", "category": "数据质量", "title": f"箱盒换算 1箱={cnt}盒", "detail": f"自动配置单位换算算子：1箱={cnt}盒"})
    elif "箱" in text:
        clarifications.append({
            "domain": "数据清洗",
            "owner_role": "数据管理员",
            "severity": "高",
            "question": "制度文档提到了按“箱”发货，但未写明箱规换算率，请问标准换算比例是多少？",
            "context_detail": f"来自文档《{filename}》，缺少 1箱=N件 换算定义。",
            "options": ["1箱=12盒（常见快消）", "1箱=24盒（标准整箱）", "1箱=6盒（礼盒大箱）"],
            "recommended_option": "1箱=12盒（常见快消）",
        })

    if re.search(r"(?:大促|双11|双12|年货节).{0,12}(?:保留|不平滑|不压扁|豁免|保护)", text):
        config_patches["cleaning"]["cop_09_promo_outlier"] = {"enabled": True, "params": {"protect_promo_weeks": True}}
        extracted_rules.append({"domain": "数据清洗", "category": "数据质量", "title": "大促高峰豁免保护", "detail": "清洗第 9 步自动保护大促/节假日高峰不被 3σ 压扁"})
    if re.search(r"(?:红冲|退货.{0,8}抵消|退货.{0,8}扣减)", text):
        wm = re.search(r"(\d+)\s*周", text)
        wks = int(wm.group(1)) if wm else 2
        config_patches["cleaning"]["cop_08_return_redflush"] = {"enabled": True, "params": {"mode": "redflush_net", "redflush_lookback_weeks": wks}}
        extracted_rules.append({"domain": "数据清洗", "category": "数据质量", "title": f"退货跨 {wks} 周红冲抵消", "detail": f"清洗第 8 步切换为红冲净额模式（回溯 {wks} 周）"})
    if re.search(r"(?:不补0|B2B|按单生产|项目制)", text, re.I):
        config_patches["cleaning"]["cop_06_zero_fill"] = {"enabled": False}
        extracted_rules.append({"domain": "数据清洗", "category": "数据质量", "title": "关闭断周自动补0", "detail": "按 B2B/项目制口径关闭第 6 步断周补 0"})

    # 2) 扫描企业业务因子
    if re.search(r"(?:高温|气温|暑期|天气).{0,12}(?:饮料|饮品)", text) or re.search(r"(?:饮料|饮品).{0,12}(?:高温|气温|暑期|天气)", text):
        config_patches["factors"].append({
            "factor_name": "暑期高温饮料脉冲",
            "factor_type": "企业文档衍生",
            "future_availability": "known_future",
            "applicable_categories": ["饮料"],
            "formula_spec": {"kind": "summer_heat"},
            "description": f"由文档《{filename}》自动识别并绑定至饮料品类",
        })
        extracted_rules.append({"domain": "因子工坊", "category": "模型", "title": "饮料品类绑定暑期高温因子", "detail": "自动创建「暑期高温饮料脉冲」仅作用于饮料品类"})
    if re.search(r"(?:春节|年货|中秋|节前).{0,12}(?:礼盒|糕点)", text) or re.search(r"(?:礼盒|糕点).{0,12}(?:春节|年货|中秋)", text):
        config_patches["factors"].append({
            "factor_name": "农历春节旺季脉冲",
            "factor_type": "衍生",
            "future_availability": "known_future",
            "applicable_categories": ["礼盒", "糕点"],
            "formula_spec": {"kind": "month_peak", "months": [1, 2, 12]},
            "description": f"由文档《{filename}》强化绑定礼盒/糕点品类",
        })
        extracted_rules.append({"domain": "因子工坊", "category": "模型", "title": "礼盒/糕点绑定春节旺季因子", "detail": "强化「农历春节旺季脉冲」作用于礼盒与糕点"})

    # 3) 扫描预测编排口径
    dem_p, dem_notes = demand_orchestrator._extract_demand_patches(text, source_label=filename[:16])
    if dem_p:
        config_patches["demand"] = dem_p
        for n in dem_notes:
            extracted_rules.append({"domain": "需求预测", "category": "模型", "title": n.split("] ")[-1][:28], "detail": n})

    # 4) 扫描有限排产口径 + 企业可配置加班/成本约束
    cur_aps_plan = {
        op["op_id"]: {"enabled": op["is_enabled"], "params": op["params"], "is_locked": op["is_locked"]}
        for op in aps_orchestrator._list_operators(conn)
    }
    aps_p, aps_notes = aps_orchestrator._extract_deterministic_patches(text, cur_aps_plan, source_label=filename[:16])
    if aps_p:
        config_patches["aps"] = aps_p
        for n in aps_notes:
            extracted_rules.append({"domain": "有限排产", "category": "排产", "title": n.split("] ")[-1][:28], "detail": n})

    # 4b) 提取企业级加班与成本参数（同步写入 constraints 补丁，落地可配置/可从知识库获取）
    constraint_patches: dict[str, dict[str, Any]] = {}
    ot_patch = (aps_p.get("op_overtime_policy") or {}).get("params") or {}
    if "daily_ot_cap_h" in ot_patch:
        constraint_patches["加班工时上限"] = {"value_num": float(ot_patch["daily_ot_cap_h"]), "is_enabled": float(ot_patch["daily_ot_cap_h"]) > 0}
    if "allow_weekend_ot" in ot_patch:
        constraint_patches["允许周末加班"] = {"value_num": 1.0 if ot_patch["allow_weekend_ot"] else 0.0, "is_enabled": bool(ot_patch["allow_weekend_ot"])}
    if "weekend_ot_cap_h" in ot_patch:
        constraint_patches["周末加班工时上限"] = {"value_num": float(ot_patch["weekend_ot_cap_h"]), "is_enabled": float(ot_patch["weekend_ot_cap_h"]) > 0}
    m_ot_cost = re.search(r"加班(?:费率|成本|费用)[^\d]{0,6}(\d+(?:\.\d+)?)\s*元", text)
    if m_ot_cost:
        v = float(m_ot_cost.group(1))
        constraint_patches["加班综合费率"] = {"value_num": v, "is_enabled": True}
        extracted_rules.append({"domain": "成本参数", "category": "排产", "title": f"加班综合费率 {v:g} 元/小时", "detail": f"由《{filename}》提取加班综合费率并统一用于 S&OP 与 APS"})
    m_sub_cost = re.search(r"外协(?:单件|加工)?(?:成本|单价|费用)[^\d]{0,6}(\d+(?:\.\d+)?)\s*元", text)
    if m_sub_cost:
        v = float(m_sub_cost.group(1))
        constraint_patches["外协单件成本"] = {"value_num": v, "is_enabled": True}
        extracted_rules.append({"domain": "成本参数", "category": "产销", "title": f"外协单件成本 {v:g} 元/件", "detail": f"由《{filename}》提取外协单件加工成本"})
    if constraint_patches:
        config_patches["constraints"] = constraint_patches

    # 如果提到了 CIP/过敏原 但没写清洗分钟数，主动追问！
    if re.search(r"(?:CIP|过敏原|坚果|花生|乳酸菌)", text, re.I) and not re.search(r"\d+\s*(?:分钟|min)", text, re.I):
        clarifications.append({
            "domain": "有限排产",
            "owner_role": "排程主管",
            "severity": "中",
            "question": "文档要求对过敏原/乳制品做 CIP 清洗隔离，但未写明清洗耗时，请问标准 CIP 清洗时长为多少分钟？",
            "context_detail": f"来自文档《{filename}》，系统默认 45 分钟，请确认是否符合本厂工艺。",
            "options": ["45 分钟 CIP 清洗（推荐）", "60 分钟 CIP 深度清洗", "30 分钟快速冲洗"],
            "recommended_option": "45 分钟 CIP 清洗（推荐）",
        })

    # 如果文档没有任何明确的大促尖峰或加班口径，生成友好追问帮助冷启动
    if not extracted_rules and clauses:
        extracted_rules.append({
            "domain": "企业通用规则",
            "category": "数据质量",
            "title": clauses[0][:28],
            "detail": clauses[0][:120],
        })

    ai_mode = "deterministic"
    if llm_client.get_effective_llm_config(conn).configured:
        llm_res, _ = llm_client.chat_json(
            conn,
            system_prompt=(
                "你是制造企业规则文档编译器。阅读企业制度文本，补充识别遗漏的模糊问题（最多2条），返回 JSON："
                "{\"clarifications\": [{\"domain\":\"数据清洗/需求预测/有限排产\",\"owner_role\":\"数据管理员/需求计划员/排程主管\",\"question\":\"...\",\"options\":[\"A\",\"B\"]}]}"
            ),
            user_prompt=text[:3000],
            temperature=0.1,
        )
        if isinstance(llm_res, dict):
            ai_mode = "llm_compiled"
            for cl in (llm_res.get("clarifications") or [])[:2]:
                if isinstance(cl, dict) and cl.get("question"):
                    clarifications.append({
                        "domain": str(cl.get("domain") or "有限排产"),
                        "owner_role": str(cl.get("owner_role") or "排程主管"),
                        "severity": "中",
                        "question": str(cl["question"]),
                        "context_detail": f"AI 通读《{filename}》发现的待确认口径",
                        "options": [str(o) for o in (cl.get("options") or ["按默认推荐", "暂不启用"])][:3],
                        "recommended_option": str((cl.get("options") or [""])[0]),
                    })

    import_id = _next_import_id(conn)
    ts = now_iso()
    conn.execute(
        """
        INSERT INTO rule_doc_imports
        (import_id, filename, doc_excerpt, status, ai_mode, extracted_rules_json,
         config_patches_json, clarifications_json, applied_summary, created_at, applied_at)
        VALUES (?,?,?,'待确认',?,?,?,?,?,'', '')
        """,
        (
            import_id, filename, text[:400], ai_mode,
            json.dumps(extracted_rules, ensure_ascii=False),
            json.dumps(config_patches, ensure_ascii=False),
            json.dumps(clarifications, ensure_ascii=False),
            ts,
        ),
    )
    # 修正参数位：确保 created_at 正确写入，并自动将原始长文档切片入库供混合检索溯源
    conn.execute("UPDATE rule_doc_imports SET created_at=?, applied_summary='' WHERE import_id=?", (ts, import_id))
    from backend.app.services import kb_engine

    kb_engine.chunk_and_index_document(conn, doc_id=import_id, filename=filename, raw_text=text)

    if auto_apply:
        return apply_rule_doc_import(conn, import_id=import_id, actor=actor)

    return _hydrate_rule_import(conn.execute("SELECT * FROM rule_doc_imports WHERE import_id = ?", (import_id,)).fetchone())


def _hydrate_rule_import(row: sqlite3.Row | None) -> dict[str, Any]:
    assert row is not None
    d = dict(row)
    d["extracted_rules"] = _safe_json(d.pop("extracted_rules_json", "[]"), [])
    d["config_patches"] = _safe_json(d.pop("config_patches_json", "{}"), {})
    d["clarifications"] = _safe_json(d.pop("clarifications_json", "[]"), [])
    return d


def apply_rule_doc_import(conn: sqlite3.Connection, *, import_id: str, actor: str = "计划主管") -> dict[str, Any]:
    """一键将规则文档解析出的 KB 规则 + 4 域算子配置 + 自定义因子全部自动落地，并推送未明晰追问到全局中心。"""
    row = conn.execute("SELECT * FROM rule_doc_imports WHERE import_id = ?", (import_id,)).fetchone()
    if row is None:
        raise ValueError(f"未找到文档解析记录：{import_id}")
    doc = _hydrate_rule_import(row)
    patches = doc["config_patches"]
    ts = now_iso()

    # 1. 写入结构化 KB 规则
    kb_rows = conn.execute("SELECT rule_id FROM knowledge_rules").fetchall()
    max_num = max([int(m.group(1)) for r in kb_rows if (m := re.search(r"KB-(\d+)", str(r["rule_id"])))], default=14)
    created_kbs: list[str] = []
    for er in doc["extracted_rules"]:
        max_num += 1
        rid = f"KB-{max_num:03d}"
        conn.execute(
            """
            INSERT INTO knowledge_rules
            (rule_id, category, description, condition, action, source, created_at, status, hit_count, notes)
            VALUES (?,?,?,?,?,?,?,?,1,?)
            """,
            (
                rid, er.get("category") or "排产", str(er.get("title") or "")[:40],
                f"来自企业制度《{doc['filename']}》自动编译", str(er.get("detail") or er.get("title") or "")[:200],
                f"文档自动导入:{doc['filename'][:18]}", ts[:10], "生效", f"导入批次 {import_id}",
            ),
        )
        created_kbs.append(rid)

    # 2. 自动应用清洗算子配置
    cln_applied = 0
    for oid, p in (patches.get("cleaning") or {}).items():
        if isinstance(p, dict):
            cleaning_orchestrator.update_cleaning_operator(
                conn, op_id=oid, is_enabled=p.get("enabled"), params=p.get("params"), actor=f"文档配置({import_id})",
            )
            cln_applied += 1

    # 3. 自动创建/绑定企业因子
    fac_applied = 0
    for fspec in (patches.get("factors") or []):
        if isinstance(fspec, dict) and fspec.get("factor_name"):
            factor_studio.create_or_update_factor(
                conn,
                factor_name=fspec["factor_name"],
                factor_type=fspec.get("factor_type", "自定义"),
                source_mode="auto_derived",
                future_availability=fspec.get("future_availability", "known_future"),
                applicable_categories=fspec.get("applicable_categories") or ["all"],
                formula_spec=fspec.get("formula_spec"),
                description=fspec.get("description", ""),
                is_enabled=True,
                owner=f"文档配置({import_id})",
            )
            fac_applied += 1

    # 4. 自动应用预测算子配置
    dem_applied = 0
    for oid, p in (patches.get("demand") or {}).items():
        if oid != "dop_cleaning_guard" and isinstance(p, dict):
            demand_orchestrator.update_demand_operator(
                conn, op_id=oid, is_enabled=p.get("enabled"), params=p.get("params"), actor=f"文档配置({import_id})",
            )
            dem_applied += 1

    # 5. 自动应用 APS 排产算子配置
    aps_applied = 0
    for oid, p in (patches.get("aps") or {}).items():
        if oid != "op_kitting_gate" and isinstance(p, dict):
            aps_orchestrator.update_operator(
                conn, op_id=oid, is_enabled=p.get("enabled"), params=p.get("params"), actor=f"文档配置({import_id})",
            )
            aps_applied += 1

    # 5b. 自动应用企业级加班/成本约束配置（aps_constraints）
    cons_applied = 0
    for cname, cp in (patches.get("constraints") or {}).items():
        if isinstance(cp, dict):
            val_num = cp.get("value_num")
            is_en = cp.get("is_enabled")
            exists_c = conn.execute("SELECT 1 FROM aps_constraints WHERE item_name = ?", (cname,)).fetchone()
            if exists_c:
                conn.execute(
                    "UPDATE aps_constraints SET value_num = COALESCE(?, value_num), is_enabled = COALESCE(?, is_enabled), impact_note = ? WHERE item_name = ?",
                    (val_num, (1 if is_en else 0) if is_en is not None else None, f"文档自动配置({import_id})", cname),
                )
            else:
                conn.execute(
                    """
                    INSERT INTO aps_constraints
                    (item_name, item_type, value_num, unit, description, is_editable, is_enabled, impact_note)
                    VALUES (?, '文档提取', ?, '', ?, 1, ?, ?)
                    """,
                    (cname, float(val_num or 0.0), f"来自文档《{doc['filename']}》", 1 if (is_en is None or is_en) else 0, f"文档自动配置({import_id})"),
                )
            cons_applied += 1

    # 6. 将未写明/歧义点自动推送至全局追问中心（带 owner_role）
    pushed_clar = 0
    for cl in doc["clarifications"]:
        create_clarification(
            conn,
            domain=str(cl.get("domain") or "数据清洗"),
            owner_role=str(cl.get("owner_role") or "数据管理员"),
            severity=str(cl.get("severity") or "中"),
            question=str(cl.get("question") or ""),
            context_detail=str(cl.get("context_detail") or f"来自《{doc['filename']}》"),
            options=list(cl.get("options") or ["按推荐默认值", "暂不启用"]),
            recommended_option=str(cl.get("recommended_option") or ""),
            source_ref=import_id,
        )
        pushed_clar += 1

    summary = (
        f"已自动生效 {len(created_kbs)} 条 KB 规则（{', '.join(created_kbs[:4])}），"
        f"自动配参：清洗 {cln_applied} 项 / 因子 {fac_applied} 项 / 预测 {dem_applied} 项 / 排产 {aps_applied} 项 / 企业约束 {cons_applied} 项"
        + (f"，并推送 {pushed_clar} 条待确认追问至全局收口中心" if pushed_clar else "")
    )
    conn.execute(
        "UPDATE rule_doc_imports SET status='已自动生效', applied_summary=?, applied_at=? WHERE import_id=?",
        (summary, ts, import_id),
    )
    append_audit(
        conn, actor=actor, action_type="企业规则文档一键自动配参", target_obj=f"{import_id} ({doc['filename']})",
        before_val="待确认", after_val=summary, approval_status="已生效", notes="文档驱动冷启动自动配置全平台",
    )
    return _hydrate_rule_import(conn.execute("SELECT * FROM rule_doc_imports WHERE import_id = ?", (import_id,)).fetchone())


def list_rule_doc_imports(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    rows = conn.execute("SELECT * FROM rule_doc_imports ORDER BY created_at DESC LIMIT 8").fetchall()
    return [_hydrate_rule_import(r) for r in rows]


# ============================================================================
# 4. 全链路一键智能计划 + 定时自动调度引擎
# ============================================================================


def _compute_next_run(cadence: str, run_weekday: int, run_time: str, interval_hours: int) -> str:
    now = datetime.now()
    try:
        hh, mm = [int(x) for x in run_time.split(":")[:2]]
    except Exception:
        hh, mm = 6, 30
    if cadence == "interval_hours":
        nxt = now + timedelta(hours=max(1, int(interval_hours)))
        return nxt.strftime("%Y-%m-%d %H:%M:%S")
    if cadence == "weekdays":
        cand = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
        if cand <= now:
            cand += timedelta(days=1)
        while cand.isoweekday() > 5:
            cand += timedelta(days=1)
        return cand.strftime("%Y-%m-%d %H:%M:%S")
    if cadence == "daily":
        cand = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
        if cand <= now:
            cand += timedelta(days=1)
        return cand.strftime("%Y-%m-%d %H:%M:%S")
    # weekly
    days_ahead = (int(run_weekday) - now.weekday()) % 7
    cand = (now + timedelta(days=days_ahead)).replace(hour=hh, minute=mm, second=0, microsecond=0)
    if cand <= now:
        cand += timedelta(days=7)
    return cand.strftime("%Y-%m-%d %H:%M:%S")


def get_auto_plan_schedule(conn: sqlite3.Connection) -> dict[str, Any]:
    ensure_autonomy_and_schedule_seeded(conn)
    row = conn.execute("SELECT * FROM auto_plan_schedule WHERE id = 1").fetchone()
    assert row is not None
    d = dict(row)
    d["is_enabled"] = bool(d["is_enabled"])
    d["run_times"] = _safe_json(d.get("run_times_json"), [str(d.get("run_time") or "06:30")])
    d["run_weekdays"] = _safe_json(d.get("run_weekdays_json"), [1, 2, 3, 4, 5])
    d["notify_channels"] = _safe_json(d.get("notify_channels_json"), ["in_app"])
    runs = [
        {
            **dict(r),
            "steps_summary": _safe_json(r["steps_summary_json"], []),
            "impact": _safe_json(r["impact_json"] if "impact_json" in r.keys() else "{}", {}),
        }
        for r in conn.execute("SELECT * FROM auto_plan_runs ORDER BY created_at DESC LIMIT 6").fetchall()
    ]
    d["recent_runs"] = runs
    return d


def update_auto_plan_schedule(
    conn: sqlite3.Connection,
    *,
    is_enabled: bool | None = None,
    cadence: str | None = None,
    run_weekday: int | None = None,
    run_time: str | None = None,
    run_times_json: list[str] | str | None = None,
    run_weekdays_json: list[int] | str | None = None,
    timezone: str | None = None,
    interval_hours: int | None = None,
    factory: str | None = None,
    notify_mode: str | None = None,
    notify_time: str | None = None,
    quiet_hours_start: str | None = None,
    quiet_hours_end: str | None = None,
    notify_channels_json: list[str] | str | None = None,
    remind_before_auto_merge_minutes: int | None = None,
    escalate_after_minutes: int | None = None,
    escalate_target_role: str | None = None,
    actor: str = "计划主管",
) -> dict[str, Any]:
    from backend.app.db.cache import bump_write_version
    from backend.app.services import plan_branch

    cur = get_auto_plan_schedule(conn)
    en = cur["is_enabled"] if is_enabled is None else bool(is_enabled)
    cad = cadence if cadence in ("daily", "weekdays", "weekly", "interval_hours") else cur["cadence"]
    wd = cur["run_weekday"] if run_weekday is None else max(0, min(6, int(run_weekday)))
    rt = run_time.strip() if (run_time and ":" in run_time) else cur["run_time"]
    ih = cur["interval_hours"] if interval_hours is None else max(1, min(168, int(interval_hours)))
    fac = factory or cur["factory"]
    tz = (timezone or str(cur.get("timezone") or "Asia/Shanghai")).strip() or "Asia/Shanghai"

    def _to_json_str(val: Any, fallback: str) -> str:
        if val is None:
            return fallback
        if isinstance(val, str):
            return val
        return json.dumps(val, ensure_ascii=False)

    rt_json = _to_json_str(run_times_json, str(cur.get("run_times_json") or f'["{rt}"]'))
    rwd_json = _to_json_str(run_weekdays_json, str(cur.get("run_weekdays_json") or "[1,2,3,4,5]"))
    n_mode = notify_mode if notify_mode in ("scheduled_window", "immediate") else str(cur.get("notify_mode") or "scheduled_window")
    n_time = notify_time.strip() if (notify_time and ":" in notify_time) else str(cur.get("notify_time") or "08:30")
    q_start = quiet_hours_start.strip() if (quiet_hours_start and ":" in quiet_hours_start) else str(cur.get("quiet_hours_start") or "22:00")
    q_end = quiet_hours_end.strip() if (quiet_hours_end and ":" in quiet_hours_end) else str(cur.get("quiet_hours_end") or "08:00")
    n_ch_json = _to_json_str(notify_channels_json, str(cur.get("notify_channels_json") or '["in_app"]'))
    rem_m = int(cur.get("remind_before_auto_merge_minutes", 30)) if remind_before_auto_merge_minutes is None else max(5, min(240, int(remind_before_auto_merge_minutes)))
    esc_m = int(cur.get("escalate_after_minutes", 180)) if escalate_after_minutes is None else max(15, min(2880, int(escalate_after_minutes)))
    esc_role = escalate_target_role if (escalate_target_role and escalate_target_role in ROLE_OPTIONS) else str(cur.get("escalate_target_role") or "管理层")

    nxt = _compute_next_run(cad, wd, rt, ih)
    conn.execute(
        """
        UPDATE auto_plan_schedule
        SET is_enabled=?, cadence=?, run_weekday=?, run_time=?, run_times_json=?,
            run_weekdays_json=?, timezone=?, interval_hours=?, factory=?,
            notify_mode=?, notify_time=?, quiet_hours_start=?, quiet_hours_end=?,
            notify_channels_json=?, remind_before_auto_merge_minutes=?, escalate_after_minutes=?,
            escalate_target_role=?, next_run_at=?, updated_at=?
        WHERE id = 1
        """,
        (
            1 if en else 0, cad, wd, rt, rt_json,
            rwd_json, tz, ih, fac,
            n_mode, n_time, q_start, q_end,
            n_ch_json, rem_m, esc_m,
            esc_role, nxt, now_iso(),
        ),
    )
    recalced = plan_branch.recalculate_pending_branch_timers(conn)
    bump_write_version(conn)
    append_audit(
        conn, actor=actor, action_type="配置全链路定时调度", target_obj="auto_plan_schedule",
        before_val=f"enabled={cur['is_enabled']}, cadence={cur['cadence']}, notify={cur.get('notify_time')}",
        after_val=f"enabled={en}, cadence={cad} ({rt} / next={nxt}, notify={n_mode}@{n_time}, quiet={q_start}-{q_end}, 重算待审分支{recalced}条)",
        approval_status="已生效", notes="更新全链路自动计划、通知与催办定时器",
    )
    return get_auto_plan_schedule(conn)


def run_full_chain_auto_plan(
    conn: sqlite3.Connection,
    *,
    factory: str = "all",
    trigger_source: str = "手动一键",
    actor: str = "计划主管",
) -> dict[str, Any]:
    """一键/定时全链路智能计划（支持 L1 分支确认 / L1.5 超时自动合并 / L2 例外自治）。

    L1 (branch_confirm) 与 L1.5 (timeout_auto_merge) 下：
    5 步全部以草案模式一次性算完，打包成 1 条 plan_branches(awaiting_confirm)，零污染 main。
    """
    from backend.app.services import plan_branch

    t0 = time.perf_counter()
    ensure_autonomy_and_schedule_seeded(conn)
    pol = get_autonomy_policy(conn)
    mode = str(pol["autonomy_mode"])
    can_auto = mode in ("exception_auto", "high_auto")
    branch_only = mode in ("branch_confirm", "timeout_auto_merge", "strict")

    steps_summary: list[dict[str, Any]] = []
    auto_exec_cnt = 0
    exc_cnt = 0
    clar_cnt = 0
    branch_payload: dict[str, Any] = {"factory": factory, "trigger_source": trigger_source}

    # Stage 1: 12步 AI 诊断式真实数据清洗
    cln = cleaning_orchestrator.run_ai_cleaning_diagnosis(
        conn, auto_execute=(can_auto and not branch_only), actor=actor,
    )
    if not branch_only and cln["status"] == "已自动放行生效":
        auto_exec_cnt += 1
        steps_summary.append({
            "stage": "1. 12步AI诊断清洗",
            "status": "auto_done",
            "badge": "自动放行",
            "summary": f"自动选跑 {cln['shadow_diff']['selected_step_count']}/12 步（跳过 {cln['shadow_diff']['skipped_step_count']} 步），健康分升至 {cln['shadow_diff']['health_score_after']}",
        })
    elif branch_only:
        branch_payload["cleaning_draft_id"] = cln["draft_id"]
        steps_summary.append({
            "stage": "1. 12步AI诊断清洗",
            "status": "branch_ready",
            "badge": "分支已算完",
            "summary": f"草案 {cln['draft_id']} 已选跑 {cln['shadow_diff']['selected_step_count']}/12 步，健康分 {cln['shadow_diff']['health_score_after']}（未改动主分支）",
        })
    else:
        exc_cnt += 1
        reasons = cln.get("exception_reasons") or ["存在高风险清洗项待确认"]
        create_clarification(
            conn,
            domain="数据清洗",
            owner_role="数据管理员",
            severity="中",
            question=f"全链路清洗发现例外：{reasons[0]}，是否按 AI 建议保护大促高峰并立即执行清洗？",
            context_detail=f"草案 {cln['draft_id']} 选跑 {cln['shadow_diff']['selected_step_count']}/12 步。",
            options=["保留大促高峰，平滑无解释脏峰并执行清洗（推荐）", "切换退货红冲模式并执行清洗", "暂不执行清洗"],
            recommended_option="保留大促高峰，平滑无解释脏峰并执行清洗（推荐）",
            source_ref=cln["draft_id"],
            action_map={
                "保留大促高峰，平滑无解释脏峰并执行清洗（推荐）": {"action": "approve_cleaning_draft", "draft_id": cln["draft_id"]},
                "切换退货红冲模式并执行清洗": {"action": "approve_cleaning_draft", "draft_id": cln["draft_id"]},
            },
        )
        clar_cnt += 1
        steps_summary.append({
            "stage": "1. 12步AI诊断清洗",
            "status": "exception",
            "badge": "例外待确认",
            "summary": reasons[0],
        })

    # Stage 2: 分品类动态因子衍生与筛选
    fac_res = factor_studio.auto_derive_and_screen_factors(
        conn, recompute_contributions=(bool(pol["auto_adopt_clean_factors"]) and not branch_only), actor=actor,
    )
    if not branch_only:
        auto_exec_cnt += 1
    steps_summary.append({
        "stage": "2. 分品类动态因子筛选",
        "status": "branch_ready" if branch_only else "auto_done",
        "badge": "分支已算完" if branch_only else "自动放行",
        "summary": f"校验 {fac_res['factor_count']} 个因子 × {len(fac_res['categories'])} 品类，入池 {fac_res['whitelisted_pairs']} 项",
    })

    # Stage 3: 高精度需求预测编排
    dem = demand_orchestrator.run_ai_demand_orchestration(conn, factory=factory, actor=actor)
    sd_dem = dem["shadow_diff"]
    base_12w = float(sd_dem.get("total_12w_before") or 0.0)
    delta_12w = float(sd_dem.get("total_12w_delta") or 0.0)
    has_valid_base = base_12w >= 100.0
    dem_delta_pct = round(min(999.9, abs(delta_12w) / base_12w * 100.0), 1) if has_valid_base else 0.0
    dem_within_guard = dem_delta_pct <= float(pol["max_demand_total_delta_pct"])

    if branch_only:
        branch_payload["demand_draft_id"] = dem["draft_id"]
        steps_summary.append({
            "stage": "3. 高精度需求预测",
            "status": "branch_ready",
            "badge": "护栏内" if dem_within_guard else "超阈值高风险",
            "summary": f"草案 {dem['draft_id']} 准度 {100.0 - sd_dem['wape_after']:.1f}%，12周变动 {dem_delta_pct:.1f}%（{delta_12w:+,.0f} 箱）",
        })
    elif can_auto and (dem_within_guard or mode == "high_auto"):
        rev_d = demand_orchestrator.review_demand_draft(conn, draft_id=dem["draft_id"], decision="approve", actor=f"{actor}(例外自治)")
        auto_exec_cnt += 1
        steps_summary.append({
            "stage": "3. 高精度需求预测",
            "status": "auto_done",
            "badge": "自动发布",
            "summary": f"历史预测准度 {100.0 - sd_dem['wape_after']:.1f}%（变动 {dem_delta_pct:.1f}% ≤ 阈值），已自动发布版本 {rev_d['published']['version']}",
        })
    else:
        exc_cnt += 1
        delta_desc = f"12周总量变动 {dem_delta_pct:.1f}%（{delta_12w:+,.0f} 箱）" if has_valid_base else f"首次生成 12 周预测总量 {sd_dem.get('total_12w_after', 0):,.0f} 箱"
        create_clarification(
            conn,
            domain="需求预测",
            owner_role="需求计划员",
            severity="高" if dem_delta_pct > 15 else "中",
            question=f"新版预测方案（{dem['draft_id']}）{delta_desc}，超过 ±{pol['max_demand_total_delta_pct']}% 自动发布红线，是否批准发布？",
            context_detail=f"历史预测准度 {100.0 - sd_dem['wape_before']:.1f}% → {100.0 - sd_dem['wape_after']:.1f}%，缺货少卖还原 {sd_dem['uncensored_weeks']} 周。",
            options=["批准发布为新预测版本（推荐）", "关闭缺货还原后保守重算", "保持当前线上版本"],
            recommended_option="批准发布为新预测版本（推荐）",
            source_ref=dem["draft_id"],
            action_map={
                "批准发布为新预测版本（推荐）": {"action": "approve_demand_draft", "draft_id": dem["draft_id"]},
                "关闭缺货还原后保守重算": {"action": "recalc_demand_no_uncensor", "factory": factory},
            },
        )
        clar_cnt += 1
        steps_summary.append({
            "stage": "3. 高精度需求预测",
            "status": "exception",
            "badge": "例外待拍板",
            "summary": f"{delta_desc}，超 ±{pol['max_demand_total_delta_pct']}% 红线，已挂起待审",
        })

    # Stage 4: S&OP 与 MPS 净需求工单衔接
    mps_preview = sop.preview_mps_work_orders(conn, factory=factory)
    suggested_list = mps_preview.get("suggested_orders") or []
    kitted_suggested = [s for s in suggested_list if s.get("kitting_status") != "缺料"]
    shortage_suggested = [s for s in suggested_list if s.get("kitting_status") == "缺料"]
    if branch_only:
        branch_payload["mps_commit"] = bool(len(kitted_suggested) > 0 and len(shortage_suggested) == 0)
        steps_summary.append({
            "stage": "4. S&OP与MPS工单衔接",
            "status": "branch_ready",
            "badge": "缺料预警" if shortage_suggested else "分支已算完",
            "summary": f"核算建议工单 {len(suggested_list)} 张（齐套 {len(kitted_suggested)} 张 / 缺料 {len(shortage_suggested)} 张）",
        })
    elif not suggested_list:
        auto_exec_cnt += 1
        steps_summary.append({
            "stage": "4. S&OP与MPS工单衔接",
            "status": "auto_done",
            "badge": "产销平衡",
            "summary": "成品现有库存与在制工单已覆盖下周净需求，无需新增补产工单",
        })
    elif can_auto and len(shortage_suggested) == 0 and len(kitted_suggested) <= 4:
        committed = sop.commit_mps_work_orders(conn, factory=factory, actor=f"{actor}(例外自治)")
        auto_exec_cnt += 1
        steps_summary.append({
            "stage": "4. S&OP与MPS工单衔接",
            "status": "auto_done",
            "badge": "自动生单",
            "summary": f"齐套净需求已自动转为 {committed.get('created_count', 0)} 张生产工单并送入 APS 排程池",
        })
    else:
        exc_cnt += 1
        create_clarification(
            conn,
            domain="产销协同",
            owner_role="需求计划员",
            severity="高" if shortage_suggested else "中",
            question=f"MPS 核算出 {len(suggested_list)} 张净需求建议工单（齐套 {len(kitted_suggested)} 张 / 缺料 {len(shortage_suggested)} 张），是否下发至排产池？",
            context_detail=f"总补产需求 {sum(float(x.get('suggested_qty') or 0) for x in suggested_list):,.0f} 箱，缺料项将自动同步采购请购。",
            options=["立即将齐套建议工单转入 APS 排产（推荐）", "暂缓下发，先在 S&OP 核对物料"],
            recommended_option="立即将齐套建议工单转入 APS 排产（推荐）",
            source_ref="MPS-PREVIEW",
            action_map={
                "立即将齐套建议工单转入 APS 排产（推荐）": {"action": "commit_mps", "factory": factory},
            },
        )
        clar_cnt += 1
        steps_summary.append({
            "stage": "4. S&OP与MPS工单衔接",
            "status": "exception",
            "badge": "例外待拍板",
            "summary": f"发现 {len(suggested_list)} 张净需求建议工单（含 {len(shortage_suggested)} 张缺料预警），待确认下发",
        })

    # Stage 5: 14 天跨周滚动有限产能 APS 编排寻优
    aps_dr = aps_orchestrator.run_ai_aps_orchestration(conn, factory=factory, actor=actor, horizon_days=14)
    sd_aps = aps_dr["shadow_diff"]
    aps_within_guard = (
        sd_aps["overflow_after"] <= sd_aps["overflow_before"]
        and sd_aps["overtime_cost_delta"] <= float(pol["max_aps_ot_cost_increase"])
    )
    if branch_only:
        branch_payload["aps_draft_id"] = aps_dr["draft_id"]
        steps_summary.append({
            "stage": "5. 14天有限产能排产",
            "status": "branch_ready",
            "badge": "护栏内" if aps_within_guard else "超阈值高风险",
            "summary": f"草案 {aps_dr['draft_id']} 准时率 {sd_aps['otd_pct_after']}%，加班变动 ¥{sd_aps['overtime_cost_delta']:+,.0f}",
        })
    elif can_auto and aps_within_guard:
        aps_orchestrator.review_aps_draft(conn, draft_id=aps_dr["draft_id"], decision="approve", actor=f"{actor}(例外自治)")
        auto_exec_cnt += 1
        steps_summary.append({
            "stage": "5. 14天有限产能排产",
            "status": "auto_done",
            "badge": "自动生效",
            "summary": f"草案 {aps_dr['draft_id']} 准时率 {sd_aps['otd_pct_after']}%，加班变动 ¥{sd_aps['overtime_cost_delta']:+,.0f} 在安全线内，已落库全厂唯一生效排程",
        })
    else:
        exc_cnt += 1
        create_clarification(
            conn,
            domain="有限排产",
            owner_role="排程主管",
            severity="高",
            question=f"排产草案 {aps_dr['draft_id']} 触发例外（溢出 {sd_aps['overflow_after']} 单 / 加班变动 ¥{sd_aps['overtime_cost_delta']:+,.0f}），请问优先保交期还是控成本？",
            context_detail=f"准时率 {sd_aps['otd_pct_after']}%，CIP 清洗 {sd_aps['cip_hours_after']}h。",
            options=["开启跨线自动分流消除溢出并生效（推荐）", "直接批准当前草案生效", "维持原排产基线"],
            recommended_option="开启跨线自动分流消除溢出并生效（推荐）",
            source_ref=aps_dr["draft_id"],
            action_map={
                "开启跨线自动分流消除溢出并生效（推荐）": {"action": "reorchestrate_aps_alt_routing", "factory": factory},
                "直接批准当前草案生效": {"action": "approve_aps_draft", "draft_id": aps_dr["draft_id"]},
            },
        )
        clar_cnt += 1
        steps_summary.append({
            "stage": "5. 14天有限产能排产",
            "status": "exception",
            "badge": "例外待拍板",
            "summary": f"草案 {aps_dr['draft_id']} 超出自治红线，已推送排程主管拍板",
        })

    # 统一风险分级与 6 项影响账单
    impact_obj = {
        "demand": f"{dem_delta_pct:.1f}% ({delta_12w:+,.0f} 箱)",
        "service": f"准时率 {sd_aps['otd_pct_after']}% / 溢出 {sd_aps['overflow_after']} 单",
        "cost": f"加班变动 ¥{sd_aps['overtime_cost_delta']:+,.0f}",
        "schedule": f"建议工单 {len(suggested_list)} 张（缺料 {len(shortage_suggested)} 张）",
        "inventory": f"健康分 {cln['shadow_diff']['health_score_after']}",
        "waste": f"CIP 清洗 {sd_aps['cip_hours_after']}h",
    }
    is_low_risk = dem_within_guard and aps_within_guard and len(shortage_suggested) == 0 and (exc_cnt == 0)
    risk_level = "low" if is_low_risk else "high"
    br_status = "awaiting_confirm" if (branch_only or exc_cnt > 0) else "auto_merged"

    branch = plan_branch.create_branch(
        conn,
        kind="auto_full_plan",
        title=f"全链路智能方案分支（{trigger_source} · {'低风险护栏内' if is_low_risk else '含超阈值/缺料项'}）",
        source="scheduler" if "定时" in trigger_source else "planner",
        risk_level=risk_level,
        owner_role="需求计划员" if not (not aps_within_guard and dem_within_guard) else "排程主管",
        trigger_reason=f"触发方式：{trigger_source} · 模式：{mode}",
        payload=branch_payload,
        options=[
            {"key": "merge", "label": "确认合并整本方案进主分支（推荐）"},
            {"key": "reject", "label": "驳回本次草案，维持线上主分支不变"},
        ],
        impact=impact_obj,
        diff_summary={"steps_summary": steps_summary, "dem_delta_pct": dem_delta_pct, "aps_ot_cost_delta": sd_aps["overtime_cost_delta"]},
        status=br_status,
        actor=actor,
    )

    rows = conn.execute("SELECT run_id FROM auto_plan_runs").fetchall()
    nums = [int(m.group(1)) for r in rows if (m := re.search(r"AUTO-RUN-(\d+)", str(r["run_id"])))]
    run_id = f"AUTO-RUN-{max(nums, default=0) + 1:03d}"
    elapsed_ms = int((time.perf_counter() - t0) * 1000)
    ts = now_iso()
    if branch_only:
        run_status = f"草稿分支 {branch['branch_id']} 已算完待确认（主分支零变动）"
    else:
        run_status = "全部自动闭环" if exc_cnt == 0 else f"自动完成 {auto_exec_cnt} 步 · {exc_cnt} 项例外待拍板"

    conn.execute(
        """
        INSERT INTO auto_plan_runs
        (run_id, trigger_source, autonomy_mode, factory, status, steps_summary_json,
         auto_executed_count, exceptions_count, clarifications_created, elapsed_ms,
         branch_id, impact_json, merged_version_id, created_at)
        VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)
        """,
        (
            run_id, trigger_source, mode, factory, run_status,
            json.dumps(steps_summary, ensure_ascii=False),
            auto_exec_cnt, exc_cnt, clar_cnt, elapsed_ms,
            branch["branch_id"], json.dumps(impact_obj, ensure_ascii=False),
            branch.get("merged_version_id") or "", ts,
        ),
    )

    sched = conn.execute("SELECT * FROM auto_plan_schedule WHERE id = 1").fetchone()
    if sched:
        nxt = _compute_next_run(str(sched["cadence"]), int(sched["run_weekday"]), str(sched["run_time"]), int(sched["interval_hours"]))
        conn.execute(
            "UPDATE auto_plan_schedule SET last_run_at=?, next_run_at=?, last_run_id=?, updated_at=? WHERE id=1",
            (ts, nxt, run_id, ts),
        )

    append_audit(
        conn, actor=actor, action_type="全链路智能计划运行", target_obj=run_id,
        before_val=f"触发方式：{trigger_source} ({mode})", after_val=run_status,
        approval_status="待确认" if br_status == "awaiting_confirm" else "已生效",
        notes=f"分支 {branch['branch_id']} · 耗时 {elapsed_ms}ms",
    )
    return {
        "run_id": run_id,
        "branch_id": branch["branch_id"],
        "branch_status": branch["status"],
        "risk_level": branch["risk_level"],
        "notify_at": branch["notify_at"],
        "auto_merge_at": branch["auto_merge_at"],
        "escalate_at": branch["escalate_at"],
        "impact": impact_obj,
        "trigger_source": trigger_source,
        "autonomy_mode": mode,
        "status": run_status,
        "auto_executed_count": auto_exec_cnt,
        "exceptions_count": exc_cnt,
        "clarifications_created": clar_cnt,
        "elapsed_ms": elapsed_ms,
        "steps_summary": steps_summary,
        "created_at": ts,
    }


def check_and_run_due_schedule(conn: sqlite3.Connection) -> dict[str, Any] | None:
    """供后台定时器轮询调用：使用数据库原子租约锁防止多 worker 并发重跑，到期自动触发全链路计划。"""
    ensure_autonomy_and_schedule_seeded(conn)
    row = conn.execute("SELECT * FROM auto_plan_schedule WHERE id = 1").fetchone()
    if not row or not int(row["is_enabled"]):
        return None
    nxt = str(row["next_run_at"] or "")
    now_str = now_iso()
    if not nxt or now_str < nxt:
        return None
    # 原子抢占 5 分钟数据库租约锁
    token = f"LOCK-{uuid.uuid4().hex[:10]}"
    lease_until = (datetime.now() + timedelta(minutes=5)).strftime("%Y-%m-%d %H:%M:%S")
    cur = conn.execute(
        """
        UPDATE auto_plan_schedule
        SET lock_token = ?, locked_until = ?
        WHERE id = 1 AND is_enabled = 1 AND (locked_until = '' OR locked_until < ?)
        """,
        (token, lease_until, now_str),
    )
    if cur.rowcount == 0:
        return None
    try:
        return run_full_chain_auto_plan(
            conn,
            factory=str(row["factory"] or "all"),
            trigger_source="定时调度",
            actor="定时调度器",
        )
    finally:
        conn.execute(
            "UPDATE auto_plan_schedule SET lock_token = '', locked_until = '' WHERE id = 1 AND lock_token = ?",
            (token,),
        )


# ============================================================================
# v15.2 分级自治红/黄/绿三区闭环（绿区静默自愈日报 + 黄区沙箱分支 + 红区强预警）
# ============================================================================


def record_green_auto_adjustment(
    conn: sqlite3.Connection,
    *,
    action_type: str,
    summary: str,
    sku_id: str = "",
    mo_id: str = "",
    line_code: str = "",
    qty_delta: float = 0.0,
    detail: dict[str, Any] | None = None,
) -> None:
    from backend.app.db.migrations import ensure_v15_2_industrial_schema

    ensure_v15_2_industrial_schema(conn)
    ts = now_iso()
    digest_date = ts[:10]
    conn.execute(
        """
        INSERT INTO autonomy_green_digest
        (digest_date, zone, action_type, sku_id, mo_id, line_code, qty_delta, summary, detail_json, created_at)
        VALUES (?, 'green', ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            digest_date,
            str(action_type or "auto_adjust"),
            str(sku_id or ""),
            str(mo_id or ""),
            str(line_code or ""),
            round(float(qty_delta or 0.0), 1),
            str(summary or "")[:300],
            json.dumps(detail or {}, ensure_ascii=False),
            ts,
        ),
    )


def run_green_zone_auto_sweep(
    conn: sqlite3.Connection,
    *,
    factory: str = "all",
    actor: str = "分级自治引擎",
) -> dict[str, Any]:
    """执行绿区静默自动微调扫描：仅在不动冻结区、零加班费且位于 DDMRP 绿区时自动吸收低于 MOQ 的余量并记日志。"""
    from backend.app.db.migrations import ensure_v15_2_industrial_schema
    from backend.app.services import aps_smart_batching, safety_stock_engine

    ensure_v15_2_industrial_schema(conn)
    expired_cleared = safety_stock_engine.expire_manual_overrides(conn)
    if expired_cleared > 0:
        record_green_auto_adjustment(
            conn,
            action_type="expire_manual_ss",
            summary=f"绿区自动清理 {expired_cleared} 条已过期人工安全库存覆写并回落模型值",
            qty_delta=0.0,
            detail={"expired_cleared": expired_cleared},
        )

    res = aps_smart_batching.apply_smart_batching(
        conn,
        factory=factory,
        horizon_days=14,
        apply_absorptions=True,
        apply_splits=False,
        apply_campaigns=False,
        actor=actor,
    )
    executed_cnt = int(res.get("absorbed_applied") or 0) + (1 if expired_cleared > 0 else 0)
    absorbed_qty = round(
        sum(float(x.get("absorbed_qty") or 0.0) for x in (res.get("summary") or {}).get("buffer_absorptions") or []),
        1,
    )
    if executed_cnt == 0:
        today = now_iso()[:10]
        already_logged = conn.execute(
            "SELECT 1 FROM autonomy_green_digest WHERE digest_date = ? AND action_type = 'daily_health_check' LIMIT 1",
            (today,),
        ).fetchone()
        if not already_logged:
            record_green_auto_adjustment(
                conn,
                action_type="daily_health_check",
                summary="绿区巡检完成：所有低风险波动均位于 DDMRP 绿区缓冲带内，无需微调",
                detail={"factory": factory},
            )
    return {
        "executed_count": executed_cnt,
        "absorbed_applied": int(res.get("absorbed_applied") or 0),
        "expired_ss_cleared": expired_cleared,
        "absorbed_qty_total": absorbed_qty,
        "snapshot_id": str(res.get("snapshot_id") or ""),
        "message": (
            f"绿区全自动静默处理了 {executed_cnt} 笔微调（未触碰冻结区，零加班成本）"
            if executed_cnt > 0
            else "绿区巡检完毕：当前库存与排程平稳，无待吸收碎单余量"
        ),
    }


def get_autonomy_zone_summary(
    conn: sqlite3.Connection,
    *,
    factory: str = "all",
    days: int = 7,
) -> dict[str, Any]:
    """返回分级自治红/黄/绿三区运行态势（Management by Exception 统一视图，纯只读不触发 DDL）。"""
    from backend.app.db.adapter import table_exists
    from backend.app.services import safety_stock_engine

    fac = (factory or "all").strip() or "all"
    today = now_iso()[:10]
    since_dt = (datetime.now() - timedelta(days=max(1, int(days)))).strftime("%Y-%m-%d")

    today_cnt = 0
    green_items: list[dict[str, Any]] = []
    if table_exists(conn, "autonomy_green_digest"):
        today_cnt = int(
            conn.execute(
                "SELECT COUNT(*) FROM autonomy_green_digest WHERE digest_date = ? AND action_type != 'daily_health_check'",
                (today,),
            ).fetchone()[0]
            or 0
        )
        digest_rows = conn.execute(
            """
            SELECT id, digest_date, zone, action_type, sku_id, mo_id, line_code, qty_delta, summary, created_at
            FROM autonomy_green_digest
            WHERE digest_date >= ?
            ORDER BY id DESC
            LIMIT 20
            """,
            (since_dt,),
        ).fetchall()
        green_items = [dict(r) for r in digest_rows]

    # 黄区：Plan Branch 待人工拍板
    yellow_items: list[dict[str, Any]] = []
    if table_exists(conn, "plan_branches"):
        yellow_rows = conn.execute(
            """
            SELECT branch_id, title, risk_level, owner_role, auto_merge_at, created_at
            FROM plan_branches
            WHERE status = 'awaiting_confirm'
            ORDER BY created_at DESC
            LIMIT 20
            """
        ).fetchall()
        yellow_items = [dict(r) for r in yellow_rows]
    yellow_auto_ok = sum(1 for y in yellow_items if str(y.get("risk_level") or "") == "low")

    # 红区：突发故障(BD) / QMS隔离 / DDMRP红区告急 SKU
    bd_cnt = 0
    qms_cnt = 0
    red_items: list[dict[str, Any]] = []
    try:
        bd_rows = conn.execute(
            "SELECT id, line_code, reason, hours FROM downtime_events WHERE COALESCE(event_category, 'PM') = 'BD' AND COALESCE(status, 'active') = 'active' LIMIT 10"
        ).fetchall()
        bd_cnt = len(bd_rows)
        for r in bd_rows:
            red_items.append({"kind": "bd_downtime", "label": f"产线 {r['line_code']} 突发故障", "detail": f"{r['reason'] or '待排查'}（影响 {r['hours']}h）"})
    except Exception:
        pass
    try:
        qms_rows = conn.execute(
            "SELECT hold_id, item_code, reason, qty FROM qms_holds WHERE status = 'active' LIMIT 10"
        ).fetchall()
        qms_cnt = len(qms_rows)
        for r in qms_rows:
            red_items.append({"kind": "qms_hold", "label": f"QMS 质量隔离 {r['item_code']}", "detail": f"{r['reason'] or '待检'}（{r['qty']} 箱/件）"})
    except Exception:
        pass
    ddmrp_bands = safety_stock_engine.get_sku_ddmrp_bands(conn, factory=fac, auto_seed=False)
    red_skus = [b for b in ddmrp_bands.values() if b["zone"] == "red"]
    for b in red_skus[:6]:
        red_items.append({
            "kind": "ddmrp_red",
            "label": f"{b['sku_id']} {b['sku_name']}",
            "detail": f"在库 {b['on_hand']:,.0f} < 红区底线 {b['red_min_qty']:,.0f} 箱",
        })

    pol_row = conn.execute("SELECT autonomy_mode, auto_merge_delay_minutes, max_auto_merges_per_day FROM autonomy_policy WHERE id = 1").fetchone()
    pol_sum = dict(pol_row) if pol_row else {"autonomy_mode": "branch_confirm", "auto_merge_delay_minutes": 120, "max_auto_merges_per_day": 3}

    return {
        "green": {
            "today_count": today_cnt,
            "recent_count": len(green_items),
            "headline": f"今日绿区全自动静默处理了 {today_cnt} 笔微调" if today_cnt > 0 else "今日绿区暂无待微调碎单（库存平稳）",
            "items": green_items,
        },
        "yellow": {
            "pending_count": len(yellow_items),
            "auto_merge_eligible_count": yellow_auto_ok,
            "branches_preview": yellow_items[:8],
        },
        "red": {
            "alert_count": bd_cnt + qms_cnt + len(red_skus),
            "bd_downtime_count": bd_cnt,
            "qms_hold_count": qms_cnt,
            "red_ddmrp_sku_count": len(red_skus),
            "items": red_items[:12],
        },
        "policy_summary": pol_sum,
    }
